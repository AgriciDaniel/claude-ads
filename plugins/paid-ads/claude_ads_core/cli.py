"""Command-line interface for deterministic Claude Ads core operations."""

from __future__ import annotations

import argparse
from datetime import date
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .adapters import AdapterError, ingest_export, ingest_export_text
from .adapters.base import decode_export_bytes, read_bounded_bytes
from .contracts import CONTRACT_NAMES, ContractError, load_contract, validate_contract
from .control_registry import RegistryError, load_control_registry
from .diagnostics import DiagnosticsError, run_diagnostics
from .editor_export import EditorExportError, generate_google_ads_editor_csv
from .math_engine import (
    MathEngineError,
    compute_meta_attribution_inflation,
    compute_snapshot_math,
    compute_unit_metrics,
    reconcile_mer_ncac,
)
from .policy_root import PolicyRootError, resolve_policy_root
from .redaction import redact_paths, redact_sensitive_text
from .report_policy import validate_report_bundle_policy
from .reporting import ReportRenderError, atomic_write_report, write_report_bundle
from .product_status import ProductStatusError, evaluate_product_status
from .scoring import ScoringError, score_portfolio


def _read_json(path: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot load {path}: {exc}") from exc


def _emit(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="claude-ads-core")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("validate", help="validate a versioned JSON contract")
    validate.add_argument("contract", choices=CONTRACT_NAMES)
    validate.add_argument("path")

    score = commands.add_parser("score", help="score one account")
    score.add_argument("--platform")
    score.add_argument("--findings", required=True)
    score.add_argument("--policy-root")
    score.add_argument("--controls", help="compatibility input; must exactly match the registry")
    score.add_argument("--weights", help="compatibility input; must exactly match the registry")

    portfolio = commands.add_parser("portfolio", help="aggregate account scores")
    portfolio.add_argument("path", help="JSON array of platform finding records")
    portfolio.add_argument("--policy-root")

    status = commands.add_parser("status", help="show repository status, or a report bundle when path is supplied")
    status.add_argument("path", nargs="?")
    status.add_argument("--root", "--policy-root", dest="policy_root")
    status.add_argument("--as-of")
    status.add_argument("--release-gate")

    next_command = commands.add_parser("next", help="show exactly one repository-artifact blocker")
    next_command.add_argument("--root", "--policy-root", dest="policy_root")
    next_command.add_argument("--as-of", required=True)
    next_command.add_argument("--release-gate")

    render = commands.add_parser(
        "render",
        aliases=["report"],
        help="render a validated report bundle beneath a safe output root",
    )
    render.add_argument("path", help="ReportBundle JSON input")
    render.add_argument("--format", choices=("markdown", "html", "pdf"), default="markdown")
    render.add_argument("--root", default=".claude-ads/runs", help="safe root for report artifacts")
    render.add_argument("--policy-root", help="root containing canonical control-plane resources")
    render.add_argument("--output", help="relative output path; defaults to <run-id>/report.<extension>")

    ingest = commands.add_parser(
        "ingest-export",
        help="normalize generic CSV, native CSV, forgiving UI CSV, or GAQL/Meta API JSON",
    )
    ingest.add_argument("--platform", required=True)
    ingest.add_argument(
        "--format",
        dest="export_format",
        choices=("auto", "generic", "native", "ui-csv", "gaql-json", "meta-json"),
        default="auto",
    )
    ingest.add_argument("--currency")
    ingest.add_argument("--account-id")
    ingest.add_argument("--campaign-id")
    ingest.add_argument("--start")
    ingest.add_argument("--end")
    ingest.add_argument("path")

    math_cmd = commands.add_parser(
        "math",
        help="compute deterministic exact-Decimal paid-media unit metrics, MER, and view-through share",
    )
    math_cmd.add_argument("--snapshot", help="optional AccountSnapshot JSON file")
    math_cmd.add_argument("--spend")
    math_cmd.add_argument("--impressions")
    math_cmd.add_argument("--clicks")
    math_cmd.add_argument("--conversions")
    math_cmd.add_argument("--conversion-value")
    math_cmd.add_argument("--business-revenue")
    math_cmd.add_argument("--gross-margin")
    math_cmd.add_argument("--ltv")
    math_cmd.add_argument("--new-customers")
    math_cmd.add_argument("--conv-1d-view")
    math_cmd.add_argument("--conv-7d-click")

    diagnose = commands.add_parser(
        "diagnose",
        help="run deterministic paid-media diagnostics and Tier-1 health scoring",
    )
    diagnose.add_argument("path", help="AccountSnapshot JSON or raw export file")
    diagnose.add_argument("--platform", help="platform ID when passing a raw CSV or GAQL/Meta JSON export")
    diagnose.add_argument(
        "--format",
        dest="export_format",
        choices=("auto", "generic", "native", "ui-csv", "gaql-json", "meta-json"),
        default="auto",
    )
    diagnose.add_argument("--currency")
    diagnose.add_argument("--account-id")
    diagnose.add_argument("--start")
    diagnose.add_argument("--end")
    diagnose.add_argument("--policy-root")
    diagnose.add_argument("--business-revenue")
    diagnose.add_argument("--gross-margin")
    diagnose.add_argument("--ltv")
    diagnose.add_argument("--new-customers")

    export_editor = commands.add_parser(
        "export-editor",
        help="generate a draft-for-human-review Google Ads Editor RFC-4180 bulk CSV",
    )
    export_editor.add_argument("--input", required=True, help="AccountSnapshot JSON, diagnostics JSON, or raw CSV export")
    export_editor.add_argument("--kind", required=True, choices=("negatives", "bid-targets"))
    export_editor.add_argument("--root", default=None, help="safe output root for --output CSV artifacts")
    export_editor.add_argument("--output", help="optional relative destination path beneath --root to write the RFC-4180 CSV file")
    export_editor.add_argument("--platform", default="google", help="platform ID when passing a raw CSV export")
    export_editor.add_argument(
        "--format",
        dest="export_format",
        choices=("auto", "generic", "native", "ui-csv", "gaql-json", "meta-json"),
        default="auto",
    )
    export_editor.add_argument("--max-rows", type=int, default=500)
    export_editor.add_argument(
        "--min-clicks", type=int, default=None,
        help="minimum clicks before a zero-conversion search term becomes a negative candidate (default 10)",
    )
    export_editor.add_argument(
        "--min-spend", default=None,
        help="minimum spend for a negative candidate (default: one account-average CPA)",
    )
    export_editor.add_argument(
        "--allow-missing-keyword-inventory", action="store_true",
        help=(
            "export negatives even when no positive keyword inventory is available "
            "(unverified draft with a #75 warning); by default negatives fail closed"
        ),
    )
    export_editor.add_argument("--currency")
    export_editor.add_argument("--account-id")
    export_editor.add_argument("--start")
    export_editor.add_argument("--end")

    from .cockpit import OPERATIONS as cockpit_operations

    cockpit = commands.add_parser("cockpit", help="inspect runs through the optional local workbench")
    cockpit_commands = cockpit.add_subparsers(dest="cockpit_command", required=True)
    for name in ("doctor", "snapshot", "compare", "action", "demo"):
        command = cockpit_commands.add_parser(name)
        command.add_argument("--policy-root")
        command.add_argument("--runs-root", required=name != "doctor")
        if name in {"snapshot", "compare", "action"}:
            command.add_argument("--run-id", required=True)
        if name in {"snapshot", "compare"}:
            command.add_argument("--as-of", help="explicit evaluation-date override, YYYY-MM-DD")
        if name == "compare":
            command.add_argument("--baseline-id", required=True)
        if name == "action":
            command.add_argument("--operation", required=True, choices=cockpit_operations)
            command.add_argument("--expected-fingerprint", required=True)
            command.add_argument("--input-id")
            command.add_argument("--format", choices=("markdown", "html", "pdf"), default="markdown")
    return parser


def _build_ingest_context(args: argparse.Namespace) -> dict[str, str]:
    context: dict[str, str] = {}
    for attr, key in (
        ("currency", "currency"),
        ("account_id", "account_id"),
        ("campaign_id", "campaign_id"),
        ("start", "start"),
        ("end", "end"),
    ):
        value = getattr(args, attr, None)
        if value:
            context[key] = value
    return context


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "cockpit":
            # Optional UI consumers and portable callers use the same backend.
            from .cockpit import CockpitError, action, compare, create_demo, doctor, snapshot

            try:
                policy_root = resolve_policy_root(args.policy_root)
            except PolicyRootError as exc:
                raise CockpitError("Cannot resolve Cockpit policy resources; supply a valid --policy-root.") from exc
            as_of = None
            if getattr(args, "as_of", None):
                try:
                    as_of = date.fromisoformat(args.as_of)
                    if as_of.isoformat() != args.as_of:
                        raise ValueError("canonical date required")
                except ValueError as exc:
                    raise CockpitError("--as-of must be an ISO 8601 date.") from exc
            if args.cockpit_command == "doctor":
                payload = doctor(policy_root, args.runs_root)
            elif args.cockpit_command == "snapshot":
                payload = snapshot(args.runs_root, args.run_id, policy_root, as_of=as_of)
            elif args.cockpit_command == "compare":
                payload = compare(args.runs_root, args.run_id, args.baseline_id, policy_root, as_of=as_of)
            elif args.cockpit_command == "demo":
                payload = create_demo(args.runs_root, policy_root)
            else:
                payload = action(
                    args.runs_root, args.run_id, policy_root, args.operation,
                    expected_fingerprint=args.expected_fingerprint,
                    input_id=args.input_id, format=args.format,
                )
            _emit(payload)
        elif args.command == "validate":
            load_contract(args.contract, args.path)
            _emit(
                {
                    "contract": args.contract,
                    "path": args.path,
                    "status": "valid",
                    "validation": "structural",
                }
            )
        elif args.command == "score":
            findings = _read_json(args.findings)
            if not isinstance(findings, list):
                raise ScoringError("findings must be an array")
            if not args.platform:
                raise ScoringError(
                    "--platform is required so controls and weights can be verified "
                    "against the canonical registry"
                )
            policy_root = resolve_policy_root(args.policy_root)
            registry = load_control_registry(policy_root)
            expected_controls, expected_weights = registry.canonical_scoring_inputs(args.platform)
            if args.controls is not None:
                controls = _read_json(args.controls)
                if controls != list(expected_controls):
                    raise ScoringError(
                        "--controls is a compatibility input and must exactly match "
                        "the canonical scoring profile"
                    )
            if args.weights is not None:
                weights = _read_json(args.weights)
                if weights != dict(expected_weights):
                    raise ScoringError(
                        "--weights is a compatibility input and must exactly match "
                        "the canonical scoring profile"
                    )
            _emit(registry.score_platform(args.platform, findings).to_dict())
        elif args.command == "portfolio":
            accounts = _read_json(args.path)
            if not isinstance(accounts, list):
                raise ScoringError("portfolio input must be an array")
            policy_root = resolve_policy_root(args.policy_root)
            registry = load_control_registry(policy_root)
            scored_accounts: list[dict[str, Any]] = []
            allowed = {"account_id", "platform", "findings", "spend", "window"}
            for index, account in enumerate(accounts):
                if not isinstance(account, dict):
                    raise ScoringError(f"accounts[{index}] must be an object")
                unexpected = sorted(set(account) - allowed)
                if unexpected:
                    raise ScoringError(
                        f"accounts[{index}] contains unverifiable caller fields: "
                        f"{', '.join(unexpected)}"
                    )
                account_id = account.get("account_id")
                platform = account.get("platform")
                findings = account.get("findings")
                if not isinstance(account_id, str) or not account_id:
                    raise ScoringError(f"accounts[{index}].account_id must be a non-empty string")
                if not isinstance(platform, str) or not platform:
                    raise ScoringError(f"accounts[{index}].platform must be a non-empty string")
                if not isinstance(findings, list):
                    raise ScoringError(f"accounts[{index}].findings must be an array")
                scoring = registry.score_platform(platform, findings)
                scored = {
                    "account_id": account_id,
                    "health_score": scoring.health_score,
                    "status": scoring.status,
                    "spend": account.get("spend"),
                    "window": account.get("window"),
                }
                scored_accounts.append(scored)
            _emit(score_portfolio(scored_accounts).to_dict())
        elif args.command == "status":
            if args.path:
                bundle = _read_json(args.path)
                policy_root = resolve_policy_root(args.policy_root)
                validate_report_bundle_policy(bundle, load_control_registry(policy_root))
                scoring = bundle["scoring"]
                manifest = bundle["run_manifest"]
                _emit(
                    {
                        "run_id": manifest["run_id"],
                        "completeness": manifest["completeness"],
                        "health_score": scoring["health_score"],
                        "evidence_coverage": scoring["evidence_coverage"],
                        "status": scoring["status"],
                    }
                )
            else:
                if not args.as_of:
                    raise ProductStatusError("repository status requires --as-of YYYY-MM-DD")
                try:
                    as_of = date.fromisoformat(args.as_of)
                except ValueError as exc:
                    raise ProductStatusError("--as-of must be an ISO 8601 date") from exc
                _emit(
                    evaluate_product_status(
                        resolve_policy_root(args.policy_root),
                        as_of=as_of,
                        release_gate_path=args.release_gate,
                    )
                )
        elif args.command == "next":
            try:
                as_of = date.fromisoformat(args.as_of)
            except ValueError as exc:
                raise ProductStatusError("--as-of must be an ISO 8601 date") from exc
            status_payload = evaluate_product_status(
                resolve_policy_root(args.policy_root),
                as_of=as_of,
                release_gate_path=args.release_gate,
            )
            _emit(
                {
                    "schema_version": status_payload["schema_version"],
                    "as_of": status_payload["as_of"],
                    "selection_policy": status_payload["selection_policy"],
                    "next_blocker": status_payload["next_blocker"],
                }
            )
        elif args.command in {"render", "report"}:
            bundle = load_contract("report-bundle", args.path)
            policy_root = resolve_policy_root(args.policy_root)
            extension = {"markdown": "md", "html": "html", "pdf": "pdf"}[args.format]
            destination = args.output or f"{bundle['run_manifest']['run_id']}/report.{extension}"
            output_path = write_report_bundle(
                bundle,
                args.format,
                args.root,
                destination,
                policy_root=policy_root,
            )
            root_path = Path(args.root)
            rel_output = output_path.relative_to(root_path.resolve(strict=True))
            emitted_path = str(root_path / rel_output)
            _emit(
                {
                    "format": args.format,
                    "path": emitted_path,
                    "run_id": bundle["run_manifest"]["run_id"],
                    "status": "rendered",
                }
            )
        elif args.command == "ingest-export":
            context = _build_ingest_context(args)
            _emit(
                ingest_export(
                    args.path,
                    args.platform,
                    fmt=args.export_format,
                    context=context or None,
                )
            )
        elif args.command == "math":
            if args.snapshot:
                snapshot = load_contract("account-snapshot", args.snapshot)
                payload = compute_snapshot_math(
                    snapshot,
                    business_revenue=args.business_revenue,
                    gross_margin=args.gross_margin,
                    customer_ltv=args.ltv,
                    new_customers=args.new_customers,
                )
            else:
                if args.spend is None:
                    raise MathEngineError("math requires either --snapshot PATH or --spend VALUE")
                payload = {
                    "unit_metrics": compute_unit_metrics(
                        spend=args.spend,
                        impressions=args.impressions,
                        clicks=args.clicks,
                        conversions=args.conversions,
                        conversion_value=args.conversion_value,
                        gross_margin=args.gross_margin,
                        customer_ltv=args.ltv,
                        new_customers=args.new_customers,
                    )
                }
                if args.business_revenue is not None and args.conversion_value is not None:
                    payload["mer_reconciliation"] = reconcile_mer_ncac(
                        platform_spend=args.spend,
                        platform_revenue=args.conversion_value,
                        business_revenue=args.business_revenue,
                        new_customers=args.new_customers,
                    )
                if args.conv_1d_view is not None and args.conv_7d_click is not None:
                    payload["meta_attribution_inflation"] = compute_meta_attribution_inflation(
                        conv_1d_view=args.conv_1d_view,
                        conv_7d_click=args.conv_7d_click,
                    )
            _emit(payload)
        elif args.command == "diagnose":
            if args.platform:
                context = _build_ingest_context(args)
                snapshot = ingest_export(
                    args.path,
                    args.platform,
                    fmt=args.export_format,
                    context=context or None,
                )
            else:
                snapshot = load_contract("account-snapshot", args.path)
            registry = None
            try:
                policy_root = resolve_policy_root(args.policy_root)
                registry = load_control_registry(policy_root)
            except PolicyRootError:
                if args.policy_root is not None:
                    raise
            _emit(
                run_diagnostics(
                    snapshot,
                    registry=registry,
                    business_revenue=args.business_revenue,
                    gross_margin=args.gross_margin,
                    customer_ltv=args.ltv,
                    new_customers=args.new_customers,
                )
            )
        elif args.command == "export-editor":
            raw_bytes = read_bounded_bytes(args.input, error_cls=EditorExportError)
            raw_text = decode_export_bytes(
                raw_bytes,
                error_cls=EditorExportError,
                allow_utf16=True,
            )
            stripped = raw_text.lstrip()
            payload_in: Any = None
            if args.export_format == "auto" and stripped.startswith("{"):
                try:
                    parsed = json.loads(raw_text)
                except json.JSONDecodeError as exc:
                    raise EditorExportError(f"cannot parse JSON input: {exc}") from exc
                if isinstance(parsed, dict):
                    keys = set(parsed)
                    if {"account", "window", "campaigns"} <= keys:
                        validate_contract("account-snapshot", parsed)
                        payload_in = parsed
                    elif "search_term_ngrams" in parsed or "budget_is_triage" in parsed:
                        payload_in = parsed
            if payload_in is None:
                context = _build_ingest_context(args)
                payload_in = ingest_export_text(
                    raw_text,
                    args.platform,
                    fmt=args.export_format,
                    context=context or None,
                )
            floor_kwargs: dict[str, object] = {}
            if args.min_clicks is not None:
                floor_kwargs["min_clicks"] = args.min_clicks
            if args.min_spend is not None:
                floor_kwargs["min_spend"] = args.min_spend
            if args.allow_missing_keyword_inventory:
                floor_kwargs["allow_missing_keyword_inventory"] = True
            receipt = generate_google_ads_editor_csv(
                payload_in,
                kind=args.kind,
                max_rows=args.max_rows,
                **floor_kwargs,
            )
            if args.output:
                root_arg = args.root or os.environ.get("CLAUDE_ADS_OUTPUT_ROOT") or "."
                try:
                    out_path = atomic_write_report(
                        root_arg,
                        args.output,
                        receipt["csv_text"].encode("utf-8"),
                    )
                    root_resolved = Path(root_arg).resolve(strict=True)
                    receipt["output_path"] = out_path.relative_to(root_resolved).as_posix()
                except (OSError, ValueError, ReportRenderError) as exc:
                    raise EditorExportError(f"cannot write editor export: {exc}") from exc
            _emit(receipt)
    except (
        AdapterError,
        ContractError,
        DiagnosticsError,
        EditorExportError,
        MathEngineError,
        PolicyRootError,
        ProductStatusError,
        RegistryError,
        ReportRenderError,
        ScoringError,
    ) as exc:
        if args.command == "cockpit":
            error = "Cockpit validation failed."
        else:
            error = redact_paths(redact_sensitive_text(str(exc)))
        print(json.dumps({"status": "invalid", "error": error}, sort_keys=True), file=sys.stderr)
        return 2
    except ValueError as exc:
        if args.command != "cockpit":
            raise
        # Only public, bounded Cockpit diagnostics may cross the bridge.
        from .cockpit import CockpitError

        error = str(exc) if isinstance(exc, CockpitError) else "Cockpit validation failed."
        print(json.dumps({"status": "invalid", "error": error}, sort_keys=True), file=sys.stderr)
        return 2
    except (OSError, RecursionError) as exc:
        if args.command != "cockpit":
            raise
        print(json.dumps({"status": "invalid", "error": "Local Cockpit resources are unavailable."}, sort_keys=True), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
