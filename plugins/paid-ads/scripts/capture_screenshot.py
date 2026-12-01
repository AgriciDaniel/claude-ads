#!/usr/bin/env python3
"""
Capture screenshots of ad landing pages for creative audit.

Usage:
    python capture_screenshot.py https://example.com/landing --egress-attestation attestation.json
    python capture_screenshot.py https://example.com/landing --viewport mobile --egress-attestation attestation.json
    python capture_screenshot.py https://example.com/landing --all --egress-attestation attestation.json
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Mapping, Any
from urllib.parse import urlparse

_SCRIPTS_DIR = Path(__file__).resolve().parent
_PLUGIN_ROOT = _SCRIPTS_DIR.parent
for _bootstrap_path in (_PLUGIN_ROOT, _SCRIPTS_DIR):
    _bootstrap_str = str(_bootstrap_path)
    if _bootstrap_str not in sys.path:
        sys.path.insert(0, _bootstrap_str)

from claude_ads_core.contracts import ContractError, load_contract, validate_contract
from url_utils import (
    EgressSandboxAttestation,
    LOCAL_BROWSER_WARNING,
    artifact_locator,
    create_guarded_browser_context,
    load_egress_sandbox_attestation,
    resolve_output_path,
    sanitize_error,
    validate_browser_url,
    write_output_atomic,
)

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
except ImportError:
    sync_playwright = None  # type: ignore[assignment]
    PlaywrightTimeout = TimeoutError  # type: ignore[assignment,misc]


VIEWPORTS = {
    "desktop": {"width": 1920, "height": 1080},
    "tablet": {"width": 768, "height": 1024},
    "mobile": {"width": 375, "height": 812},
}

_ALLOWED_CAPTURE_CLASSIFICATIONS = {"public", "internal", "confidential"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _default_public_data_lifecycle() -> dict[str, Any]:
    """Return a valid public data-lifecycle contract for unauthenticated public URLs."""
    return {
        "schema_version": "1.0.0",
        "lifecycle_id": "public-landing-screenshot",
        "classification": "public",
        "retention": {
            "minimum_seconds": 0,
            "mode": "operator-defined",
            "delete_after": None,
            "purpose": "Public landing page creative audit screenshot",
            "exception_reason": None,
        },
        "encryption": {
            "at_rest": "not-applicable",
            "in_transit": "not-applicable",
            "evidence_refs": [],
        },
        "access": {
            "owner": "local-operator",
            "authorized_roles": ["local-operator"],
            "access_log_locator": None,
        },
        "deletion": {
            "status": "scheduled",
            "method": "Operator removes local screenshot directory",
            "verification_required": True,
            "verification_artifact_locator": None,
        },
        "incident": {
            "owner": "local-operator",
            "reporting_channel": "Local operator log",
            "status": "not-triggered",
            "record_locator": None,
        },
    }


def _target_origin(validated_url: str) -> str:
    parsed = urlparse(validated_url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _write_capture_receipt(
    screenshot_path: Path,
    validated_url: str,
    attestation: EgressSandboxAttestation | None,
    data_lifecycle: Mapping[str, Any],
    screenshot_data: bytes | None = None,
) -> Path:
    """Atomically bind a screenshot digest to its lifecycle and egress authority."""
    validate_contract("data-lifecycle", data_lifecycle)
    classification = data_lifecycle["classification"]
    if classification not in _ALLOWED_CAPTURE_CLASSIFICATIONS:
        raise ValueError(f"Screenshot capture does not support classification={classification}.")
    screenshot_data = screenshot_data if screenshot_data is not None else screenshot_path.read_bytes()
    if not screenshot_data:
        raise ValueError("Screenshot artifact is empty; receipt was not written.")
    receipt = {
        "schema_version": "1.0.0",
        "operation": "browser-screenshot-capture",
        "privacy_class": classification,
        "data_lifecycle": dict(data_lifecycle),
        "recorded_at": _utc_now(),
        "target": {
            "origin": _target_origin(validated_url),
            "url_sha256": hashlib.sha256(validated_url.encode("utf-8")).hexdigest(),
        },
        "artifact": {
            "locator": artifact_locator(screenshot_path),
            "sha256": hashlib.sha256(screenshot_data).hexdigest(),
            "size": len(screenshot_data),
        },
        "egress_attestation": (
            attestation.audit_reference()
            if attestation is not None
            else {"mode": "local-browser-opt-in"}
        ),
    }
    receipt_path = resolve_output_path(
        screenshot_path.with_suffix(screenshot_path.suffix + ".receipt.json"),
        create_parent=True,
    )
    _atomic_write_private(
        receipt_path,
        (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )
    return receipt_path


def _atomic_write_private(path: Path, data: bytes) -> None:
    """Write private bytes atomically through the shared no-follow output writer.

    Callers resolve ``path`` against the output root first; the shared writer
    re-checks the final segment, refuses symlinks, and never writes through one.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_output_atomic(path, data, root=path.parent, private=True)


