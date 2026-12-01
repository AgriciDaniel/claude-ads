"""Release gate check that the legacy marketplace tag is published on a remote.

The temporary legacy ``claude-ads`` marketplace entry resolves to the ``v2.1.1``
tag on ``origin``. If v3 reaches ``main`` before that tag exists, v2 users lose
their plugin source on the next catalog refresh. ``gate --legacy-tag-remote``
makes that ordering mistake fail the gate instead of shipping silently.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.release.test_release import release


def _run(cwd: Path, *args: str) -> None:
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


def _remote_with_tags(tmp_path: Path, *tags: str) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    _run(work, "git", "init", "-q")
    _run(work, "git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "base")
    for tag in tags:
        _run(work, "git", "-c", "tag.gpgsign=false", "tag", tag)
    bare = tmp_path / "remote.git"
    _run(tmp_path, "git", "clone", "-q", "--bare", str(work), str(bare))
    return bare


def test_legacy_tag_check_passes_when_tag_is_on_remote(tmp_path: Path) -> None:
    remote = _remote_with_tags(tmp_path, "v2.1.0", "v2.1.1")
    evidence = release._check_legacy_tag_published(tmp_path, str(remote))
    assert evidence == {"remote": str(remote), "ref": "refs/tags/v2.1.1"}


def test_legacy_tag_check_fails_when_tag_is_missing(tmp_path: Path) -> None:
    remote = _remote_with_tags(tmp_path, "v2.1.0")
    try:
        release._check_legacy_tag_published(tmp_path, str(remote))
    except release.ReleaseError as exc:
        assert "v2.1.1" in str(exc) and "push" in str(exc)
    else:
        raise AssertionError("missing legacy tag must fail the gate")


def test_legacy_tag_check_does_not_match_tag_prefixes(tmp_path: Path) -> None:
    remote = _remote_with_tags(tmp_path, "v2.1.10", "v2.1.1-rc1")
    try:
        release._check_legacy_tag_published(tmp_path, str(remote))
    except release.ReleaseError:
        pass
    else:
        raise AssertionError("only the exact v2.1.1 tag may satisfy the check")


def test_legacy_tag_check_rejects_option_like_remote(tmp_path: Path) -> None:
    try:
        release._check_legacy_tag_published(tmp_path, "--upload-pack=touch pwned")
    except release.ReleaseError as exc:
        assert "remote" in str(exc)
    else:
        raise AssertionError("an option-like remote must be refused")
    assert not (tmp_path / "pwned").exists()


def test_gate_without_remote_flag_skips_network_check(tmp_path: Path, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(release, "_check_legacy_tag_published", lambda root, remote: calls.append(remote))
    report = release.evaluate_release_gate(tmp_path, run_claude_cli=False)
    assert calls == []
    assert all(item["id"] != "legacy-tag-published" for item in report["checks"])


def test_gate_with_remote_flag_records_the_check(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        release, "_check_legacy_tag_published",
        lambda root, remote: {"remote": remote, "ref": "refs/tags/v2.1.1"},
    )
    report = release.evaluate_release_gate(tmp_path, run_claude_cli=False, legacy_tag_remote="origin")
    item = next(item for item in report["checks"] if item["id"] == "legacy-tag-published")
    assert item["status"] == "pass"
