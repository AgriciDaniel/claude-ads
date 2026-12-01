"""Regression checks for reference-layer evidence and safety boundaries."""

from __future__ import annotations

import re

import json
from pathlib import Path


AUDIT_SOURCES = {
    "amazon": "amazon-ads-api-official",
    "apple": "apple-ads-api-official",
    "youtube": "youtube-google-ads-video-official",
    "reddit": "reddit-business-help",
    "pinterest": "pinterest-conversions-api",
    "snapchat": "snap-marketing-api",
    "x": "x-conversion-tracking",
}


def _plugin_root(repo_root: Path) -> Path:
    return repo_root / "plugins" / "paid-ads"


def _refs_root(repo_root: Path) -> Path:
    return _plugin_root(repo_root) / "skills" / "ads" / "references"


def test_additional_audits_name_registered_sources_and_runtime_boundary(repo_root):
    ledger = json.loads(
        (_plugin_root(repo_root) / "control-plane/manifests/source-ledger.json").read_text(
            encoding="utf-8"
        )
    )
    registered = {source["id"] for source in ledger["sources"]}

    for platform, source_id in AUDIT_SOURCES.items():
        text = (_refs_root(repo_root) / f"{platform}-audit.md").read_text(
            encoding="utf-8"
        )
        assert source_id in registered
        assert f"`{source_id}`" in text
        assert "## Runtime evaluation contract" in text
        assert "`unknown`" in text
        assert "`not_applicable`" in text
        assert "does not provide a live" in text


def test_reference_layer_rejects_legacy_automatic_actions(repo_root):
    references = _refs_root(repo_root)
    text = "\n".join(
        (references / name).read_text(encoding="utf-8")
        for name in (
            "gaql-notes.md",
            "tiktok-creative-specs.md",
            "image-providers.md",
            "google-audit.md",
            "meta-audit.md",
        )
    )
    forbidden = (
        "True intentional broad match is ALWAYS",
        "The 3× Kill Rule",
        "There is no alternative",
        "default image generation provider",
        "auto-uses `gemini",
    )
    for phrase in forbidden:
        assert phrase not in text


def test_creative_guides_require_current_specification_evidence(repo_root):
    for platform in ("google", "meta", "linkedin", "tiktok", "microsoft", "youtube"):
        text = (
            _refs_root(repo_root) / f"{platform}-creative-specs.md"
        ).read_text(encoding="utf-8")
        normalized = " ".join(text.split())
        assert re.search(r"\*\*Verified:\*\* 2026-(11-27|12-01)", text)
        assert "**Refresh tier:**" in text
        assert "## Specification gate" in text
        assert "official source ID" in normalized
        assert "does not imply" in normalized or "no live" in normalized


def test_volatile_audit_guides_carry_standard_verification_headers(repo_root):
    refs = _refs_root(repo_root)
    for path in sorted(refs.glob("*-audit.md")):
        text = path.read_text(encoding="utf-8")
        assert re.search(r"\*\*Verified:\*\* 2026-(11-27|12-01)", text), path.name
        assert "**Refresh tier:**" in text, path.name
