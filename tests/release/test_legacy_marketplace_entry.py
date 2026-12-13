"""Temporary legacy v2 marketplace entry: one narrow, expiring allowlist.

The v3 marketplace keeps a second entry named ``claude-ads`` that points at the
frozen ``v2.1.1`` tag so existing v2 installs keep working after a catalog
refresh. The name uses the reserved ``claude-`` prefix, so the release audit
allows it only for that exact name and source, only in the marketplace file,
and only before 2027-03-01. Everything else stays strict.
"""

from __future__ import annotations

import copy
import json
from datetime import date
from pathlib import Path
import subprocess

import pytest

from tests.release.test_release import (
    ReleaseError,
    _commit,
    _git,
    _populate_fixture_tree,
    _repository,
    _write,
    audit_repository,
    build_release,
    evaluate_release_gate,
    release,
    verify_release,
)

BEFORE_EXPIRY = date(2027, 2, 28)
ON_EXPIRY = date(2027, 3, 1)
AFTER_EXPIRY = date(2027, 6, 1)

LEGACY_ENTRY = {
    "name": "claude-ads",
    "source": {"source": "github", "repo": "AgriciDaniel/claude-ads", "ref": "v2.1.1"},
    "description": "Frozen legacy v2 line. Switch to paid-ads.",
    "version": "2.1.1",
    "license": "MIT",
}


def _marketplace(root: Path) -> dict:
    return json.loads((root / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))


def _set_marketplace(root: Path, doc: dict, *, commit: bool = True) -> None:
    _write(root, ".claude-plugin/marketplace.json", json.dumps(doc, indent=2))
    if commit and (root / ".git").exists():
        _git(root, "add", ".")
        _git(root, "commit", "--quiet", "-m", "marketplace change")


def _with_entry(root: Path, entry: dict) -> None:
    doc = _marketplace(root)
    doc["plugins"].append(copy.deepcopy(entry))
    _set_marketplace(root, doc)


def legacy_repo(tmp_path: Path) -> Path:
    root = _repository(tmp_path)
    _with_entry(root, LEGACY_ENTRY)
    return root


def test_allowlisted_legacy_entry_passes_before_expiry(tmp_path: Path) -> None:
    root = legacy_repo(tmp_path)
    assert audit_repository(root, run_claude_cli=False, today=BEFORE_EXPIRY) == []
    assert audit_repository(root, run_claude_cli=False, today=date(2026, 12, 12)) == []


@pytest.mark.parametrize("today", [ON_EXPIRY, AFTER_EXPIRY])
def test_allowlisted_legacy_entry_fails_on_and_after_expiry(tmp_path: Path, today: date) -> None:
    root = legacy_repo(tmp_path)
    errors = audit_repository(root, run_claude_cli=False, today=today)
    assert any(
        "legacy" in error and "2027-03-01" in error and "remove" in error.lower()
        for error in errors
    ), errors


@pytest.mark.parametrize(
    "name",
    ["claude-ads-v2", "claude-tools", "Claude-Ads", "claude-ads ", "anthropic-ads", "cc-plugin-ads"],
)
def test_other_reserved_marketplace_names_still_fail(tmp_path: Path, name: str) -> None:
    root = _repository(tmp_path)
    entry = copy.deepcopy(LEGACY_ENTRY)
    entry["name"] = name
    _with_entry(root, entry)
    errors = audit_repository(root, run_claude_cli=False, today=BEFORE_EXPIRY)
    assert any("reserved prefix" in error for error in errors), errors


