"""Public documentation and repository-template consistency checks."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DASHES = (chr(0x2013), chr(0x2014))
OWNED_TEXT_FILES = (
    "README.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "SUPPORT.md",
    "install.sh",
    "install.ps1",
    "uninstall.sh",
    "uninstall.ps1",
    ".gitignore",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
)


def _text(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_owned_documents_use_no_em_or_en_dashes() -> None:
    for relative in OWNED_TEXT_FILES:
        text = _text(relative)
        assert not any(dash in text for dash in DASHES), relative


def test_contributing_matches_control_plane_publication_stance() -> None:
    contributing = _text("CONTRIBUTING.md")
    policy = _text("plugins/paid-ads/control-plane/PUBLISHING_POLICY.md")
    assert "remains private" not in contributing
    assert "AgriciDaniel/claude-ads" in contributing
    assert "AgriciDaniel/claude-ads" in policy
    assert "PUBLISHING_POLICY.md" in contributing


def test_pull_request_template_has_core_checks() -> None:
    template = _text(".github/PULL_REQUEST_TEMPLATE.md")
    assert "python -m pytest -q" in template
    assert "200 lines" not in template
    assert "500 lines" in template


def test_bug_report_collects_version_install_method_and_host() -> None:
    form = yaml.safe_load(_text(".github/ISSUE_TEMPLATE/bug_report.yml"))
    fields = {item["id"]: item for item in form["body"] if "id" in item}
    assert {"version", "install_method", "host"} <= set(fields)
    for identifier in ("version", "install_method", "host"):
        assert fields[identifier]["validations"]["required"] is True
    assert "OpenAI Codex CLI" in fields["host"]["attributes"]["options"]


def test_security_policy_is_accurate_about_pdf_paths_and_versions() -> None:
    security = _text("SECURITY.md")
    assert "v2.0.0" not in security
    assert "WeasyPrint" in security and "ReportLab" in security
    assert "weasyprint" in _text("plugins/paid-ads/claude_ads_core/reporting.py")
    assert "reportlab" in _text("plugins/paid-ads/scripts/generate_report.py")


def test_support_does_not_point_at_a_missing_readme_faq() -> None:
    support = _text("SUPPORT.md")
    readme = _text("README.md")
    assert "FAQ" not in support
    for heading in ("Quickstart", "Installation", "Commands"):
        assert re.search(rf"^## {heading}\b", readme, flags=re.MULTILINE)
        assert heading in support


def test_status_claims_match_the_scoring_manifest() -> None:
    profiles = json.loads(
        _text("plugins/paid-ads/control-plane/manifests/scoring-profiles.json")
    )["profiles"]
    assert len(profiles) == 12
    enabled = {p["platform"] for p in profiles if p["status"] == "enabled"}
    disabled = {p["platform"] for p in profiles if p["status"] == "disabled"}
    assert enabled == {"google", "meta"}
    assert len(disabled) == 10


def test_no_tracked_file_is_ignored() -> None:
    result = subprocess.run(
        ["git", "ls-files", "-ci", "--exclude-standard"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return  # Not a Git checkout (for example an extracted archive).
    assert result.stdout.strip() == ""
