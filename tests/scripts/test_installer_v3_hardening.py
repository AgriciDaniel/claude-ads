"""Installer v3 hardening regressions.

Each test here pins one concrete mistake found while hardening the v3 installer:
stale files left behind on upgrade, a manifest that could widen recursive
deletion, Windows profile paths with parentheses, bash 3.2 and BSD tool
portability for macOS, Python discovery messages, and symlinked install roots.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import io
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ROOT = ROOT / "plugins/paid-ads"
MANAGE_SCRIPT = PLUGIN_ROOT / "scripts/manage_install.py"
UNIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="Bash installer behavior is exercised on Unix runners")
V2_RELEASES = ("v2.0.0", "v2.0.1", "v2.0.2", "v2.1.0")


def _run(script: str, *args: str, env: dict[str, str] | None = None, cwd: Path = ROOT, timeout: int = 180):
    return subprocess.run(
        ["bash", str(script if os.path.isabs(str(script)) else ROOT / script), *args],
        cwd=cwd,
        env={**os.environ, **(env or {})},
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _manage(*args: str, env: dict[str, str] | None = None):
    return subprocess.run(
        [sys.executable, str(MANAGE_SCRIPT), *args],
        cwd=ROOT,
        env={**os.environ, **(env or {})},
        check=False,
        capture_output=True,
        text=True,
        timeout=180,
    )


def _home_env(home: Path) -> dict[str, str]:
    home.mkdir(parents=True, exist_ok=True)
    return {"HOME": str(home), "USERPROFILE": str(home), "CLAUDE_ADS_PYTHON": ""}


def _distribution(path: Path, agents: dict[str, str]) -> Path:
    plugin = path / "plugins/paid-ads"
    (plugin / "skills/ads/references").mkdir(parents=True)
    (plugin / "skills/ads/SKILL.md").write_text("---\nname: ads\n---\n", encoding="utf-8")
    (plugin / "skills/ads/references/keep.md").write_text("keep\n", encoding="utf-8")
    (plugin / "skills/ads-demo").mkdir(parents=True)
    (plugin / "skills/ads-demo/SKILL.md").write_text("---\nname: ads-demo\n---\n", encoding="utf-8")
    (plugin / "agents").mkdir()
    for name, body in agents.items():
        (plugin / "agents" / name).write_text(body, encoding="utf-8")
    (plugin / "control-plane").mkdir()
    (plugin / "control-plane/README.md").write_text("# fixture\n", encoding="utf-8")
    (plugin / "control-plane/runtime-resources.txt").write_text("control-plane/README.md\n", encoding="utf-8")
    return path


def _git_has(ref: str) -> bool:
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        return False
    res = subprocess.run(
        ["git", "-C", str(ROOT), "cat-file", "-e", f"{ref}^{{commit}}"],
        capture_output=True,
        check=False,
        timeout=30,
    )
    return res.returncode == 0


def _git_extract(ref: str, dest: Path) -> Path:
    dest.mkdir(parents=True)
    archive = subprocess.run(
        ["git", "-C", str(ROOT), "archive", "--format=tar", ref],
        capture_output=True,
        check=True,
        timeout=120,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter="data")  # this repository's own history; the filter refuses unsafe members anyway
    return dest


# ---------------------------------------------------------------------------
# Issue 1: upgrades prune stale owned files, but only when unmodified
# ---------------------------------------------------------------------------


@UNIX_ONLY
def test_upgrade_prunes_dropped_unmodified_files_and_keeps_modified_ones(tmp_path):
    source = _distribution(
        tmp_path / "dist",
        {"audit-meta.md": "keep\n", "audit-tiktok.md": "clean\n", "audit-x.md": "edited\n"},
    )
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    common = ["--target=claude", "--source=local", "--no-deps", f"--repo-dir={source}",
              f"--skill-dir={skills}", f"--agent-dir={agents}"]
    first = _run("install.sh", *common)
    assert first.returncode == 0, first.stdout + first.stderr

    (agents / "audit-x.md").write_text("edited\nmy own notes\n", encoding="utf-8")
    (source / "plugins/paid-ads/agents/audit-tiktok.md").unlink()
    (source / "plugins/paid-ads/agents/audit-x.md").unlink()
    shutil.rmtree(source / "plugins/paid-ads/skills/ads-demo")

    second = _run("install.sh", *common)
    assert second.returncode == 0, second.stdout + second.stderr
    assert sorted(p.name for p in agents.iterdir()) == ["audit-meta.md", "audit-x.md"]
    assert not (skills / "ads-demo").exists(), "stale sub-skill directory must be pruned"
    assert "audit-x.md" in second.stdout + second.stderr
    assert "modified" in (second.stdout + second.stderr).lower()

    manifest = json.loads((skills / ".paid-ads-claude.manifest.json").read_text(encoding="utf-8"))
    owned = set(manifest["files"])
    assert str((agents / "audit-tiktok.md").resolve()) not in owned
    assert str((agents / "audit-x.md").resolve()) not in owned, "modified file must be disowned"

    removed = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert (agents / "audit-x.md").read_text(encoding="utf-8").endswith("my own notes\n")
    assert not (agents / "audit-meta.md").exists()


@UNIX_ONLY
def test_uninstall_keeps_files_modified_after_install(tmp_path):
    source = _distribution(tmp_path / "dist", {"audit-meta.md": "keep\n"})
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    res = _run("install.sh", "--target=claude", "--source=local", "--no-deps", f"--repo-dir={source}",
               f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert res.returncode == 0, res.stdout + res.stderr
    (skills / "ads/references/keep.md").write_text("customized\n", encoding="utf-8")
    un = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert un.returncode == 0, un.stdout + un.stderr
    assert (skills / "ads/references/keep.md").read_text(encoding="utf-8") == "customized\n"
    assert "keep.md" in un.stdout + un.stderr
    assert not (skills / "ads/SKILL.md").exists()


@UNIX_ONLY
@pytest.mark.skipif(not _git_has("v2.1.0"), reason="needs v2.1.0 in local git history")
def test_standalone_v2_install_then_v3_install_leaves_only_v3_agents(tmp_path):
    v2 = _git_extract("v2.1.0", tmp_path / "v2src")
    home = tmp_path / "home"
    env = _home_env(home)
    old = _run(v2 / "install.sh", "--source=local", "--no-deps", env=env, cwd=v2)
    assert old.returncode == 0, old.stdout + old.stderr
    agents = home / ".claude/agents"
    assert len(list(agents.glob("*.md"))) == 25
    (agents / "audit-google.md").write_text("my edited agent\n", encoding="utf-8")

    new = _run("install.sh", "--source=local", "--no-deps", env=env)
    assert new.returncode == 0, new.stdout + new.stderr
    expected = sorted(p.name for p in (PLUGIN_ROOT / "agents").glob("*.md"))
    assert sorted(p.name for p in agents.iterdir()) == sorted([*expected, "audit-google.md"])
    assert "audit-google.md" in new.stdout + new.stderr
    v3_skill_dirs = {p.name for p in (PLUGIN_ROOT / "skills").iterdir() if p.is_dir()}
    installed_dirs = {p.name for p in (home / ".claude/skills").iterdir() if p.is_dir()}
    assert installed_dirs == v3_skill_dirs
    assert not (home / ".claude/skills/.claude-ads-claude.manifest").exists()

    un = _run("uninstall.sh", "--target=claude", env=env)
    assert un.returncode == 0, un.stdout + un.stderr
    assert sorted(p.name for p in agents.iterdir()) == ["audit-google.md"]


V2_1_1_BASE = "fc3908e"  # v2.1.1 is v2.1.0 plus the end-of-life notice patch


def _v2_1_1_source(tmp_path: Path) -> Path | None:
    """A v2.1.1 tree: the tag once it exists, else fc3908e plus CLAUDE_ADS_V2_1_1_PATCH."""
    if _git_has("v2.1.1"):
        return _git_extract("v2.1.1", tmp_path / "v2.1.1")
    patch = os.environ.get("CLAUDE_ADS_V2_1_1_PATCH", "")
    if not patch or not Path(patch).is_file() or not _git_has(V2_1_1_BASE):
        return None
    tree = _git_extract(V2_1_1_BASE, tmp_path / "v2.1.1")
    subprocess.run(["git", "apply", str(Path(patch).resolve())], cwd=tree, check=True,
                   capture_output=True, timeout=60)
    return tree


def _installable_v2_files(tree: Path):
    for path in sorted(tree.rglob("*")):
        if not path.is_file():
            continue
        name = path.relative_to(tree).as_posix()
        if re.fullmatch(r"agents/[^/]+\.md", name):
            yield name, path
        elif re.fullmatch(r"ads/SKILL\.md|ads/references/[^/]+\.md", name):
            yield "skills/" + name, path
        elif re.fullmatch(r"skills/[^/]+/(SKILL\.md|assets/[^/]+\.md)", name):
            yield name, path


@pytest.mark.skipif(not all(_git_has(t) for t in V2_RELEASES), reason="needs v2 tags in local git history")
def test_embedded_legacy_v2_hash_table_matches_every_v2_release(tmp_path):
    """The legacy table is generated data; rebuild it from every v2 release and compare."""
    table = _import_manage().legacy_v2_hashes()
    trees = {tag: _git_extract(tag, tmp_path / tag) for tag in V2_RELEASES}
    v211 = _v2_1_1_source(tmp_path)
    if v211 is not None:
        trees["v2.1.1"] = v211
    for tag, tree in trees.items():
        for rel, path in _installable_v2_files(tree):
            assert hashlib.sha256(path.read_bytes()).hexdigest() in table.get(rel, ()), f"{tag} {rel}"
    if v211 is None:
        pytest.skip("v2.1.1 not checked: no v2.1.1 tag and CLAUDE_ADS_V2_1_1_PATCH unset")


@UNIX_ONLY
def test_v2_1_1_install_then_v3_prunes_every_unmodified_file(tmp_path):
    v211 = _v2_1_1_source(tmp_path)
    if v211 is None:
        pytest.skip("needs a v2.1.1 tag or CLAUDE_ADS_V2_1_1_PATCH")
    home = tmp_path / "home"
    env = _home_env(home)
    old = _run(v211 / "install.sh", "--source=local", "--no-deps", env=env, cwd=v211)
    assert old.returncode == 0, old.stdout + old.stderr
    new = _run("install.sh", "--source=local", "--no-deps", env=env)
    assert new.returncode == 0, new.stdout + new.stderr
    assert "modified" not in new.stderr and "cannot be verified" not in new.stderr
    expected = sorted(p.name for p in (PLUGIN_ROOT / "agents").glob("*.md"))
    assert sorted(p.name for p in (home / ".claude/agents").iterdir()) == expected
    un = _run("uninstall.sh", env=env)
    assert un.returncode == 0, un.stdout + un.stderr
    assert [p for p in (home / ".claude").rglob("*") if p.is_file()] == []


# ---------------------------------------------------------------------------
# Issue 2: a manifest can never widen recursive deletion beyond skill_dir/.venv
# ---------------------------------------------------------------------------


@UNIX_ONLY
@pytest.mark.parametrize("victim_rel", ["unrelated-skill", "ads/references", "ads"])
def test_tampered_recursive_entry_cannot_delete_unrelated_tree(tmp_path, victim_rel):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    res = _run("install.sh", "--target=claude", "--source=local", "--no-deps",
               f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert res.returncode == 0, res.stdout + res.stderr
    unrelated = skills / "unrelated-skill"
    unrelated.mkdir()
    (unrelated / "SKILL.md").write_text("someone else's skill\n", encoding="utf-8")
    victim = (skills / victim_rel).resolve()
    manifest_path = skills / ".paid-ads-claude.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["recursive_directories"] = [str(victim)]
    if str(victim) in manifest["directories"]:
        manifest["directories"].remove(str(victim))
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    un = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert un.returncode != 0
    assert "managed environment" in un.stderr or "outside the Paid Ads" in un.stderr
    assert (unrelated / "SKILL.md").is_file()
    assert victim.is_dir()

    again = _run("install.sh", "--target=claude", "--source=local", "--no-deps",
                 f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert again.returncode != 0
    assert (unrelated / "SKILL.md").is_file()


@UNIX_ONLY
def test_recursive_entry_for_managed_venv_is_still_removed(tmp_path):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    res = _run("install.sh", "--target=claude", "--source=local", "--no-deps",
               f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert res.returncode == 0, res.stdout + res.stderr
    venv = skills / "ads/.venv"
    (venv / "lib").mkdir(parents=True)
    (venv / "lib/marker.txt").write_text("x\n", encoding="utf-8")
    manifest_path = skills / ".paid-ads-claude.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["recursive_directories"] = [str(venv.resolve())]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    un = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert un.returncode == 0, un.stdout + un.stderr
    assert not venv.exists()


# ---------------------------------------------------------------------------
# Issue 3: Windows profile paths with parentheses; PowerShell literal paths
# ---------------------------------------------------------------------------


def _ps_main_pyargs(text: str) -> list[str]:
    return [line for line in text.splitlines() if "$PyArgs = @(" in line]


@pytest.mark.parametrize("script", ["install.ps1", "uninstall.ps1"])
def test_powershell_passes_skill_dir_only_when_user_supplied(script):
    text = (ROOT / script).read_text(encoding="utf-8")
    base_args = _ps_main_pyargs(text)
    assert base_args, "PyArgs construction not found"
    for line in base_args:
        assert "--skill-dir" not in line, line
        assert "--agent-dir" not in line, line
    assert re.search(r"if \(\$SkillDir\)\s*\{\s*\$PyArgs \+= @\(\"--skill-dir\"", text)
    assert re.search(r"if \(\$AgentDir\)\s*\{\s*\$PyArgs \+= @\(\"--agent-dir\"", text)


@pytest.mark.parametrize("script", ["install.ps1", "uninstall.ps1"])
def test_powershell_filesystem_cmdlets_use_literal_paths(script):
    text = (ROOT / script).read_text(encoding="utf-8")
    offenders = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for match in re.finditer(r"\b(Remove-Item|Test-Path|Get-Item|Get-ChildItem|Copy-Item)\b([^;|{}()]*)", line):
            if "-LiteralPath" not in match.group(2):
                offenders.append(f"{script}:{lineno}: {line.strip()}")
    assert offenders == []


@UNIX_ONLY
def test_profile_path_with_parentheses_ampersand_and_dollar_installs_by_default(tmp_path):
    home = tmp_path / "John (Contoso) & $Team"
    env = _home_env(home)
    res = _manage("--target=claude", f"--source-dir={ROOT}", "--no-deps", env=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert (home / ".claude/skills/ads/SKILL.md").is_file()
    tilde = _manage("--target=agents", f"--source-dir={ROOT}", "--no-deps",
                    "--skill-dir=~/custom/skills", "--agent-dir=~/custom/agents", env=env)
    assert tilde.returncode == 0, tilde.stdout + tilde.stderr
    assert (home / "custom/skills/ads/SKILL.md").is_file()
    for args in (["--target=claude"], ["--target=agents", "--skill-dir=~/custom/skills", "--agent-dir=~/custom/agents"]):
        un = _manage("--uninstall", *args, env=env)
        assert un.returncode == 0, un.stdout + un.stderr
    assert not (home / ".claude/skills/ads").exists()
    assert not (home / "custom/skills/ads").exists()


# ---------------------------------------------------------------------------
# Issue 4: macOS ships bash 3.2 and BSD userland
# ---------------------------------------------------------------------------


BASH4_ONLY = {
    "associative array": r"\b(declare|local|typeset)\s+-[a-zA-Z]*A",
    "nameref": r"\b(declare|local|typeset)\s+-[a-zA-Z]*n\b",
    "case modification": r"\$\{[A-Za-z_][A-Za-z0-9_]*(\[[^]]*\])?(,,?|\^\^?)\}",
    "mapfile/readarray": r"\b(mapfile|readarray)\b",
    "pipe stderr shorthand": r"\|&",
    "append both redirect": r"&>>",
    "negative array index": r"\[\s*-[0-9]+\s*\]\}",
    "globstar/coproc": r"\b(shopt\s+-s\s+globstar|coproc)\b",
}
GNU_ONLY = {
    "sed -i": r"\bsed\s+(-[a-zA-Z]*\s+)*-i",
    "readlink -f": r"\breadlink\s+-f",
    "realpath": r"\brealpath\b",
    "stat -c": r"\bstat\s+-c",
    "date -d": r"\bdate\s+-d",
    "grep -P": r"\bgrep\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*P",
    "find -printf": r"-printf\b",
    "sha256sum": r"\bsha256sum\b",
    "base64 -d": r"\bbase64\s+-d",
    "mktemp long option": r"\bmktemp\s+--",
}


def _code_lines(path: Path) -> list[tuple[int, str]]:
    out = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        out.append((lineno, line))
    return out


@pytest.mark.parametrize("script", ["install.sh", "uninstall.sh"])
def test_shell_scripts_avoid_bash4_and_gnu_only_features(script):
    offenders = []
    for lineno, line in _code_lines(ROOT / script):
        for label, pattern in {**BASH4_ONLY, **GNU_ONLY}.items():
            if re.search(pattern, line):
                offenders.append(f"{script}:{lineno}: {label}: {line.strip()}")
    assert offenders == []


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
def test_shellcheck_clean():
    res = subprocess.run(
        ["shellcheck", "-s", "bash", "install.sh", "uninstall.sh"],
        cwd=ROOT, capture_output=True, text=True, check=False, timeout=120,
    )
    assert res.returncode == 0, res.stdout + res.stderr


@UNIX_ONLY
@pytest.mark.skipif(not os.environ.get("CLAUDE_ADS_BASH32"), reason="set CLAUDE_ADS_BASH32 to a bash 3.2 binary")
def test_install_and_uninstall_run_under_bash_32(tmp_path):
    bash32 = os.environ["CLAUDE_ADS_BASH32"]
    home = tmp_path / "home"
    env = {**os.environ, **_home_env(home)}
    for argv in (["install.sh", "--source=local", "--no-deps"], ["uninstall.sh"]):
        res = subprocess.run([bash32, str(ROOT / argv[0]), *argv[1:]], cwd=ROOT, env=env,
                             capture_output=True, text=True, check=False, timeout=180)
        assert res.returncode == 0, res.stdout + res.stderr


# ---------------------------------------------------------------------------
# Issue 5: Python discovery messages are actionable and never tracebacks
# ---------------------------------------------------------------------------


def _tool_bin(tmp_path: Path) -> Path:
    """A PATH with the shell userland but no Python and no uv."""
    directory = tmp_path / "tools"
    directory.mkdir()
    for tool in ("bash", "sh", "dirname", "basename", "pwd", "mkdir", "cp", "find", "rm", "mktemp",
                 "cat", "env", "uname", "tr", "head", "printf"):
        found = shutil.which(tool)
        if found:
            (directory / tool).symlink_to(found)
    return directory


def _fake_py(directory: Path, name: str, probe: str | None, *, stderr: str = "", rc: int = 0) -> None:
    script = directory / name
    body = "#!/bin/sh\n"
    if probe is None:
        body += f"printf '%s\\n' {shlex.quote(stderr)} >&2\nexit {rc}\n"
    else:
        body += (
            f"if [ \"$1\" = \"-c\" ]; then printf '%s\\n' {shlex.quote(probe)}; exit 0; fi\n"
            f"exec {shlex.quote(sys.executable)} \"$@\"\n"
        )
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)


DISCOVERY_CASES = {
    "only-310": ("python3", "cpython|3.10|linux|x86_64|glibc|2.35|supported", ["3.10", "3.11, 3.12, or 3.13", "--no-deps"]),
    "only-315": ("python3", "cpython|3.15|linux|x86_64|glibc|2.42|supported", ["3.15", "3.11, 3.12, or 3.13", "--no-deps"]),
    "xcode-39": ("python3", "cpython|3.9|darwin|arm64|none|14.5|supported", ["3.9", "3.11, 3.12, or 3.13", "--no-deps"]),
    "intel-mac": ("python3.12", "cpython|3.12|darwin|x86_64|none|14.5|supported", ["Intel", "--no-deps"]),
    "musl": ("python3.12", "cpython|3.12|linux|x86_64|musl|1.2.5|unsupported", ["musl", "--no-deps"]),
    "old-glibc": ("python3.12", "cpython|3.12|linux|x86_64|glibc|2.17|unsupported", ["glibc", "2.28", "--no-deps"]),
}


@UNIX_ONLY
@pytest.mark.parametrize("case", sorted(DISCOVERY_CASES))
def test_python_discovery_messages_are_actionable(tmp_path, case):
    name, probe, needles = DISCOVERY_CASES[case]
    tools = _tool_bin(tmp_path)
    _fake_py(tools, name, probe)
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    res = _run("install.sh", "--source=local", f"--skill-dir={skills}", f"--agent-dir={agents}",
               env={"PATH": str(tools), "CLAUDE_ADS_PYTHON": ""})
    assert res.returncode != 0
    for needle in needles:
        assert needle in res.stderr, (needle, res.stderr)
    assert "Traceback" not in res.stdout + res.stderr
    assert not skills.exists()

    ok = _run("install.sh", "--source=local", "--no-deps", f"--skill-dir={skills}", f"--agent-dir={agents}",
              env={"PATH": str(tools), "CLAUDE_ADS_PYTHON": ""})
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "Traceback" not in ok.stdout + ok.stderr


@UNIX_ONLY
@pytest.mark.parametrize("variant", ["none", "xcode-stub"])
def test_no_working_python_message_and_no_deps_fallback(tmp_path, variant):
    tools = _tool_bin(tmp_path)
    if variant == "xcode-stub":
        _fake_py(tools, "python3", None, rc=1,
                 stderr="xcode-select: note: No developer tools were found, requesting install.")
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    res = _run("install.sh", "--source=local", f"--skill-dir={skills}", f"--agent-dir={agents}",
               env={"PATH": str(tools), "CLAUDE_ADS_PYTHON": ""})
    assert res.returncode != 0
    assert "3.11, 3.12, or 3.13" in res.stderr
    assert "--no-deps" in res.stderr
    assert "Xcode" in res.stderr
    assert "Traceback" not in res.stdout + res.stderr
    ok = _run("install.sh", "--source=local", "--no-deps", f"--skill-dir={skills}", f"--agent-dir={agents}",
              env={"PATH": str(tools), "CLAUDE_ADS_PYTHON": ""})
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert (skills / "ads/SKILL.md").is_file()


# ---------------------------------------------------------------------------
# Issue 6: symlinked install roots
# ---------------------------------------------------------------------------


@UNIX_ONLY
def test_symlinked_skills_root_inside_home_is_accepted(tmp_path):
    home = tmp_path / "home"
    env = _home_env(home)
    real = home / "dotfiles/claude/skills"
    real.mkdir(parents=True)
    (home / ".claude").mkdir()
    (home / ".claude/skills").symlink_to(real, target_is_directory=True)
    res = _run("install.sh", "--source=local", "--no-deps", env=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert (real / "ads/SKILL.md").is_file()
    assert (home / ".claude/skills").is_symlink()
    un = _run("uninstall.sh", env=env)
    assert un.returncode == 0, un.stdout + un.stderr
    assert not (real / "ads").exists()
    assert (home / ".claude/skills").is_symlink()


@UNIX_ONLY
def test_symlinked_skills_root_outside_home_is_refused_with_actionable_message(tmp_path):
    home = tmp_path / "home"
    env = _home_env(home)
    outside = tmp_path / "elsewhere/skills"
    outside.mkdir(parents=True)
    (home / ".claude").mkdir()
    (home / ".claude/skills").symlink_to(outside, target_is_directory=True)
    res = _run("install.sh", "--source=local", "--no-deps", env=env)
    assert res.returncode != 0
    assert "Refusing symlinked install directory" in res.stderr
    assert f"--skill-dir={outside.resolve()}" in res.stderr
    assert not (outside / "ads").exists()
    explicit = _run("install.sh", "--source=local", "--no-deps", f"--skill-dir={outside.resolve()}", env=env)
    assert explicit.returncode == 0, explicit.stdout + explicit.stderr


# ---------------------------------------------------------------------------
# Review finding: a manifest listing alone never authorizes deleting a file
# ---------------------------------------------------------------------------

# A v3 file whose bytes are identical to what v2.x shipped at the same path, so
# legacy-manifest tests can use genuine release content without git history.
PRISTINE_V2_REL = "skills/ads/references/additional-platforms.md"


@UNIX_ONLY
def test_appended_unhashed_json_v2_entries_do_not_delete_user_files(tmp_path):
    home = tmp_path / "home"
    env = _home_env(home)
    res = _run("install.sh", "--source=local", "--no-deps", env=env)
    assert res.returncode == 0, res.stdout + res.stderr
    # Names inside the Paid Ads namespace pass the namespace check, so the hash
    # rule is what protects them (names outside it are refused outright; see
    # test_installer_v3_resilience.py).
    mine_skill = home / ".claude/skills/ads-mine/SKILL.md"
    mine_skill.parent.mkdir(parents=True)
    mine_skill.write_text("my skill\n", encoding="utf-8")
    mine_agent = home / ".claude/agents/audit-google.md"
    mine_agent.write_text("my agent\n", encoding="utf-8")
    manifest_path = home / ".claude/skills/.paid-ads-claude.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"] += [str(mine_skill.resolve()), str(mine_agent.resolve())]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    un = _run("uninstall.sh", env=env)
    assert un.returncode == 0, un.stdout + un.stderr
    assert mine_skill.read_text(encoding="utf-8") == "my skill\n"
    assert mine_agent.read_text(encoding="utf-8") == "my agent\n"
    assert "no recorded hash" in un.stderr
    assert str(mine_agent.resolve()) in un.stderr
    assert not (home / ".claude/skills/ads/SKILL.md").exists()


@UNIX_ONLY
@pytest.mark.parametrize("fmt", ["tsv-v1", "json-v1"])
def test_legacy_manifest_uninstall_deletes_only_known_release_content(tmp_path, fmt):
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    pristine = skills / PRISTINE_V2_REL.split("/", 1)[1]
    pristine.parent.mkdir(parents=True)
    shutil.copyfile(PLUGIN_ROOT / PRISTINE_V2_REL, pristine)
    agents.mkdir()
    planted = agents / "audit-google.md"  # a real v2 agent path, but not v2 content
    planted.write_text("user content at a legacy path\n", encoding="utf-8")
    files = [str(pristine.resolve()), str(planted.resolve())]
    if fmt == "tsv-v1":
        (skills / ".claude-ads-claude.manifest").write_text(
            "V\t1\nT\tclaude\n" + "".join(f"F\t{f}\n" for f in files), encoding="utf-8"
        )
    else:
        (skills / ".claude-ads-claude.manifest.json").write_text(json.dumps({
            "version": 1, "target": "claude", "files": files,
            "directories": [], "recursive_directories": [],
        }), encoding="utf-8")
    un = _run("uninstall.sh", "--target=claude", f"--skill-dir={skills}", f"--agent-dir={agents}")
    assert un.returncode == 0, un.stdout + un.stderr
    assert not pristine.exists()
    assert planted.read_text(encoding="utf-8") == "user content at a legacy path\n"
    assert str(planted.resolve()) in un.stderr


# ---------------------------------------------------------------------------
# Container matrix findings: pre-release Python, old bundled pip, seeded
# setuptools on 3.11, distro-accurate help
# ---------------------------------------------------------------------------


def _import_manage():
    sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
    try:
        import manage_install  # noqa: PLC0415
    finally:
        sys.path.pop(0)
    return manage_install


@UNIX_ONLY
def test_prerelease_python_is_skipped_for_managed_installs(tmp_path):
    tools = _tool_bin(tmp_path)
    _fake_py(tools, "python3.11", "cpython|3.11|linux|x86_64|glibc|2.35|prerelease")
    _fake_py(tools, "python3", "cpython|3.10|linux|x86_64|glibc|2.35|supported")
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    env = {"PATH": str(tools), "CLAUDE_ADS_PYTHON": ""}
    res = _run("install.sh", "--source=local", f"--skill-dir={skills}", f"--agent-dir={agents}", env=env)
    assert res.returncode != 0
    assert "pre-release" in res.stderr and "--no-deps" in res.stderr
    assert not skills.exists()
    _fake_py(tools, "python3.12", "cpython|3.12|linux|x86_64|glibc|2.35|supported")
    ok = _run("install.sh", "--source=local", "--dry-run", f"--skill-dir={skills}", f"--agent-dir={agents}", env=env)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "runtime-linux-cp312" in ok.stdout


@UNIX_ONLY
def test_manage_install_probe_rejects_prerelease_interpreter(tmp_path):
    manage = _import_manage()
    fake = tmp_path / "py"
    fake.write_text("#!/bin/sh\nprintf '%s\\n' 'cpython|3.11|linux|x86_64|glibc|2.35|prerelease'\n", encoding="utf-8")
    fake.chmod(0o755)
    with pytest.raises(manage.InstallError, match="pre-release"):
        manage.probe_python_target(str(fake))


@UNIX_ONLY
def test_bundled_pip_older_than_22_2_fails_before_mutation_with_reason(tmp_path):
    fake_dir = tmp_path / "fake"
    fake_dir.mkdir()
    fake = fake_dir / "python3.11"
    fake.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = \"-c\" ]; then printf '%s\\n' 'cpython|3.11|linux|x86_64|glibc|2.35|supported'; exit 0; fi\n"
        "case \"$*\" in *ensurepip*) printf '%s\\n' '22.0.2'; exit 0;; esac\n"
        f"exec {shlex.quote(sys.executable)} \"$@\"\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    skills, agents = tmp_path / "skills", tmp_path / "agents"
    res = _run("install.sh", "--source=local", f"--skill-dir={skills}", f"--agent-dir={agents}",
               env={"CLAUDE_ADS_PYTHON": str(fake)})
    assert res.returncode != 0
    assert "22.0.2" in res.stderr and "22.2" in res.stderr and "--no-deps" in res.stderr
    assert "Usage:" not in res.stdout + res.stderr
    assert not skills.exists() and not agents.exists()


def test_lock_closure_check_matches_verifier_rules(tmp_path):
    manage = _import_manage()
    extra, hooks = manage.unlocked_venv_contents(
        ["pip", "setuptools", "requests"],
        ["distutils-precedence.pth", "claude-ads-core.pth", "requests", "sitecustomize.py"],
        {"requests"},
    )
    assert extra == ["setuptools"]
    assert hooks == ["distutils-precedence.pth", "sitecustomize.py"]
    assert manage.unlocked_venv_contents(["pip", "requests"], ["claude-ads-core.pth"], {"requests"}) == ([], [])
    lock = tmp_path / "requirements.lock"
    lock.write_text("Brotli==1.2.1 ; x \\\n    --hash=sha256:00\nzope.interface==7\n# c\n", encoding="utf-8")
    assert manage.locked_distribution_names(lock) == {"brotli", "zope-interface"}
    real = manage.locked_distribution_names(PLUGIN_ROOT / "requirements.lock")
    assert "setuptools" not in real and "pip" not in real


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="distro hints come from os-release on Linux; macOS gets the Homebrew/python.org hint",
)
@pytest.mark.parametrize(
    ("os_release", "expected", "forbidden"),
    [
        ('ID=ubuntu\nVERSION_ID="22.04"\n', "deadsnakes", "sudo apt install python3.12 python3.12-venv (use"),
        ('ID=ubuntu\nVERSION_ID="24.04"\n', "sudo apt install python3.12 python3.12-venv", "deadsnakes"),
        ('ID=debian\nVERSION_ID="12"\n', "sudo apt install python3 python3-venv", "apt install python3.12"),
        ('ID=fedora\nVERSION_ID=45\n', "sudo dnf install python3.12", "apt"),
    ],
)
def test_python_install_hint_is_distro_accurate(tmp_path, os_release, expected, forbidden):
    tools = _tool_bin(tmp_path)
    _fake_py(tools, "python3", "cpython|3.10|linux|x86_64|glibc|2.35|supported")
    fixture = tmp_path / "os-release"
    fixture.write_text(os_release, encoding="utf-8")
    res = _run("install.sh", "--source=local", f"--skill-dir={tmp_path / 's'}", f"--agent-dir={tmp_path / 'a'}",
               env={"PATH": str(tools), "CLAUDE_ADS_PYTHON": "", "CLAUDE_ADS_OS_RELEASE": str(fixture)})
    assert res.returncode != 0
    assert expected in res.stderr
    assert forbidden not in res.stderr


@UNIX_ONLY
def test_v3_uninstaller_removes_an_untouched_v2_1_1_install(tmp_path):
    v211 = _v2_1_1_source(tmp_path)
    if v211 is None:
        pytest.skip("needs a v2.1.1 tag or CLAUDE_ADS_V2_1_1_PATCH")
    home = tmp_path / "home"
    env = _home_env(home)
    old = _run(v211 / "install.sh", "--source=local", "--no-deps", env=env, cwd=v211)
    assert old.returncode == 0, old.stdout + old.stderr
    un = _run("uninstall.sh", env=env)
    assert un.returncode == 0, un.stdout + un.stderr
    assert "could not be verified" not in un.stderr
    assert [p for p in (home / ".claude").rglob("*") if p.is_file()] == []


@pytest.mark.parametrize("script", ["install.ps1", "uninstall.ps1"])
def test_powershell_owner_check_accepts_elevated_admin_owner_only(script):
    """Files written from an elevated admin session are owned by BUILTIN\\Administrators.

    The owner check must accept that one SID only when the caller is elevated (v2 did,
    via every caller group), and must not fall back to accepting any caller group.
    """
    text = (ROOT / script).read_text(encoding="utf-8")
    start = text.index("function Assert-CurrentUserOwnedFile")
    body = text[start:text.index("\n}\n", start)]
    assert "S-1-5-32-544" in body
    assert "IsInRole" in body
    assert "foreach" not in body, "must not trust every group the caller belongs to"
    assert "re-run this command from an elevated PowerShell" in body, "say how to recover, not only that it failed"
