#!/usr/bin/env python3
"""Validate the curated compact v2 control registry and scoring profiles under plugins/paid-ads/."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any


def resolve_manifest_root(root: Path) -> Path:
    """Locate control-plane/manifests under plugins/paid-ads/ or root."""
    plugin_manifests = root / "plugins" / "paid-ads" / "control-plane" / "manifests"
    if plugin_manifests.is_dir():
        return plugin_manifests
    direct_manifests = root / "control-plane" / "manifests"
    if direct_manifests.is_dir():
        return direct_manifests
    raise SystemExit(f"control-plane/manifests not found under {root}")


def validate_compact_registry(root: Path) -> dict[str, Any]:
    """Verify the curated v2 control-registry.json and scoring-profiles.json against ledgers."""
    manifest_root = resolve_manifest_root(root)
    registry = json.loads((manifest_root / "control-registry.json").read_text(encoding="utf-8"))
    profiles_doc = json.loads((manifest_root / "scoring-profiles.json").read_text(encoding="utf-8"))
    claims_doc = json.loads((manifest_root / "claim-ledger.json").read_text(encoding="utf-8"))
    sources_doc = json.loads((manifest_root / "source-ledger.json").read_text(encoding="utf-8"))

    claims = {item["id"]: item for item in claims_doc.get("claims", [])}
    sources = {item["id"] for item in sources_doc.get("sources", [])}
    controls = registry.get("controls", [])
    if not isinstance(controls, list) or not controls:
        raise SystemExit("control-registry.json has no controls")

    by_platform: dict[str, set[str]] = {}
    for entry in controls:
        platform = entry["platform"]
        control_id = entry["control_id"]
        by_platform.setdefault(platform, set()).add(control_id)
        for claim_id in entry.get("source_claim_ids", []):
            if claim_id not in claims:
                raise SystemExit(f"{platform}/{control_id} references unknown claim {claim_id}")
        definition = entry.get("control_definition", {})
        for source_id in definition.get("source_ids", []):
            if source_id not in sources:
                raise SystemExit(f"{platform}/{control_id} references unknown source {source_id}")

    profiles = profiles_doc.get("profiles", [])
    enabled = []
    disabled = []
    for profile in profiles:
        platform = profile["platform"]
        status = profile["status"]
        if status == "enabled":
            enabled.append(platform)
            missing = set(profile.get("health_control_ids", [])) - by_platform.get(platform, set())
            if missing:
                raise SystemExit(
                    f"scoring profile {platform} references unregistered controls: {sorted(missing)}"
                )
        elif status == "disabled":
            disabled.append(platform)
        else:
            raise SystemExit(f"scoring profile {platform} has invalid status: {status!r}")

    return {
        "registry_version": registry.get("registry_version"),
        "control_count": len(controls),
        "enabled_profiles": sorted(enabled),
        "disabled_profiles": sorted(disabled),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root (defaults to parent of tools/).",
    )
    args = parser.parse_args(argv)
    summary = validate_compact_registry(args.root.resolve())
    print(
        "Compact v2 control registry verified "
        f"(version={summary['registry_version']}, "
        f"controls={summary['control_count']}, "
        f"enabled={','.join(summary['enabled_profiles'])}, "
        f"disabled={len(summary['disabled_profiles'])}). "
        "v3 maintains plugins/paid-ads/control-plane/manifests/control-registry.json "
        "and scoring-profiles.json as curated source-grounded manifests."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