def capture_screenshot(
    url: str,
    output_path: str,
    viewport: str = "desktop",
    full_page: bool = False,
    timeout: int = 30000,
    *,
    egress_attestation: EgressSandboxAttestation | None = None,
    allow_local_browser: bool = False,
    data_lifecycle: Mapping[str, Any] | None = None,
) -> dict:
    """
    Capture a screenshot of an ad landing page.

    Returns:
        Dictionary with hashed target identity, relative artifact locators, and status.
    """
    effective_lifecycle = (
        dict(data_lifecycle) if data_lifecycle is not None else _default_public_data_lifecycle()
    )
    result = {
        "target_url_sha256": hashlib.sha256(url.encode("utf-8")).hexdigest(),
        "target_origin": None,
        "output_locator": None,
        "viewport": viewport,
        "success": False,
        "error": None,
        "receipt_locator": None,
        "egress_attestation": None,
        "data_lifecycle": effective_lifecycle,
    }

    if viewport not in VIEWPORTS:
        result["error"] = f"Invalid viewport: {viewport}. Choose from: {list(VIEWPORTS.keys())}"
        return result

    vp = VIEWPORTS[viewport]

    try:
        validate_contract("data-lifecycle", effective_lifecycle)
        if effective_lifecycle["classification"] not in _ALLOWED_CAPTURE_CLASSIFICATIONS:
            raise ValueError("Screenshot capture does not support restricted data lifecycles.")
        url = validate_browser_url(
            url,
            egress_attestation=egress_attestation,
            allow_local_browser=allow_local_browser,
        )
        if egress_attestation is None and allow_local_browser:
            print(LOCAL_BROWSER_WARNING, file=sys.stderr)
        output_path = resolve_output_path(output_path, create_parent=True)
        result["target_origin"] = _target_origin(url)
        result["output_locator"] = artifact_locator(output_path)
    except ValueError as e:
        print(f"Capture preflight failed: {sanitize_error(e)}", file=sys.stderr)
        result["error"] = "capture preflight failed; inspect private ephemeral runtime logs"
        return result

    if sync_playwright is None:
        result["error"] = (
            "playwright required. Install with: pip install -r requirements.txt && playwright install chromium"
        )
        return result

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
            )
            context, blocked_requests = create_guarded_browser_context(
                browser,
                viewport={"width": vp["width"], "height": vp["height"]},
                device_scale_factor=2 if viewport == "mobile" else 1,
                egress_attestation=egress_attestation,
                allow_local_browser=allow_local_browser,
            )
            page = context.new_page()
            page.goto(url, wait_until="networkidle", timeout=timeout)
            # Playwright follows redirects silently. Re-validate the final URL
            # against the SSRF blocklist (initial URL was already checked).
            validate_browser_url(
                page.url,
                egress_attestation=egress_attestation,
                allow_local_browser=allow_local_browser,
            )
            page.wait_for_timeout(1000)
            if blocked_requests:
                blocked = blocked_requests[0]
                raise ValueError(f"Blocked browser request to {blocked['url']}: {blocked['error']}")
            screenshot_data = page.screenshot(full_page=full_page)
            if not isinstance(screenshot_data, bytes) or not screenshot_data:
                raise ValueError("Browser returned an empty screenshot artifact.")
            _atomic_write_private(output_path, screenshot_data)
            try:
                receipt_path = _write_capture_receipt(
                    output_path,
                    url,
                    egress_attestation,
                    effective_lifecycle,
                    screenshot_data,
                )
            except Exception:
                output_path.unlink(missing_ok=True)
                raise
            result["output_locator"] = artifact_locator(output_path)
            result["receipt_locator"] = artifact_locator(receipt_path)
            result["egress_attestation"] = (
                egress_attestation.audit_reference()
                if egress_attestation is not None
                else {"mode": "local-browser-opt-in"}
            )
            result["success"] = True
            browser.close()

    except PlaywrightTimeout:
        result["error"] = f"Page load timed out after {timeout}ms"
    except Exception as e:
        print(f"Capture failed: {sanitize_error(e)}", file=sys.stderr)
        result["error"] = "capture failed; inspect private ephemeral runtime logs"

    return result