@pytest.mark.parametrize(
    "source",
    [
        "./",
        "./plugins/paid-ads",
        {"source": "github", "repo": "AgriciDaniel/claude-ads", "ref": "main"},
        {"source": "github", "repo": "AgriciDaniel/claude-ads", "ref": "v2"},
        {"source": "github", "repo": "AgriciDaniel/claude-ads"},
        {"source": "github", "repo": "AI-Marketing-Hub/claude-ads", "ref": "v2.1.1"},
        {"source": "github", "repo": "agricidaniel/claude-ads", "ref": "v2.1.1"},
        {"source": "url", "url": "https://github.com/AgriciDaniel/claude-ads.git", "ref": "v2.1.1"},
        {"source": "github", "repo": "AgriciDaniel/claude-ads", "ref": "v2.1.1", "sha": "0" * 40},
    ],
)
def test_claude_ads_entry_with_other_source_or_ref_fails(tmp_path: Path, source: object) -> None:
    root = _repository(tmp_path)
    entry = copy.deepcopy(LEGACY_ENTRY)
    entry["source"] = source
    _with_entry(root, entry)
    errors = audit_repository(root, run_claude_cli=False, today=BEFORE_EXPIRY)
    assert any("reserved prefix" in error for error in errors), errors


def test_reserved_name_stays_rejected_for_shipped_plugin_manifest(tmp_path: Path) -> None:
    root = tmp_path / "shipped"
    root.mkdir()
    _populate_fixture_tree(root, plugin_name="claude-ads")
    errors = audit_repository(root, run_claude_cli=False, today=BEFORE_EXPIRY)
    assert any(
        "plugins/paid-ads/.claude-plugin/plugin.json" in error and "reserved prefix" in error
        for error in errors
    ), errors


def test_duplicate_legacy_entry_is_rejected(tmp_path: Path) -> None:
    root = legacy_repo(tmp_path)
    _with_entry(root, LEGACY_ENTRY)
    errors = audit_repository(root, run_claude_cli=False, today=BEFORE_EXPIRY)
    assert any("unique" in error for error in errors), errors


def test_package_and_verify_pass_with_active_legacy_entry(tmp_path: Path) -> None:
    root = legacy_repo(tmp_path)
    artifacts = build_release(root, tmp_path / "dist", run_claude_cli=False, today=BEFORE_EXPIRY)
    verify_release(tmp_path / "dist", expected_commit=_commit(root), repository_root=root)
    assert artifacts["archive"].name == "paid-ads-3.0.0.zip"
    manifest = json.loads(artifacts["manifest"].read_text(encoding="utf-8"))
    assert manifest["product"]["name"] == "paid-ads"


def test_package_refuses_expired_legacy_entry(tmp_path: Path) -> None:
    root = legacy_repo(tmp_path)
    with pytest.raises(ReleaseError, match="2027-03-01"):
        build_release(root, tmp_path / "dist", run_claude_cli=False, today=ON_EXPIRY)


def test_release_manifest_still_rejects_reserved_product_name(tmp_path: Path) -> None:
    root = legacy_repo(tmp_path)
    artifacts = build_release(root, tmp_path / "dist", run_claude_cli=False, today=BEFORE_EXPIRY)
    manifest = json.loads(artifacts["manifest"].read_text(encoding="utf-8"))
    manifest["product"]["name"] = "claude-ads"
    artifacts["manifest"].write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ReleaseError, match="reserved prefix"):
        verify_release(tmp_path / "dist", repository_root=root)


def test_release_gate_passes_clock_to_audit(tmp_path: Path) -> None:
    root = legacy_repo(tmp_path)
    audit_check = lambda report: next(c for c in report["checks"] if c["id"] == "repository-audit")
    before = evaluate_release_gate(root, as_of=BEFORE_EXPIRY, run_claude_cli=False)
    after = evaluate_release_gate(root, as_of=ON_EXPIRY, run_claude_cli=False)
    assert audit_check(before)["status"] == "pass"
    assert audit_check(after)["status"] == "fail"
    assert "2027-03-01" in audit_check(after)["error"]


