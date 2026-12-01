"""Installer ownership, hybrid consolidation, and dependency-isolation regression tests."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ROOT = ROOT / "plugins/paid-ads"
MANAGE_SCRIPT = PLUGIN_ROOT / "scripts/manage_install.py"
BASH_INSTALLER_ONLY = pytest.mark.skipif(
    os.name == "nt", reason="Bash installer behavior is exercised on Unix runners"
)
POWERSHELL_ONLY = pytest.mark.skipif(
    shutil.which("pwsh") is None, reason="PowerShell is not installed"
)
LEGACY_INSTALL_MESSAGE = "Existing Claude Ads files without an ownership manifest detected"
EMPTY_JSON_V2_MANIFEST = {
    "version": 2,
    "target": "claude",
    "files": [],
    "directories": [],
    "recursive_directories": [],
    "bytecode_directories": [],
}
EMPTY_POWERSHELL_V1_MANIFEST = {
    "version": 1,
    "target": "claude",
    "files": [],
    "directories": [],
    "recursive_directories": [],
}


def _run(script: str, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    if os.name == "nt":
        pytest.skip("Bash installer behavior is exercised on Linux and macOS runners")
    return subprocess.run(
        ["bash", str(ROOT / script), *args],
        cwd=ROOT,
        env={**os.environ, **(env or {})},
        check=False,
        capture_output=True,
        text=True,
    )


def _fake_python(tmp_path: Path, target: str, *, name: str = "python3", fail_venv: bool = False) -> Path:
    directory = tmp_path / "fake-bin"
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / name
    delegate = shlex.quote(sys.executable)
    if target.count("|") == 3:
        target += "|glibc|2.28|supported" if "|linux|" in target else "|none|11.0|supported"
    script.write_text(
        "#!/bin/sh\n"
        f"if [ \"$1\" = \"-c\" ]; then printf '%s\\n' '{target}'; exit 0; fi\n"
        + ("if [ \"$1\" = \"-m\" ] && [ \"$2\" = \"venv\" ]; then exit 42; fi\n" if fail_venv else "")
        + f"exec {delegate} \"$@\"\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return directory


def _install(tmp_path: Path, *, target: str = "claude") -> tuple[Path, Path]:
    skills = tmp_path / "skills"
    agents = tmp_path / "agents"
    result = _run(
        "install.sh",
        f"--target={target}",
        "--source=local",
        "--no-deps",
        f"--skill-dir={skills}",
        f"--agent-dir={agents}",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return skills, agents


def _runtime_resources() -> list[str]:
    return [
        line
        for line in (PLUGIN_ROOT / "control-plane/runtime-resources.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        if line and not line.startswith("#")
    ]


def _minimal_distribution(path: Path, *, with_scripts: bool = False) -> Path:
    plugin = path / "plugins/paid-ads"
    (plugin / "skills/ads/references").mkdir(parents=True)
    (plugin / "skills/ads/SKILL.md").write_text("---\nname: ads\n---\n", encoding="utf-8")
    (plugin / "skills/ads-demo").mkdir(parents=True)
    (plugin / "skills/ads-demo/SKILL.md").write_text("---\nname: ads-demo\n---\n", encoding="utf-8")
    (plugin / "agents").mkdir()
    (plugin / "agents/audit-google.md").write_text("legacy\n", encoding="utf-8")
    (plugin / "control-plane").mkdir()
    (plugin / "control-plane/README.md").write_text("# Runtime resource fixture\n", encoding="utf-8")
    (plugin / "control-plane/runtime-resources.txt").write_text(
        "control-plane/README.md\n", encoding="utf-8"
    )
    if with_scripts:
        (plugin / "scripts").mkdir()
        (plugin / "scripts/tool.py").write_text("VALUE = 1\n", encoding="utf-8")
        shutil.copy2(MANAGE_SCRIPT, plugin / "scripts/manage_install.py")
        (plugin / "requirements.lock").write_text(
            "example==1 --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8"
        )
        (plugin / "claude_ads_core/adapters").mkdir(parents=True)
        (plugin / "claude_ads_core/schemas/v1").mkdir(parents=True)
        (plugin / "claude_ads_core/__init__.py").write_text("", encoding="utf-8")
        (plugin / "claude_ads_core/adapters/__init__.py").write_text("", encoding="utf-8")
        (plugin / "claude_ads_core/schemas/v1/sample.json").write_text("{}\n", encoding="utf-8")
    return path


def _tree_snapshot(*roots: Path) -> dict[str, tuple[str, bytes]]:
    snapshot: dict[str, tuple[str, bytes]] = {}
    for root in roots:
        if not root.exists():
            snapshot[str(root)] = ("missing", b"")
            continue
        for path in [root, *sorted(root.rglob("*"))]:
            kind = "symlink" if path.is_symlink() else "directory" if path.is_dir() else "file"
            payload = path.read_bytes() if kind == "file" else b""
            snapshot[str(path)] = (kind, payload)
    return snapshot


def _fake_git(tmp_path: Path, distribution: Path) -> tuple[Path, Path]:
    directory = tmp_path / "fake-git-bin"
    directory.mkdir()
    log = tmp_path / "fake-git.log"
    script = directory / "git"
    script.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$FAKE_GIT_LOG"\n'
        'if [ -n "$FAKE_GIT_FAIL" ]; then\n'
        '  echo "fatal: simulated clone failure" >&2\n'
        "  exit 128\n"
        "fi\n"
        "for last; do :; done\n"
        'cp -R "$FAKE_GIT_SOURCE" "$last"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return directory, log


# ---------------------------------------------------------------------------
# Syntax, static invariants, and hybrid wrapper checks
# ---------------------------------------------------------------------------


def test_minimal_distribution_declares_real_runtime_resources(tmp_path):
    source = _minimal_distribution(tmp_path / "distribution")
    plugin = source / "plugins/paid-ads"
    entries = [
        line
        for line in (plugin / "control-plane/runtime-resources.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        if line and not line.startswith("#")
    ]
    assert entries
    assert all((plugin / entry).is_file() for entry in entries)
    assert all((plugin / entry).resolve().is_relative_to(plugin.resolve()) for entry in entries)


@BASH_INSTALLER_ONLY
def test_hybrid_installer_syntax_and_security_invariants():
    for script in ("install.sh", "uninstall.sh"):
        result = subprocess.run(
            ["bash", "-n", str(ROOT / script)], capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, result.stderr

    manager = MANAGE_SCRIPT.read_text(encoding="utf-8")
    assert "--break-system-packages" not in manager
    assert "--require-hashes" in manager
    assert "--only-binary=:all:" in manager
    assert '"pip", "check"' in manager or "'pip', 'check'" in manager
    assert "write_install_receipt.py" in manager
    assert "--inventory" not in manager
    assert "--evidence" not in manager
    assert "managed-runtime-receipt.json" in manager
    assert "runtime-resources.txt" in manager
    assert "verify_managed_install.py" in manager
    assert "0o600" in manager
    assert LEGACY_INSTALL_MESSAGE in manager

    installer_sh = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "--break-system-packages" not in installer_sh
    assert "curl -fsSL" not in installer_sh
    assert "CLAUDE_ADS_PYTHON" in installer_sh
    assert "python3.13" in installer_sh
    assert "uv python find --system --no-project" in installer_sh
    assert "manage_install.py" in installer_sh

    powershell = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "Assert-CurrentUserOwnedFile" in powershell
    assert "Get-NormalizedInstallRoot" in powershell
    assert "System.IO.File]::GetAccessControl" in powershell
    assert "System.IO.FileSystemAclExtensions]::GetAccessControl" in powershell
    assert "Get-Acl" not in powershell
    assert "[System.IO.Path]::GetRelativePath" not in powershell
    assert "manage_install.py" in powershell

    powershell_uninstall = (ROOT / "uninstall.ps1").read_text(encoding="utf-8")
    assert "Assert-CurrentUserOwnedFile" in powershell_uninstall
    assert "System.IO.File]::GetAccessControl" in powershell_uninstall
    assert "System.IO.FileSystemAclExtensions]::GetAccessControl" in powershell_uninstall
    assert "Get-Acl" not in powershell_uninstall
    assert "manage_install.py" in powershell_uninstall


def test_installer_wording_does_not_claim_signatures_or_authenticated_git():
    for script in ("install.sh", "install.ps1"):
        text = (ROOT / script).read_text(encoding="utf-8")
        lowered = text.lower()
        assert "authenticated git" not in lowered, script
        assert "signed release archive" not in lowered, script
        assert "unpinned" in lowered, script
        assert "SHA256SUMS" in text, script


def test_powershell_installer_surfaces_git_clone_error_text():
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "git clone --depth 1 $RepoUrl" in text
    assert "Out-Null" not in "".join(
        line for line in text.splitlines() if "git clone" in line
    )
    assert "Could not download Paid Ads from $RepoUrl (git exit code $GitExitCode): $GitText" in text
    assert "Check your internet connection or proxy" in text


# ---------------------------------------------------------------------------
# JSON v2 manifest, permissions, targets, and uninstall safety
# ---------------------------------------------------------------------------


@BASH_INSTALLER_ONLY
def test_json_v2_manifest_permissions_and_uninstall_preserves_unrelated_skill(tmp_path):
    skills, agents = _install(tmp_path)
    manifest_path = skills / ".paid-ads-claude.manifest.json"
    assert manifest_path.is_file()
    mode = stat.S_IMODE(manifest_path.stat().st_mode)
    assert mode == 0o600
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["version"] == 2
    assert manifest["target"] == "claude"
    assert (skills / "ads" / "requirements.lock").is_file()
    installed_resources = [skills / "ads" / rel for rel in _runtime_resources()]
    assert all(p.is_file() for p in installed_resources)

    unrelated = skills / "ads-user-owned"
    unrelated.mkdir()
    (unrelated / "SKILL.md").write_text("user data", encoding="utf-8")

    result = _run(
        "uninstall.sh", "--target=claude",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (skills / "ads" / "SKILL.md").exists()
    assert not (skills / "ads" / "requirements.lock").exists()
    assert not any(p.exists() for p in installed_resources)
    assert unrelated.joinpath("SKILL.md").read_text(encoding="utf-8") == "user data"
    assert not manifest_path.exists()


@BASH_INSTALLER_ONLY
def test_target_agents_installs_under_dot_agents_and_uninstalls_cleanly(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    install = _run(
        "install.sh", "--target=agents", "--source=local", "--no-deps",
        env={"HOME": str(home)},
    )
    assert install.returncode == 0, install.stdout + install.stderr
    skill_base = home / ".agents/skills"
    assert (skill_base / "ads/SKILL.md").is_file()
    assert (skill_base / ".paid-ads-agents.manifest.json").is_file()

    uninstall = _run(
        "uninstall.sh", "--target=agents",
        env={"HOME": str(home)},
    )
    assert uninstall.returncode == 0, uninstall.stdout + uninstall.stderr
    assert not (skill_base / "ads/SKILL.md").exists()
    assert not (skill_base / ".paid-ads-agents.manifest.json").exists()


@BASH_INSTALLER_ONLY
def test_installer_includes_portable_interface_all_platforms_and_generic_agents(tmp_path):
    skills, agents = _install(tmp_path)
    assert (skills / "ads" / "agents" / "openai.yaml").is_file()
    for platform in (
        "google", "meta", "youtube", "linkedin", "tiktok", "microsoft",
        "apple", "amazon", "reddit", "pinterest", "snapchat", "x",
    ):
        assert (skills / f"ads-{platform}" / "SKILL.md").is_file()
    assert (agents / "audit-platform.md").is_file()
    assert (agents / "audit-cross-platform.md").is_file()
    assert not (skills / "ads/scripts/verify_managed_install.py").exists()


# ---------------------------------------------------------------------------
# Legacy TSV and PowerShell JSON v1 manifest uninstall and migration
# ---------------------------------------------------------------------------


@BASH_INSTALLER_ONLY
def test_legacy_tsv_manifest_uninstalls_cleanly(tmp_path):
    """Legacy entries are deleted only when the bytes match a v2.x release file."""
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    owned_skill = skills / "ads/references/additional-platforms.md"
    owned_skill.parent.mkdir(parents=True)
    # Unchanged since v2.x, so its bytes are genuine v2 release content.
    shutil.copyfile(PLUGIN_ROOT / "skills/ads/references/additional-platforms.md", owned_skill)
    agents.mkdir()
    owned_agent = agents / "audit-platform.md"
    owned_agent.write_text("legacy agent\n", encoding="utf-8")
    unrelated = skills / "ads-keep/SKILL.md"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("keep me\n", encoding="utf-8")

    tsv = skills / ".claude-ads-claude.manifest"
    tsv.write_text(
        f"V\t1\nT\tclaude\n"
        f"F\t{owned_skill.resolve()}\n"
        f"F\t{owned_agent.resolve()}\n"
        f"D\t{owned_skill.parent.resolve()}\n",
        encoding="utf-8",
    )

    result = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not owned_skill.exists()
    # Not v2 release content, so the listing alone does not authorize deletion.
    assert owned_agent.read_text(encoding="utf-8") == "legacy agent\n"
    assert str(owned_agent.resolve()) in result.stderr
    assert not tsv.exists()
    assert unrelated.read_text(encoding="utf-8") == "keep me\n"


@BASH_INSTALLER_ONLY
def test_legacy_json_v1_manifest_uninstalls_and_upgrades_cleanly(tmp_path):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    owned_skill = skills / "ads/SKILL.md"
    owned_skill.parent.mkdir(parents=True)
    owned_skill.write_text("legacy v1 json\n", encoding="utf-8")
    agents.mkdir()
    legacy_json = skills / ".claude-ads-claude.manifest.json"
    legacy_json.write_text(
        json.dumps({
            **EMPTY_POWERSHELL_V1_MANIFEST,
            "files": [str(owned_skill.resolve())],
            "directories": [str(owned_skill.parent.resolve())],
        }),
        encoding="utf-8",
    )

    # Upgrade migrates legacy v1 JSON to v2 JSON and removes the old manifest
    upgrade = _run(
        "install.sh", "--target=claude", "--source=local", "--no-deps",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
    )
    assert upgrade.returncode == 0, upgrade.stdout + upgrade.stderr
    assert not legacy_json.exists()
    v2_manifest = skills / ".paid-ads-claude.manifest.json"
    assert v2_manifest.is_file()
    assert json.loads(v2_manifest.read_text(encoding="utf-8"))["version"] == 2

    # Clean uninstall from migrated v2 manifest
    uninstall = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert uninstall.returncode == 0, uninstall.stdout + uninstall.stderr
    assert not owned_skill.exists()
    assert not v2_manifest.exists()


@BASH_INSTALLER_ONLY
def test_legacy_json_v1_direct_uninstall(tmp_path):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    owned = skills / "ads/references/additional-platforms.md"
    owned.parent.mkdir(parents=True)
    agents.mkdir()
    shutil.copyfile(PLUGIN_ROOT / "skills/ads/references/additional-platforms.md", owned)
    legacy_json = skills / ".claude-ads-claude.manifest.json"
    legacy_json.write_text(
        json.dumps({**EMPTY_POWERSHELL_V1_MANIFEST, "files": [str(owned.resolve())]}),
        encoding="utf-8",
    )

    result = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not owned.exists()
    assert not legacy_json.exists()


# ---------------------------------------------------------------------------
# Pre-flight collision, unowned files, forged manifests, and symlink escapes
# ---------------------------------------------------------------------------


@BASH_INSTALLER_ONLY
def test_bash_late_collision_fails_before_any_destination_mutation(tmp_path):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    skills.mkdir()
    agents.mkdir()
    manifest = skills / ".paid-ads-claude.manifest.json"
    manifest.write_text(json.dumps(EMPTY_JSON_V2_MANIFEST), encoding="utf-8")
    late_agent = agents / sorted((PLUGIN_ROOT / "agents").glob("*.md"))[-1].name
    late_agent.write_text("user-owned\n", encoding="utf-8")
    before = _tree_snapshot(skills, agents)

    result = _run(
        "install.sh", "--target=claude", "--source=local", "--no-deps",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
    )

    assert result.returncode != 0
    assert "Refusing to overwrite unowned file" in result.stderr
    assert _tree_snapshot(skills, agents) == before


@pytest.mark.parametrize(
    "manifest_rows",
    [
        "F\t{file}\n",
        "V\t2\nT\tclaude\nF\t{file}\n",
        "V\t1\nT\tcodex\nF\t{file}\n",
        "V\t1\nT\tclaude\nF\t{file}\nF\t{file}\n",
        "V\t1\nV\t1\nT\tclaude\nF\t{file}\n",
        "T\tclaude\nV\t1\nF\t{file}\n",
    ],
    ids=["missing-headers", "wrong-version", "wrong-target", "duplicate-path", "duplicate-header", "reordered-headers"],
)
@BASH_INSTALLER_ONLY
def test_forged_legacy_tsv_manifest_rejected_on_install_and_uninstall(tmp_path, manifest_rows):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    main_skill = skills / "ads/SKILL.md"
    main_skill.parent.mkdir(parents=True)
    agents.mkdir()
    main_skill.write_text("user-owned\n", encoding="utf-8")
    manifest = skills / ".claude-ads-claude.manifest"
    manifest.write_text(manifest_rows.format(file=main_skill.resolve()), encoding="utf-8")
    before = _tree_snapshot(skills, agents)

    install_res = _run(
        "install.sh", "--target=claude", "--source=local", "--no-deps",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
    )
    assert install_res.returncode != 0
    assert _tree_snapshot(skills, agents) == before

    uninstall_res = _run(
        "uninstall.sh", "--target=claude",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
    )
    assert uninstall_res.returncode != 0
    assert _tree_snapshot(skills, agents) == before


@BASH_INSTALLER_ONLY
def test_tampered_and_traversal_v2_manifest_rejected_before_removal(tmp_path):
    skills, agents = _install(tmp_path)
    manifest_path = skills / ".paid-ads-claude.manifest.json"
    original = json.loads(manifest_path.read_text(encoding="utf-8"))

    # Outside path
    tampered = {**original, "files": [*original["files"], str(tmp_path.parent / "outside.txt")]}
    manifest_path.write_text(json.dumps(tampered), encoding="utf-8")
    res = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert res.returncode != 0
    assert "Unsafe ownership-manifest path" in res.stderr
    assert (skills / "ads/SKILL.md").is_file()

    # Traversal path
    traversal = {**original, "files": [*original["files"], f"{skills}/ads/../../outside.txt"]}
    manifest_path.write_text(json.dumps(traversal), encoding="utf-8")
    res2 = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert res2.returncode != 0
    assert (skills / "ads/SKILL.md").is_file()


@BASH_INSTALLER_ONLY
def test_symlinked_manifest_and_symlink_escape_rejected_before_mutation(tmp_path):
    # Symlinked manifest on uninstall
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    victim = skills / "ads/SKILL.md"
    victim.parent.mkdir(parents=True)
    agents.mkdir()
    victim.write_text("preserve\n", encoding="utf-8")
    external = tmp_path / "external.manifest.json"
    external.write_text(
        json.dumps({**EMPTY_JSON_V2_MANIFEST, "files": [str(victim.resolve())]}),
        encoding="utf-8",
    )
    (skills / ".paid-ads-claude.manifest.json").symlink_to(external)
    before = _tree_snapshot(skills, agents)

    uninstall_res = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert uninstall_res.returncode != 0
    assert "Ownership manifest not found or unsafe" in uninstall_res.stderr
    assert _tree_snapshot(skills, agents) == before

    # Symlink escape on install
    skills2, agents2, outside = tmp_path / "skills2", tmp_path / "agents2", tmp_path / "outside"
    skills2.mkdir()
    outside.mkdir()
    (skills2 / "ads").symlink_to(outside, target_is_directory=True)
    install_res = _run(
        "install.sh", "--target=claude", "--source=local", "--no-deps",
        f"--skill-dir={skills2}", f"--agent-dir={agents2}",
    )
    assert install_res.returncode != 0
    assert "Refusing symlinked install directory" in install_res.stderr
    assert not (outside / "SKILL.md").exists()


@BASH_INSTALLER_ONLY
def test_repeat_prunes_dropped_unmodified_owned_file(tmp_path):
    """v3: an upgrade removes owned files the new payload dropped when they are unmodified.

    This replaced the v2 behavior of carrying dropped files until uninstall, which
    left 25 stale v2 agents active after a v2 to v3 upgrade.
    """
    source = _minimal_distribution(tmp_path / "distribution")
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    first = _run(
        "install.sh", "--target=claude", "--source=local", "--no-deps",
        f"--repo-dir={source}", f"--skill-dir={skills}", f"--agent-dir={agents}",
    )
    assert first.returncode == 0, first.stdout + first.stderr
    installed_legacy = agents / "audit-google.md"
    assert installed_legacy.is_file()
    (source / "plugins/paid-ads/agents/audit-google.md").unlink()

    repeat = _run(
        "install.sh", "--target=claude", "--source=local", "--no-deps",
        f"--repo-dir={source}", f"--skill-dir={skills}", f"--agent-dir={agents}",
    )
    assert repeat.returncode == 0, repeat.stdout + repeat.stderr
    manifest = json.loads((skills / ".paid-ads-claude.manifest.json").read_text(encoding="utf-8"))
    assert str(installed_legacy.resolve()) not in manifest["files"]
    assert not installed_legacy.exists()

    uninstall = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert uninstall.returncode == 0, uninstall.stdout + uninstall.stderr


@pytest.mark.parametrize(
    "missing",
    ["main-skill", "sub-skill", "lockfile", "core-tree", "runtime-resource"],
)
@BASH_INSTALLER_ONLY
def test_missing_planned_source_fails_without_destination_mutation(tmp_path, missing):
    source = _minimal_distribution(tmp_path / "distribution", with_scripts=True)
    plugin = source / "plugins/paid-ads"
    if missing == "main-skill":
        (plugin / "skills/ads/SKILL.md").unlink()
    elif missing == "sub-skill":
        (plugin / "skills/ads-demo/SKILL.md").unlink()
    elif missing == "lockfile":
        (plugin / "requirements.lock").unlink()
    elif missing == "core-tree":
        shutil.rmtree(plugin / "claude_ads_core/adapters")
    else:
        (plugin / "control-plane/runtime-resources.txt").write_text(
            "control-plane/missing.json\n", encoding="utf-8"
        )
    skills, agents = tmp_path / "skills", tmp_path / "agents"

    result = _run(
        "install.sh", "--target=claude", "--source=local", "--no-deps",
        f"--repo-dir={source}", f"--skill-dir={skills}", f"--agent-dir={agents}",
    )
    assert result.returncode != 0
    assert not skills.exists()
    assert not agents.exists()


@BASH_INSTALLER_ONLY
@pytest.mark.parametrize(
    ("entries", "message"),
    [
        (["control-plane/../private.json"], "Unsafe runtime resource path"),
        (["control-plane/README.md", "control-plane/readme.md"], "Duplicate runtime resource path"),
    ],
)
def test_runtime_resource_allowlist_fails_before_install_mutation(tmp_path, entries, message):
    source = _minimal_distribution(tmp_path / "source")
    (source / "plugins/paid-ads/control-plane/runtime-resources.txt").write_text(
        "\n".join(entries) + "\n", encoding="utf-8"
    )
    skills, agents = tmp_path / "skills", tmp_path / "agents"

    result = _run(
        "install.sh", "--target=claude", "--source=local", "--no-deps",
        f"--repo-dir={source}", f"--skill-dir={skills}", f"--agent-dir={agents}",
    )
    assert result.returncode != 0
    assert message in result.stderr
    assert not skills.exists()
    assert not agents.exists()


@BASH_INSTALLER_ONLY
def test_legacy_manifest_free_install_reported_once_before_mutation(tmp_path):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    main_skill = skills / "ads/SKILL.md"
    main_skill.parent.mkdir(parents=True)
    main_skill.write_text("legacy v1 skill\n", encoding="utf-8")
    agent_name = sorted((PLUGIN_ROOT / "agents").glob("*.md"))[0].name
    agent_file = agents / agent_name
    agent_file.parent.mkdir(parents=True)
    agent_file.write_text("legacy v1 agent\n", encoding="utf-8")

    result = _run(
        "install.sh", "--target=claude", "--source=local", "--no-deps",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
    )
    assert result.returncode != 0
    assert LEGACY_INSTALL_MESSAGE in result.stderr
    assert "older than v2.0.0" in result.stderr
    assert str(main_skill) in result.stderr
    assert str(agent_file) in result.stderr
    assert main_skill.read_text(encoding="utf-8") == "legacy v1 skill\n"
    assert not (skills / ".paid-ads-claude.manifest.json").exists()


# ---------------------------------------------------------------------------
# Bytecode tracking: scripts/__pycache__ + cpython-313.pyc cleanup
# ---------------------------------------------------------------------------


@BASH_INSTALLER_ONLY
def test_scripts_and_core_pycache_cleanup_handles_cpython_313_and_preserves_unknown(tmp_path):
    skills, agents = _install(tmp_path)
    skill_root = skills / "ads"
    scripts_cache = skill_root / "scripts/__pycache__"
    core_cache = skill_root / "scripts/claude_ads_core/__pycache__"
    adapter_cache = skill_root / "scripts/claude_ads_core/adapters/__pycache__"

    manifest = json.loads((skills / ".paid-ads-claude.manifest.json").read_text(encoding="utf-8"))
    assert str(scripts_cache.resolve()) in manifest["bytecode_directories"]
    assert str(core_cache.resolve()) in manifest["bytecode_directories"]
    assert str(adapter_cache.resolve()) in manifest["bytecode_directories"]

    # Create simulated Python 3.13 bytecode for owned modules plus user-owned files
    scripts_cache.mkdir(parents=True, exist_ok=True)
    core_cache.mkdir(parents=True, exist_ok=True)
    adapter_cache.mkdir(parents=True, exist_ok=True)

    owned_pycs = [
        scripts_cache / "fetch_page.cpython-313.pyc",
        scripts_cache / "fetch_page.cpython-313.opt-1.pyc",
        core_cache / "__init__.cpython-313.pyc",
        adapter_cache / "__init__.cpython-312.pyc",
    ]
    for p in owned_pycs:
        p.write_bytes(b"bytecode\n")

    unknown_pyc = scripts_cache / "user_custom.cpython-313.pyc"
    unknown_pyc.write_bytes(b"keep unknown pyc\n")
    sentinel = core_cache / "user-note.txt"
    sentinel.write_text("keep note\n", encoding="utf-8")

    uninstall = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert uninstall.returncode == 0, uninstall.stdout + uninstall.stderr
    for p in owned_pycs:
        assert not p.exists(), f"expected owned bytecode to be deleted: {p}"
    assert unknown_pyc.read_bytes() == b"keep unknown pyc\n"
    assert sentinel.read_text(encoding="utf-8") == "keep note\n"
    assert not adapter_cache.exists()
    assert not (skills / ".paid-ads-claude.manifest.json").exists()


@BASH_INSTALLER_ONLY
@pytest.mark.parametrize("operation", ["repeat", "uninstall"])
def test_rejects_bytecode_authority_outside_exact_package_roots(tmp_path, operation):
    skills, agents = _install(tmp_path)
    unsafe_cache = skills / "ads/scripts/user-owned/__pycache__"
    unsafe_cache.mkdir(parents=True)
    (unsafe_cache / "keep.txt").write_text("user-owned\n", encoding="utf-8")
    manifest_path = skills / ".paid-ads-claude.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["bytecode_directories"].append(str(unsafe_cache.resolve()))
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    before = _tree_snapshot(skills, agents)

    args = ["--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}"]
    if operation == "repeat":
        args += ["--source=local", "--no-deps"]
    res = _run("install.sh" if operation == "repeat" else "uninstall.sh", *args)
    assert res.returncode != 0
    assert "Unsafe bytecode ownership root" in res.stderr
    assert _tree_snapshot(skills, agents) == before


# ---------------------------------------------------------------------------
# Python discovery (default python3=3.14 with python3.12 present), --deps-only,
# musl / Windows / unsupported Python, and managed venv security
# ---------------------------------------------------------------------------


@BASH_INSTALLER_ONLY
def test_python_discovery_skips_default_python3_314_and_selects_python312(tmp_path):
    """Mirror PR #16: default python3=3.14 is skipped when python3.12 is present."""
    fake_bin = _fake_python(tmp_path, "cpython|3.14|linux|x86_64|glibc|2.39|supported", name="python3")
    _fake_python(tmp_path, "cpython|3.12|linux|x86_64|glibc|2.39|supported", name="python3.12")
    skills, agents = tmp_path / "skills", tmp_path / "agents"

    # Dry-run with deps enabled verifies python3.12 was selected instead of failing on 3.14
    result = _run(
        "install.sh", "--target=claude", "--source=local", "--dry-run",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={"PATH": f"{fake_bin}:/usr/bin:/bin"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "runtime-linux-cp312" in result.stdout
    assert not skills.exists()


@BASH_INSTALLER_ONLY
def test_unsupported_python_314_alone_fails_before_mutation(tmp_path):
    fake_bin = _fake_python(tmp_path, "cpython|3.14|linux|x86_64|glibc|2.39|supported", name="python3")
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    result = _run(
        "install.sh", "--target=claude", "--source=local",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={"CLAUDE_ADS_PYTHON": str(fake_bin / "python3")},
    )
    assert result.returncode != 0
    assert "Found Python 3.14" in result.stderr
    assert "need CPython 3.11, 3.12, or 3.13" in result.stderr
    assert "--no-deps" in result.stderr
    assert not skills.exists()
    assert not agents.exists()


@BASH_INSTALLER_ONLY
def test_musl_and_windows_bash_fail_before_mutation(tmp_path):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    musl_bin = _fake_python(tmp_path / "m", "cpython|3.12|linux|x86_64|musl|1.2.5|unsupported")
    res_musl = _run(
        "install.sh", "--target=claude", "--source=local",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={"CLAUDE_ADS_PYTHON": str(musl_bin / "python3")},
    )
    assert res_musl.returncode != 0
    assert "musl Linux is unsupported" in res_musl.stderr
    assert not skills.exists()

    win_bin = _fake_python(tmp_path / "w", "cpython|3.12|windows|amd64|none|none|unsupported")
    res_win = _run(
        "install.sh", "--target=claude", "--source=local",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={"CLAUDE_ADS_PYTHON": str(win_bin / "python3")},
    )
    assert res_win.returncode != 0
    assert "Use install.ps1" in res_win.stderr
    assert not skills.exists()


@BASH_INSTALLER_ONLY
def test_deps_only_mode_does_not_touch_skills_or_agents(tmp_path):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    fake_bin = _fake_python(tmp_path, "cpython|3.12|linux|x86_64|glibc|2.39|supported")
    dry = _run(
        "install.sh", "--target=claude", "--source=local", "--deps-only", "--dry-run",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={"CLAUDE_ADS_PYTHON": str(fake_bin / "python3")},
    )
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert "deps-only managed venv" in dry.stdout
    assert not (skills / "ads/SKILL.md").exists()
    assert not agents.exists()

    # Even when venv fails in --deps-only, no skill, agent, or broken manifest is written
    fail_bin = _fake_python(tmp_path / "f", "cpython|3.12|linux|x86_64|glibc|2.39|supported", fail_venv=True)
    failed = _run(
        "install.sh", "--target=claude", "--source=local", "--deps-only",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={"CLAUDE_ADS_PYTHON": str(fail_bin / "python3")},
    )
    assert failed.returncode != 0
    assert not (skills / "ads/SKILL.md").exists()
    assert not agents.exists()
    assert not (skills / ".paid-ads-claude.manifest.json").exists()


@BASH_INSTALLER_ONLY
def test_dependency_failure_preserves_prior_manifest_and_removes_stale_receipt(tmp_path):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    stale_receipt = skills / "ads/managed-runtime-receipt.json"
    stale_receipt.parent.mkdir(parents=True)
    stale_receipt.write_text('{"stale": true}\n', encoding="utf-8")
    manifest_path = skills / ".paid-ads-claude.manifest.json"
    original_manifest = json.dumps({**EMPTY_JSON_V2_MANIFEST, "files": [str(stale_receipt.resolve())]})
    manifest_path.write_text(original_manifest, encoding="utf-8")
    fake_bin = _fake_python(tmp_path, "cpython|3.12|linux|x86_64|glibc|2.39|supported", fail_venv=True)
    result = _run(
        "install.sh", "--target=claude", "--source=local",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={"CLAUDE_ADS_PYTHON": str(fake_bin / "python3")},
    )
    assert result.returncode != 0
    assert manifest_path.read_text(encoding="utf-8") == original_manifest
    assert not (skills / "ads/requirements.lock").exists()
    assert not stale_receipt.exists()

    uninstall = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert uninstall.returncode == 0, uninstall.stdout + uninstall.stderr
    assert not manifest_path.exists()


@BASH_INSTALLER_ONLY
def test_stdlib_venv_links_and_forged_interpreter_rejection(tmp_path):
    supported_py = (
        shutil.which("python3.13")
        or shutil.which("python3.12")
        or shutil.which("python3.11")
        or (sys.executable if sys.version_info[:2] in {(3, 11), (3, 12), (3, 13)} else None)
    )
    if not supported_py:
        pytest.skip("Managed venv layouts are declared for CPython 3.11-3.13")
    skills, agents = _install(tmp_path)
    venv_dir = skills / "ads/.venv"
    subprocess.run([supported_py, "-m", "venv", "--without-pip", str(venv_dir)], check=True)
    manifest_path = skills / ".paid-ads-claude.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["recursive_directories"].append(str(venv_dir.resolve()))
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    # Forged interpreter must be rejected before execution
    marker = tmp_path / "forged-ran"
    forged = tmp_path / "forged-py"
    forged.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexit 0\n", encoding="utf-8")
    forged.chmod(0o755)
    interp = venv_dir / "bin/python"
    interp.unlink()
    shutil.copy2(forged, interp)

    res = _run(
        "install.sh", "--target=claude", "--source=local", "--dry-run",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={"CLAUDE_ADS_PYTHON": supported_py},
    )
    assert res.returncode != 0
    assert "managed interpreter" in res.stderr
    assert not marker.exists()

    # Unexpected symlink inside venv must be rejected on uninstall
    outside = tmp_path / "outside"
    outside.mkdir()
    (venv_dir / "share").mkdir(exist_ok=True)
    (venv_dir / "share/escape").symlink_to(outside, target_is_directory=True)
    un = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert un.returncode != 0
    assert outside.is_dir()


# ---------------------------------------------------------------------------
# Runtime policy resolution, temp dir cleanup, tilde, dotdot, and banner
# ---------------------------------------------------------------------------


@BASH_INSTALLER_ONLY
def test_installed_runtime_resolves_public_policy_from_arbitrary_cwd(tmp_path):
    skills, _agents = _install(tmp_path)
    skill_root = skills / "ads"
    elsewhere = tmp_path / "arbitrary-cwd"
    elsewhere.mkdir()
    findings = elsewhere / "empty-findings.json"
    findings.write_text("[]\n", encoding="utf-8")
    environment = {**os.environ, "PYTHONPATH": str(skill_root / "scripts")}

    def run_core(*arguments: str) -> dict:
        result = subprocess.run(
            [sys.executable, "-m", "claude_ads_core", *arguments],
            cwd=elsewhere, env=environment, check=False, capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)

    status = run_core("status", "--as-of", "2026-11-27")
    assert status["as_of"] == "2026-11-27"
    score = run_core("score", "--platform", "google", "--findings", str(findings))
    assert score["health_score"] is None
    assert score["evidence_coverage"] == 0.0
    assert score["status"] == "insufficient_evidence"


@BASH_INSTALLER_ONLY
@pytest.mark.parametrize("scenario", ["success", "collision", "clone-failure"])
@pytest.mark.parametrize("source_mode", ["git", "local"])
def test_bash_installer_removes_temp_dirs_on_every_exit_path(tmp_path, scenario, source_mode):
    if source_mode == "local" and scenario == "clone-failure":
        pytest.skip("A clone failure only exists for --source=git")
    distribution = _minimal_distribution(tmp_path / "distribution")
    fake_bin, log = _fake_git(tmp_path, distribution)
    scratch = tmp_path / "scratch-tmp"
    scratch.mkdir()
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    if scenario == "collision":
        (skills / "ads").mkdir(parents=True)
        (skills / "ads/SKILL.md").write_text("user-owned\n", encoding="utf-8")
    source_args = ["--source=git"] if source_mode == "git" else ["--source=local", f"--repo-dir={distribution}"]

    result = _run(
        "install.sh", "--target=claude", "--no-deps", *source_args,
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
            "TMPDIR": str(scratch),
            "FAKE_GIT_LOG": str(log),
            "FAKE_GIT_SOURCE": str(distribution),
            "FAKE_GIT_FAIL": "1" if scenario == "clone-failure" else "",
        },
    )
    if scenario == "success":
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode != 0
    assert list(scratch.iterdir()) == [], "installer leaked temporary directories"


@BASH_INSTALLER_ONLY
def test_bash_installer_git_source_works_when_tmpdir_is_a_symlink(tmp_path):
    distribution = _minimal_distribution(tmp_path / "distribution")
    fake_bin, log = _fake_git(tmp_path, distribution)
    real_scratch = tmp_path / "real-tmp"
    real_scratch.mkdir()
    linked_scratch = tmp_path / "linked-tmp"
    linked_scratch.symlink_to(real_scratch, target_is_directory=True)
    skills, agents = tmp_path / "skills", tmp_path / "agents"

    result = _run(
        "install.sh", "--target=claude", "--no-deps", "--source=git",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
            "TMPDIR": str(linked_scratch),
            "FAKE_GIT_LOG": str(log),
            "FAKE_GIT_SOURCE": str(distribution),
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert list(real_scratch.iterdir()) == [], "installer leaked temporary directories"


@BASH_INSTALLER_ONLY
def test_tilde_expansion_tilde_user_rejection_and_dotdot_handling(tmp_path):
    distribution = _minimal_distribution(tmp_path / "distribution")
    home = tmp_path / "home"
    home.mkdir()
    res = _run(
        "install.sh", "--target=claude", "--no-deps", "--source=local",
        f"--repo-dir={distribution}",
        "--skill-dir=~/custom/skills", "--agent-dir=~/custom/agents",
        env={"HOME": str(home)},
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert (home / "custom/skills/ads/SKILL.md").is_file()

    bad_tilde = _run(
        "install.sh", "--target=claude", "--no-deps", "--source=local",
        "--skill-dir=~someone/skills", f"--agent-dir={tmp_path / 'agents'}",
    )
    assert bad_tilde.returncode != 0
    assert "Unsupported ~user path" in bad_tilde.stderr

    bad_dotdot = _run(
        "install.sh", "--target=claude", "--no-deps", "--source=local",
        f"--skill-dir={tmp_path}/a/../b", f"--agent-dir={tmp_path / 'agents'}",
    )
    assert bad_dotdot.returncode != 0
    assert "Invalid --skill-dir" in bad_dotdot.stderr

    legit_skills = tmp_path / "my..skills v1..2" / "with space"
    legit_agents = tmp_path / "agents..dir"
    ok = _run(
        "install.sh", "--target=claude", "--no-deps", "--source=local",
        f"--repo-dir={distribution}",
        f"--skill-dir={legit_skills}", f"--agent-dir={legit_agents}",
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert (legit_skills / "ads/SKILL.md").is_file()


@BASH_INSTALLER_ONLY
def test_banner_template_count_is_derived_from_files(tmp_path):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    result = _run(
        "install.sh", "--target=claude", "--source=local", "--no-deps",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    expected = len(list((PLUGIN_ROOT / "skills/ads-plan/assets").glob("*.md")))
    assert expected > 0
    assert f"{expected} industry templates" in result.stdout


@BASH_INSTALLER_ONLY
def test_deps_only_rejects_unowned_receipt_without_prior_manifest(tmp_path):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    receipt = skills / "ads/managed-runtime-receipt.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text('{"unowned": true}\n', encoding="utf-8")
    before = _tree_snapshot(skills, agents)
    fake_bin = _fake_python(tmp_path, "cpython|3.12|linux|x86_64|glibc|2.39|supported")

    result = _run(
        "install.sh", "--target=claude", "--source=local", "--deps-only",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={"CLAUDE_ADS_PYTHON": str(fake_bin / "python3")},
    )
    assert result.returncode != 0
    assert "Refusing to overwrite unowned file" in result.stderr
    assert _tree_snapshot(skills, agents) == before


@BASH_INSTALLER_ONLY
def test_deps_only_git_source_installs_persistent_core_and_uninstalls_cleanly(tmp_path):
    distribution = _minimal_distribution(tmp_path / "distribution", with_scripts=True)
    plugin = distribution / "plugins/paid-ads"
    (plugin / "scripts/write_install_receipt.py").write_text(
        "import argparse, pathlib\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--lock'); p.add_argument('--pip-report')\n"
        "p.add_argument('--target-id'); p.add_argument('--output', required=True)\n"
        "a = p.parse_args()\n"
        "pathlib.Path(a.output).write_text('{\"ok\": true}\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    fake_git_bin, log = _fake_git(tmp_path, distribution)
    scratch = tmp_path / "scratch-tmp"
    scratch.mkdir()

    # Fake python whose -m venv creates a minimal stub venv and records the .pth target.
    fake_py_dir = tmp_path / "fake-py"
    fake_py_dir.mkdir()
    fake_py = fake_py_dir / "python3"
    delegate = shlex.quote(sys.executable)
    fake_py.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-c" ]; then printf "%s\\n" "cpython|3.12|linux|x86_64|glibc|2.39|supported"; exit 0; fi\n'
        'if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then\n'
        '  vdir="$3"\n'
        '  mkdir -p "$vdir/bin" "$vdir/purelib"\n'
        '  cat > "$vdir/bin/python" <<EOF\n'
        "#!/bin/sh\n"
        'if [ "\\$1" = "-I" ]; then shift; fi\n'
        'if [ "\\$1" = "-m" ] && [ "\\$2" = "pip" ]; then exit 0; fi\n'
        # Inventory probe used by the lock-closure check: only pip, no stray .pth files.
        'if [ "\\$1" = "-c" ]; then case "\\$2" in *importlib*) '
        "printf '%s\\n' '{\"pip\": \"24.0\", \"dists\": [\"pip\"], \"entries\": []}'; exit 0;; esac; fi\n"
        'if [ "\\$1" = "-c" ]; then printf "%s\\n" "$vdir/purelib"; exit 0; fi\n'
        f'exec {delegate} "\\$@"\n'
        "EOF\n"
        '  chmod +x "$vdir/bin/python"\n'
        "  exit 0\n"
        "fi\n"
        f'exec {delegate} "$@"\n',
        encoding="utf-8",
    )
    fake_py.chmod(0o755)

    skills, agents = tmp_path / "skills", tmp_path / "agents"
    result = _run(
        "install.sh", "--target=claude", "--source=git", "--deps-only",
        f"--skill-dir={skills}", f"--agent-dir={agents}",
        env={
            "PATH": f"{fake_git_bin}{os.pathsep}{os.environ['PATH']}",
            "TMPDIR": str(scratch),
            "FAKE_GIT_LOG": str(log),
            "FAKE_GIT_SOURCE": str(distribution),
            "CLAUDE_ADS_PYTHON": str(fake_py),
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert list(scratch.iterdir()) == [], "temp git clone directory was not cleaned up"

    pth = skills / "ads/.venv/purelib/claude-ads-core.pth"
    assert pth.is_file()
    pth_target = Path(pth.read_text(encoding="utf-8").strip())
    assert pth_target == (skills / "ads/scripts").resolve()
    shim = skills / "ads/.venv/bin/claude-ads-core"
    assert shim.is_file()
    assert stat.S_IMODE(shim.stat().st_mode) & 0o111
    assert "-I -m claude_ads_core" in shim.read_text(encoding="utf-8")
    assert (pth_target / "claude_ads_core/__init__.py").is_file()
    assert (skills / "ads/control-plane/README.md").is_file()
    assert not (skills / "ads/SKILL.md").exists()
    assert not agents.exists()

    uninstall = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert uninstall.returncode == 0, uninstall.stdout + uninstall.stderr
    assert not (skills / "ads").exists()
    assert not (skills / ".paid-ads-claude.manifest.json").exists()


@BASH_INSTALLER_ONLY
def test_bash_no_python_fallback_respects_target_dry_run_and_collisions(tmp_path):
    distribution = _minimal_distribution(tmp_path / "distribution")
    no_py_bin = tmp_path / "no-py-bin"
    no_py_bin.mkdir()
    for tool in ("bash", "dirname", "pwd", "mkdir", "cp", "find", "basename", "rm", "mktemp"):
        resolved = shutil.which(tool)
        if resolved:
            (no_py_bin / tool).symlink_to(resolved)

    home = tmp_path / "home"
    home.mkdir()
    base_env = {"PATH": str(no_py_bin), "HOME": str(home), "CLAUDE_ADS_PYTHON": ""}

    # 1. Dry-run honors --target=codex and does not mutate disk
    dry = _run(
        "install.sh", "--target=codex", "--source=local", "--no-deps", "--dry-run",
        f"--repo-dir={distribution}",
        env=base_env,
    )
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert "[dry-run]" in dry.stdout
    assert str(home / ".codex/skills") in dry.stdout
    assert not (home / ".codex").exists()
    assert not (home / ".claude").exists()

    # 2. Existing unowned sub-skill blocks install without mutating disk
    sub_skill = home / ".codex/skills/ads-demo/SKILL.md"
    sub_skill.parent.mkdir(parents=True)
    sub_skill.write_text("user sub-skill\n", encoding="utf-8")
    coll_skill = _run(
        "install.sh", "--target=codex", "--source=local", "--no-deps",
        f"--repo-dir={distribution}",
        env=base_env,
    )
    assert coll_skill.returncode != 0
    assert "Refusing to overwrite unowned file" in coll_skill.stderr
    assert sub_skill.read_text(encoding="utf-8") == "user sub-skill\n"
    assert not (home / ".codex/skills/ads").exists()
    sub_skill.unlink()
    sub_skill.parent.rmdir()

    # 3. Existing unowned agent blocks install without mutating disk
    agent_file = home / ".codex/agents/audit-google.md"
    agent_file.parent.mkdir(parents=True)
    agent_file.write_text("user agent\n", encoding="utf-8")
    coll_agent = _run(
        "install.sh", "--target=codex", "--source=local", "--no-deps",
        f"--repo-dir={distribution}",
        env=base_env,
    )
    assert coll_agent.returncode != 0
    assert "Refusing to overwrite unowned file" in coll_agent.stderr
    assert agent_file.read_text(encoding="utf-8") == "user agent\n"
    assert not (home / ".codex/skills/ads").exists()
    agent_file.unlink()

    # 4. Clean no-Python --no-deps installs under target root (.codex)
    ok = _run(
        "install.sh", "--target=codex", "--source=local", "--no-deps",
        f"--repo-dir={distribution}",
        env=base_env,
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert (home / ".codex/skills/ads/SKILL.md").is_file()
    assert (home / ".codex/skills/ads-demo/SKILL.md").is_file()
    assert (home / ".codex/agents/audit-google.md").is_file()
    assert not (home / ".claude").exists()


def test_powershell_fallback_and_uninstall_path_validation_invariants():
    install_ps = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "if ($DryRun)" in install_ps
    assert "(-NoDeps fallback)" in install_ps
    assert 'Join-Path $PluginRoot "agents"' in install_ps

    uninstall_ps = (ROOT / "uninstall.ps1").read_text(encoding="utf-8")
    assert "function Test-InstallPath" in uninstall_ps
    assert 'if (-not (Test-InstallPath $SkillDir)) { throw "Invalid -SkillDir" }' in uninstall_ps
    assert 'if (-not (Test-InstallPath $AgentDir)) { throw "Invalid -AgentDir" }' in uninstall_ps
    main_body = uninstall_ps.split("function Main", 1)[1]
    assert main_body.index("Test-InstallPath $SkillDir") < main_body.index("Assert-CurrentUserOwnedFile")
    assert main_body.index("Test-InstallPath $AgentDir") < main_body.index("Assert-CurrentUserOwnedFile")

    # FIX-20a, FIX-24, FIX-32, FIX-48 PowerShell hardening invariants
    assert "$Id.Groups" not in install_ps
    assert "$Id.Groups" not in uninstall_ps
    assert "Assert-NoReparseChain" in install_ps
    assert 'if (-not (Test-InstallPath $RepoDir)) { throw "Invalid -RepoDir" }' in install_ps
    assert "Configured CLAUDE_ADS_PYTHON is not a verified" in install_ps
    assert "no ownership manifest was written" in install_ps

    # Pre-release hardening: git stderr Continue/finally wrapper, tilde expansion, no v2.0.2 example
    assert '$ErrorActionPreference = "Continue"' in install_ps
    assert '$ErrorActionPreference = $PrevEAP' in install_ps
    assert "function Expand-PaidAdsHomePath" in install_ps
    assert "function Expand-PaidAdsHomePath" in uninstall_ps
    assert "v2.0.2" not in install_ps
    assert "v2.0.2" not in (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "uninstall.ps1 -Target" in MANAGE_SCRIPT.read_text(encoding="utf-8")


@BASH_INSTALLER_ONLY
def test_uninstall_sh_fails_closed_without_python_even_with_legacy_tsv(tmp_path):
    """FIX-03: uninstall.sh must never execute an uncontained Bash rm fallback."""
    no_py_bin = tmp_path / "no-py-bin"
    no_py_bin.mkdir()
    for tool in ("bash", "dirname", "pwd", "rm", "sed", "printf"):
        resolved = shutil.which(tool)
        if resolved:
            (no_py_bin / tool).symlink_to(resolved)

    skills = tmp_path / "skills"
    skills.mkdir()
    victim = tmp_path / "outside-secret.txt"
    victim.write_text("do not delete\n", encoding="utf-8")
    tsv = skills / ".claude-ads-claude.manifest"
    tsv.write_text(f"V\t1\nT\tclaude\nF\t{victim.resolve()}\n", encoding="utf-8")

    res = _run(
        "uninstall.sh",
        "--target=claude",
        f"--skill-dir={skills}",
        "--dry-run",
        env={"PATH": str(no_py_bin), "CLAUDE_ADS_PYTHON": ""},
    )
    assert res.returncode != 0
    assert "Python 3.9+" in res.stderr
    assert victim.read_text(encoding="utf-8") == "do not delete\n"
    assert tsv.is_file()


@BASH_INSTALLER_ONLY
def test_ancestor_symlink_above_skill_base_installs_and_uninstalls_cleanly(tmp_path):
    """FIX-04: OS-level ancestor symlinks (/home -> /var/home, /tmp -> /private/tmp) work cleanly."""
    real_home = tmp_path / "var-home" / "user"
    real_home.mkdir(parents=True)
    linked_home = tmp_path / "home"
    linked_home.symlink_to(tmp_path / "var-home", target_is_directory=True)
    user_home = linked_home / "user"

    # Install into a path beneath an ancestor symlink (simulating Aurora /home -> /var/home)
    res = _run(
        "install.sh",
        "--target=claude",
        "--source=local",
        "--no-deps",
        env={"HOME": str(user_home)},
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert (real_home / ".claude/skills/ads/SKILL.md").is_file()
    assert (real_home / ".claude/skills/.paid-ads-claude.manifest.json").is_file()

    # Repeat install through the same ancestor symlink works
    repeat = _run(
        "install.sh",
        "--target=claude",
        "--source=local",
        "--no-deps",
        env={"HOME": str(user_home)},
    )
    assert repeat.returncode == 0, repeat.stdout + repeat.stderr

    # Uninstall through the same ancestor symlink works cleanly
    un = _run(
        "uninstall.sh",
        "--target=claude",
        env={"HOME": str(user_home)},
    )
    assert un.returncode == 0, un.stdout + un.stderr
    assert not (real_home / ".claude/skills/ads/SKILL.md").exists()
    assert not (real_home / ".claude/skills/.paid-ads-claude.manifest.json").exists()

    # A symlink on the leaf skill_base that points outside HOME is still rejected
    # (symlinks into a directory the user owns inside HOME are accepted; see
    # test_installer_v3_hardening.py).
    outside = tmp_path / "outside"
    outside.mkdir()
    sym_skills = tmp_path / "sym-skills"
    sym_skills.symlink_to(outside, target_is_directory=True)
    bad = _run(
        "install.sh",
        "--target=claude",
        "--source=local",
        "--no-deps",
        f"--skill-dir={sym_skills}",
        f"--agent-dir={tmp_path / 'agents-leaf'}",
        env={"HOME": str(real_home)},
    )
    assert bad.returncode != 0
    assert "Refusing symlinked install directory" in bad.stderr


@BASH_INSTALLER_ONLY
def test_no_python_fallback_rejects_symlinked_subdirectory_and_warns_no_manifest(tmp_path):
    """FIX-24 & FIX-48: --no-deps shell fallback rejects nested symlinks and warns about no manifest."""
    distribution = _minimal_distribution(tmp_path / "distribution")
    no_py_bin = tmp_path / "no-py-bin"
    no_py_bin.mkdir()
    for tool in ("bash", "dirname", "pwd", "mkdir", "cp", "find", "basename", "rm", "mktemp"):
        resolved = shutil.which(tool)
        if resolved:
            (no_py_bin / tool).symlink_to(resolved)

    skills, agents, outside = tmp_path / "skills", tmp_path / "agents", tmp_path / "outside"
    skills.mkdir()
    outside.mkdir()
    (skills / "ads").symlink_to(outside, target_is_directory=True)
    base_env = {"PATH": str(no_py_bin), "CLAUDE_ADS_PYTHON": ""}

    rejected = _run(
        "install.sh",
        "--target=claude",
        "--source=local",
        "--no-deps",
        f"--repo-dir={distribution}",
        f"--skill-dir={skills}",
        f"--agent-dir={agents}",
        env=base_env,
    )
    assert rejected.returncode != 0
    assert "Refusing symlinked install path" in rejected.stderr
    assert not (outside / "SKILL.md").exists()

    # Clean fallback warns explicitly that no ownership manifest was written
    skills2, agents2 = tmp_path / "skills2", tmp_path / "agents2"
    ok = _run(
        "install.sh",
        "--target=claude",
        "--source=local",
        "--no-deps",
        f"--repo-dir={distribution}",
        f"--skill-dir={skills2}",
        f"--agent-dir={agents2}",
        env=base_env,
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "no ownership manifest was written" in ok.stderr


@BASH_INSTALLER_ONLY
def test_offline_upgrade_failure_preserves_working_venv_and_legacy_manifest(tmp_path):
    """FIX-20b & FIX-29: failed venv rebuild restores prior working .venv and keeps prior manifest."""
    supported_py = (
        shutil.which("python3.13")
        or shutil.which("python3.12")
        or shutil.which("python3.11")
        or (sys.executable if sys.version_info[:2] in {(3, 11), (3, 12), (3, 13)} else None)
    )
    if not supported_py:
        pytest.skip("CPython 3.11-3.13 required for real venv interpreter binding")

    skills, agents = tmp_path / "skills", tmp_path / "agents"
    venv_dir = skills / "ads/.venv"
    receipt = skills / "ads/managed-runtime-receipt.json"
    skills.mkdir(parents=True)
    agents.mkdir(parents=True)
    subprocess.run([supported_py, "-m", "venv", "--without-pip", str(venv_dir)], check=True)
    (venv_dir / "sentinel.txt").write_text("working-venv\n", encoding="utf-8")
    receipt.write_text('{"working": true}\n', encoding="utf-8")

    # Legacy TSV manifest referencing the working venv and receipt
    tsv = skills / ".claude-ads-claude.manifest"
    tsv.write_text(
        f"V\t1\nT\tclaude\nF\t{receipt.resolve()}\nR\t{venv_dir.resolve()}\n",
        encoding="utf-8",
    )

    # Create a fake python that matches supported_py's base executable for binding check
    # but fails when creating a new venv (simulating offline failure).
    fake_dir = tmp_path / "offline-bin"
    fake_dir.mkdir()
    fake_py = fake_dir / "python3"
    q_py = shlex.quote(supported_py)
    fake_py.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then exit 42; fi\n'
        f'exec {q_py} "$@"\n',
        encoding="utf-8",
    )
    fake_py.chmod(0o755)

    res = _run(
        "install.sh",
        "--target=claude",
        "--source=local",
        f"--skill-dir={skills}",
        f"--agent-dir={agents}",
        env={"CLAUDE_ADS_PYTHON": str(fake_py)},
    )
    assert res.returncode != 0
    assert (venv_dir / "sentinel.txt").read_text(encoding="utf-8") == "working-venv\n"
    assert receipt.read_text(encoding="utf-8") == '{"working": true}\n'
    assert tsv.is_file()
    assert not (skills / ".paid-ads-claude.manifest.json").exists()


def test_manage_install_unit_hardening_invariants(tmp_path, monkeypatch):
    """FIX-20a, FIX-29a, FIX-46: POSIX UID check, case-preserving _path_key, and .pth newline rejection."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("manage_install_mod", MANAGE_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    if os.name != "nt":
        assert mod._path_key("/tmp/Alpha") != mod._path_key("/tmp/alpha")

    with pytest.raises(mod.InstallError, match="newline"):
        mod.provision_managed_venv(
            python_exe=sys.executable,
            target_id="runtime-linux-cp312",
            venv_dir=tmp_path / "venv",
            lock_path=tmp_path / "requirements.lock",
            receipt_path=tmp_path / "receipt.json",
            write_receipt_script=tmp_path / "write_receipt.py",
            pth_target=Path("/tmp/bad\nimport os"),
        )

    if os.name != "nt":
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        agents.mkdir()
        manifest = skills / ".paid-ads-claude.manifest.json"
        manifest.write_text(json.dumps(EMPTY_JSON_V2_MANIFEST), encoding="utf-8")
        monkeypatch.setattr(mod.os, "getuid", lambda: manifest.lstat().st_uid + 1)
        with pytest.raises(mod.InstallError, match="not owned by the current user"):
            mod.read_and_validate_manifest(
                manifest,
                "json-v2",
                target="claude",
                skill_base=skills,
                agent_dir=agents,
                skill_dir=skills / "ads",
            )


def test_windows_stdlib_venv_launcher_binding_accepts_launchers_and_rejects_forged(tmp_path, monkeypatch):
    """BUG-1a: Windows stdlib venv copies venvlauncher.exe/venvwlauncher.exe into Scripts/."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("manage_install_win_mod", MANAGE_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    host_dir = tmp_path / "Python313"
    nt_dir = host_dir / "Lib/venv/scripts/nt"
    nt_dir.mkdir(parents=True)
    base_exe = host_dir / "python.exe"
    base_exe.write_bytes(b"MZ-base-python-exe")
    (host_dir / "pythonw.exe").write_bytes(b"MZ-base-pythonw-exe")
    launcher = nt_dir / "venvlauncher.exe"
    launcher.write_bytes(b"MZ-stdlib-venvlauncher")
    wlauncher = nt_dir / "venvwlauncher.exe"
    wlauncher.write_bytes(b"MZ-stdlib-venvwlauncher")

    venv_dir = tmp_path / "venv"
    scripts_dir = venv_dir / "Scripts"
    scripts_dir.mkdir(parents=True)
    (venv_dir / "pyvenv.cfg").write_text(f"home = {host_dir}\n", encoding="utf-8")
    shutil.copy2(launcher, scripts_dir / "python.exe")
    shutil.copy2(wlauncher, scripts_dir / "pythonw.exe")

    class FakeProc:
        returncode = 0
        stdout = json.dumps({"base": str(base_exe), "nt_dir": str(nt_dir)}) + "\n"

    monkeypatch.setattr(mod, "_is_windows", lambda: True)
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **kw: FakeProc())

    # Legitimate Windows stdlib venvlauncher + venvwlauncher must pass
    mod.assert_managed_interpreter_binding(venv_dir, str(base_exe))

    # Swapping pythonw.exe with forged bytes must be rejected
    (scripts_dir / "pythonw.exe").write_bytes(b"MZ-forged-pythonw")
    with pytest.raises(mod.InstallError, match="managed interpreter"):
        mod.assert_managed_interpreter_binding(venv_dir, str(base_exe))

    # Restoring pythonw.exe and forging python.exe must also be rejected
    shutil.copy2(wlauncher, scripts_dir / "pythonw.exe")
    (scripts_dir / "python.exe").write_bytes(b"MZ-forged-python")
    with pytest.raises(mod.InstallError, match="managed interpreter"):
        mod.assert_managed_interpreter_binding(venv_dir, str(base_exe))


def test_windows_pre_313_venv_launcher_names_are_accepted(tmp_path, monkeypatch):
    """Python 3.11 and 3.12 ship the venv launchers as scripts/nt/python.exe and pythonw.exe.

    3.13 renamed them to venvlauncher.exe and venvwlauncher.exe. Both layouts must bind,
    and the console and windowed launchers must still not be interchangeable.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("manage_install_win312_mod", MANAGE_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    host_dir = tmp_path / "Python312"
    nt_dir = host_dir / "Lib/venv/scripts/nt"
    nt_dir.mkdir(parents=True)
    base_exe = host_dir / "python.exe"
    base_exe.write_bytes(b"MZ-base-python-exe")
    (host_dir / "pythonw.exe").write_bytes(b"MZ-base-pythonw-exe")
    launcher = nt_dir / "python.exe"
    launcher.write_bytes(b"MZ-stdlib-312-launcher")
    wlauncher = nt_dir / "pythonw.exe"
    wlauncher.write_bytes(b"MZ-stdlib-312-wlauncher")

    venv_dir = tmp_path / "venv"
    scripts_dir = venv_dir / "Scripts"
    scripts_dir.mkdir(parents=True)
    (venv_dir / "pyvenv.cfg").write_text(f"home = {host_dir}\n", encoding="utf-8")
    shutil.copy2(launcher, scripts_dir / "python.exe")
    shutil.copy2(wlauncher, scripts_dir / "pythonw.exe")

    class FakeProc:
        returncode = 0
        stdout = json.dumps({"base": str(base_exe), "nt_dir": str(nt_dir)}) + "\n"

    monkeypatch.setattr(mod, "_is_windows", lambda: True)
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **kw: FakeProc())

    mod.assert_managed_interpreter_binding(venv_dir, str(base_exe))

    # The windowed launcher in the console slot is still rejected
    shutil.copy2(wlauncher, scripts_dir / "python.exe")
    with pytest.raises(mod.InstallError, match="managed interpreter"):
        mod.assert_managed_interpreter_binding(venv_dir, str(base_exe))


@BASH_INSTALLER_ONLY
def test_unix_minor_version_upgrade_allowed_while_forged_symlink_and_copy_rejected(tmp_path):
    """BUG-1b: Legitimate 3.11 -> 3.12 stdlib venv symlink upgrades pass; forged binaries/links fail."""
    import importlib.util

    py_versions = [
        p
        for p in (shutil.which("python3.11"), shutil.which("python3.12"), shutil.which("python3.13"))
        if p
    ]
    # Deduplicate by resolved executable path
    distinct_pys: list[str] = []
    seen_real: set[Path] = set()
    for p in py_versions:
        rp = Path(p).resolve()
        if rp not in seen_real:
            seen_real.add(rp)
            distinct_pys.append(p)
    if len(distinct_pys) < 2:
        pytest.skip("Two distinct CPython 3.11-3.13 interpreters required for upgrade binding test")

    older_py, newer_py = distinct_pys[0], distinct_pys[1]
    spec = importlib.util.spec_from_file_location("manage_install_unix_mod", MANAGE_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    venv_dir = tmp_path / "venv"
    subprocess.run([older_py, "-m", "venv", "--without-pip", str(venv_dir)], check=True)

    # Upgrading with a newer host Python must accept the legitimate prior stdlib venv symlinks
    mod.assert_managed_interpreter_binding(venv_dir, newer_py)

    # A rogue symlink pointing outside pyvenv.cfg home must still be rejected
    evil = tmp_path / "python-evil"
    evil.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    evil.chmod(0o755)
    interp = venv_dir / "bin/python"
    interp.unlink()
    interp.symlink_to(evil)
    with pytest.raises(mod.InstallError, match="managed interpreter"):
        mod.assert_managed_interpreter_binding(venv_dir, newer_py)

    # A forged regular file copied into .venv/bin/python must still be rejected
    interp.unlink()
    shutil.copy2(evil, interp)
    with pytest.raises(mod.InstallError, match="managed interpreter"):
        mod.assert_managed_interpreter_binding(venv_dir, newer_py)

    # Forged pyvenv.cfg self-authorization attack on Unix must be rejected even if
    # pyvenv.cfg points home to the attacker directory containing python3.11
    evil_dir = tmp_path / "evil_py"
    evil_dir.mkdir()
    evil_bin = evil_dir / "python3.11"
    evil_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    evil_bin.chmod(0o755)
    (venv_dir / "pyvenv.cfg").write_text(f"home = {evil_dir}\n", encoding="utf-8")
    interp.unlink()
    interp.symlink_to(evil_bin)
    with pytest.raises(mod.InstallError, match="managed interpreter"):
        mod.assert_managed_interpreter_binding(venv_dir, newer_py)

    # Corrupt non-UTF-8 pyvenv.cfg must never raise UnicodeDecodeError
    (venv_dir / "pyvenv.cfg").write_bytes(b"\xff\xfe\x00invalid-utf8")
    with pytest.raises(mod.InstallError, match="managed interpreter"):
        mod.assert_managed_interpreter_binding(venv_dir, newer_py)


def test_windows_pyvenv_cfg_cannot_self_authorize_forged_binary_and_ps1_checks_git(
    tmp_path, monkeypatch
):
    """Blocker 1 & Bug 4: Windows pyvenv.cfg cannot self-authorize forged exe; install.ps1 checks git."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("manage_install_win_sec_mod", MANAGE_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    host_dir = tmp_path / "Python313"
    nt_dir = host_dir / "Lib/venv/scripts/nt"
    nt_dir.mkdir(parents=True)
    base_exe = host_dir / "python.exe"
    base_exe.write_bytes(b"MZ-real-python")
    (nt_dir / "venvlauncher.exe").write_bytes(b"MZ-real-launcher")

    evil_dir = tmp_path / "EvilPy"
    (evil_dir / "Lib/venv/scripts/nt").mkdir(parents=True)
    evil_exe = evil_dir / "python.exe"
    evil_exe.write_bytes(b"MZ-attacker-forged")

    venv_dir = tmp_path / "venv"
    scripts_dir = venv_dir / "Scripts"
    scripts_dir.mkdir(parents=True)
    (venv_dir / "pyvenv.cfg").write_text(f"home = {evil_dir}\n", encoding="utf-8")
    shutil.copy2(evil_exe, scripts_dir / "python.exe")

    class FakeProc:
        returncode = 0
        stdout = (
            json.dumps(
                {
                    "base": str(base_exe),
                    "nt_dir": str(nt_dir),
                    "impl": "cpython",
                    "ver": [3, 13],
                }
            )
            + "\n"
        )

    monkeypatch.setattr(mod, "_is_windows", lambda: True)
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **kw: FakeProc())
    monkeypatch.setattr(mod.shutil, "which", lambda _name: None)

    with pytest.raises(mod.InstallError, match="managed interpreter"):
        mod.assert_managed_interpreter_binding(venv_dir, str(base_exe))

    ps1_text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "Get-Command git -ErrorAction SilentlyContinue" in ps1_text