def main():
    parser = argparse.ArgumentParser(description="Capture ad landing page screenshots")
    parser.add_argument("url", help="URL to capture")
    parser.add_argument("--output", "-o", default="screenshots", help="Output directory")
    parser.add_argument("--viewport", "-v", default="desktop", choices=VIEWPORTS.keys())
    parser.add_argument("--all", "-a", action="store_true", help="Capture all viewports")
    parser.add_argument("--full", "-f", action="store_true", help="Capture full page")
    parser.add_argument("--timeout", "-t", type=int, default=30000, help="Timeout in ms")
    parser.add_argument(
        "--egress-attestation",
        default=None,
        help=(
            "Path to a signed, short-lived egress-sandbox attestation. Trust key, "
            "key ID, and environment ID must be provisioned through environment variables."
        ),
    )
    parser.add_argument(
        "--allow-local-browser",
        action="store_true",
        help=(
            "Explicit local workstation opt-in without an egress-sandbox attestation "
            "(retains Playwright SSRF route guards; blocked when "
            "CLAUDE_ADS_REQUIRE_EGRESS_ATTESTATION=1)."
        ),
    )
    parser.add_argument(
        "--data-lifecycle",
        default=None,
        help=(
            "Optional path to a valid data-lifecycle JSON contract. Defaults to "
            "non-confidential public landing-page metadata when omitted."
        ),
    )

    args = parser.parse_args()

    try:
        egress_attestation = (
            load_egress_sandbox_attestation(args.egress_attestation)
            if args.egress_attestation
            else None
        )
    except ValueError as exc:
        print(f"Error: {sanitize_error(exc)}", file=sys.stderr)
        sys.exit(1)

    try:
        if args.data_lifecycle:
            data_lifecycle = load_contract("data-lifecycle", args.data_lifecycle)
            if data_lifecycle["classification"] not in _ALLOWED_CAPTURE_CLASSIFICATIONS:
                raise ContractError(
                    f"Screenshot capture does not support classification={data_lifecycle['classification']}"
                )
        else:
            data_lifecycle = None
    except ContractError as exc:
        print(f"Error: {sanitize_error(exc)}", file=sys.stderr)
        sys.exit(1)

    try:
        output_dir = resolve_output_path(args.output)
        output_dir.mkdir(parents=True, exist_ok=True)
    except ValueError as exc:
        print(f"Error: {sanitize_error(exc)}", file=sys.stderr)
        sys.exit(1)

    normalized_url = args.url.strip()
    if normalized_url and not urlparse(normalized_url).scheme:
        normalized_url = f"https://{normalized_url}"
    parsed = urlparse(normalized_url)
    base_name = (parsed.hostname or "landing-page").replace(".", "_")

    viewports = VIEWPORTS.keys() if args.all else [args.viewport]
    any_failed = False

    for viewport in viewports:
        filename = f"{base_name}_{viewport}.png"
        output_path = output_dir / filename

        print(f"Capturing {viewport} screenshot...")
        result = capture_screenshot(
            normalized_url,
            output_path,
            viewport=viewport,
            full_page=args.full,
            timeout=args.timeout,
            egress_attestation=egress_attestation,
            allow_local_browser=args.allow_local_browser,
            data_lifecycle=data_lifecycle,
        )

        if result["success"]:
            print(f"  Saved artifact: {result['output_locator']}")
            print(f"  Receipt: {result['receipt_locator']}")
        else:
            any_failed = True
            print(f"  Failed: {result['error']}")

    if any_failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
