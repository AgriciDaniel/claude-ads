from __future__ import annotations

import json
from pathlib import Path

import pytest

from claude_ads_core.cli import main
from claude_ads_core.contracts import PLATFORMS
from tests.core.test_contracts import account_snapshot, registry_report_bundle

TIER1_PLATFORMS = {"google", "meta"}


def _plugin_root(repo_root: Path) -> Path:
    return repo_root / "plugins" / "paid-ads"


def write_json(tmp_path, name: str, payload) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def test_validate_command_emits_machine_readable_success(tmp_path, capsys):
    path = write_json(tmp_path, "snapshot.json", account_snapshot())
    assert main(["validate", "account-snapshot", path]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output == {
        "contract": "account-snapshot",
        "path": path,
        "status": "valid",
        "validation": "structural",
    }


def test_validate_command_returns_two_and_json_error(tmp_path, capsys):
    path = write_json(tmp_path, "snapshot.json", {"schema_version": "1.0.0"})
    assert main(["validate", "account-snapshot", path]) == 2
    error = json.loads(capsys.readouterr().err)
    assert error["status"] == "invalid"
    assert "missing required" in error["error"]


def test_validate_command_dispatches_audit_worker_result(repo_root: Path, capsys):
    path = repo_root / "tests/fixtures/audit-worker-results/valid.json"
    assert main(["validate", "audit-worker-result", str(path)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["contract"] == "audit-worker-result"
    assert output["validation"] == "structural"


def test_status_command_reports_registry_validated_bundle_status(
    tmp_path, capsys, repo_root: Path
):
    policy_root = _plugin_root(repo_root)
    path = write_json(tmp_path, "report.json", registry_report_bundle(policy_root))
    assert main(["status", path, "--policy-root", str(policy_root)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output == {
        "run_id": "run-20260711-001",
        "completeness": "complete",
        "health_score": None,
        "evidence_coverage": 0.0,
        "status": "insufficient_evidence",
    }


def test_score_command_uses_disabled_registry_profile_for_tier2_platform(
    tmp_path, capsys, repo_root: Path
):
    policy_root = _plugin_root(repo_root)
    findings = write_json(tmp_path, "findings.json", [])
    controls = write_json(tmp_path, "controls.json", [])
    weights = write_json(tmp_path, "weights.json", {})
    assert (
        main(
            [
                "score",
                "--platform",
                "linkedin",
                "--controls",
                controls,
                "--findings",
                findings,
                "--weights",
                weights,
                "--policy-root",
                str(policy_root),
            ]
        )
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert output == {
        "categories": [],
        "evidence_coverage": 0.0,
        "health_score": None,
        "status": "insufficient_evidence",
    }


@pytest.mark.parametrize("platform", sorted(PLATFORMS))
def test_public_score_with_empty_findings_fails_safe_for_every_profile(
    tmp_path, capsys, repo_root: Path, platform: str
):
    policy_root = _plugin_root(repo_root)
    findings = write_json(tmp_path, f"{platform}-findings.json", [])
    assert (
        main(
            [
                "score",
                "--platform",
                platform,
                "--findings",
                findings,
                "--policy-root",
                str(policy_root),
            ]
        )
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert output["health_score"] is None
    assert output["evidence_coverage"] == 0.0
    assert output["status"] == "insufficient_evidence"
    if platform in TIER1_PLATFORMS:
        assert len(output["categories"]) >= 3
    else:
        assert output["categories"] == []


def test_score_command_scores_tier1_google_findings(tmp_path, capsys, repo_root: Path):
    from tests.core.test_scoring_engine import finding

    policy_root = _plugin_root(repo_root)
    google_ids = ["G42", "G43", "G45", "G-CT1", "G14", "G16", "G-KW1", "G37", "G39", "G54"]
    findings = write_json(tmp_path, "google-findings.json", [finding(cid, "pass") for cid in google_ids])
    assert (
        main(
            [
                "score",
                "--platform",
                "google",
                "--findings",
                findings,
                "--policy-root",
                str(policy_root),
            ]
        )
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert output["health_score"] == 100.0
    assert output["evidence_coverage"] == 100.0
    assert output["status"] == "normal"


def test_score_command_rejects_custom_compatibility_inputs(
    tmp_path, capsys, repo_root: Path
):
    policy_root = _plugin_root(repo_root)
    findings = write_json(tmp_path, "findings.json", [])
    controls = write_json(tmp_path, "controls.json", [{"control_id": "invented"}])
    assert (
        main(
            [
                "score",
                "--platform",
                "google",
                "--controls",
                controls,
                "--findings",
                findings,
                "--policy-root",
                str(policy_root),
            ]
        )
        == 2
    )
    error = json.loads(capsys.readouterr().err)
    assert "must exactly match" in error["error"]


def test_legacy_score_flags_without_platform_return_json_error(
    tmp_path, capsys, repo_root: Path
):
    policy_root = _plugin_root(repo_root)
    findings = write_json(tmp_path, "findings.json", [])
    controls = write_json(tmp_path, "controls.json", [])
    weights = write_json(tmp_path, "weights.json", {})
    assert (
        main(
            [
                "score",
                "--controls",
                controls,
                "--findings",
                findings,
                "--weights",
                weights,
                "--policy-root",
                str(policy_root),
            ]
        )
        == 2
    )
    error = json.loads(capsys.readouterr().err)
    assert error["status"] == "invalid"
    assert "--platform is required" in error["error"]


def test_score_command_rejects_noncanonical_finding(tmp_path, capsys, repo_root: Path):
    from tests.core.test_scoring_engine import finding

    policy_root = _plugin_root(repo_root)
    findings = write_json(tmp_path, "findings.json", [finding("invented", "pass")])
    assert (
        main(
            [
                "score",
                "--platform",
                "google",
                "--findings",
                findings,
                "--policy-root",
                str(policy_root),
            ]
        )
        == 2
    )
    assert "non-canonical" in json.loads(capsys.readouterr().err)["error"]


def test_portfolio_recomputes_registry_scores(tmp_path, capsys, repo_root: Path):
    policy_root = _plugin_root(repo_root)
    path = write_json(
        tmp_path,
        "portfolio.json",
        [
            {
                "account_id": "acct-1",
                "platform": "google",
                "findings": [],
                "spend": 100,
                "window": {"start": "2026-06-01", "end": "2026-06-30"},
            }
        ],
    )
    assert main(["portfolio", path, "--policy-root", str(policy_root)]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "accounts": [],
        "health_score": None,
        "status": "insufficient_evidence",
        "weighting": "none",
    }


def test_portfolio_rejects_caller_supplied_health(tmp_path, capsys, repo_root: Path):
    policy_root = _plugin_root(repo_root)
    path = write_json(
        tmp_path,
        "portfolio.json",
        [
            {
                "account_id": "acct-1",
                "platform": "google",
                "findings": [],
                "health_score": 100,
            }
        ],
    )
    assert main(["portfolio", path, "--policy-root", str(policy_root)]) == 2
    assert "unverifiable caller fields" in json.loads(capsys.readouterr().err)["error"]


def test_status_rejects_forged_non_null_health(tmp_path, capsys, repo_root: Path):
    policy_root = _plugin_root(repo_root)
    bundle = registry_report_bundle(policy_root)
    bundle["scoring"]["health_score"] = 100.0
    path = write_json(tmp_path, "forged-report.json", bundle)
    assert main(["status", path, "--policy-root", str(policy_root)]) == 2
    assert "does not match canonical" in json.loads(capsys.readouterr().err)["error"]


def test_status_rejects_complete_bundle_with_failed_platform_worker(
    tmp_path, capsys, repo_root: Path
):
    policy_root = _plugin_root(repo_root)
    bundle = registry_report_bundle(policy_root)
    bundle["run_manifest"]["worker_status"] = {"google": "failed"}
    path = write_json(tmp_path, "contradictory-report.json", bundle)
    assert main(["status", path, "--policy-root", str(policy_root)]) == 2
    assert "unfinished or failed" in json.loads(capsys.readouterr().err)["error"]


def test_ingest_export_command_emits_normalized_snapshot_across_formats(capsys):
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "exports" / "google.csv"
    assert main(["ingest-export", "--platform", "google", str(fixture)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["schema_version"] == "1.0.0"
    assert output["account"]["platform"] == "google"
    assert output["spend"] == 42.5

    native_fixture = Path(__file__).resolve().parents[1] / "fixtures" / "native_exports" / "google.csv"
    assert main(["ingest-export", "--platform", "google", "--format", "native", str(native_fixture)]) == 0
    native_out = json.loads(capsys.readouterr().out)
    assert native_out["spend"] == 42.5


def test_cli_math_and_diagnose_commands(tmp_path, capsys, repo_root: Path):
    assert (
        main(
            [
                "math",
                "--spend",
                "1000",
                "--impressions",
                "50000",
                "--clicks",
                "1000",
                "--conversions",
                "50",
                "--conversion-value",
                "5000",
                "--business-revenue",
                "3500",
                "--gross-margin",
                "40%",
            ]
        )
        == 0
    )
    math_out = json.loads(capsys.readouterr().out)
    assert math_out["unit_metrics"]["cpa"] == 20.0
    assert math_out["unit_metrics"]["roas"] == 5.0
    assert math_out["unit_metrics"]["break_even_roas"] == 2.5
    assert math_out["mer_reconciliation"]["blended_mer"] == 3.5
    assert math_out["mer_reconciliation"]["overclaim_flag"] is True

    snap_path = write_json(tmp_path, "snap.json", account_snapshot())
    policy_root = _plugin_root(repo_root)
    assert main(["diagnose", snap_path, "--policy-root", str(policy_root)]) == 0
    diag_out = json.loads(capsys.readouterr().out)
    assert diag_out["platform"] == "google"
    assert len(diag_out["findings"]) == 10
    assert diag_out["scoring"]["status"] == "insufficient_evidence"


def test_cli_diagnose_context_flags_and_export_editor_command(tmp_path, capsys, repo_root: Path):
    # L2: diagnose accepts --currency, --account-id, --start, --end on raw CSV
    csv_path = tmp_path / "search-terms.csv"
    csv_path.write_text(
        "Search term,Campaign,Clicks,Cost,Conversions\n"
        "free crm download,Generic Search,45,180.00,0\n"
        "buy crm software,Brand Search,30,120.00,6\n",
        encoding="utf-8",
    )
    assert (
        main(
            [
                "diagnose",
                str(csv_path),
                "--platform",
                "google",
                "--currency",
                "EUR",
                "--account-id",
                "acct-eu-1",
                "--start",
                "2026-10-01",
                "--end",
                "2026-10-31",
                "--policy-root",
                str(_plugin_root(repo_root)),
            ]
        )
        == 0
    )
    diag_out = json.loads(capsys.readouterr().out)
    assert diag_out["currency"] == "EUR"
    assert diag_out["account_id"] == "acct-eu-1"
    assert diag_out["window"] == {"start": "2026-10-01", "end": "2026-10-31"}
    assert diag_out["search_term_ngrams"]["zero_conversion_spend"] == 180.0

    # export-editor --kind negatives --root --output
    neg_out_csv = tmp_path / "negatives-editor.csv"
    assert (
        main(
            [
                "export-editor",
                "--input",
                str(csv_path),
                "--kind",
                "negatives",
                # No keyword inventory in this fixture: opt in to the unverified draft (#75).
                "--allow-missing-keyword-inventory",
                "--root",
                str(tmp_path),
                "--output",
                "negatives-editor.csv",
            ]
        )
        == 0
    )
    neg_receipt = json.loads(capsys.readouterr().out)
    assert neg_receipt["status"] == "draft_for_human_review"
    assert neg_receipt["row_count"] == 1
    assert neg_receipt["output_path"] == "negatives-editor.csv"
    assert str(tmp_path) not in neg_receipt["output_path"]
    assert neg_out_csv.is_file()
    assert "free crm download" in neg_out_csv.read_text(encoding="utf-8")

    # export-editor --kind bid-targets --root --output
    camp_snap = account_snapshot()
    camp_snap["campaigns"] = [
        {
            "campaign_id": "c-1",
            "name": "Loose tCPA Campaign",
            "status": "enabled",
            "spend": 1000.0,
            "conversions": 40.0,
            "bidding_strategy": "target_cpa",
            "target_cpa": 50.0,
            "is_lost_budget": 0.35,
            "is_lost_rank": 0.05,
        }
    ]
    camp_snap_path = write_json(tmp_path, "loose-snap.json", camp_snap)
    bt_out_csv = tmp_path / "bid-targets-editor.csv"
    assert (
        main(
            [
                "export-editor",
                "--input",
                camp_snap_path,
                "--kind",
                "bid-targets",
                "--root",
                str(tmp_path),
                "--output",
                "bid-targets-editor.csv",
            ]
        )
        == 0
    )
    bt_receipt = json.loads(capsys.readouterr().out)
    assert bt_receipt["status"] == "draft_for_human_review"
    assert bt_receipt["row_count"] == 1
    assert bt_receipt["output_path"] == "bid-targets-editor.csv"
    assert "Loose tCPA Campaign" in bt_out_csv.read_text(encoding="utf-8")


def test_cli_cockpit_action_accepts_export_editor_operation(tmp_path, capsys, repo_root: Path):
    from claude_ads_core.cli import build_parser

    parsed = build_parser().parse_args(
        [
            "cockpit",
            "action",
            "--runs-root",
            str(tmp_path),
            "--run-id",
            "demo-current",
            "--operation",
            "export-editor",
            "--expected-fingerprint",
            "0" * 64,
        ]
    )
    assert parsed.operation == "export-editor"

    policy_root = _plugin_root(repo_root)
    runs_root = tmp_path / "runs"
    assert main(["cockpit", "demo", "--runs-root", str(runs_root), "--policy-root", str(policy_root)]) == 0
    demo_info = json.loads(capsys.readouterr().out)
    demo_policy = demo_info["policy_root"]

    assert (
        main(
            [
                "cockpit",
                "snapshot",
                "--runs-root",
                str(runs_root),
                "--run-id",
                "demo-current",
                "--policy-root",
                str(demo_policy),
            ]
        )
        == 0
    )
    snap = json.loads(capsys.readouterr().out)
    fingerprint = snap["fingerprint"]

    # Confirm CLI dispatches --operation export-editor to cockpit.action (no argparse exit-2).
    code = main(
        [
            "cockpit",
            "action",
            "--runs-root",
            str(runs_root),
            "--run-id",
            "demo-current",
            "--operation",
            "export-editor",
            "--expected-fingerprint",
            fingerprint,
            "--policy-root",
            str(demo_policy),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    receipt = json.loads(captured.out)
    assert receipt["operation"] == "export-editor"


def test_cli_export_editor_utf16_gaql_json_containment_and_error_redaction(tmp_path, capsys):
    import os
    import stat

    # UTF-16 LE BOM Google Ads CSV
    utf16_csv = tmp_path / "utf16-search-terms.csv"
    utf16_csv.write_bytes(
        "Search term\tCampaign\tClicks\tCost\tConversions\nfree tool\tBrand\t12\t60.00\t0\n".encode("utf-16")
    )
    assert (
        main(
            [
                "export-editor",
                "--input",
                str(utf16_csv),
                "--kind",
                "negatives",
                # No keyword inventory in this fixture: opt in to the unverified draft (#75).
                "--allow-missing-keyword-inventory",
                "--root",
                str(tmp_path),
                "--output",
                "sub/utf16-out.csv",
            ]
        )
        == 0
    )
    utf16_receipt = json.loads(capsys.readouterr().out)
    assert utf16_receipt["row_count"] == 1
    assert utf16_receipt["output_path"] == "sub/utf16-out.csv"
    out_file = tmp_path / "sub" / "utf16-out.csv"
    if os.name != "nt":
        assert stat.S_IMODE(out_file.stat().st_mode) == 0o600

    # --format gaql-json routes JSON through ingest_export_text instead of treating as AccountSnapshot
    gaql_path = write_json(
        tmp_path,
        "gaql-terms.json",
        {
            "results": [
                {
                    "campaign": {"id": "c-1", "name": "Core Search"},
                    "adGroup": {"id": "ag-1", "name": "Brand Exact"},
                    "searchTermView": {"searchTerm": "free demo download"},
                    "metrics": {"costMicros": "75000000", "clicks": "15", "conversions": 0},
                }
            ]
        },
    )
    assert (
        main(
            [
                "export-editor",
                "--input",
                gaql_path,
                "--format",
                "gaql-json",
                "--kind",
                "negatives",
                "--allow-missing-keyword-inventory",
            ]
        )
        == 0
    )
    gaql_receipt = json.loads(capsys.readouterr().out)
    assert gaql_receipt["row_count"] == 1
    assert "free demo download" in gaql_receipt["csv_text"]
    assert "Brand Exact" in gaql_receipt["csv_text"]

    # Reject path traversal and absolute output paths
    assert (
        main(
            [
                "export-editor",
                "--input",
                gaql_path,
                "--kind",
                "negatives",
                "--root",
                str(tmp_path),
                "--output",
                "../escape.csv",
            ]
        )
        == 2
    )
    err = json.loads(capsys.readouterr().err)
    assert err["status"] == "invalid"
    assert str(tmp_path) not in err["error"]

    # Reject symlink destination
    outside = tmp_path / "outside.csv"
    outside.write_text("orig", encoding="utf-8")
    safe_root = tmp_path / "safe"
    safe_root.mkdir()
    (safe_root / "link.csv").symlink_to(outside)
    assert (
        main(
            [
                "export-editor",
                "--input",
                gaql_path,
                "--kind",
                "negatives",
                "--root",
                str(safe_root),
                "--output",
                "link.csv",
            ]
        )
        == 2
    )
    capsys.readouterr()
    assert outside.read_text(encoding="utf-8") == "orig"

    # CLI stderr redacts local paths and secret tokens
    secret_missing = tmp_path / "token=EAA1234567890abcdefghij.json"
    assert main(["validate", "account-snapshot", str(secret_missing)]) == 2
    err_secret = json.loads(capsys.readouterr().err)["error"]
    assert "EAA1234567890abcdefghij" not in err_secret
    assert str(tmp_path) not in err_secret


def test_orchestration_store_supersedes_rejects_role_change_and_uses_lock(tmp_path, repo_root: Path):
    import copy
    from claude_ads_core.orchestration import OrchestrationError, OrchestrationStore

    fixtures = json.loads(
        (repo_root / "tests/fixtures/workflows/valid-artifacts.json").read_text(encoding="utf-8")
    )
    store = OrchestrationStore(tmp_path / "orch")
    first = copy.deepcopy(fixtures["orchestration-result"])
    store.write("result", first)
    assert len(store.list("result")) == 1

    wrong_role = copy.deepcopy(first)
    wrong_role["result_id"] = "build-plan-result-wrong-role"
    wrong_role["supersedes"] = first["result_id"]
    wrong_role["created_at"] = "2026-07-11T10:25:00Z"
    wrong_role["role"] = "different-worker"
    with pytest.raises(OrchestrationError, match="same role"):
        store.write("result", wrong_role)