class _FakeRun:
    """Record claude CLI calls and capture the marketplace copy it was given."""

    def __init__(self, fail_on: str | None = None) -> None:
        self.calls: list[list[str]] = []
        self.marketplace_docs: list[dict] = []
        self.fail_on = fail_on

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        target = Path(cmd[-1])
        if target.name == "marketplace.json":
            self.marketplace_docs.append(json.loads(target.read_text(encoding="utf-8")))
        failed = self.fail_on is not None and self.fail_on in cmd[-1]
        return subprocess.CompletedProcess(
            cmd, 1 if failed else 0, stdout="", stderr="simulated failure" if failed else ""
        )


def test_marketplace_cli_validation_neutralizes_only_the_legacy_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = legacy_repo(tmp_path)
    fake = _FakeRun()
    monkeypatch.delenv("CLAUDE_ADS_SKIP_CLAUDE_CLI", raising=False)
    monkeypatch.setattr(release.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(release.subprocess, "run", fake)
    errors = release._audit_manifest_consistency(
        root, set(release.tracked_files(root)), run_claude_cli=True, today=BEFORE_EXPIRY
    )
    assert errors == []

    plugin_calls = [c for c in fake.calls if c[-1].endswith("plugins/paid-ads")]
    assert plugin_calls and plugin_calls[0][:6] == [
        "claude", "plugin", "validate", "--strict", "--profile", "directory"
    ]
    market_calls = [c for c in fake.calls if c[-1].endswith("marketplace.json")]
    assert len(market_calls) == 1 and "--strict" in market_calls[0]
    assert str(root) not in market_calls[0][-1], "the real marketplace file must not be edited"

    (validated,) = fake.marketplace_docs
    names = [entry["name"] for entry in validated["plugins"]]
    assert "claude-ads" not in names
    assert names[0] == "paid-ads"
    original = _marketplace(root)
    assert len(validated["plugins"]) == len(original["plugins"])
    stand_in = validated["plugins"][-1]
    assert stand_in["source"] == LEGACY_ENTRY["source"]
    assert {k: v for k, v in stand_in.items() if k != "name"} == {
        k: v for k, v in original["plugins"][-1].items() if k != "name"
    }
    # The real file still carries the legacy entry untouched.
    assert original["plugins"][-1]["name"] == "claude-ads"


def test_marketplace_cli_validation_failure_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = legacy_repo(tmp_path)
    monkeypatch.delenv("CLAUDE_ADS_SKIP_CLAUDE_CLI", raising=False)
    monkeypatch.setattr(release.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(release.subprocess, "run", _FakeRun(fail_on="marketplace.json"))
    errors = release._audit_manifest_consistency(
        root, set(release.tracked_files(root)), run_claude_cli=True, today=BEFORE_EXPIRY
    )
    assert any("marketplace" in error and "simulated failure" in error for error in errors), errors


def test_marketplace_without_legacy_entry_is_validated_as_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _repository(tmp_path)
    fake = _FakeRun()
    monkeypatch.delenv("CLAUDE_ADS_SKIP_CLAUDE_CLI", raising=False)
    monkeypatch.setattr(release.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(release.subprocess, "run", fake)
    assert (
        release._audit_manifest_consistency(
            root, set(release.tracked_files(root)), run_claude_cli=True, today=BEFORE_EXPIRY
        )
        == []
    )
    (validated,) = fake.marketplace_docs
    assert validated == _marketplace(root)


def test_live_marketplace_legacy_entry_matches_allowlist() -> None:
    doc = json.loads(
        (release.Path(release.__file__).resolve().parents[1] / ".claude-plugin/marketplace.json")
        .read_text(encoding="utf-8")
    )
    names = [entry["name"] for entry in doc["plugins"]]
    assert names[0] == "paid-ads"
    legacy = [entry for entry in doc["plugins"] if entry["name"] == "claude-ads"]
    if legacy:
        (entry,) = legacy
        assert entry["source"] == LEGACY_ENTRY["source"]
        assert entry["version"] == "2.1.1"
        assert "paid-ads" in entry["description"]
        assert release.LEGACY_MARKETPLACE_ENTRY_EXPIRES == ON_EXPIRY
