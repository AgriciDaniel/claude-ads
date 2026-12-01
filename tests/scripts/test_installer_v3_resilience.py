"""Installer resilience regressions: user edits, interruptions, concurrency, scope.

Each test pins one failure from the final installer review: upgrades that
overwrote edited files, Ctrl-C during the managed venv build, an interrupted
first copy that wedged reruns, overlapping installs, and a manifest that could
claim files outside the Paid Ads skill and agent namespace.
"""

from __future__ import annotations

import json
import shutil
import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ROOT = ROOT / "plugins/paid-ads"
MANAGE_SCRIPT = PLUGIN_ROOT / "scripts/manage_install.py"
UNIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="Bash installer behavior is exercised on Unix runners")


def _run(script, *args, env=None, cwd=ROOT, timeout=180):
    return subprocess.run(
        ["bash", str(script if os.path.isabs(str(script)) else ROOT / script), *args],
        cwd=cwd, env={**os.environ, **(env or {})}, check=False, capture_output=True, text=True,
        timeout=timeout,
    )


def _home(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    home = tmp_path / "home"
    home.mkdir()
    return home, {"HOME": str(home), "USERPROFILE": str(home), "CLAUDE_ADS_PYTHON": ""}


def _manage():
    sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
    try:
        import manage_install  # noqa: PLC0415
    finally:
        sys.path.pop(0)
    return manage_install


# ---------------------------------------------------------------------------
# 1. Upgrades never silently overwrite an edited shipped file
# ---------------------------------------------------------------------------


@UNIX_ONLY
def test_reinstall_backs_up_edited_shipped_file_and_reports_it(tmp_path):
    home, env = _home(tmp_path)
    assert _run("install.sh", "--source=local", "--no-deps", env=env).returncode == 0
    skill = home / ".claude/skills/ads/SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "\nmy own rule\n", encoding="utf-8")

    again = _run("install.sh", "--source=local", "--no-deps", env=env)
    assert again.returncode == 0, again.stdout + again.stderr
    assert skill.read_bytes() == (PLUGIN_ROOT / "skills/ads/SKILL.md").read_bytes()
    backups = sorted(skill.parent.glob("SKILL.md.user-*.bak"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8").endswith("my own rule\n")
    assert str(backups[0]) in again.stderr

    quiet = _run("install.sh", "--source=local", "--no-deps", env=env)
    assert quiet.returncode == 0
    assert len(sorted(skill.parent.glob("SKILL.md.user-*.bak"))) == 1, "unchanged file must not be backed up"

    un = _run("uninstall.sh", env=env)
    assert un.returncode == 0, un.stdout + un.stderr
    assert backups[0].is_file(), "the user's saved copy is never deleted by uninstall"
    assert not skill.exists()


@UNIX_ONLY
def test_v2_edit_to_a_file_v3_still_ships_is_backed_up(tmp_path):
    if subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", "v2.1.0^{commit}"],
                      capture_output=True, check=False, timeout=30).returncode:
        pytest.skip("needs v2.1.0 in local git history")
    src = tmp_path / "v2"
    src.mkdir()
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", "v2.1.0"], capture_output=True,
                             check=True, timeout=120).stdout
    subprocess.run(["tar", "-x", "-C", str(src)], input=archive, check=True, timeout=120)
    home, env = _home(tmp_path)
    assert _run(src / "install.sh", "--source=local", "--no-deps", env=env, cwd=src).returncode == 0
    skill = home / ".claude/skills/ads/SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "\nedited in v2\n", encoding="utf-8")
    up = _run("install.sh", "--source=local", "--no-deps", env=env)
    assert up.returncode == 0, up.stdout + up.stderr
    backups = sorted(skill.parent.glob("SKILL.md.user-*.bak"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8").endswith("edited in v2\n")


# ---------------------------------------------------------------------------
# 2. Interrupting the managed venv build restores or cleans up
# ---------------------------------------------------------------------------


def _provision_args(manage, skill_dir: Path) -> dict:
    skill_dir.parent.mkdir(parents=True, exist_ok=True)
    lock = skill_dir.parent / "requirements.lock"
    lock.write_text("example==1 --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8")
    return dict(
        python_exe=sys.executable, target_id="runtime-linux-cp312", venv_dir=skill_dir / ".venv",
        lock_path=lock, receipt_path=skill_dir / "managed-runtime-receipt.json",
        write_receipt_script=skill_dir / "w.py", pth_target=skill_dir / "scripts",
    )


def _interrupting_run(venv_dir: Path):
    def fake_run(cmd, *a, **k):
        if "venv" in cmd:
            (venv_dir / "bin").mkdir(parents=True)
            (venv_dir / "partial.txt").write_text("half built\n", encoding="utf-8")
            raise KeyboardInterrupt
        raise AssertionError(f"unexpected command {cmd}")
    return fake_run


@pytest.mark.parametrize("exc", [KeyboardInterrupt, SystemExit])
def test_interrupted_upgrade_restores_previous_venv_and_receipt(tmp_path, monkeypatch, exc):
    manage = _manage()
    skill_dir = tmp_path / "skills/ads"
    old = skill_dir / ".venv"
    old.mkdir(parents=True)
    (old / "old.txt").write_text("working venv\n", encoding="utf-8")
    receipt = skill_dir / "managed-runtime-receipt.json"
    receipt.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(manage, "assert_managed_interpreter_binding", lambda *a, **k: None)
    fake = _interrupting_run(old)

    def raising(cmd, *a, **k):
        try:
            return fake(cmd, *a, **k)
        except KeyboardInterrupt:
            raise exc()
    monkeypatch.setattr(manage.subprocess, "run", raising)
    with pytest.raises(exc):
        manage.provision_managed_venv(**_provision_args(manage, skill_dir))
    assert (old / "old.txt").read_text(encoding="utf-8") == "working venv\n"
    assert not (old / "partial.txt").exists()
    assert receipt.read_text(encoding="utf-8") == "{}\n"
    assert [p.name for p in skill_dir.iterdir() if p.name.startswith((".venv-backup-", ".receipt-backup-"))] == []


def test_interrupted_fresh_venv_build_leaves_nothing(tmp_path, monkeypatch):
    manage = _manage()
    skill_dir = tmp_path / "skills/ads"
    monkeypatch.setattr(manage.subprocess, "run", _interrupting_run(skill_dir / ".venv"))
    with pytest.raises(KeyboardInterrupt):
        manage.provision_managed_venv(**_provision_args(manage, skill_dir))
    assert not (skill_dir / ".venv").exists()


def _marked_venv(path: Path, *, complete: bool, note: str) -> Path:
    manage = _manage()
    path.mkdir(parents=True)
    (path / manage.VENV_OWNER_MARKER).write_text(manage.VENV_OWNER_TEXT, encoding="utf-8")
    if complete:
        (path / manage.VENV_COMPLETE_MARKER).write_text(manage.VENV_OWNER_TEXT, encoding="utf-8")
    (path / "note.txt").write_text(note, encoding="utf-8")
    return path


def test_rerun_recovers_stranded_backup_over_partial_venv(tmp_path):
    manage = _manage()
    skill_dir = tmp_path / "ads"
    _marked_venv(skill_dir / ".venv", complete=False, note="partial")
    _marked_venv(skill_dir / ".venv-backup-abc123", complete=True, note="working")
    _marked_venv(skill_dir / ".venv-backup-def456", complete=True, note="older")
    foreign = skill_dir / ".venv-backup-notours"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("x", encoding="utf-8")
    manage.recover_interrupted_venv(skill_dir, owned_venv=True)
    assert (skill_dir / ".venv/note.txt").read_text(encoding="utf-8") in {"working", "older"}
    assert sorted(p.name for p in skill_dir.iterdir()) == [".venv", ".venv-backup-notours"]


def test_rerun_removes_unowned_partial_venv_it_created(tmp_path):
    manage = _manage()
    skill_dir = tmp_path / "ads"
    _marked_venv(skill_dir / ".venv", complete=True, note="built but never recorded")
    manage.recover_interrupted_venv(skill_dir, owned_venv=False)
    assert not (skill_dir / ".venv").exists()
    plain = skill_dir / ".venv"
    plain.mkdir()
    manage.recover_interrupted_venv(skill_dir, owned_venv=False)
    assert plain.is_dir(), "a venv without the installer marker is never touched"


@UNIX_ONLY
def test_uninstall_removes_stranded_marked_backups_only(tmp_path):
    home, env = _home(tmp_path)
    assert _run("install.sh", "--source=local", "--no-deps", env=env).returncode == 0
    skill_dir = home / ".claude/skills/ads"
    _marked_venv(skill_dir / ".venv-backup-xyz", complete=True, note="stranded")
    foreign = skill_dir / ".venv-backup-foreign"
    foreign.mkdir()
    un = _run("uninstall.sh", env=env)
    assert un.returncode == 0, un.stdout + un.stderr
    assert not (skill_dir / ".venv-backup-xyz").exists()
    assert foreign.is_dir()


# ---------------------------------------------------------------------------
# 3. An interrupted first copy (files written, no manifest) reruns cleanly
# ---------------------------------------------------------------------------


@UNIX_ONLY
def test_rerun_after_copy_without_manifest_completes_and_uninstalls(tmp_path):
    home, env = _home(tmp_path)
    assert _run("install.sh", "--source=local", "--no-deps", env=env).returncode == 0
    skills = home / ".claude/skills"
    (skills / ".paid-ads-claude.manifest.json").unlink()
    for path in sorted((skills / "ads/references").glob("*.md"))[::2]:
        path.unlink()
    rerun = _run("install.sh", "--source=local", "--no-deps", env=env)
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert "older than v2.0.0" not in rerun.stderr
    un = _run("uninstall.sh", env=env)
    assert un.returncode == 0, un.stdout + un.stderr
    assert [p for p in (home / ".claude").rglob("*") if p.is_file()] == []
    assert not (skills / "ads").exists()


@UNIX_ONLY
def test_manifest_free_file_with_different_content_is_still_refused(tmp_path):
    home, env = _home(tmp_path)
    target = home / ".claude/skills/ads/SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("someone else's skill\n", encoding="utf-8")
    res = _run("install.sh", "--source=local", "--no-deps", env=env)
    assert res.returncode != 0
    assert target.read_text(encoding="utf-8") == "someone else's skill\n"


# ---------------------------------------------------------------------------
# 4. Exclusive install lock
# ---------------------------------------------------------------------------


def _write_lock(skills: Path, pid: int) -> Path:
    manage = _manage()
    skills.mkdir(parents=True, exist_ok=True)
    lock = skills / manage.LOCK_NAME
    lock.write_text(json.dumps({"pid": pid, "host": os.uname().nodename, "started": "x"}), encoding="utf-8")
    return lock


@UNIX_ONLY
def test_live_lock_blocks_install_and_uninstall_with_clear_message(tmp_path):
    home, env = _home(tmp_path)
    assert _run("install.sh", "--source=local", "--no-deps", env=env).returncode == 0
    lock = _write_lock(home / ".claude/skills", os.getpid())
    for script, args in (("install.sh", ["--source=local", "--no-deps"]), ("uninstall.sh", [])):
        res = _run(script, *args, env=env)
        assert res.returncode != 0
        assert "Another Paid Ads install or uninstall is running" in res.stderr
        assert str(lock) in res.stderr
    assert (home / ".claude/skills/ads/SKILL.md").is_file()


@UNIX_ONLY
def test_stale_lock_from_dead_process_is_taken_over_and_released(tmp_path):
    home, env = _home(tmp_path)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=30)
    lock = _write_lock(home / ".claude/skills", dead.pid)
    res = _run("install.sh", "--source=local", "--no-deps", env=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert not lock.exists()
    un = _run("uninstall.sh", env=env)
    assert un.returncode == 0 and not lock.exists()


# ---------------------------------------------------------------------------
# 5. Manifest entries are confined to the Paid Ads namespace
# ---------------------------------------------------------------------------


@UNIX_ONLY
@pytest.mark.parametrize("rel", [".claude/skills/other-skill/SKILL.md", ".claude/agents/mine.md"])
def test_hashed_entry_outside_paid_ads_namespace_is_refused(tmp_path, rel):
    manage = _manage()
    home, env = _home(tmp_path)
    assert _run("install.sh", "--source=local", "--no-deps", env=env).returncode == 0
    victim = home / rel
    victim.parent.mkdir(parents=True, exist_ok=True)
    victim.write_text("user data\n", encoding="utf-8")
    mpath = home / ".claude/skills/.paid-ads-claude.manifest.json"
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    manifest["files"].append(str(victim.resolve()))
    manifest["file_sha256"][str(victim.resolve())] = manage._sha256_file(victim)
    mpath.write_text(json.dumps(manifest), encoding="utf-8")
    un = _run("uninstall.sh", env=env)
    assert un.returncode != 0
    assert "outside the Paid Ads" in un.stderr
    assert victim.read_text(encoding="utf-8") == "user data\n"


def test_v3_agent_allowlist_matches_shipped_agents():
    manage = _manage()
    shipped = {p.name for p in (PLUGIN_ROOT / "agents").glob("*.md")}
    assert set(manage.V3_AGENT_NAMES) == shipped


# ---------------------------------------------------------------------------
# 6. Windows: uninstall never deletes through an NTFS junction
# ---------------------------------------------------------------------------
#
# v2 proved this with PowerShell tests. v3 moved deletion into manage_install.py,
# so these run the real Python installer on Windows runners against real junctions.

WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="NTFS junctions exist only on Windows")


def _junction(link: Path, target: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def _manage_cli(home: Path, *args: str):
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    return subprocess.run(
        [sys.executable, str(MANAGE_SCRIPT), "--target", "claude", *args],
        cwd=ROOT, env=env, check=False, capture_output=True, text=True, timeout=300,
    )


def _snapshot(directory: Path) -> dict[str, bytes]:
    return {str(p.relative_to(directory)): p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file()}


@WINDOWS_ONLY
@pytest.mark.parametrize("swap", ["owned-directory", "skills-root"])
def test_windows_uninstall_never_deletes_through_a_junction(tmp_path, swap):
    home = tmp_path / "home"
    home.mkdir()
    skills, agents = home / "skills", home / "agents"
    dirs = (f"--skill-dir={skills}", f"--agent-dir={agents}")
    installed = _manage_cli(home, f"--source-dir={ROOT}", f"--python={sys.executable}", "--no-deps", *dirs)
    assert installed.returncode == 0, installed.stdout + installed.stderr

    # An attacker or a sync tool swaps an owned path for a junction to data the user cares about.
    # The outside copy has the same file names, so a path-only check would delete it.
    outside = tmp_path / "outside"
    swapped = skills / "ads" / "references" if swap == "owned-directory" else skills
    shutil.copytree(swapped, outside)
    (outside / "keep-me.txt").write_text("user data", encoding="utf-8")
    shutil.rmtree(swapped)
    _junction(swapped, outside)
    before = _snapshot(outside)

    _manage_cli(home, "--uninstall", *dirs)

    assert _snapshot(outside) == before, "uninstall deleted or changed files behind a junction"
