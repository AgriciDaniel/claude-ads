#!/usr/bin/env python3
"""Cross-platform installer, upgrader, and uninstaller for Paid Ads (Claude Ads).

Requires Python 3.9+ standard library only. Handles post-clone installation,
in-place upgrades, --deps-only managed runtime setup, --no-deps portable skill
installs, and manifest-scoped uninstall across Linux (x86_64, arm64), macOS
(arm64), and Windows (amd64).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence


SUPPORTED_PYTHON_VERSIONS = ("3.13", "3.12", "3.11")
LEGACY_INSTALL_MESSAGE = "Existing Claude Ads files without an ownership manifest detected"
FORBIDDEN_PATH_CHARS = set(";&|$()<>`\n\r\t")
FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
MANIFEST_HASH_KEY = "file_sha256"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
# Generated outputs that a later --no-deps install keeps owning instead of pruning.
_CARRIED_OUTPUT_NAMES = ("managed-runtime-receipt.json",)

TARGETS: dict[str, dict[str, Any]] = {
    "claude": {
        "skill_rel": ".claude/skills",
        "agent_rel": ".claude/agents",
        "allow_pip": True,
        "label": "Claude Code",
    },
    "codex": {
        "skill_rel": ".codex/skills",
        "agent_rel": ".codex/agents",
        "allow_pip": True,
        "label": "OpenAI Codex CLI",
    },
    "cursor": {
        "skill_rel": ".cursor/skills",
        "agent_rel": ".cursor/agents",
        "allow_pip": False,
        "label": "Cursor IDE",
    },
    "windsurf": {
        "skill_rel": ".windsurf/skills",
        "agent_rel": ".windsurf/agents",
        "allow_pip": False,
        "label": "Windsurf IDE",
    },
    "gemini": {
        "skill_rel": ".gemini/skills",
        "agent_rel": ".gemini/agents",
        "allow_pip": False,
        "label": "Gemini CLI",
    },
    "goose": {
        "skill_rel": ".config/goose/skills",
        "agent_rel": ".config/goose/agents",
        "allow_pip": False,
        "label": "Goose CLI",
    },
    "agents": {
        "skill_rel": ".agents/skills",
        "agent_rel": ".agents/agents",
        "allow_pip": False,
        "label": "Agent Skills",
    },
}

_RUNTIME_RESOURCE_RE = re.compile(r"^control-plane/[A-Za-z0-9._/-]+$")
_PYCACHE_SUFFIX_RE_TEMPLATE = r"^{module}\.cpython-3[0-9]+(?:\.opt-[0-9])?\.pyc$"
_PROBE_SNIPPET = (
    "import platform, sys\n"
    "system = platform.system().lower()\n"
    "machine = platform.machine().lower()\n"
    "libc_name, libc_version = platform.libc_ver()\n"
    "if system == 'linux' and not libc_name:\n"
    "    import glob\n"
    "    if 'musl' in (getattr(sys.implementation, '_multiarch', '') or '') or glob.glob('/lib/ld-musl-*'):\n"
    "        libc_name = 'musl'\n"
    "mac_version = platform.mac_ver()[0]\n"
    "def pair(v):\n"
    "    try:\n"
    "        return tuple(int(p) for p in v.split('.')[:2])\n"
    "    except ValueError:\n"
    "        return (0, 0)\n"
    "boundary_ok = (\n"
    "    (system == 'linux' and libc_name == 'glibc' and pair(libc_version) >= (2, 28))\n"
    "    or (system == 'darwin' and pair(mac_version) >= (11, 0))\n"
    "    or (system == 'windows')\n"
    ")\n"
    "print('|'.join((\n"
    "    sys.implementation.name,\n"
    "    f'{sys.version_info.major}.{sys.version_info.minor}',\n"
    "    system,\n"
    "    machine,\n"
    "    libc_name or 'none',\n"
    "    libc_version or mac_version or 'none',\n"
    "    ('supported' if sys.version_info.releaselevel == 'final' else 'prerelease') if boundary_ok else 'unsupported',\n"
    ")))\n"
)


class InstallError(RuntimeError):
    """Raised when a preflight, security, manifest, or runtime check fails."""


@dataclass
class PriorManifest:
    path: Path
    fmt: str
    files: list[Path]
    directories: list[Path]
    recursive_directories: list[Path]
    bytecode_directories: list[Path]
    hashes: dict[str, str] = field(default_factory=dict)


@dataclass
class StalePrune:
    """Prior-owned files that the new payload no longer ships."""

    delete: list[Path] = field(default_factory=list)
    kept_modified: list[Path] = field(default_factory=list)
    kept_unverified: list[Path] = field(default_factory=list)
    carried: list[Path] = field(default_factory=list)
    stale_dirs: list[Path] = field(default_factory=list)


@dataclass
class InstallPlan:
    file_copies: list[tuple[Path, Path]]
    output_files: list[Path]
    directories: list[Path]
    recursive_directories: list[Path]
    bytecode_directories: list[Path]
    sub_skill_count: int
    agent_count: int
    reference_count: int
    template_count: int


def _is_windows() -> bool:
    return os.name == "nt"


def _path_key(path: Path | str) -> str:
    return os.path.normcase(str(path))


def _user_home() -> Path:
    if _is_windows():
        for env_key in ("USERPROFILE", "HOME"):
            val = os.environ.get(env_key, "").strip()
            if val:
                return Path(val)
    home_env = os.environ.get("HOME", "").strip()
    if home_env:
        return Path(home_env)
    return Path.home()


def validate_cli_path(raw: str, label: str) -> Path:
    if not raw or not raw.strip():
        raise InstallError(f"Invalid {label}: path cannot be empty")
    if raw.startswith("-"):
        raise InstallError(f"Invalid {label}: contains leading hyphen")
    if any(ch in FORBIDDEN_PATH_CHARS for ch in raw):
        raise InstallError(f"Invalid {label}: contains forbidden characters or control bytes")
    if not _is_windows() and "\\" in raw:
        raise InstallError(f"Invalid {label}: contains backslash")
    if raw.startswith("//") or raw.startswith("\\\\"):
        raise InstallError(f"Invalid {label}: UNC paths are not allowed")

    # Tilde handling: allow ~ and ~/... (and ~\... on Windows), reject ~user.
    expanded = raw
    if raw.startswith("~"):
        if raw == "~":
            expanded = str(_user_home())
        elif raw.startswith("~/") or (_is_windows() and raw.startswith("~\\")):
            expanded = str(_user_home() / raw[2:])
        else:
            raise InstallError(
                "Unsupported ~user path. Use an absolute path or a path starting with ~/"
            )

    parts = re.split(r"[\\/]", expanded)
    if ".." in parts:
        raise InstallError(f"Invalid {label}: contains forbidden characters or traversal")

    normalized = Path(os.path.abspath(expanded))
    root_anchor = Path(normalized.anchor) if normalized.anchor else Path("/")
    if normalized == root_anchor:
        raise InstallError("Configured install roots cannot be the filesystem root")
    return normalized


def normalize_root(path: Path) -> Path:
    full = Path(os.path.abspath(str(path)))
    root_anchor = Path(full.anchor) if full.anchor else Path("/")
    if full == root_anchor:
        raise InstallError("Configured install roots cannot be the filesystem root")
    return full


def _root_prefix(root: Path) -> str:
    text = str(root)
    sep = os.sep
    return text if text.endswith(sep) else text + sep


def is_strictly_inside(path: Path, root: Path) -> bool:
    p_key = _path_key(path)
    r_prefix = _path_key(_root_prefix(root))
    return p_key.startswith(r_prefix) and p_key != _path_key(root)


def is_inside_roots(path: Path, skill_base: Path, agent_dir: Path) -> bool:
    return is_strictly_inside(path, skill_base) or is_strictly_inside(path, agent_dir)


def containing_root(path: Path, skill_base: Path, agent_dir: Path) -> Path:
    if is_strictly_inside(path, skill_base):
        return skill_base
    if is_strictly_inside(path, agent_dir):
        return agent_dir
    raise InstallError(f"Install destination escapes configured roots: {path}")


def assert_non_overlapping_roots(skill_base: Path, agent_dir: Path) -> None:
    if (
        _path_key(skill_base) == _path_key(agent_dir)
        or is_strictly_inside(skill_base, agent_dir)
        or is_strictly_inside(agent_dir, skill_base)
    ):
        raise InstallError(
            f"Skill and agent install roots must not overlap: {skill_base} ; {agent_dir}"
        )


def is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def path_exists_or_link(path: Path) -> bool:
    try:
        os.lstat(path)
        return True
    except OSError:
        return False


def symlinked_root_real_dir(link: Path) -> Path | None:
    """Return the real directory behind a symlinked install root when it is safe to use.

    Decision (dotfile managers such as GNU Stow or chezmoi symlink ~/.claude/skills):
    a symlinked root is accepted only on POSIX, only when both the link and the
    real directory are owned by the current user, the real directory is not
    world-writable, and it resolves strictly inside the user's real home. That
    is no wider than the OS-level ancestor symlinks (/home -> /var/home) that are
    already accepted, and every manifest path is recorded against the resolved
    directory, so retargeting the link later makes the manifest fail validation
    instead of redirecting deletions. Anything else (another user's directory,
    a shared or world-writable location, Windows reparse points) stays refused.
    """
    if _is_windows():
        return None
    try:
        link_st = os.lstat(link)
        target = link.resolve(strict=True)
        target_st = os.stat(target)
        home = _user_home().resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    uid = os.getuid()
    if not stat.S_ISDIR(target_st.st_mode):
        return None
    if link_st.st_uid != uid or target_st.st_uid != uid or target_st.st_mode & 0o002:
        return None
    if not is_strictly_inside(target, home):
        return None
    return normalize_root(target)


def _symlinked_root_message(full: Path, context: str, flag: str) -> str:
    try:
        target: Path | None = full.resolve(strict=True)
    except (OSError, RuntimeError):
        target = None
    if _is_windows():
        flag = "-SkillDir" if flag == "--skill-dir" else "-AgentDir"
    if target is None:
        return (
            f"Refusing symlinked {context} directory {full}: it points to a missing location. "
            "Remove the broken link or create its target, then re-run."
        )
    return (
        f"Refusing symlinked {context} directory {full} -> {target}. "
        "A symlinked install root is accepted only when it points to a directory you own "
        "inside your home folder. To use the real directory, re-run with "
        f"{flag}={target} (pass the same value to the uninstaller later), "
        "or replace the symlink with a regular directory."
    )


def resolve_safe_install_root(
    root: Path,
    *,
    context: str = "install",
    must_exist: bool = False,
    flag: str = "--skill-dir",
) -> Path:
    """Resolve an install root once; a symlinked leaf is accepted only via the trusted rule."""
    full = normalize_root(root)
    if path_exists_or_link(full):
        if is_reparse_or_symlink(full):
            real_dir = symlinked_root_real_dir(full)
            if real_dir is None:
                raise InstallError(_symlinked_root_message(full, context, flag))
            return real_dir
        if not full.is_dir():
            raise InstallError(f"Configured {context} root is not a directory: {full}")
        return normalize_root(full.resolve(strict=True))
    if must_exist:
        raise InstallError(f"Skill root not found: {full}")

    missing_parts: list[str] = []
    probe = full
    while not path_exists_or_link(probe):
        missing_parts.append(probe.name)
        parent = probe.parent
        if parent == probe:
            break
        probe = parent

    try:
        resolved_ancestor = probe.resolve(strict=True)
    except OSError as exc:
        raise InstallError(f"Install path parent is not a directory: {probe}") from exc
    if not resolved_ancestor.is_dir():
        raise InstallError(f"Install path parent is not a directory: {probe}")

    rebuilt = resolved_ancestor
    for segment in reversed(missing_parts):
        rebuilt = rebuilt / segment
        if path_exists_or_link(rebuilt) and is_reparse_or_symlink(rebuilt):
            raise InstallError(
                f"Refusing symlinked {context} directory or file (reparse-point): {rebuilt}"
            )
    return normalize_root(rebuilt)


def assert_no_symlink_chain(
    path: Path,
    *,
    stop_at: Path | None = None,
    context: str = "install",
) -> None:
    full = Path(os.path.abspath(str(path)))
    stop_key = _path_key(os.path.abspath(str(stop_at))) if stop_at is not None else None
    current = full
    while True:
        if path_exists_or_link(current):
            if is_reparse_or_symlink(current):
                raise InstallError(
                    f"Refusing symlinked {context} directory or file (reparse-point): {current}"
                )
            if _path_key(current) != _path_key(full) and not current.is_dir():
                raise InstallError(f"Install path parent is not a directory: {current}")
        if stop_key is not None and _path_key(current) == stop_key:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent


def allowed_bytecode_roots(skill_dir: Path) -> set[str]:
    scripts_dir = skill_dir / "scripts"
    return {
        _path_key(scripts_dir / "__pycache__"),
        _path_key(scripts_dir / "claude_ads_core" / "__pycache__"),
        _path_key(scripts_dir / "claude_ads_core" / "adapters" / "__pycache__"),
    }


def assert_managed_venv_path(tree: Path, *, skill_dir: Path) -> None:
    """Recursive deletion authority is exactly <skill_dir>/.venv, never anything a manifest names.

    Every installer release (v2.0.0 onward, Bash and PowerShell) only ever
    recorded that one recursive entry, so a manifest listing any other tree is
    corrupt or tampered and must not widen what rmtree can reach.
    """
    expected = skill_dir / ".venv"
    if _path_key(Path(os.path.abspath(str(tree)))) != _path_key(expected):
        raise InstallError(
            f"Refusing recursive ownership entry outside the managed environment {expected}: {tree}"
        )
    if path_exists_or_link(tree):
        if is_reparse_or_symlink(tree):
            raise InstallError(f"Refusing symlinked managed environment: {tree}")
        try:
            real = tree.resolve(strict=True)
            real_skill_dir = skill_dir.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise InstallError(f"Cannot resolve managed environment {tree}: {exc}") from exc
        if _path_key(real) != _path_key(real_skill_dir / ".venv"):
            raise InstallError(
                f"Refusing managed environment that resolves elsewhere: {tree} -> {real}"
            )


def assert_safe_recursive_tree(
    tree: Path,
    *,
    skill_dir: Path,
    skill_base: Path,
    agent_dir: Path,
    context: str = "install",
) -> None:
    assert_managed_venv_path(tree, skill_dir=skill_dir)
    root = containing_root(tree, skill_base, agent_dir)
    assert_no_symlink_chain(tree, stop_at=root, context=context)
    if not path_exists_or_link(tree):
        return
    if not tree.is_dir() or is_reparse_or_symlink(tree):
        raise InstallError(f"Recursive ownership entry is not a directory: {tree}")

    is_venv = True
    allowed_posix_bin_names = {
        "python",
        "python3",
        "python3.11",
        "python3.12",
        "python3.13",
    }

    stack: list[Path] = [tree]
    while stack:
        directory = stack.pop()
        assert_no_symlink_chain(directory, stop_at=root, context=context)
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            raise InstallError(f"Cannot inspect recursive directory {directory}: {exc}") from exc
        for entry in entries:
            child = Path(entry.path)
            if is_reparse_or_symlink(child):
                if _is_windows() or not is_venv:
                    raise InstallError(
                        f"Refusing reparse point inside managed recursive directory: {child}"
                    )
                rel = child.relative_to(tree).as_posix()
                if rel == "lib64":
                    try:
                        link_target = os.readlink(child)
                    except OSError as exc:
                        raise InstallError(f"Unsafe symlink inside venv: {child}") from exc
                    lib_dir = tree / "lib"
                    if link_target != "lib" or not lib_dir.is_dir() or is_reparse_or_symlink(lib_dir):
                        raise InstallError(f"Unsafe lib64 symlink inside venv: {child}")
                elif rel.startswith("bin/") and child.name in allowed_posix_bin_names:
                    try:
                        link_target = os.readlink(child)
                    except OSError as exc:
                        raise InstallError(f"Unsafe interpreter symlink inside venv: {child}") from exc
                    if not (child.is_file() and os.access(child, os.X_OK)):
                        raise InstallError(f"Broken or non-executable venv interpreter: {child}")
                    if link_target not in allowed_posix_bin_names and not link_target.startswith("/"):
                        raise InstallError(f"Unsafe interpreter symlink target inside venv: {child}")
                else:
                    raise InstallError(f"Refusing unexpected symlink inside venv: {child}")
            elif child.is_dir():
                stack.append(child)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_digests(path: Path) -> set[str]:
    """Raw SHA-256 plus the LF-normalized digest (a Windows checkout may carry CRLF)."""
    data = path.read_bytes()
    digests = {hashlib.sha256(data).hexdigest()}
    if b"\r\n" in data:
        digests.add(hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest())
    return digests


_LEGACY_V2_CACHE: dict[str, frozenset[str]] | None = None


def legacy_v2_hashes() -> dict[str, frozenset[str]]:
    """Map 'skills/<rel>' or 'agents/<name>' to every SHA-256 a v2.x release shipped there."""
    global _LEGACY_V2_CACHE
    if _LEGACY_V2_CACHE is None:
        table: dict[str, set[str]] = {}
        for line in _LEGACY_V2_SHA256SUMS.strip().splitlines():
            digest, rel = line.split("  ", 1)
            table.setdefault(rel, set()).add(digest)
        _LEGACY_V2_CACHE = {rel: frozenset(d) for rel, d in table.items()}
    return _LEGACY_V2_CACHE


def _legacy_relative_key(path: Path, skill_base: Path, agent_dir: Path) -> str | None:
    if is_strictly_inside(path, skill_base):
        return "skills/" + path.relative_to(skill_base).as_posix()
    if is_strictly_inside(path, agent_dir):
        return "agents/" + path.relative_to(agent_dir).as_posix()
    return None


def _expected_digests(
    path: Path,
    prior: PriorManifest,
    *,
    skill_base: Path,
    agent_dir: Path,
    allow_legacy: bool,
) -> tuple[set[str], bool]:
    """Return (digests the installer wrote at this path, digests_are_exact)."""
    recorded = prior.hashes.get(_path_key(path))
    if recorded:
        return {recorded}, True
    if allow_legacy:
        rel = _legacy_relative_key(path, skill_base, agent_dir)
        if rel is not None:
            return set(legacy_v2_hashes().get(rel, ())), False
    return set(), False


def classify_owned_file(
    path: Path,
    manifest: PriorManifest,
    *,
    skill_base: Path,
    agent_dir: Path,
) -> str:
    """Return 'pristine', 'modified', or 'unverified' for an existing owned regular file.

    Deletion authority comes from content, not from the manifest listing alone:
    a manifest entry proves nothing by itself (anyone who can write the manifest
    can append paths), so a file is pristine only when its bytes match the hash
    recorded at install time or, for entries without one, a digest shipped at
    that exact relative path by a v2.x release.
    """
    expected, exact = _expected_digests(
        path, manifest, skill_base=skill_base, agent_dir=agent_dir, allow_legacy=True
    )
    if not expected:
        return "unverified"
    try:
        actual = {_sha256_file(path)} if exact else _file_digests(path)
    except OSError:
        return "unverified"
    if actual & expected:
        return "pristine"
    return "modified"


def plan_stale_prune(
    prior: PriorManifest | None,
    *,
    new_file_keys: set[str],
    new_dir_keys: set[str],
    skill_dir: Path,
    skill_base: Path,
    agent_dir: Path,
) -> StalePrune:
    """Classify prior-owned files the new payload dropped. Never mutates.

    A file is deleted only when its current bytes match what an installer wrote
    there (the hash recorded in a v3 manifest, or a v2.x release digest for
    manifests that predate recorded hashes). Edited files are disowned and
    reported, so neither this upgrade nor a later uninstall deletes them.
    """
    result = StalePrune()
    if prior is None:
        return result
    carried_keys = {_path_key(skill_dir / name) for name in _CARRIED_OUTPUT_NAMES}
    for path in prior.files:
        key = _path_key(path)
        if key in new_file_keys:
            continue
        if key in carried_keys:
            result.carried.append(path)
            continue
        if not path_exists_or_link(path):
            continue
        if is_reparse_or_symlink(path) or not path.is_file():
            result.kept_modified.append(path)
            continue
        expected, exact = _expected_digests(
            path, prior, skill_base=skill_base, agent_dir=agent_dir, allow_legacy=True
        )
        if not expected:
            result.kept_unverified.append(path)
            continue
        try:
            actual = {_sha256_file(path)} if exact else _file_digests(path)
        except OSError:
            result.kept_unverified.append(path)
            continue
        if actual & expected:
            result.delete.append(path)
        else:
            result.kept_modified.append(path)
    result.stale_dirs = sorted(
        (d for d in prior.directories if _path_key(d) not in new_dir_keys),
        key=lambda d: len(str(d)),
        reverse=True,
    )
    return result


def apply_stale_prune(
    prune: StalePrune,
    prior: PriorManifest,
    *,
    skill_base: Path,
    agent_dir: Path,
) -> list[Path]:
    """Delete verified stale files and now-empty stale directories; return kept directories."""
    bytecode_keys = {_path_key(b) for b in prior.bytecode_directories}
    for path in prune.delete:
        root = containing_root(path, skill_base, agent_dir)
        assert_no_symlink_chain(path, stop_at=root, context="install")
        if is_reparse_or_symlink(path) or not path.is_file():
            raise InstallError(f"Stale owned file changed type before pruning: {path}")
        path.unlink()
        pycache = path.parent / "__pycache__"
        if path.suffix == ".py" and _path_key(pycache) in bytecode_keys and pycache.is_dir() \
                and not is_reparse_or_symlink(pycache):
            pattern = re.compile(_PYCACHE_SUFFIX_RE_TEMPLATE.format(module=re.escape(path.stem)))
            for child in list(pycache.iterdir()):
                if not is_reparse_or_symlink(child) and child.is_file() and pattern.fullmatch(child.name):
                    child.unlink()
    kept_dirs: list[Path] = []
    for directory in prune.stale_dirs:
        root = containing_root(directory, skill_base, agent_dir)
        assert_no_symlink_chain(directory, stop_at=root, context="install")
        if not path_exists_or_link(directory):
            continue
        if is_reparse_or_symlink(directory) or not directory.is_dir():
            raise InstallError(f"Stale owned directory changed type before pruning: {directory}")
        try:
            if not any(directory.iterdir()):
                directory.rmdir()
                continue
        except OSError:
            pass
        kept_dirs.append(directory)
    return kept_dirs


def backup_if_edited(
    dest: Path,
    src: Path,
    prior: PriorManifest | None,
    *,
    skill_base: Path,
    agent_dir: Path,
    stamp: str,
) -> Path | None:
    """Move an edited copy of a still-shipped file aside before it is replaced.

    No backup when the file already holds the new bytes (a rerun) or matches what
    an installer wrote (recorded hash or v2.x digest). Otherwise the user's copy
    is renamed to <name>.user-<UTC stamp>.bak beside it. The backup is the
    user's file: it is not listed in the manifest, so uninstall never deletes it,
    and the .bak suffix keeps hosts from loading it as a skill or agent.
    """
    if is_reparse_or_symlink(dest) or not dest.is_file():
        return None
    if _sha256_file(dest) == _sha256_file(src):
        return None
    if prior is not None and classify_owned_file(
        dest, prior, skill_base=skill_base, agent_dir=agent_dir
    ) == "pristine":
        return None
    backup = dest.with_name(f"{dest.name}.user-{stamp}.bak")
    counter = 1
    while path_exists_or_link(backup):
        backup = dest.with_name(f"{dest.name}.user-{stamp}-{counter}.bak")
        counter += 1
    os.rename(dest, backup)
    return backup


def report_saved_edits(saved: Sequence[Path]) -> None:
    if not saved:
        return
    print(
        "You had edited these files. The new version was installed and your copy was saved "
        "next to it (the installer will not touch these copies):",
        file=sys.stderr,
    )
    for path in saved:
        print(f"    {path}", file=sys.stderr)


def report_stale_prune(prune: StalePrune, *, dry_run: bool = False) -> None:
    verb = "Would remove" if dry_run else "Removed"
    if prune.delete:
        print(f"{verb} {len(prune.delete)} unmodified file(s) from the previous version that this version no longer ships.")
    if prune.kept_modified:
        print(
            "Kept these files from the previous version because they were modified after install. "
            "They are no longer managed by the installer; delete them yourself if you do not need them:",
            file=sys.stderr,
        )
        for path in prune.kept_modified:
            print(f"    {path}", file=sys.stderr)
    if prune.kept_unverified:
        print(
            "Kept these files from the previous version because their installed content cannot be "
            "verified. They are no longer managed by the installer; delete them yourself if you do "
            "not need them:",
            file=sys.stderr,
        )
        for path in prune.kept_unverified:
            print(f"    {path}", file=sys.stderr)


def _add_windows_python_digests(
    py_home: Path,
    nt_dir: Path,
    py_digests: set[str],
    pyw_digests: set[str],
) -> None:
    for path, target_set in (
        (py_home / "python.exe", py_digests),
        (nt_dir / "venvlauncher.exe", py_digests),
        # Python 3.11 and 3.12 ship the same stdlib launchers as python.exe/pythonw.exe
        (nt_dir / "python.exe", py_digests),
        (py_home / "pythonw.exe", pyw_digests),
        (nt_dir / "venvwlauncher.exe", pyw_digests),
        (nt_dir / "pythonw.exe", pyw_digests),
    ):
        if path_exists_or_link(path) and not is_reparse_or_symlink(path) and path.is_file():
            try:
                target_set.add(_sha256_file(path))
            except OSError:
                pass


_INTERPRETER_PROBE_CODE = (
    "import json, pathlib, sys, venv; "
    "print(json.dumps({"
    "'base': str(pathlib.Path(sys._base_executable).resolve(strict=True)), "
    "'nt_dir': str(pathlib.Path(venv.__file__).resolve().parent / 'scripts' / 'nt'), "
    "'impl': sys.implementation.name, "
    "'ver': [sys.version_info.major, sys.version_info.minor]"
    "}))"
)


def _probe_host_interpreter(
    cmd: Sequence[str],
    *,
    require_supported_cpython: bool = False,
) -> tuple[Path, Path] | None:
    proc = subprocess.run(
        [*cmd, "-I", "-S", "-c", _INTERPRETER_PROBE_CODE],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        probe_info = json.loads(proc.stdout.strip().splitlines()[-1])
        base_exe = Path(probe_info["base"])
        nt_dir = Path(probe_info["nt_dir"])
    except (ValueError, KeyError, TypeError):
        return None
    if require_supported_cpython:
        impl = probe_info.get("impl")
        ver = probe_info.get("ver")
        if impl != "cpython" or not isinstance(ver, list) or len(ver) < 2:
            return None
        try:
            ver_tuple = (int(ver[0]), int(ver[1]))
        except (TypeError, ValueError):
            return None
        if ver_tuple < (3, 11) or ver_tuple > (3, 13):
            return None
    return base_exe, nt_dir


def _is_safe_host_candidate(candidate_path: Path, venv_resolved: Path) -> bool:
    try:
        resolved = candidate_path.resolve(strict=True)
    except OSError:
        return False
    if not resolved.is_file():
        return False
    if _path_key(resolved) == _path_key(venv_resolved) or is_strictly_inside(
        resolved, venv_resolved
    ):
        return False
    if not _is_windows():
        try:
            st = resolved.stat()
            parent_st = resolved.parent.stat()
        except OSError:
            return False
        if (st.st_mode & 0o002) or (parent_st.st_mode & 0o002):
            return False
    return True


def _discover_additional_host_interpreters(
    selected_base: Path,
    venv_resolved: Path,
) -> list[tuple[Path, Path]]:
    """Independently discover other installed host CPython 3.11-3.13 interpreters.

    Never reads .venv/pyvenv.cfg (which lives inside the untrusted directory
    being verified) so a forged pyvenv.cfg cannot self-authorize a binary.
    """
    seen_bases: set[str] = {_path_key(selected_base)}
    discovered: list[tuple[Path, Path]] = []

    commands: list[list[str]] = []
    if _is_windows():
        py_launcher = shutil.which("py")
        if py_launcher and _is_safe_host_candidate(Path(py_launcher), venv_resolved):
            for ver in SUPPORTED_PYTHON_VERSIONS:
                commands.append([py_launcher, f"-{ver}"])
        for name in ("python3.13", "python3.12", "python3.11", "python3", "python"):
            found = shutil.which(name)
            if found and _is_safe_host_candidate(Path(found), venv_resolved):
                commands.append([found])
    else:
        for name in ("python3.13", "python3.12", "python3.11", "python3"):
            found = shutil.which(name)
            if found and _is_safe_host_candidate(Path(found), venv_resolved):
                commands.append([found])

    seen_cmds: set[tuple[str, ...]] = set()
    for cmd in commands:
        key = tuple(cmd)
        if key in seen_cmds:
            continue
        seen_cmds.add(key)
        probed = _probe_host_interpreter(cmd, require_supported_cpython=True)
        if probed is None:
            continue
        base_exe, nt_dir = probed
        if not _is_safe_host_candidate(base_exe, venv_resolved):
            continue
        base_key = _path_key(base_exe)
        if base_key in seen_bases:
            continue
        seen_bases.add(base_key)
        discovered.append((base_exe, nt_dir))
    return discovered


def assert_managed_interpreter_binding(venv_dir: Path, host_python: str) -> None:
    selected = _probe_host_interpreter([host_python], require_supported_cpython=False)
    if selected is None:
        raise InstallError(
            "Cannot verify the selected host Python executable for managed interpreter check"
        )
    base_exe, nt_dir = selected
    try:
        expected_digest = _sha256_file(base_exe)
    except OSError as exc:
        raise InstallError(f"Cannot hash host Python executable: {exc}") from exc

    try:
        venv_resolved = venv_dir.resolve(strict=True)
    except OSError:
        venv_resolved = normalize_root(venv_dir)

    additional_hosts = _discover_additional_host_interpreters(base_exe, venv_resolved)

    if _is_windows():
        allowed_py_digests: set[str] = {expected_digest}
        allowed_pyw_digests: set[str] = set()
        _add_windows_python_digests(base_exe.parent, nt_dir, allowed_py_digests, allowed_pyw_digests)
        for extra_base, extra_nt in additional_hosts:
            _add_windows_python_digests(
                extra_base.parent, extra_nt, allowed_py_digests, allowed_pyw_digests
            )

        candidates = sorted((venv_dir / "Scripts").glob("python*.exe"))
        if not candidates:
            raise InstallError("Existing managed interpreter is missing inside .venv")

        for candidate in candidates:
            try:
                if is_reparse_or_symlink(candidate) or not candidate.is_file():
                    raise InstallError(
                        "Existing managed interpreter does not match the selected host Python"
                    )
                digest = _sha256_file(candidate)
            except OSError as exc:
                raise InstallError(f"Cannot verify existing managed interpreter: {exc}") from exc
            allowed = (
                allowed_pyw_digests
                if candidate.name.lower().startswith("pythonw")
                else allowed_py_digests
            )
            if digest not in allowed:
                raise InstallError(
                    "Existing managed interpreter does not match the selected host Python"
                )
        return

    trusted_prior_bases: set[str] = {_path_key(extra_base) for extra_base, _ in additional_hosts}
    candidates = sorted((venv_dir / "bin").glob("python*"))
    if not candidates:
        raise InstallError("Existing managed interpreter is missing inside .venv")

    for candidate in candidates:
        try:
            if not candidate.is_file():
                raise InstallError(
                    "Existing managed interpreter does not match the selected host Python"
                )
            if _sha256_file(candidate) == expected_digest:
                continue
            if candidate.is_symlink():
                resolved = candidate.resolve(strict=True)
                if _path_key(resolved) in trusted_prior_bases:
                    continue
            raise InstallError(
                "Existing managed interpreter does not match the selected host Python"
            )
        except OSError as exc:
            raise InstallError(f"Cannot verify existing managed interpreter: {exc}") from exc


def manifest_candidates(skill_base: Path, target: str) -> list[tuple[Path, str]]:
    return [
        (skill_base / f".paid-ads-{target}.manifest.json", "json-v2"),
        (skill_base / f".claude-ads-{target}.manifest", "tsv-v1"),
        (skill_base / f".claude-ads-{target}.manifest.json", "json-v1"),
    ]


def discover_prior_manifest(skill_base: Path, target: str) -> tuple[Path, str] | None:
    found: list[tuple[Path, str]] = []
    for path, fmt in manifest_candidates(skill_base, target):
        if path_exists_or_link(path):
            found.append((path, fmt))
    if not found:
        return None
    if len(found) > 1:
        names = ", ".join(str(p) for p, _ in found)
        raise InstallError(
            f"Multiple conflicting ownership manifests detected: {names}. "
            "Uninstall or resolve before proceeding."
        )
    return found[0]


# Agents v3 ships. A test keeps this equal to plugins/paid-ads/agents/*.md.
V3_AGENT_NAMES = ("audit-cross-platform.md", "audit-platform.md")
_SKILL_DIR_NAME_RE = re.compile(r"^ads(-[a-z0-9][a-z0-9-]*)?$")
# Agent names shipped by the distribution being installed (trusted source tree).
_SOURCE_AGENT_NAMES: set[str] = set()


def allowed_agent_names() -> set[str]:
    legacy = {rel.split("/", 1)[1] for rel in legacy_v2_hashes() if rel.startswith("agents/")}
    return set(V3_AGENT_NAMES) | legacy | _SOURCE_AGENT_NAMES


def assert_in_paid_ads_namespace(path: Path, *, kind: str, skill_base: Path, agent_dir: Path) -> None:
    """A manifest may only claim the ads/ and ads-*/ skill trees and known agent files.

    Even with a correct hash, an entry such as skills/other-skill/SKILL.md or
    agents/mine.md names somebody else's file, so the whole manifest is refused.
    """
    if is_strictly_inside(path, skill_base):
        first = path.relative_to(skill_base).parts[0]
        if _SKILL_DIR_NAME_RE.fullmatch(first):
            return
    elif is_strictly_inside(path, agent_dir):
        rel = path.relative_to(agent_dir).parts
        if kind == "file" and len(rel) == 1 and rel[0] in allowed_agent_names():
            return
    raise InstallError(
        f"Refusing ownership-manifest entry outside the Paid Ads skill and agent namespace: {path}"
    )


LOCK_NAME = ".paid-ads.lock"
_STALE_LOCK_SECONDS_WINDOWS = 2 * 60 * 60


def _pid_alive(pid: int) -> bool:
    if _is_windows():
        return True  # os.kill would terminate the process on Windows; age decides instead
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


class InstallLock:
    """Exclusive O_CREAT|O_EXCL lock file in the skill base, removed on exit.

    A lock left by a process that died (SIGKILL, power loss) is detected by its
    PID on the same host and taken over; anything else is reported, never broken.
    """

    def __init__(self, skill_base: Path) -> None:
        self.skill_base = skill_base
        self.path = skill_base / LOCK_NAME
        self.created_base = False
        self.held = False

    def _try_create(self) -> bool:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(str(self.path), flags, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"pid": os.getpid(), "host": platform.node(),
                       "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, handle)
        return True

    def _is_stale(self) -> tuple[bool, str]:
        try:
            if is_reparse_or_symlink(self.path):
                return False, "the lock path is a symlink"
            data = json.loads(self.path.read_text(encoding="utf-8"))
            pid = int(data["pid"])
            host = str(data.get("host", ""))
            started = str(data.get("started", "unknown"))
        except (OSError, ValueError, KeyError, TypeError):
            age = time.time() - self.path.stat().st_mtime if self.path.exists() else 0
            return age > 60, "unreadable lock file"
        detail = f"pid {pid} on {host or 'unknown host'}, started {started}"
        if host and host != platform.node():
            return False, detail
        if _is_windows():
            age = time.time() - self.path.stat().st_mtime
            return age > _STALE_LOCK_SECONDS_WINDOWS, detail
        return not _pid_alive(pid), detail

    def __enter__(self) -> "InstallLock":
        if not path_exists_or_link(self.skill_base):
            self.skill_base.mkdir(parents=True, exist_ok=True)
            self.created_base = True
        for _attempt in range(2):
            if self._try_create():
                self.held = True
                return self
            stale, detail = self._is_stale()
            if not stale:
                raise InstallError(
                    f"Another Paid Ads install or uninstall is running ({detail}). Wait for it to "
                    f"finish and re-run. If no installer is running, delete {self.path} and re-run."
                )
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
        raise InstallError(f"Could not acquire the installer lock {self.path}; re-run.")

    def __exit__(self, *exc: object) -> None:
        if self.held:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
        if self.created_base:
            try:
                self.skill_base.rmdir()
            except OSError:
                pass


def _validate_manifest_entry_path(
    raw: Any,
    *,
    kind: str,
    skill_base: Path,
    agent_dir: Path,
    skill_dir: Path,
    seen_keys: set[str],
    context: str,
) -> Path:
    if not isinstance(raw, str) or not raw:
        raise InstallError("Invalid empty ownership-manifest path")
    if any(ch in ("\n", "\r", "\t") for ch in raw):
        raise InstallError(f"Unsafe ownership-manifest path: {raw}")
    if raw.endswith("/") or (_is_windows() and raw.endswith("\\")):
        raise InstallError(f"Non-canonical ownership-manifest path: {raw}")
    parts = re.split(r"[\\/]", raw)
    if ".." in parts or "." in parts:
        raise InstallError(f"Unsafe ownership-manifest path: {raw}")

    candidate = Path(raw)
    if not candidate.is_absolute():
        raise InstallError(f"Non-canonical ownership-manifest path: {raw}")
    canonical = Path(os.path.abspath(raw))
    if _path_key(canonical) != _path_key(raw):
        raise InstallError(f"Non-canonical ownership-manifest path: {raw}")
    if not is_inside_roots(canonical, skill_base, agent_dir):
        raise InstallError(f"Unsafe ownership-manifest path: {raw}")
    assert_in_paid_ads_namespace(canonical, kind=kind, skill_base=skill_base, agent_dir=agent_dir)

    if kind == "bytecode":
        if _path_key(canonical) not in allowed_bytecode_roots(skill_dir):
            raise InstallError(f"Unsafe bytecode ownership root: {raw}")
    if kind == "recursive":
        assert_managed_venv_path(canonical, skill_dir=skill_dir)

    key = _path_key(canonical)
    if key in seen_keys:
        raise InstallError(f"Duplicate ownership-manifest path: {raw}")
    seen_keys.add(key)

    root = containing_root(canonical, skill_base, agent_dir)
    assert_no_symlink_chain(canonical, stop_at=root, context=context)

    if path_exists_or_link(canonical):
        if kind == "file" and canonical.is_dir():
            raise InstallError(f"Owned file entry is a directory: {canonical}")
        if kind != "file" and not canonical.is_dir():
            raise InstallError(f"Owned directory entry is not a directory: {canonical}")
    return canonical


def read_and_validate_manifest(
    manifest_path: Path,
    fmt: str,
    *,
    target: str,
    skill_base: Path,
    agent_dir: Path,
    skill_dir: Path,
    context: str = "install",
) -> PriorManifest:
    if not path_exists_or_link(manifest_path) or is_reparse_or_symlink(manifest_path) or not manifest_path.is_file():
        raise InstallError(f"Ownership manifest not found or unsafe: {manifest_path}")
    if not _is_windows():
        try:
            st = manifest_path.lstat()
        except OSError as exc:
            raise InstallError(f"Ownership manifest not found or unsafe: {manifest_path}") from exc
        if st.st_uid != os.getuid():
            raise InstallError(
                f"Ownership manifest is not owned by the current user: {manifest_path}"
            )
    assert_no_symlink_chain(manifest_path, stop_at=skill_base, context=context)

    raw_files: list[Any] = []
    raw_dirs: list[Any] = []
    raw_recursive: list[Any] = []
    raw_bytecode: list[Any] = []
    raw_hashes: Any = {}

    if fmt == "tsv-v1":
        try:
            text = manifest_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise InstallError(f"Cannot read ownership manifest: {exc}") from exc
        version_count = 0
        target_count = 0
        for idx, line in enumerate(text.splitlines(), start=1):
            fields = line.split("\t")
            if len(fields) != 2:
                raise InstallError(f"Invalid ownership-manifest record shape: {manifest_path}")
            kind, value = fields
            if kind == "V":
                if idx != 1 or value != "1":
                    raise InstallError("Invalid ownership-manifest version/header")
                version_count += 1
            elif kind == "T":
                if idx != 2 or value != target:
                    raise InstallError("Ownership-manifest target/header mismatch")
                target_count += 1
            elif kind in ("F", "D", "R", "B"):
                if idx <= 2:
                    raise InstallError("Ownership records must follow manifest headers")
                if kind == "F":
                    raw_files.append(value)
                elif kind == "D":
                    raw_dirs.append(value)
                elif kind == "R":
                    raw_recursive.append(value)
                else:
                    raw_bytecode.append(value)
            else:
                raise InstallError(f"Unknown ownership-manifest record: {kind}")
        if version_count != 1 or target_count != 1:
            raise InstallError("Ownership manifest must contain exactly one V and one T record")
    else:
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise InstallError(f"Invalid ownership manifest: {manifest_path}") from exc
        if not isinstance(data, dict):
            raise InstallError(f"Invalid or mismatched ownership manifest: {manifest_path}")
        expected_version = 2 if fmt == "json-v2" else 1
        base_keys = {"version", "target", "files", "directories", "recursive_directories"}
        full_keys = base_keys | {"bytecode_directories"}
        keys = set(data.keys())
        if fmt == "json-v2":
            valid_shape = keys in (full_keys, full_keys | {MANIFEST_HASH_KEY})
        else:
            valid_shape = keys in (base_keys, full_keys)
        version_val = data.get("version")
        target_val = data.get("target")
        if (
            not valid_shape
            or type(version_val) is not int
            or version_val != expected_version
            or not isinstance(target_val, str)
            or target_val != target
        ):
            raise InstallError(f"Invalid or mismatched ownership manifest: {manifest_path}")
        for prop in ("files", "directories", "recursive_directories"):
            if not isinstance(data[prop], list):
                raise InstallError(f"Ownership manifest property must be an array: {prop}")
        if "bytecode_directories" in data and not isinstance(data["bytecode_directories"], list):
            raise InstallError("Ownership manifest property must be an array: bytecode_directories")
        raw_files = data["files"]
        raw_dirs = data["directories"]
        raw_recursive = data["recursive_directories"]
        raw_bytecode = data.get("bytecode_directories", [])
        raw_hashes = data.get(MANIFEST_HASH_KEY, {})
        if not isinstance(raw_hashes, dict):
            raise InstallError(f"Ownership manifest property must be an object: {MANIFEST_HASH_KEY}")

    seen: set[str] = set()
    files = [
        _validate_manifest_entry_path(
            item, kind="file", skill_base=skill_base, agent_dir=agent_dir,
            skill_dir=skill_dir, seen_keys=seen, context=context
        )
        for item in raw_files
    ]
    directories = [
        _validate_manifest_entry_path(
            item, kind="directory", skill_base=skill_base, agent_dir=agent_dir,
            skill_dir=skill_dir, seen_keys=seen, context=context
        )
        for item in raw_dirs
    ]
    recursive_directories = [
        _validate_manifest_entry_path(
            item, kind="recursive", skill_base=skill_base, agent_dir=agent_dir,
            skill_dir=skill_dir, seen_keys=seen, context=context
        )
        for item in raw_recursive
    ]
    bytecode_directories = [
        _validate_manifest_entry_path(
            item, kind="bytecode", skill_base=skill_base, agent_dir=agent_dir,
            skill_dir=skill_dir, seen_keys=seen, context=context
        )
        for item in raw_bytecode
    ]

    for rec in recursive_directories:
        assert_safe_recursive_tree(
            rec, skill_dir=skill_dir, skill_base=skill_base, agent_dir=agent_dir, context=context
        )

    for bdir in bytecode_directories:
        parent_key = _path_key(bdir.parent)
        has_py = any(
            _path_key(f.parent) == parent_key and f.suffix == ".py"
            for f in files
        )
        if not has_py:
            raise InstallError(f"Bytecode ownership root has no owned Python modules: {bdir}")

    file_keys = {_path_key(f) for f in files}
    hashes: dict[str, str] = {}
    for raw_path, digest in raw_hashes.items():
        if not isinstance(raw_path, str) or not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise InstallError(f"Invalid ownership-manifest hash entry: {raw_path!r}")
        key = _path_key(raw_path)
        if key not in file_keys:
            raise InstallError(f"Ownership-manifest hash names an unowned file: {raw_path}")
        hashes[key] = digest

    return PriorManifest(
        path=manifest_path,
        fmt=fmt,
        files=files,
        directories=directories,
        recursive_directories=recursive_directories,
        bytecode_directories=bytecode_directories,
        hashes=hashes,
    )


def write_manifest_v2(
    manifest_path: Path,
    *,
    target: str,
    files: Sequence[Path],
    directories: Sequence[Path],
    recursive_directories: Sequence[Path],
    bytecode_directories: Sequence[Path],
    hashes: dict[str, str] | None = None,
) -> None:
    def _dedupe(paths: Sequence[Path]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for p in paths:
            k = _path_key(p)
            if k not in seen:
                seen.add(k)
                out.append(str(p))
        return out

    payload = {
        "version": 2,
        "target": target,
        "files": _dedupe(files),
        "directories": _dedupe(directories),
        "recursive_directories": _dedupe(recursive_directories),
        "bytecode_directories": _dedupe(bytecode_directories),
    }
    file_list = payload["files"]
    recorded = hashes or {}
    payload[MANIFEST_HASH_KEY] = {
        path: recorded[_path_key(path)] for path in file_list if _path_key(path) in recorded
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".paid-ads-manifest.", dir=str(manifest_path.parent))
    tmp_path = Path(tmp_name)
    try:
        if not _is_windows():
            os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_path, manifest_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def resolve_plugin_root(source_dir: Path) -> tuple[Path, Path]:
    resolved = source_dir.resolve()
    v3_plugin = resolved / "plugins" / "paid-ads"
    if (v3_plugin / "skills" / "ads" / "SKILL.md").is_file():
        return resolved, v3_plugin
    if (resolved / "skills" / "ads" / "SKILL.md").is_file():
        return resolved, resolved
    if (resolved / "ads" / "SKILL.md").is_file():
        return resolved, resolved
    raise InstallError(f"Local source is not a Paid Ads distribution: {source_dir}")


def _assert_safe_source(path: Path, plugin_root: Path, *, expect_dir: bool = False) -> None:
    if not path_exists_or_link(path) or is_reparse_or_symlink(path):
        raise InstallError(f"Missing or symlinked install source: {path}")
    assert_no_symlink_chain(path, stop_at=plugin_root, context="source")
    if expect_dir and not path.is_dir():
        raise InstallError(f"Missing or invalid install source directory: {path}")
    if not expect_dir and not path.is_file():
        raise InstallError(f"Missing or invalid install source file: {path}")


def validate_runtime_resources(plugin_root: Path) -> list[str]:
    allowlist = plugin_root / "control-plane" / "runtime-resources.txt"
    if not path_exists_or_link(allowlist) or is_reparse_or_symlink(allowlist) or not allowlist.is_file():
        raise InstallError("Missing or symlinked runtime resource allowlist")

    seen: set[str] = set()
    entries: list[str] = []
    for raw in allowlist.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if (
            not _RUNTIME_RESOURCE_RE.fullmatch(line)
            or "\\" in line
            or "//" in line
            or "/../" in line
            or line.endswith("/..")
            or "/./" in line
            or line.endswith("/.")
        ):
            raise InstallError(f"Unsafe runtime resource path: {line}")
        key = line.lower()
        if key in seen:
            raise InstallError(f"Duplicate runtime resource path: {line}")
        seen.add(key)
        source_file = plugin_root / line
        _assert_safe_source(source_file, plugin_root, expect_dir=False)
        entries.append(line)
    return entries


def _plan_core_runtime(
    plugin_root: Path,
    skill_dir: Path,
    *,
    include_core: bool = True,
) -> tuple[list[tuple[Path, Path]], list[Path]]:
    """Collect core Python runtime files, schemas, control-plane resources, and bytecode roots."""
    scripts_dir = skill_dir / "scripts"
    copies: list[tuple[Path, Path]] = []
    bytecode_dirs: list[Path] = []
    if include_core:
        core_src = plugin_root / "claude_ads_core"
        for req_dir in (core_src, core_src / "adapters", core_src / "schemas" / "v1"):
            _assert_safe_source(req_dir, plugin_root, expect_dir=True)
        for py_file in sorted(core_src.glob("*.py")):
            copies.append((py_file, scripts_dir / "claude_ads_core" / py_file.name))
        for py_file in sorted((core_src / "adapters").glob("*.py")):
            copies.append((py_file, scripts_dir / "claude_ads_core" / "adapters" / py_file.name))
        for schema_file in sorted((core_src / "schemas" / "v1").glob("*.json")):
            copies.append(
                (schema_file, scripts_dir / "claude_ads_core" / "schemas" / "v1" / schema_file.name)
            )
        bytecode_dirs.extend(
            [
                scripts_dir / "claude_ads_core" / "__pycache__",
                scripts_dir / "claude_ads_core" / "adapters" / "__pycache__",
            ]
        )
    for rel in validate_runtime_resources(plugin_root):
        copies.append((plugin_root / rel, skill_dir / rel))
    return copies, bytecode_dirs


def build_install_plan(
    *,
    repo_root: Path,
    plugin_root: Path,
    skill_base: Path,
    agent_dir: Path,
    install_deps: bool,
    allow_pip: bool,
) -> InstallPlan:
    skill_dir = skill_base / "ads"
    scripts_dir = skill_dir / "scripts"

    file_copies: list[tuple[Path, Path]] = []
    output_files: list[Path] = []
    directories: list[Path] = []
    dir_keys: set[str] = set()
    dest_keys: set[str] = set()
    recursive_directories: list[Path] = []
    bytecode_directories: list[Path] = []

    def add_dir(directory: Path) -> None:
        if _path_key(directory) in (_path_key(skill_base), _path_key(agent_dir)):
            return
        if not is_inside_roots(directory, skill_base, agent_dir):
            raise InstallError(f"Unsafe planned install directory: {directory}")
        cur = directory
        while _path_key(cur) not in (_path_key(skill_base), _path_key(agent_dir)):
            k = _path_key(cur)
            if k not in dir_keys:
                dir_keys.add(k)
                directories.append(cur)
            cur = cur.parent

    def add_dest(destination: Path) -> None:
        if not is_inside_roots(destination, skill_base, agent_dir):
            raise InstallError(f"Unsafe planned install file: {destination}")
        k = _path_key(destination)
        if k in dest_keys:
            raise InstallError(f"Duplicate planned install file: {destination}")
        dest_keys.add(k)
        add_dir(destination.parent)

    def add_file(source: Path, destination: Path) -> None:
        _assert_safe_source(source, plugin_root, expect_dir=False)
        add_dest(destination)
        file_copies.append((source, destination))

    # Locate main skill directory (v3: skills/ads, fallback: ads)
    main_skill_src = plugin_root / "skills" / "ads"
    if not main_skill_src.is_dir():
        main_skill_src = plugin_root / "ads"
    _assert_safe_source(main_skill_src, plugin_root, expect_dir=True)
    _assert_safe_source(main_skill_src / "references", plugin_root, expect_dir=True)
    add_file(main_skill_src / "SKILL.md", skill_dir / "SKILL.md")

    reference_count = 0
    for ref in sorted((main_skill_src / "references").glob("*.md")):
        add_file(ref, skill_dir / "references" / ref.name)
        reference_count += 1

    if path_exists_or_link(main_skill_src / "agents"):
        _assert_safe_source(main_skill_src / "agents", plugin_root, expect_dir=True)
        for yaml_file in sorted((main_skill_src / "agents").glob("*.yaml")):
            add_file(yaml_file, skill_dir / "agents" / yaml_file.name)

    # Sub-skills under skills/
    skills_src = plugin_root / "skills"
    _assert_safe_source(skills_src, plugin_root, expect_dir=True)
    sub_skill_count = 0
    template_count = 0
    for child in sorted(skills_src.iterdir()):
        if not child.is_dir() or child.name == "ads":
            continue
        _assert_safe_source(child, plugin_root, expect_dir=True)
        target_skill = skill_base / child.name
        add_file(child / "SKILL.md", target_skill / "SKILL.md")
        sub_skill_count += 1
        assets_dir = child / "assets"
        if path_exists_or_link(assets_dir):
            _assert_safe_source(assets_dir, plugin_root, expect_dir=True)
            for asset in sorted(assets_dir.glob("*.md")):
                add_file(asset, target_skill / "assets" / asset.name)
                if child.name == "ads-plan":
                    template_count += 1

    # Agents
    agents_src = plugin_root / "agents"
    _assert_safe_source(agents_src, plugin_root, expect_dir=True)
    agent_count = 0
    for agent_file in sorted(agents_src.glob("*.md")):
        add_file(agent_file, agent_dir / agent_file.name)
        agent_count += 1

    # Scripts, lockfile, and claude_ads_core
    scripts_src = plugin_root / "scripts"
    has_scripts = path_exists_or_link(scripts_src)
    if has_scripts:
        _assert_safe_source(scripts_src, plugin_root, expect_dir=True)
        for py_file in sorted(scripts_src.glob("*.py")):
            if py_file.name == "verify_managed_install.py":
                continue
            add_file(py_file, scripts_dir / py_file.name)

        lock_src = plugin_root / "requirements.lock"
        add_file(lock_src, skill_dir / "requirements.lock")
        req_txt = plugin_root / "requirements.txt"
        if not req_txt.exists() and (repo_root / "requirements.txt").is_file():
            req_txt = repo_root / "requirements.txt"
        if path_exists_or_link(req_txt) and req_txt.is_file() and not is_reparse_or_symlink(req_txt):
            # Only require requirements.txt when present; never fail on plugin-only layout.
            add_dest(skill_dir / "requirements.txt")
            file_copies.append((req_txt, skill_dir / "requirements.txt"))

        bytecode_directories.append(scripts_dir / "__pycache__")

    # Core runtime files and curated control-plane resources
    core_copies, core_bytecode = _plan_core_runtime(
        plugin_root, skill_dir, include_core=has_scripts
    )
    for src, dest in core_copies:
        add_file(src, dest)
    bytecode_directories.extend(core_bytecode)

    if allow_pip and install_deps:
        receipt_path = skill_dir / "managed-runtime-receipt.json"
        add_dest(receipt_path)
        output_files.append(receipt_path)
        recursive_directories.append(skill_dir / ".venv")

    return InstallPlan(
        file_copies=file_copies,
        output_files=output_files,
        directories=sorted(directories, key=lambda p: str(p)),
        recursive_directories=recursive_directories,
        bytecode_directories=bytecode_directories,
        sub_skill_count=sub_skill_count,
        agent_count=agent_count,
        reference_count=reference_count,
        template_count=template_count,
    )


def probe_python_target(python_exe: str) -> tuple[str, str]:
    proc = subprocess.run(
        [python_exe, "-c", _PROBE_SNIPPET],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise InstallError(
            f"Unable to probe Python interpreter {python_exe}. Re-run with --no-deps."
        )
    target_str = proc.stdout.strip().splitlines()[-1]
    parts = target_str.split("|")
    if len(parts) != 7:
        raise InstallError(
            f"No verified dependency lock target for {target_str}. Re-run with --no-deps; moving-range fallback is disabled."
        )
    impl, ver, system, machine, libc_name, _libc_ver, boundary = parts
    if system == "linux" and libc_name == "musl":
        raise InstallError(
            "Managed dependencies require glibc >=2.28; musl Linux is unsupported. Re-run with --no-deps."
        )
    if boundary == "prerelease":
        raise InstallError(
            f"Python {ver} at {python_exe} is a pre-release build (for example Ubuntu 22.04's "
            "python3.11 package is 3.11.0rc1). Managed dependencies need a final CPython 3.11, "
            "3.12, or 3.13 release; point CLAUDE_ADS_PYTHON at one, or re-run with --no-deps."
        )
    if impl != "cpython" or ver not in SUPPORTED_PYTHON_VERSIONS or boundary != "supported":
        raise InstallError(
            f"No verified dependency lock target for {target_str}. Re-run with --no-deps; moving-range fallback is disabled."
        )

    abi = f"cp{ver.replace('.', '')}"
    if system == "linux" and machine in ("x86_64", "amd64") and libc_name == "glibc":
        return f"runtime-linux-{abi}", target_str
    if system == "linux" and machine in ("aarch64", "arm64") and libc_name == "glibc":
        return f"runtime-linux-arm64-{abi}", target_str
    if system == "darwin" and machine in ("arm64", "aarch64"):
        return f"runtime-macos-arm-{abi}", target_str
    if system == "windows" and machine in ("amd64", "x86_64"):
        return f"runtime-windows-{abi}", target_str
    raise InstallError(
        f"No verified dependency lock target for {target_str}. Re-run with --no-deps; moving-range fallback is disabled."
    )


# pip gained `install --report` in 22.2. The receipt and verify_managed_install.py
# bind the managed runtime to that report, and requirements.lock carries no pip
# hashes, so an old pip is never upgraded from an unpinned source and no
# report-free path exists (either would weaken the hash-pinned chain). The
# installer fails before any mutation with a precise fix instead.
MIN_PIP_FOR_REPORT = (22, 2)
_ENSUREPIP_PROBE = "import ensurepip; print(ensurepip.version())"
_VENV_INVENTORY_PROBE = (
    "import json, re, sys, sysconfig\n"
    "from importlib import metadata\n"
    "from pathlib import Path\n"
    "names = sorted({re.sub(r'[-_.]+', '-', d.metadata['Name']).lower() "
    "for d in metadata.distributions() if d.metadata.get('Name')})\n"
    "site = {sysconfig.get_paths()['purelib'], sysconfig.get_paths()['platlib']}\n"
    "entries = sorted({p.name for s in site if Path(s).is_dir() for p in Path(s).iterdir()})\n"
    "print(json.dumps({'pip': metadata.version('pip'), 'dists': names, 'entries': entries}))\n"
)


def _version_tuple(text: str) -> tuple[int, ...]:
    out: list[int] = []
    for part in text.strip().split("."):
        digits = re.match(r"\d+", part)
        if not digits:
            break
        out.append(int(digits.group(0)))
    return tuple(out)


def pip_too_old_message(pip_version: str, python_exe: str) -> str:
    return (
        f"The pip bundled with {python_exe} is {pip_version}, but managed installs need pip 22.2 "
        "or newer (for `pip install --report`). Old bundled pip usually means a pre-release or "
        "very early Python build such as Ubuntu 22.04's python3.11 (3.11.0rc1). Use a final "
        "CPython 3.11, 3.12, or 3.13 (set CLAUDE_ADS_PYTHON to it), or re-run with --no-deps. "
        "The installer does not upgrade pip from an unpinned source."
    )


def assert_python_can_build_managed_venv(python_exe: str) -> None:
    """Fail before any mutation when the interpreter cannot seed a report-capable pip."""
    proc = subprocess.run(
        [python_exe, "-I", "-c", _ENSUREPIP_PROBE],
        capture_output=True,
        text=True,
        check=False,
    )
    version = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    if proc.returncode != 0 or not _version_tuple(version):
        raise InstallError(
            f"Python at {python_exe} cannot create a virtual environment with pip (ensurepip is "
            "missing). On Debian or Ubuntu install the matching venv package, for example "
            "`sudo apt install python3-venv` or `python3.12-venv`; or re-run with --no-deps."
        )
    if _version_tuple(version) < MIN_PIP_FOR_REPORT:
        raise InstallError(pip_too_old_message(version, python_exe))


def locked_distribution_names(lock_path: Path) -> set[str]:
    names: set[str] = set()
    for line in lock_path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==", line)
        if match:
            names.add(re.sub(r"[-_.]+", "-", match.group(1)).lower())
    return names


def unlocked_venv_contents(
    dists: Sequence[str], entries: Sequence[str], locked: set[str]
) -> tuple[list[str], list[str]]:
    """Return (unlocked distributions, unexpected startup hooks or .pth files).

    Mirrors verify_managed_install.py: the managed venv may hold exactly the
    locked closure plus pip, and no .pth file except claude-ads-core.pth.
    """
    extra = sorted(set(dists) - locked - {"pip"})
    hooks = sorted(
        name
        for name in entries
        if (name.lower().endswith(".pth") and name != "claude-ads-core.pth")
        or name.lower() in {"sitecustomize.py", "usercustomize.py"}
    )
    return extra, hooks


def _venv_inventory(venv_python: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [str(venv_python), "-I", "-c", _VENV_INVENTORY_PROBE],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise InstallError(f"Cannot inspect managed environment: {proc.stderr.strip()}") from exc
    if not isinstance(data, dict):
        raise InstallError("Cannot inspect managed environment")
    return data


def _strip_unlocked_seed_packages(venv_python: Path, locked: set[str]) -> None:
    """venv on CPython 3.11 also seeds setuptools (and its distutils-precedence.pth)."""
    inventory = _venv_inventory(venv_python)
    pip_version = str(inventory.get("pip", ""))
    if _version_tuple(pip_version) < MIN_PIP_FOR_REPORT:
        raise InstallError(pip_too_old_message(pip_version, str(venv_python)))
    seeds = [name for name in ("setuptools", "wheel") if name in inventory.get("dists", []) and name not in locked]
    if seeds:
        subprocess.run(
            [str(venv_python), "-I", "-m", "pip", "uninstall", "-q", "-y", *seeds],
            check=True,
        )


def assert_venv_matches_lock(venv_python: Path, locked: set[str]) -> None:
    inventory = _venv_inventory(venv_python)
    extra, hooks = unlocked_venv_contents(
        list(inventory.get("dists", [])), list(inventory.get("entries", [])), locked
    )
    if extra or hooks:
        raise InstallError(
            "Managed environment contains content outside requirements.lock: "
            f"distributions={extra}, startup files={hooks}"
        )


def _atomic_write_text(path: Path, content: str, *, mode: int) -> None:
    if is_reparse_or_symlink(path.parent) or is_reparse_or_symlink(path):
        raise InstallError(f"Refusing symlinked destination: {path}")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        if not _is_windows():
            os.chmod(tmp_path, mode)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _write_console_shim(venv_dir: Path) -> Path:
    if _is_windows():
        shim_path = venv_dir / "Scripts" / "claude-ads-core.cmd"
        content = '@echo off\r\n"%~dp0python.exe" -I -m claude_ads_core %*\r\n'
        _atomic_write_text(shim_path, content, mode=0o755)
    else:
        shim_path = venv_dir / "bin" / "claude-ads-core"
        content = (
            "#!/bin/sh\n"
            "DIR=\"$(CDPATH='' cd -- \"$(dirname -- \"$0\")\" && pwd)\"\n"
            "exec \"$DIR/python\" -I -m claude_ads_core \"$@\"\n"
        )
        _atomic_write_text(shim_path, content, mode=0o755)
    return shim_path


VENV_OWNER_MARKER = ".paid-ads-managed-venv"
VENV_COMPLETE_MARKER = ".paid-ads-venv-complete"
VENV_OWNER_TEXT = "Created by the Paid Ads (Claude Ads) installer. Safe to delete with the venv.\n"
_VENV_BACKUP_RE = re.compile(r"^\.venv-backup-[A-Za-z0-9_]+$")
_RECEIPT_BACKUP_RE = re.compile(r"^\.receipt-backup-[A-Za-z0-9_]+$")


def _write_venv_marker(venv_dir: Path, name: str) -> None:
    _atomic_write_text(venv_dir / name, VENV_OWNER_TEXT, mode=0o600)


def _has_marker(directory: Path, name: str) -> bool:
    marker = directory / name
    if not path_exists_or_link(marker) or is_reparse_or_symlink(marker) or not marker.is_file():
        return False
    try:
        return marker.read_text(encoding="utf-8") == VENV_OWNER_TEXT
    except (OSError, UnicodeDecodeError):
        return False


def _installer_made_dir(path: Path, *, complete: bool = False) -> bool:
    """True only for a real (non-symlink) directory carrying the installer's marker."""
    if not path_exists_or_link(path) or is_reparse_or_symlink(path) or not path.is_dir():
        return False
    if not _has_marker(path, VENV_OWNER_MARKER):
        return False
    return _has_marker(path, VENV_COMPLETE_MARKER) if complete else True


def stranded_venv_backups(skill_dir: Path) -> list[Path]:
    """Backups an interrupted earlier run left behind; only installer-marked ones count."""
    if not skill_dir.is_dir() or is_reparse_or_symlink(skill_dir):
        return []
    return sorted(
        child
        for child in skill_dir.iterdir()
        if _VENV_BACKUP_RE.fullmatch(child.name) and _installer_made_dir(child)
    )


def stranded_receipt_backups(skill_dir: Path) -> list[Path]:
    if not skill_dir.is_dir() or is_reparse_or_symlink(skill_dir):
        return []
    return sorted(
        child
        for child in skill_dir.iterdir()
        if _RECEIPT_BACKUP_RE.fullmatch(child.name)
        and not is_reparse_or_symlink(child)
        and child.is_file()
        and _looks_like_receipt(child)
    )


def _looks_like_receipt(path: Path) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    return isinstance(data, dict) and "schema_version" in data


def recover_interrupted_venv(skill_dir: Path, *, owned_venv: bool) -> list[str]:
    """Repair what a killed earlier run left behind (SIGKILL, power loss, old code).

    Ownership is proven by the marker written right after `python -m venv`, never
    by a manifest entry or a directory name alone. A complete, installer-made
    backup replaces a partial installer-made .venv (or a missing one); every other
    marked backup is deleted. A marked .venv the manifest does not own is a fresh
    install that never finished, so it is removed for a clean rebuild.
    """
    notes: list[str] = []
    venv_dir = skill_dir / ".venv"
    backups = stranded_venv_backups(skill_dir)
    venv_present = path_exists_or_link(venv_dir)
    venv_complete = _installer_made_dir(venv_dir, complete=True)
    venv_partial = _installer_made_dir(venv_dir) and not venv_complete
    complete_backups = [b for b in backups if _has_marker(b, VENV_COMPLETE_MARKER)]
    receipt = skill_dir / "managed-runtime-receipt.json"
    if owned_venv and complete_backups and (venv_partial or not venv_present):
        if venv_partial:
            shutil.rmtree(venv_dir)
        restore = complete_backups[-1]
        os.rename(restore, venv_dir)
        backups.remove(restore)
        receipts = stranded_receipt_backups(skill_dir)
        if receipts and not path_exists_or_link(receipt):
            os.rename(receipts[-1], receipt)
        notes.append(f"Restored the managed environment saved by an interrupted run: {venv_dir}")
    elif not owned_venv and _installer_made_dir(venv_dir):
        shutil.rmtree(venv_dir)
        notes.append(f"Removed an unfinished managed environment from an interrupted run: {venv_dir}")
    for backup in backups:
        shutil.rmtree(backup)
        notes.append(f"Removed a stale managed environment backup: {backup}")
    for leftover in stranded_receipt_backups(skill_dir):
        leftover.unlink()
    return notes


def provision_managed_venv(
    *,
    python_exe: str,
    target_id: str,
    venv_dir: Path,
    lock_path: Path,
    receipt_path: Path,
    write_receipt_script: Path,
    pth_target: Path,
) -> None:
    pth_text = str(pth_target)
    if "\n" in pth_text or "\r" in pth_text:
        raise InstallError(f"Unsafe .pth target path contains newline: {pth_target!r}")

    had_existing_venv = path_exists_or_link(venv_dir)
    if had_existing_venv:
        assert_managed_interpreter_binding(venv_dir, python_exe)

    skill_dir_parent = venv_dir.parent
    skill_dir_created = not path_exists_or_link(skill_dir_parent)
    skill_dir_parent.mkdir(parents=True, exist_ok=True)

    backup_venv: Path | None = None
    backup_receipt: Path | None = None
    if had_existing_venv:
        backup_venv = Path(tempfile.mkdtemp(prefix=".venv-backup-", dir=str(skill_dir_parent)))
        backup_venv.rmdir()
        os.rename(venv_dir, backup_venv)
        if path_exists_or_link(receipt_path) and not is_reparse_or_symlink(receipt_path):
            fd_b, tmp_b = tempfile.mkstemp(prefix=".receipt-backup-", dir=str(skill_dir_parent))
            os.close(fd_b)
            backup_receipt = Path(tmp_b)
            backup_receipt.unlink()
            os.rename(receipt_path, backup_receipt)
    elif path_exists_or_link(receipt_path):
        receipt_path.unlink()

    venv_python = venv_dir / ("Scripts/python.exe" if _is_windows() else "bin/python")
    report_path = venv_dir / "install-report.json"

    locked_names = locked_distribution_names(lock_path)
    try:
        subprocess.run([python_exe, "-m", "venv", str(venv_dir)], check=True)
        _write_venv_marker(venv_dir, VENV_OWNER_MARKER)
        _strip_unlocked_seed_packages(venv_python, locked_names)
        subprocess.run(
            [
                str(venv_python),
                "-I",
                "-m",
                "pip",
                "install",
                "-q",
                "--ignore-installed",
                "--report",
                str(report_path),
                "--require-hashes",
                "--only-binary=:all:",
                "-r",
                str(lock_path),
            ],
            check=True,
        )
        purelib_proc = subprocess.run(
            [str(venv_python), "-I", "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
            capture_output=True,
            text=True,
            check=True,
        )
        purelib = Path(purelib_proc.stdout.strip())
        _atomic_write_text(purelib / "claude-ads-core.pth", f"{pth_text}\n", mode=0o600)
        _write_console_shim(venv_dir)
        subprocess.run([str(venv_python), "-I", "-m", "pip", "check"], check=True)
        assert_venv_matches_lock(venv_python, locked_names)
        subprocess.run(
            [
                str(venv_python),
                "-I",
                str(write_receipt_script),
                "--lock",
                str(lock_path),
                "--pip-report",
                str(report_path),
                "--target-id",
                target_id,
                "--output",
                str(receipt_path),
            ],
            check=True,
        )
        _write_venv_marker(venv_dir, VENV_COMPLETE_MARKER)
    except BaseException as exc:
        # Ctrl-C (KeyboardInterrupt), SIGTERM (SystemExit via the handler installed
        # in main), and ordinary failures all restore the previous runtime: the
        # partial .venv is ours because the old one was renamed away first.
        if venv_dir.exists() and not is_reparse_or_symlink(venv_dir):
            shutil.rmtree(venv_dir, ignore_errors=True)
        receipt_path.unlink(missing_ok=True)
        if backup_venv is not None and backup_venv.exists():
            os.rename(backup_venv, venv_dir)
        if backup_receipt is not None and backup_receipt.exists():
            os.rename(backup_receipt, receipt_path)
        if skill_dir_created and skill_dir_parent.exists():
            try:
                skill_dir_parent.rmdir()
            except OSError:
                pass
        if not isinstance(exc, Exception):
            raise
        if isinstance(exc, InstallError):
            reason = f" Reason: {exc}"
        elif isinstance(exc, subprocess.CalledProcessError):
            reason = f" Reason: {Path(str(exc.cmd[0])).name} {' '.join(str(a) for a in exc.cmd[1:4])} exited with status {exc.returncode}."
        else:
            reason = f" Reason: {exc}"
        raise InstallError(
            "Exact hashed dependency installation failed; no moving-range fallback was attempted."
            + reason
        ) from exc
    else:
        if backup_venv is not None and backup_venv.exists():
            shutil.rmtree(backup_venv, ignore_errors=True)
        if backup_receipt is not None and backup_receipt.exists():
            backup_receipt.unlink(missing_ok=True)


def run_install(args: argparse.Namespace) -> int:
    if args.target not in TARGETS:
        raise InstallError(
            f"Unknown target: {args.target}. Valid targets: {', '.join(TARGETS)}"
        )
    target_info = TARGETS[args.target]
    home = _user_home()
    skill_base = resolve_safe_install_root(
        validate_cli_path(args.skill_dir, "--skill-dir")
        if args.skill_dir
        else normalize_root(home / target_info["skill_rel"]),
        context="install",
    )
    agent_dir = resolve_safe_install_root(
        validate_cli_path(args.agent_dir, "--agent-dir")
        if args.agent_dir
        else normalize_root(home / target_info["agent_rel"]),
        context="install",
        flag="--agent-dir",
    )
    assert_non_overlapping_roots(skill_base, agent_dir)

    skill_dir = skill_base / "ads"
    manifest_v2_path = skill_base / f".paid-ads-{args.target}.manifest.json"
    source_root = Path(args.source_dir).resolve() if args.source_dir else Path(__file__).resolve().parents[1]
    repo_root, plugin_root = resolve_plugin_root(source_root)
    _SOURCE_AGENT_NAMES.update(p.name for p in (plugin_root / "agents").glob("*.md"))

    if not args.dry_run and not getattr(args, "_locked", False):
        with InstallLock(skill_base):
            args._locked = True
            return run_install(args)

    allow_pip = bool(target_info["allow_pip"]) or bool(args.deps_only)
    install_deps = (not args.no_deps) and allow_pip
    python_exe = args.python or sys.executable

    target_id: str | None = None
    if install_deps:
        target_id, _ = probe_python_target(python_exe)
        assert_python_can_build_managed_venv(python_exe)

    prior_found = discover_prior_manifest(skill_base, args.target)
    prior: PriorManifest | None = None
    if prior_found is not None:
        prior = read_and_validate_manifest(
            prior_found[0],
            prior_found[1],
            target=args.target,
            skill_base=skill_base,
            agent_dir=agent_dir,
            skill_dir=skill_dir,
            context="install",
        )

    prior_file_keys = {_path_key(p) for p in prior.files} if prior else set()
    prior_rec_keys = {_path_key(p) for p in prior.recursive_directories} if prior else set()
    if not args.dry_run and path_exists_or_link(skill_dir):
        assert_no_symlink_chain(skill_dir, stop_at=skill_base, context="install")
        for note in recover_interrupted_venv(
            skill_dir, owned_venv=_path_key(skill_dir / ".venv") in prior_rec_keys
        ):
            print(note)
    prior_all_keys = (
        prior_file_keys
        | {_path_key(p) for p in prior.directories}
        | prior_rec_keys
        | {_path_key(p) for p in prior.bytecode_directories}
    ) if prior else set()

    if args.deps_only:
        return _run_deps_only(
            args=args,
            plugin_root=plugin_root,
            skill_base=skill_base,
            agent_dir=agent_dir,
            skill_dir=skill_dir,
            manifest_v2_path=manifest_v2_path,
            prior=prior,
            prior_file_keys=prior_file_keys,
            prior_rec_keys=prior_rec_keys,
            python_exe=python_exe,
            target_id=target_id or "",
        )

    plan = build_install_plan(
        repo_root=repo_root,
        plugin_root=plugin_root,
        skill_base=skill_base,
        agent_dir=agent_dir,
        install_deps=install_deps,
        allow_pip=allow_pip,
    )

    # Check bytecode conflict with prior ownership
    prior_bc_keys = {_path_key(p) for p in prior.bytecode_directories} if prior else set()
    for bdir in plan.bytecode_directories:
        k = _path_key(bdir)
        if k in prior_all_keys and k not in prior_bc_keys:
            raise InstallError(f"Bytecode cache root conflicts with prior ownership: {bdir}")

    # Legacy manifest-free collision check. A file byte-identical to what this
    # payload writes there is adopted: it is what an interrupted earlier run (or
    # the no-Python fallback) copied, and overwriting it changes nothing.
    adopted_keys: set[str] = set()
    if prior is None:
        collisions = []
        for src, dest in plan.file_copies:
            if not path_exists_or_link(dest):
                continue
            if (
                not is_reparse_or_symlink(dest)
                and dest.is_file()
                and _sha256_file(dest) == _sha256_file(src)
            ):
                adopted_keys.add(_path_key(dest))
            else:
                collisions.append(dest)
        if collisions:
            lines = [f"{LEGACY_INSTALL_MESSAGE}:"]
            for dest in collisions:
                lines.append(f"    {dest}")
            lines.extend(
                [
                    "  Installs older than v2.0.0 wrote no ownership manifest, so this installer",
                    "  cannot verify what it may overwrite. Remove the old install manually, then",
                    f"  re-run. Paths this installer would own for target {args.target}:",
                    f"    {skill_dir}/",
                    f"    {agent_dir}/",
                    f"    {manifest_v2_path}",
                ]
            )
            raise InstallError("\n".join(lines))
    prior_file_keys = prior_file_keys | adopted_keys

    # Pre-flight symlink, type, and ownership checks before any mutation
    assert_no_symlink_chain(skill_base, stop_at=skill_base, context="install")
    assert_no_symlink_chain(agent_dir, stop_at=agent_dir, context="install")
    if path_exists_or_link(skill_base) and not skill_base.is_dir():
        raise InstallError(f"Configured install root is not a directory: {skill_base}")
    if path_exists_or_link(agent_dir) and not agent_dir.is_dir():
        raise InstallError(f"Configured install root is not a directory: {agent_dir}")

    for directory in plan.directories:
        root = containing_root(directory, skill_base, agent_dir)
        assert_no_symlink_chain(directory, stop_at=root, context="install")
        if path_exists_or_link(directory) and not directory.is_dir():
            raise InstallError(f"Install directory destination is not a directory: {directory}")

    for _, dest in plan.file_copies:
        root = containing_root(dest, skill_base, agent_dir)
        assert_no_symlink_chain(dest, stop_at=root, context="install")
        if path_exists_or_link(dest):
            if dest.is_dir() or _path_key(dest) not in prior_file_keys:
                raise InstallError(f"Refusing to overwrite unowned file: {dest}")

    for dest in plan.output_files:
        root = containing_root(dest, skill_base, agent_dir)
        assert_no_symlink_chain(dest, stop_at=root, context="install")
        if path_exists_or_link(dest):
            if dest.is_dir() or _path_key(dest) not in prior_file_keys:
                raise InstallError(f"Refusing to overwrite unowned file: {dest}")

    for bdir in plan.bytecode_directories:
        root = containing_root(bdir, skill_base, agent_dir)
        assert_no_symlink_chain(bdir, stop_at=root, context="install")
        if path_exists_or_link(bdir) and not bdir.is_dir():
            raise InstallError(f"Bytecode cache root is not a directory: {bdir}")

    venv_dir = skill_dir / ".venv"
    if install_deps and path_exists_or_link(venv_dir):
        if not venv_dir.is_dir() or _path_key(venv_dir) not in prior_rec_keys:
            raise InstallError(f"Refusing to reuse unowned managed environment: {venv_dir}")
        assert_safe_recursive_tree(
            venv_dir, skill_dir=skill_dir, skill_base=skill_base, agent_dir=agent_dir
        )
        assert_managed_interpreter_binding(venv_dir, python_exe)

    new_file_keys = {_path_key(dest) for _, dest in plan.file_copies} | {
        _path_key(dest) for dest in plan.output_files
    }
    new_dir_keys = {_path_key(d) for d in plan.directories}
    prune = plan_stale_prune(
        prior,
        new_file_keys=new_file_keys,
        new_dir_keys=new_dir_keys,
        skill_dir=skill_dir,
        skill_base=skill_base,
        agent_dir=agent_dir,
    )

    if args.dry_run:
        print(f"[dry-run] Would install {len(plan.file_copies)} files to {skill_base} and {agent_dir}")
        report_stale_prune(prune, dry_run=True)
        if install_deps:
            print(f"[dry-run] Would provision managed venv at {venv_dir} ({target_id})")
        return 0

    # Snapshot pre-existing planned directories before venv creation so directories
    # created implicitly during venv provisioning are still recorded for clean uninstall.
    preexisting_dir_keys = {
        _path_key(directory) for directory in plan.directories if path_exists_or_link(directory)
    }

    # Provision managed venv before mutating skill/agent files or persisting manifest,
    # so an offline upgrade failure preserves any existing working runtime and manifest.
    if install_deps and target_id:
        lock_src = plugin_root / "requirements.lock"
        write_receipt_src = plugin_root / "scripts" / "write_install_receipt.py"
        _assert_safe_source(lock_src, plugin_root, expect_dir=False)
        _assert_safe_source(write_receipt_src, plugin_root, expect_dir=False)
        print("Installing exact hashed Python dependencies into a managed virtual environment...")
        provision_managed_venv(
            python_exe=python_exe,
            target_id=target_id,
            venv_dir=venv_dir,
            lock_path=lock_src,
            receipt_path=skill_dir / "managed-runtime-receipt.json",
            write_receipt_script=write_receipt_src,
            pth_target=skill_dir / "scripts",
        )
        print(f"Exact locked Python dependencies installed in {venv_dir}")
    elif args.no_deps:
        print("Skipping Python dependencies (--no-deps).")
    else:
        print(f"Skipping Python dependencies for {target_info['label']} target.")

    # Execute mutations
    skill_base.mkdir(parents=True, exist_ok=True)
    agent_dir.mkdir(parents=True, exist_ok=True)
    created_dirs: list[Path] = []
    for directory in plan.directories:
        root = containing_root(directory, skill_base, agent_dir)
        assert_no_symlink_chain(directory, stop_at=root, context="install")
        if not path_exists_or_link(directory):
            directory.mkdir(parents=True, exist_ok=True)
            created_dirs.append(directory)
        elif not directory.is_dir():
            raise InstallError(f"Install directory changed type: {directory}")
        elif _path_key(directory) not in preexisting_dir_keys:
            created_dirs.append(directory)

    copied_files: list[Path] = []
    saved_edits: list[Path] = []
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    for src, dest in plan.file_copies:
        root = containing_root(dest, skill_base, agent_dir)
        assert_no_symlink_chain(dest, stop_at=root, context="install")
        if path_exists_or_link(dest):
            if dest.is_dir() or _path_key(dest) not in prior_file_keys:
                raise InstallError(f"Refusing to overwrite unowned file: {dest}")
            saved = backup_if_edited(
                dest, src, prior, skill_base=skill_base, agent_dir=agent_dir, stamp=stamp
            )
            if saved is not None:
                saved_edits.append(saved)
        shutil.copyfile(src, dest)
        copied_files.append(dest)

    # Prune files the previous version owned but this payload dropped, only when
    # they are byte-identical to what was installed. Edited files are disowned.
    kept_stale_dirs: list[Path] = []
    if prior is not None:
        kept_stale_dirs = apply_stale_prune(
            prune, prior, skill_base=skill_base, agent_dir=agent_dir
        )

    hashes: dict[str, str] = {}
    for path in prune.carried:
        recorded = prior.hashes.get(_path_key(path)) if prior else None
        if recorded:
            hashes[_path_key(path)] = recorded
    for path in [*copied_files, *plan.output_files]:
        if path_exists_or_link(path) and path.is_file() and not is_reparse_or_symlink(path):
            hashes[_path_key(path)] = _sha256_file(path)

    all_files = prune.carried + copied_files + plan.output_files
    # After adopting an interrupted first copy, its directories are ours too; owning
    # a directory only ever means "remove it at uninstall if it is empty".
    adopted_dirs = (
        [d for d in plan.directories if _path_key(d) in preexisting_dir_keys]
        if prior is None and adopted_keys
        else []
    )
    all_dirs = (
        [d for d in (prior.directories if prior else []) if _path_key(d) in new_dir_keys]
        + kept_stale_dirs
        + created_dirs
        + adopted_dirs
    )
    all_rec = (prior.recursive_directories if prior else []) + plan.recursive_directories
    all_bc = (prior.bytecode_directories if prior else []) + plan.bytecode_directories

    write_manifest_v2(
        manifest_v2_path,
        target=args.target,
        files=all_files,
        directories=all_dirs,
        recursive_directories=all_rec,
        bytecode_directories=all_bc,
        hashes=hashes,
    )
    if prior is not None and _path_key(prior.path) != _path_key(manifest_v2_path):
        prior.path.unlink(missing_ok=True)
    print(f"Ownership manifest: {manifest_v2_path}")
    report_stale_prune(prune)
    report_saved_edits(saved_edits)

    print(f"\nPaid Ads (Claude Ads) installed successfully for {target_info['label']}!")
    print(f"  Skills: {skill_base}")
    print(f"  Agents: {agent_dir}")
    print(f"  Bundled: 1 main skill, {plan.sub_skill_count} sub-skills, {plan.agent_count} agents, {plan.reference_count} reference files")
    if plan.template_count > 0:
        print(f"  Included: {plan.template_count} industry templates")
    if _is_windows():
        print(f"To uninstall: .\\uninstall.ps1 -Target {args.target}")
    else:
        print(f"To uninstall: bash uninstall.sh --target={args.target}")
    return 0


def _run_deps_only(
    *,
    args: argparse.Namespace,
    plugin_root: Path,
    skill_base: Path,
    agent_dir: Path,
    skill_dir: Path,
    manifest_v2_path: Path,
    prior: PriorManifest | None,
    prior_file_keys: set[str],
    prior_rec_keys: set[str],
    python_exe: str,
    target_id: str,
) -> int:
    lock_src = plugin_root / "requirements.lock"
    write_receipt_src = plugin_root / "scripts" / "write_install_receipt.py"
    _assert_safe_source(lock_src, plugin_root, expect_dir=False)
    _assert_safe_source(write_receipt_src, plugin_root, expect_dir=False)

    scripts_dir = skill_dir / "scripts"
    venv_dir = skill_dir / ".venv"
    receipt_path = skill_dir / "managed-runtime-receipt.json"
    runtime_copies: list[tuple[Path, Path]] = []
    runtime_dirs: list[Path] = []
    runtime_dir_keys: set[str] = set()
    runtime_dest_keys: set[str] = set()
    runtime_bytecode_dirs: list[Path] = []

    def add_runtime_dir(directory: Path) -> None:
        if _path_key(directory) == _path_key(skill_base):
            return
        if not is_strictly_inside(directory, skill_base):
            raise InstallError(f"Unsafe planned install directory: {directory}")
        cur = directory
        while _path_key(cur) != _path_key(skill_base):
            k = _path_key(cur)
            if k not in runtime_dir_keys:
                runtime_dir_keys.add(k)
                runtime_dirs.append(cur)
            cur = cur.parent

    def add_runtime_file(source: Path, destination: Path) -> None:
        _assert_safe_source(source, plugin_root, expect_dir=False)
        if not is_strictly_inside(destination, skill_base):
            raise InstallError(f"Unsafe planned install file: {destination}")
        k = _path_key(destination)
        if k in runtime_dest_keys:
            raise InstallError(f"Duplicate planned install file: {destination}")
        runtime_dest_keys.add(k)
        add_runtime_dir(destination.parent)
        runtime_copies.append((source, destination))

    core_copies, runtime_bytecode_dirs = _plan_core_runtime(plugin_root, skill_dir)
    for src, dest in core_copies:
        add_runtime_file(src, dest)

    prior_all_keys = (
        prior_file_keys
        | ({_path_key(p) for p in prior.directories} if prior else set())
        | prior_rec_keys
        | ({_path_key(p) for p in prior.bytecode_directories} if prior else set())
    )
    prior_bc_keys = {_path_key(p) for p in prior.bytecode_directories} if prior else set()
    for bdir in runtime_bytecode_dirs:
        k = _path_key(bdir)
        if k in prior_all_keys and k not in prior_bc_keys:
            raise InstallError(f"Bytecode cache root conflicts with prior ownership: {bdir}")

    assert_no_symlink_chain(skill_base, stop_at=skill_base, context="install")
    assert_no_symlink_chain(skill_dir, stop_at=skill_base, context="install")
    assert_no_symlink_chain(receipt_path, stop_at=skill_base, context="install")
    if path_exists_or_link(skill_base) and not skill_base.is_dir():
        raise InstallError(f"Configured install root is not a directory: {skill_base}")
    for directory in sorted(runtime_dirs, key=lambda p: str(p)):
        assert_no_symlink_chain(directory, stop_at=skill_base, context="install")
        if path_exists_or_link(directory) and not directory.is_dir():
            raise InstallError(f"Install directory destination is not a directory: {directory}")
    for _, dest in runtime_copies:
        assert_no_symlink_chain(dest, stop_at=skill_base, context="install")
        if path_exists_or_link(dest):
            if dest.is_dir() or prior is None or _path_key(dest) not in prior_file_keys:
                raise InstallError(f"Refusing to overwrite unowned file: {dest}")
    for bdir in runtime_bytecode_dirs:
        assert_no_symlink_chain(bdir, stop_at=skill_base, context="install")
        if path_exists_or_link(bdir) and not bdir.is_dir():
            raise InstallError(f"Bytecode cache root is not a directory: {bdir}")
    if path_exists_or_link(receipt_path):
        if receipt_path.is_dir() or (prior is None or _path_key(receipt_path) not in prior_file_keys):
            raise InstallError(f"Refusing to overwrite unowned file: {receipt_path}")
    if path_exists_or_link(venv_dir):
        if not venv_dir.is_dir() or prior is None or _path_key(venv_dir) not in prior_rec_keys:
            raise InstallError(f"Refusing to reuse unowned managed environment: {venv_dir}")
        assert_safe_recursive_tree(
            venv_dir, skill_dir=skill_dir, skill_base=skill_base, agent_dir=agent_dir
        )
        assert_managed_interpreter_binding(venv_dir, python_exe)

    if args.dry_run:
        print(f"[dry-run] Would provision deps-only managed venv at {venv_dir} ({target_id})")
        return 0

    preexisting_dir_keys = {
        _path_key(directory) for directory in runtime_dirs if path_exists_or_link(directory)
    }

    print(f"Provisioning managed Python runtime (--deps-only) at {venv_dir}...")
    provision_managed_venv(
        python_exe=python_exe,
        target_id=target_id,
        venv_dir=venv_dir,
        lock_path=lock_src,
        receipt_path=receipt_path,
        write_receipt_script=write_receipt_src,
        pth_target=scripts_dir,
    )

    skill_base.mkdir(parents=True, exist_ok=True)
    created_dirs: list[Path] = []
    for directory in sorted(runtime_dirs, key=lambda p: str(p)):
        assert_no_symlink_chain(directory, stop_at=skill_base, context="install")
        if not path_exists_or_link(directory):
            directory.mkdir(parents=True, exist_ok=True)
            created_dirs.append(directory)
        elif not directory.is_dir():
            raise InstallError(f"Install directory changed type: {directory}")
        elif _path_key(directory) not in preexisting_dir_keys:
            created_dirs.append(directory)

    copied_files: list[Path] = []
    saved_edits: list[Path] = []
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    for src, dest in runtime_copies:
        assert_no_symlink_chain(dest, stop_at=skill_base, context="install")
        if path_exists_or_link(dest):
            if dest.is_dir() or prior is None or _path_key(dest) not in prior_file_keys:
                raise InstallError(f"Refusing to overwrite unowned file: {dest}")
            saved = backup_if_edited(
                dest, src, prior, skill_base=skill_base, agent_dir=agent_dir, stamp=stamp
            )
            if saved is not None:
                saved_edits.append(saved)
        shutil.copyfile(src, dest)
        copied_files.append(dest)

    all_files = (prior.files if prior else []) + copied_files + [receipt_path]
    all_dirs = (prior.directories if prior else []) + created_dirs
    all_rec = (prior.recursive_directories if prior else []) + [venv_dir]
    all_bc = (prior.bytecode_directories if prior else []) + runtime_bytecode_dirs
    hashes = dict(prior.hashes) if prior else {}
    for path in [*copied_files, receipt_path]:
        if path_exists_or_link(path) and path.is_file() and not is_reparse_or_symlink(path):
            hashes[_path_key(path)] = _sha256_file(path)

    write_manifest_v2(
        manifest_v2_path,
        target=args.target,
        files=all_files,
        directories=all_dirs,
        recursive_directories=all_rec,
        bytecode_directories=all_bc,
        hashes=hashes,
    )
    if prior is not None and _path_key(prior.path) != _path_key(manifest_v2_path):
        prior.path.unlink(missing_ok=True)
    report_saved_edits(saved_edits)
    print(f"Managed runtime verified ({target_id}): {receipt_path}")
    return 0


def run_uninstall(args: argparse.Namespace) -> int:
    if args.target not in TARGETS:
        raise InstallError(
            f"Unknown target: {args.target}. Valid targets: {', '.join(TARGETS)}"
        )
    target_info = TARGETS[args.target]
    home = _user_home()
    skill_base = resolve_safe_install_root(
        validate_cli_path(args.skill_dir, "--skill-dir")
        if args.skill_dir
        else normalize_root(home / target_info["skill_rel"]),
        context="uninstall",
        must_exist=True,
    )
    agent_dir = resolve_safe_install_root(
        validate_cli_path(args.agent_dir, "--agent-dir")
        if args.agent_dir
        else normalize_root(home / target_info["agent_rel"]),
        context="uninstall",
        flag="--agent-dir",
    )
    assert_non_overlapping_roots(skill_base, agent_dir)

    assert_no_symlink_chain(skill_base, stop_at=skill_base, context="uninstall")
    if path_exists_or_link(agent_dir):
        assert_no_symlink_chain(agent_dir, stop_at=agent_dir, context="uninstall")

    if not args.dry_run and not getattr(args, "_locked", False):
        with InstallLock(skill_base):
            args._locked = True
            return run_uninstall(args)

    skill_dir = skill_base / "ads"
    found = discover_prior_manifest(skill_base, args.target)
    if found is None:
        expected = skill_base / f".paid-ads-{args.target}.manifest.json"
        raise InstallError(
            f"Ownership manifest not found or unsafe: {expected}. "
            "Installs older than v2.0.0 wrote no ownership manifest. "
            "Refusing namespace-based deletion."
        )

    manifest_path, fmt = found
    manifest = read_and_validate_manifest(
        manifest_path,
        fmt,
        target=args.target,
        skill_base=skill_base,
        agent_dir=agent_dir,
        skill_dir=skill_dir,
        context="uninstall",
    )

    if args.dry_run:
        print(
            f"[dry-run] Would uninstall {len(manifest.files)} files, "
            f"{len(manifest.recursive_directories)} recursive dirs, "
            f"{len(manifest.bytecode_directories)} bytecode dirs from {skill_base}"
        )
        return 0

    print(f"Uninstalling Paid Ads (Claude Ads) from {skill_base} and {agent_dir}...")

    # 1. Remove owned files only when their bytes prove they are what an installer wrote
    kept_modified: list[Path] = []
    kept_unverified: list[Path] = []
    unhashed = [f for f in manifest.files if _path_key(f) not in manifest.hashes]
    if manifest.fmt == "json-v2" and unhashed:
        print(
            f"Warning: {len(unhashed)} ownership-manifest entr{'y' if len(unhashed) == 1 else 'ies'} "
            f"in {manifest_path} have no recorded hash. Every v3 install records one, so the "
            "manifest may have been edited; those files are deleted only if they match a known "
            "release file.",
            file=sys.stderr,
        )
    for file_path in manifest.files:
        root = containing_root(file_path, skill_base, agent_dir)
        assert_no_symlink_chain(file_path, stop_at=root, context="uninstall")
        if not path_exists_or_link(file_path):
            continue
        if file_path.is_dir() or is_reparse_or_symlink(file_path):
            raise InstallError(f"Owned file changed type before deletion: {file_path}")
        verdict = classify_owned_file(
            file_path, manifest, skill_base=skill_base, agent_dir=agent_dir
        )
        if verdict == "modified":
            kept_modified.append(file_path)
            continue
        if verdict == "unverified":
            kept_unverified.append(file_path)
            continue
        file_path.unlink()

    # 2. Selectively remove owned-module CPython 3.x bytecode only
    for bdir in manifest.bytecode_directories:
        root = containing_root(bdir, skill_base, agent_dir)
        assert_no_symlink_chain(bdir, stop_at=root, context="uninstall")
        if not path_exists_or_link(bdir):
            continue
        if not bdir.is_dir() or is_reparse_or_symlink(bdir):
            raise InstallError(f"Bytecode directory changed type before cleanup: {bdir}")
        parent_key = _path_key(bdir.parent)
        owned_modules = [
            f.stem for f in manifest.files
            if _path_key(f.parent) == parent_key and f.suffix == ".py"
        ]
        patterns = [
            re.compile(_PYCACHE_SUFFIX_RE_TEMPLATE.format(module=re.escape(mod)))
            for mod in owned_modules
        ]
        for child in list(bdir.iterdir()):
            if is_reparse_or_symlink(child) or not child.is_file():
                continue
            if any(pat.fullmatch(child.name) for pat in patterns):
                child.unlink()
        try:
            if not any(bdir.iterdir()):
                bdir.rmdir()
        except OSError:
            pass

    # 3. Remove safe recursive directories (e.g. .venv)
    for rec in manifest.recursive_directories:
        assert_safe_recursive_tree(
            rec, skill_dir=skill_dir, skill_base=skill_base, agent_dir=agent_dir, context="uninstall"
        )
        if path_exists_or_link(rec):
            # Re-check right before deletion: only the exact, non-symlinked managed venv.
            assert_managed_venv_path(rec, skill_dir=skill_dir)
            shutil.rmtree(rec)

    # 3b. Leftovers of interrupted runs, proven ours by the installer marker only
    if path_exists_or_link(skill_dir) and not is_reparse_or_symlink(skill_dir):
        assert_no_symlink_chain(skill_dir, stop_at=skill_base, context="uninstall")
        for backup in stranded_venv_backups(skill_dir):
            shutil.rmtree(backup)
        for leftover in stranded_receipt_backups(skill_dir):
            leftover.unlink()
        if _installer_made_dir(skill_dir / ".venv"):
            shutil.rmtree(skill_dir / ".venv")

    # 4. Remove empty owned directories deepest-first
    for directory in sorted(manifest.directories, key=lambda p: len(str(p)), reverse=True):
        root = containing_root(directory, skill_base, agent_dir)
        assert_no_symlink_chain(directory, stop_at=root, context="uninstall")
        if not path_exists_or_link(directory):
            continue
        if not directory.is_dir() or is_reparse_or_symlink(directory):
            raise InstallError(f"Owned directory changed type before deletion: {directory}")
        try:
            if not any(directory.iterdir()):
                directory.rmdir()
        except OSError:
            pass

    # 5. Remove manifest itself
    assert_no_symlink_chain(manifest_path, stop_at=skill_base, context="uninstall")
    if not manifest_path.is_file() or is_reparse_or_symlink(manifest_path):
        raise InstallError(f"Ownership manifest changed before deletion: {manifest_path}")
    manifest_path.unlink()
    if kept_modified:
        print(
            "Kept these files because they were modified after install; delete them yourself "
            "if you do not need them:",
            file=sys.stderr,
        )
        for path in kept_modified:
            print(f"    {path}", file=sys.stderr)
    if kept_unverified:
        print(
            "Kept these files because their content could not be verified as installed by "
            "Paid Ads; delete them yourself if they are leftovers:",
            file=sys.stderr,
        )
        for path in kept_unverified:
            print(f"    {path}", file=sys.stderr)
    print("Paid Ads (Claude Ads) uninstalled.")
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default="claude")
    parser.add_argument("--skill-dir", default="")
    parser.add_argument("--agent-dir", default="")
    parser.add_argument("--source-dir", default="")
    parser.add_argument("--python", default="")
    parser.add_argument("--no-deps", action="store_true")
    parser.add_argument("--deps-only", action="store_true")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def _raise_system_exit(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if not _is_windows():
        # SIGTERM unwinds like Ctrl-C so the venv restore and lock release run.
        signal.signal(signal.SIGTERM, _raise_system_exit)
    if args.no_deps and args.deps_only:
        print("Error: --no-deps and --deps-only cannot be combined.", file=sys.stderr)
        return 1
    try:
        if args.uninstall:
            return run_uninstall(args)
        return run_install(args)
    except InstallError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(
            "Interrupted. Any managed environment being rebuilt was restored or removed; "
            "re-run the same command to finish.",
            file=sys.stderr,
        )
        return 130


# Generated from the v2.0.0, v2.0.1, v2.0.2, v2.1.0, and v2.1.1 release installers
# (each run with --no-deps; every F record of the resulting ownership manifest,
# hashed). Format matches SHA256SUMS. Used only to prove a stale v2 file is
# unmodified before an upgrade prunes it. Do not edit by hand.
_LEGACY_V2_SHA256SUMS = """
a43400eadb64283c776aef7035de5e6a03f8adf4bffda09fa1780a8399c3f74f  agents/audit-amazon.md
a898c9a3f28d705a286a9e399450c56e9112dc7149057170c4989f4fd5f73ced  agents/audit-amazon.md
9b8e608ac2c246d55e30784616a2e8badff36a1ed0a27e7036cf73662691d158  agents/audit-apple.md
fee01f8de576c52123de888350a6560378aae07fd41fbfa3937594f0b68e0f70  agents/audit-apple.md
694027e02dbced9cad7a95af3cfad0ae07d210c2f385785c1af55ad78b114074  agents/audit-budget.md
b9f0f78d5bd2dc9185430ac11773636ffbcc602cb8255065a1f4f5a7ff56fee4  agents/audit-budget.md
080689f89cd60ec0c5a474402609b967353e20128d7ef2378e75d442e2c57e83  agents/audit-creative.md
29c0c78a728e4fe0bba00d8a03e776a478be2aecdf4384c8d02f348eadb06ba5  agents/audit-creative.md
5bd619f24f56ce28295b146ca89e22c2636c2d27d52b900ff7ff9a46c16f1c7e  agents/audit-google.md
947587a2e29cbcd3a7a79a8c245298b6bd3bef0ef45b3231e3b4fb635bd5ce3c  agents/audit-google.md
79352b9c9166f8722fda41140a531493eac5ea006f384ac89bfbcf0aa1cc2efa  agents/audit-linkedin.md
c3813300e464194713d059e4c1155b8a68f316b1b014a1c905b069781a339dda  agents/audit-linkedin.md
a6be52a89be8957d9d5401c509b7543afc7cfb26327b95a67cbe9ac6d6f7cc62  agents/audit-meta.md
c90ba7dbf90213b87f760d56d67d54f34a749b12673e442faa9a8be0b33a1913  agents/audit-meta.md
7c729af7543fb91cf887d18d29cbe5130e1447ae3370501fa37ef42957a982b5  agents/audit-microsoft.md
c9b1d316198454c9efad860b1b792fd20a82023aa4b78d51b8848ed9b6142c62  agents/audit-microsoft.md
195d7cc0ef27e27443bc1652d169a669d7afc3c7ebb2038bf0b26770d167760d  agents/audit-pinterest.md
44da1e0280cc801a3ca593d0ad8896aa4690e623999c5da1bc5728fafc164263  agents/audit-pinterest.md
d577f74ee1e80774eea6f4db46c62ef834e44d48926f3e4270a39cc21ded380e  agents/audit-policy-compliance.md
fa1cc1fb27a506f560f2f15ada63f7e1367f190f3298ea7c0fddf15c07c17082  agents/audit-policy-compliance.md
20c28d456fa308c79a165d9d13d77659bf0f96c7c34e34e7e686789a6104ee7b  agents/audit-reddit.md
72f23af30ab3bfb45d9dccc074ff0f32f449537ff86bff93504faef4a948fc75  agents/audit-reddit.md
17a059e4f111e5c8fb1270f5f19d0ab81b383a848d1cd9fc247b825e961d589f  agents/audit-regulatory-compliance.md
b607e42f00ca5ba6343278fe9ff160d23b4b199954cf1047a185da820d947ddc  agents/audit-regulatory-compliance.md
e74269a5cdb3673da40122e8c7a3d9004726cf8f86400a3b48bdfd3e2e536945  agents/audit-snapchat.md
fa02dabce38a7fbb99f87affe2228c7336ae0ecd5784c4a97592c545f0034858  agents/audit-snapchat.md
71b3385734aa5fd6a07cf849698cf11cafc974218d02c2a39e2748321d6801ec  agents/audit-tiktok.md
a1be9ef8d9867da2214b4822dd5e99a3e8779ce6dfaf34db74f409a00af4e36c  agents/audit-tiktok.md
0353791f493c906565a682aa4bd4ba2717510be38220cf83f79a7c22116afd21  agents/audit-tracking.md
90fe39499592f33b210fafe4995169059e221130985b84a8281fd4215b7ebc46  agents/audit-tracking.md
49f3324c38d6319849d90770d3ce3f3683123ba03809679c290fb06b18922e58  agents/audit-x.md
937d770d262bbfba40f15d5ddd5523e3c0a39c97f69726bbc3ccf8e8c2c3807b  agents/audit-x.md
3907127516641ac77e132c709ab7e0c994ad9c15d78d93b2c4c24e1af10cfcf3  agents/audit-youtube.md
784377401ff0f2827d90a91095cf532a8bd0dc1059e68e0a0cca0d9dfd4a9c4b  agents/audit-youtube.md
91cdbb5ecfddfe30f1adaa5b23d16ffb676f2d25ac00f52731469280686c2edb  agents/copy-writer.md
984cb959a5a8cb7b03acbcc8fb2b3dc101049fbe58f1e9c77c043de9552408de  agents/copy-writer.md
1c447651728fa4745784c87151d9d015825b33a81f094996dc5bdf8a8d8f869d  agents/creative-strategist.md
25f0c005940d840958ca2ab62a7b3d6fa3eda6f596c16975f6ceec03df114947  agents/creative-strategist.md
1317df03c5a6a4526471d2b4eb87904f85c7bd9438ccd8c0273c407f876dafa7  agents/format-adapter.md
755d511d3c588da902fe2056da16210693e8bbda2f11496dc5240c69026d010b  agents/format-adapter.md
679ac50ee0a5e394b78bd57c7deaa1834ac1776e8ed0c50f0d35aae6d6b25e8f  agents/release-verifier.md
b4114c3d5b3f7c2247959e4bc5c738df4c4bb527a1c2e4f3aa4c84d511aefa6b  agents/release-verifier.md
4c37ccf55aa9deb4db1b913b9c03f220bfee5ba9613a4f17b795459601323894  agents/research-worker.md
d80b2b55bb57ddd3c5b6d05101608b44f01ffcdd7b5793be4aa11a1cc6b9b69f  agents/research-worker.md
08619058e947b69976e9c4f6dab8084afb77496a2be55e37a9a6f8d768615b0b  agents/skill-reviewer.md
94dca812a931ec320cda453bb871c2e13f3133fd823739984391103240503347  agents/skill-reviewer.md
eea307d95889378a09aa1ce79e0f66438a9c24bbf5fd6dd74623a678c793e08e  agents/source-verifier.md
fea5892ac9bd64aaab9eafaafad42461020fa27a3a2a0e58ee27209932247f49  agents/source-verifier.md
fa0cb98d22fb6bad2d50172eff6c26fde3213fc0fd4ca090bab02a7100ea570a  agents/visual-designer.md
fb4e9b17abe9a16ddf2c02d3b03dfb1485a6dffe65e2fdd0e4444f5b3eea45df  agents/visual-designer.md
3e45ddc8e71df5d5b76c387aab31d935ad95a58cbaa4ec3524d529f93a0c42f2  skills/ads-amazon/SKILL.md
e1890c0cb3938472a426bb9e50e1740457d094ab5257d591a4804f0a5980bfc5  skills/ads-amazon/SKILL.md
3624c8848d7e833c4ae2cd7a33a856c639d0fd882eae91090744d2441b1d0d42  skills/ads-apple/SKILL.md
fbd3a496ccd0e1a58a0e84c741d328e6c5aad51e7b0f19dda4637bdc558f0393  skills/ads-apple/SKILL.md
e121015d4c2e09278c94954e959d3683e3a06ad3ea3259f972a358cf327896b4  skills/ads-attribution/SKILL.md
116af34f04c9f0ac92c09ecb9bcfad18ca68577e63a163d1ad833bfcae5401e6  skills/ads-audit/SKILL.md
d599927da30b8752ccf8091e7f07d70d8cba00dbde79b3d97a471aea68f9c515  skills/ads-audit/SKILL.md
4d5db971dee2dcf8fb37dc1e3d238d31c65d2dd83bf9ab6fd8640f77aa9bb80e  skills/ads-budget/SKILL.md
f5416bd786da49b4bee3a4eaf215fa8871e7eeafa8f5eebe1b5a811226dc2779  skills/ads-budget/SKILL.md
4e3bd1d01ce669cffb1a1fe74672ec320753ea3fcc194f5337976050ef75010b  skills/ads-competitor/SKILL.md
c91b9061ea7f24b93292365c39631d15afabcb9d6b3e994a75cf172ab1752bd1  skills/ads-competitor/SKILL.md
148da652ea7e495408d07d415227888bc8795e3573109f890225ce18bb520de0  skills/ads-create/SKILL.md
2fd9e7c8db76d5a52440d911a1653871d8fb027f0ecaf7c9373f5a520da859cb  skills/ads-create/SKILL.md
c0d440623877bc52bd97e7a197df09c49b014b7aa63bf2335e025806d98974dc  skills/ads-create/SKILL.md
4cf88555061246505d007be0014f57a5c8df11593599f53aa3d908235c56bfd4  skills/ads-creative/SKILL.md
99d62bffb751501af4b1ed58d58fb605e8778e9e493515a86f809eb72800d805  skills/ads-dna/SKILL.md
c7bf32613cd6a3f161115d9330785a005ebcb46939c711c261e6b05f9cd93849  skills/ads-generate/SKILL.md
0cf60bf1e579fce3250bee339b7e4c79a9ab31ce596d466e87880add99cdf4f9  skills/ads-google/SKILL.md
1319cc053cbcf9c34ec6fd86fe6c4edc69c8b6bc53cb9c733a00f1ee642d85d1  skills/ads-google/SKILL.md
82f0083ad202098e9814850b1031b0dce1650497fa6b37923b56f72b1c01a9a4  skills/ads-google/SKILL.md
3411fc6abc824fcff4946809eccf505853910d1433ef3c4d302d60a49ff543a8  skills/ads-landing/SKILL.md
d178024b94aba046f7eb67a4a1fd561590fd3a3f9855d829147df23820f62581  skills/ads-landing/SKILL.md
b1614308347ac705982ebeb54bb5e753251db3e4a71d15042ac6e8ab01d4667b  skills/ads-launch/SKILL.md
45cd90060dbd0470a6624d687bc4b4b661cef13b50045a3302bdc9f37679b1df  skills/ads-linkedin/SKILL.md
c62438c210727b929ea329cdb5275554fae63327a7248f542ea8d60e635f5269  skills/ads-linkedin/SKILL.md
b129b371f983c8f42e2ae8a22eb780b8248121dbf7128e00e9425a9947317fbf  skills/ads-math/SKILL.md
1e06b50f7d0a16cfd76371b752d9ad0ede7c6b59a0da7da66f8b48425c015ecf  skills/ads-meta/SKILL.md
291f3c9c1c8559c905c087b105ca67447739898acda7e0912c1414637baddc68  skills/ads-meta/SKILL.md
f907448e602beba288368df17a64d7a3c1def3469a8807db1fe4fd99c07a1e4c  skills/ads-meta/SKILL.md
32dd374016aa75e5904790ecbbbcecdf1b6c730f47b659bdc3df10c60f85e73c  skills/ads-microsoft/SKILL.md
fe5c7916aaf6814eee83727b0f48415ebb7ce216d11dcac0a4ed21fc528c3948  skills/ads-microsoft/SKILL.md
ffa46fc0720d97cf55b447928ae6d61b5867965190f7812e6324707ba8d60798  skills/ads-microsoft/SKILL.md
0f90d9d08718be0e5340a6301949976b87838fa1bafdaa06c7994790035b5972  skills/ads-monitor/SKILL.md
f1420bbdc71bfc45d8216e3522cd926f5846701eda0a26e9442e532ad63fd2c2  skills/ads-monitor/SKILL.md
0f8548e97be960827e14a06c6fff3fb3a40f84ec303ceb99c36706d3bda473d6  skills/ads-optimize/SKILL.md
ac42a9c63510e3ba734b0e162736535b3f6143f98375606793752438f4bf9ef0  skills/ads-photoshoot/SKILL.md
ab8be1dc5a6d10cd9f5de71fd595fa705d1cf47a925f1acb83638f59a445a792  skills/ads-pinterest/SKILL.md
bc9f711acea287e27933580b832395ecaa6bd8ba6ae8ac2dddcc0cc6b896c007  skills/ads-pinterest/SKILL.md
2705e32fc1910b9fca631b076a9f3401cc1f742b1c47b30316c9772902a88f56  skills/ads-plan/SKILL.md
590f8062e556b28a66a57f34e0cf4fae57a9f02d774e5cc475e687ef7e822212  skills/ads-plan/SKILL.md
ac2617f0d4761e5cd1b8b09144cdc67a6c72c793a26303034d0931d86c23b79f  skills/ads-plan/SKILL.md
d375e7ee92b22f99e9986b098fa3337ee1a13b4b107b69a0e79760b768bcac10  skills/ads-plan/assets/agency.md
9c74043f81e51bfe79373d80faa3ebc4658dd1eb0f6ca813b11152c34e71dcd4  skills/ads-plan/assets/b2b-enterprise.md
0699d4ec5c24dee1dd8c2abe9d41d8d574559d261dec75c7bee57bc2d6ccbaaa  skills/ads-plan/assets/ecommerce-creative.md
ceef8bd791a8c83512ca6b2ab948c6326778faf7dd8d9d941db03a8dfc92f488  skills/ads-plan/assets/ecommerce.md
d317bf65173cd221291085039a2f41f7172b9c5ec42b140ab8ce5486aeccd5d3  skills/ads-plan/assets/finance.md
55fd1afcae04d6e805f0c648722934bfbf80972d03d61157d63b7580c89e85d5  skills/ads-plan/assets/generic.md
36a19ce76365ca7f9a044aec390db702c1f01cda1f48972074f15065af85dff9  skills/ads-plan/assets/healthcare.md
7d677e2e5c206fc34c951d032a573450665f3bdefcc34e2160eba1ef4f2a507c  skills/ads-plan/assets/info-products.md
01e35477ec0b0051f49a900cd7a0728b40cf17c2a09c7643380f81831e114bcd  skills/ads-plan/assets/local-service.md
6c431dbea2b190719c35bd96d304e3382c5f3902a8deb66865e4f1acb216d411  skills/ads-plan/assets/mobile-app.md
cc0ce261d791f89a1a52eb565e96d6373a5070c87a6fbb6d55820e9bb0dc4ee7  skills/ads-plan/assets/real-estate.md
4f2d348bd5e754a117c5b603a45e61e51258e18d2f9f99d07e0a32e437a9094c  skills/ads-plan/assets/saas.md
4adf69f0a8cffef7a843b4f779ea32e59d21489eebfd66c42d7f9e0aa3d5f19b  skills/ads-reddit/SKILL.md
5eaf0e578137c6daceb2fb8e2b2a8ba32d9591f669615e0edbf5c981e321a79e  skills/ads-reddit/SKILL.md
3174b83b076cd5490f2ad5b9e731fc44f9b41b134ce689207162f4719ff9627d  skills/ads-report/SKILL.md
b9927d1b497fd2c883fee05383f15745c8a7d437300f534d85ba2e86208743e8  skills/ads-report/SKILL.md
3438ddc3e7c45e23c93222328f97f0a0b319c4c39c195873d989b62b50286fe5  skills/ads-research/SKILL.md
7be4b6009ff62a79a9a1dfa5885a24f75c850322643e80564ca2478810030883  skills/ads-research/SKILL.md
a0c090d8ec07d7f04f6f0029ad8704836985ce313d2e955351f3c6747e1beacf  skills/ads-server-side-tracking/SKILL.md
bfdd1c4bb95ddf49740b61a8c3d34e5a70fda98a58782434ec0b2aea8b812a2e  skills/ads-server-side-tracking/SKILL.md
67704bae892d5973063c3a782f9523abeb72158f39f5af8055f7b8a87d1865cf  skills/ads-setup/SKILL.md
a3d2763cc2034e6fbb001b2e1bbfbc1780943f894b944ceb9447fb08ca076163  skills/ads-setup/SKILL.md
189aff1955477c6b173963ae2a3f711b7a73a1d7590a02a8db9d93216b44dfe7  skills/ads-snapchat/SKILL.md
6720862c9d0a2c7daa463083d80ff2eba5a3eaa15ea9407e839cbf088d5241e5  skills/ads-snapchat/SKILL.md
5f1a0c5580f598927197b513540ef02570e2f14e5d045316ef10d779842ee0b4  skills/ads-test/SKILL.md
6f50b45e98deb81e6ab897ed6b64fef2b774a93b23d1e465692697b209918d75  skills/ads-tiktok/SKILL.md
793841c65be017a25344a531b6092dd7cbdf126b4062743956264211e5d68671  skills/ads-tiktok/SKILL.md
a61da0abd3e6f95c25b4baa8f505b2685f33a113bd779445f83f2b9a7dec75ca  skills/ads-validate/SKILL.md
ce1dba27a7f99ff78be30a050f492748a4a76bfe2b8b4c926a93cd9e621af9ce  skills/ads-validate/SKILL.md
10b342e81a76cbc08184029b3795735b065a1d09c33a977a1a3bf3dc1ed31245  skills/ads-x/SKILL.md
d3df9f01d2c02fd42992e8c92adc2b86d12980044674312161cd80cdccc2d449  skills/ads-x/SKILL.md
097147e4ae0efe062ac99cbe0fede874c5f94a6cc1ae6a486b9e50d02123558f  skills/ads-youtube/SKILL.md
4b08d58d0b7fad343bf20ba958bdab660a997c3365210e2e9336bbacfac5ac5b  skills/ads-youtube/SKILL.md
42e77a8b9eacac86a7b56c8f36becdc928b944444f0934664fd51781a2952814  skills/ads/SKILL.md
72fecd78dbe7610d943fc29fbf55c11f951d67f61a9bd53efa30ab6a72d99b40  skills/ads/SKILL.md
9ebffb0dc399f4d2539bad13afc3b665a2b017c3f66d2552190986b8661689e8  skills/ads/SKILL.md
ab62ecc33f6fb47911ee74ea591b4852f5d9faf7a37677e8a2f312743527b94d  skills/ads/SKILL.md
4a1c5ca363d7cfd2203b5aac30924dd55f37f54d086f5638822626bc1ea5ee5b  skills/ads/agents/openai.yaml
438af138bf3026e75d728d6518a2f5527449a9b3bfa00dc5655ff22541744b21  skills/ads/control-plane/COCKPIT.md
87483feb5951805d873c90844846ae4f4901e280b13af83ccb6263eecdbb6f7e  skills/ads/control-plane/PRODUCT_BOUNDARIES.md
69ebca85ede3d2c125cccadce220c75410d764a773346a4f63569740d27e86ff  skills/ads/control-plane/PUBLISHING_POLICY.md
c69e0321ae9b11c928387174fdeed8f47a4a0a74820771a74e6db5ac66520bbe  skills/ads/control-plane/README.md
9521d04f1fe891fafd87325706ca07e5d087695a8134bfee9da006ac06ec587a  skills/ads/control-plane/RELEASE_REQUIREMENTS.md
df82f01c4ca67a09bfbe0ebe3f298d5c2f92ff4df6d10b0b0f39304fa50fc3a9  skills/ads/control-plane/manifests/capability-manifest.json
9c8947d77ea10f77574ec453959896fdf6774052cdcc42374512ae8445dc041b  skills/ads/control-plane/manifests/claim-ledger.json
42d66ce11ec6ab9cddd96cf9ac3556591310799af6f27ce83359bea09b9dbd6e  skills/ads/control-plane/manifests/control-registry.json
a53d7a2c796788e208d5fc9d332df95f99b7e0bd640f9226a543723db7902d75  skills/ads/control-plane/manifests/data-lifecycle-policy.json
c1a6e7a1a49e1a6f6662a37f3f731dc7c30bc4ac247f34496fb58d50d7f7d66b  skills/ads/control-plane/manifests/external-runtime-dependencies.json
f74073454502aa885501ed4a53e494bc9e12043261f065e946df1854aebe2411  skills/ads/control-plane/manifests/maturity-status.json
d1c29d72baa70e5d611e327ea6ebc62b3f2a9c199812cd834970f055fb8a9038  skills/ads/control-plane/manifests/orchestration-policy.json
6704c201eb83536a45cda4dfeb0aa3d1bea9d2f83c18026971fa75e274115978  skills/ads/control-plane/manifests/product-manifest.json
f58444eecc66d09f846b96226b78b6b580dd504a0d322c0ccc30837e112a5431  skills/ads/control-plane/manifests/safety-policy.json
a567563ac3081da4df26b4785ade697c46383d3b6c782733a45731f2451f93e8  skills/ads/control-plane/manifests/scoring-profiles.json
cee50f3f06ca14ae5e98e71cb8216f457ff97c1dc19d241415c4779251549268  skills/ads/control-plane/manifests/source-ledger.json
19d6f7072a933a4597c18220c48465c3fb46593765183f4ed663e2053ff8bd3b  skills/ads/control-plane/schemas/capability-manifest.schema.json
b7262ec64da7af024d2599820e464de5cd187a8ba828e92df638a51a2a247a32  skills/ads/control-plane/schemas/claim-ledger.schema.json
3cf3a6d41a2b5094197b8de1e2027ed8ee859a91ed602be794275c6c6545a8a8  skills/ads/control-plane/schemas/control-registry.schema.json
6de13c2e1d8b0ac65c1bd6aade19bcf4bcc6d4c1df9066505606cf8121cb4ea0  skills/ads/control-plane/schemas/creative-worker-result.schema.json
990c852dadd8ec53f2870a97a9d3ebdee75ba71fc79b4f1370d395be9b9213c0  skills/ads/control-plane/schemas/data-lifecycle-policy.schema.json
a1b33f90922293db4b758ce18d975ceda6b4ca82e5ee8e82fb1b65c1ac976d5d  skills/ads/control-plane/schemas/maturity-status.schema.json
e7b9f2a7e58f0a821ea6c1c5bb4d7ee347b831c454c3de55eb9e936cb9b4dbae  skills/ads/control-plane/schemas/orchestration-packet.schema.json
f8c2e0111cc410851cb60917537b1304c7814a2c0331b0ad444f5537dad2d522  skills/ads/control-plane/schemas/product-status.schema.json
ef365fa3226c6bf9e103b106e9a0eb118e6127191fed7eb5d3353172f567ea98  skills/ads/control-plane/schemas/release-gate-report.schema.json
90998f7df68dd2f79bdfb1d5cd38f4dd2913edbf6dde4f4b2a485de385950375  skills/ads/control-plane/schemas/release-gate-report.v1.schema.json
c6ec1949191e949e8c87ab8cec85805b18e0ad2d965267f5419222c6e8100d26  skills/ads/control-plane/schemas/safety-policy.schema.json
8bd41c0e9598d3b0f3662e360144df787dc14ef83446d0a79bb054dcac7cc3e2  skills/ads/control-plane/schemas/scoring-profiles.schema.json
9fef1bbc4b679ca8666bfb227533466830f6e46b2e6761e6f4b9570ed5af5023  skills/ads/control-plane/schemas/source-ledger.schema.json
0008ac1fa05a8a91a0db9877022603a7b4c33019c5ff01658612aadad06e1f33  skills/ads/references/additional-platforms.md
14b321d2de9ad2562e573a8d0601161cd7394b5801a7eaf48f7cb88c03cd83c9  skills/ads/references/amazon-audit.md
5ee2ffbb3180eb683a34fa38df70f597a3b9aaec9ee01683f01f7a99bc168f2a  skills/ads/references/amazon-audit.md
ee5e042a0202e6585cca0eafd33606138071c766cada89c350f2a6faf2532c83  skills/ads/references/apple-audit.md
f114dd8b8af0bd39c439935a51c831b39fa62412fd13baacd3e4f22a3076c930  skills/ads/references/apple-audit.md
acac058a3365556c17e18b503224b7d0adb0f706e23108cbd42c3e59b1da4d73  skills/ads/references/automation-tier-classifier.md
793ac2554ca74c79aefad49297ddb0c35de099aa0202ee43e5646b4214e90394  skills/ads/references/benchmarks.md
45d8d51476dfd8bb4863142c0722cfa80e83621890b69197933d75fcce382eb0  skills/ads/references/bidding-strategies.md
70602e10289bb3b1bf226359c729cf30072432154b7cff42df075739cc00489c  skills/ads/references/bidding-strategies.md
88388182a2fee9c7063bede946a0a5b91f50797a9e4b56cad9b95c09e0d213ef  skills/ads/references/bidding-strategies.md
db57270f15f26658210e2cd4992c083eb4fabadd74f7c81876f6824e48b89130  skills/ads/references/budget-allocation.md
6d2b79258fef8e435a327fae889b78c9a29c240d5851646b34ab9f7f36d68791  skills/ads/references/compliance-requirements.md
7be84847ac0cd559eb3a1cf01830b52578d7815e13189815868f65adb4b9e53d  skills/ads/references/compliance-requirements.md
cf9d969d6a76b6788acb20c02152d7906c3c33f9d14fb29b65fd00feb2549b73  skills/ads/references/compliance-requirements.md
4af68d24faca250512e4475fe8b9477eb23506de54a5605d356d2722daee64aa  skills/ads/references/compliance.md
b2067d84522244b14319b89674ab44eec3f45e06f573619a45f3fb8f213f7d26  skills/ads/references/compliance.md
fef712af4fe91eecf1a226bad258cccec7e0eca7858bb6eb40987189ed85684d  skills/ads/references/compliance.md
1bb26ad7f495032edf0fd5d00ae11c1f8de73501ba79c35d4ccd7a59bdd946ef  skills/ads/references/conversion-tracking.md
691b62271bef064898fa4b2b4c14dbc2b58f0d12b68bac7dbc8fbcf5cab5e81b  skills/ads/references/conversion-tracking.md
eb54840465a3e6debf870062b1bdc534b5ff6bbfb87a7ccc3b42d68cca397992  skills/ads/references/conversion-tracking.md
f3acff06cc46703c7e819a70034d97ea62ca2c2690ddb571e5bca688c4474b60  skills/ads/references/copy-frameworks.md
028ae0f17379d7fa504964bc9222b73c30883811f1c9908f3fbfd821b3e097f8  skills/ads/references/creative-source-registry.md
10d6c07ffa570166aa9c6e3de12c7087d275e5ebfe1f6969df51efc33452649a  skills/ads/references/gaql-notes.md
2860285f983b6e88b61fc03afaabb6f9300411dddfbee3376b16b6cfb7e4afb1  skills/ads/references/gaql-notes.md
541ae6f3831c9fee0b00158a6f633a86008965e2f2e183f8fa664910e53fc346  skills/ads/references/google-audit.md
a4f0f088e40e5dc9dd1c1a29cd363fc4e2ae64dae62c0b557a45bd8f3b41d373  skills/ads/references/google-audit.md
f2ca2a41634e5f972b22f4f7fb2e056108fedc579bc2c191c214aa1392970f9e  skills/ads/references/google-audit.md
19dc49b02cb5fb987e5dbc8fcfba45ab8266fd00d8328b6c1e9d03656b64b51e  skills/ads/references/google-creative-specs.md
3a750ef89d3407556adb6fd486b09be7f06b3a39bb6f0c53ca764dfb9221a607  skills/ads/references/image-providers.md
5d046f150a34dd205913f363951952ff011bc1cdf7ea4d2a5257ef2308eb5459  skills/ads/references/linkedin-audit.md
cee128aaf8ae9a98e2f4357355d1336e7d5eb30d7e66adf565c7f71a615ef474  skills/ads/references/linkedin-audit.md
2d05a0979d5242ab4e5569b12298f8cd98e759061896c7d8e17a05c3958cd6b7  skills/ads/references/linkedin-creative-specs.md
0739e2e9e691b4551da516a0b924ebf3e9e67c7b0e54a1637acc71731733983f  skills/ads/references/mcp-integration.md
47a861e057207a52e10dac44e1d9817d47c4ed70c5201b1e8a9320f78cc1fdfe  skills/ads/references/mcp-integration.md
f54067f158fe25e10fe4bc4c781b268c14c6299ed55a078cd402e6a703ec7ec9  skills/ads/references/mcp-integration.md
1fa0d2c9b52e4f784069de1b5ef7a5f2c1c2e6a464264c2da2cf4eb014f88ee4  skills/ads/references/meta-ai-stack.md
65214adb30a9473920be38a37bd6e6178e45fb453eab369de9a1da45864f2c58  skills/ads/references/meta-ai-stack.md
9202022581046fc598fa2a8ebd222eb7fc5af67faf900865907b360f8af9684c  skills/ads/references/meta-ai-stack.md
26979ad229332f2ed888e21df9b7052a5f826f45bd902910bb7091b1e46f3cef  skills/ads/references/meta-audit.md
7381ccd5111f9ae453cbb8ff74f3ee55c4050809ec86b075b6d9645e195b1a80  skills/ads/references/meta-audit.md
8b32cbc92f9353686d2dd89e3e437971a7af65421b85ee40be13389cb24bb5c9  skills/ads/references/meta-creative-specs.md
06b3bddef122c31a8775b8a572d523216d9c9d11eebb673b003b457924112a74  skills/ads/references/microsoft-audit.md
c8502d348c18e40f89954fd492d98e12eb865f10051b16df49125d4b7a8dc41d  skills/ads/references/microsoft-audit.md
132f15475f6bd64a7f3819956429bafd0b45e3d1d04bf9a4ff2c355cafc423f0  skills/ads/references/microsoft-creative-specs.md
18a5101c5eac6a6e24846bb43efa8ea0943b150f88fc8b931ec661391e055e8b  skills/ads/references/pinterest-audit.md
bd840a3b4642294d4ac4bf7c666490ca08af463dcc987aaf32b80006e2ab7414  skills/ads/references/pinterest-audit.md
1e1f1db3887c1132c48523f75bb939b561e9ecb3e5e8c9ad7eedbc5ee5142958  skills/ads/references/platform-specs.md
95c78d0f75af61f80d34855943856be6f2c335fc94b44afcb257ac8a9b74259b  skills/ads/references/platform-specs.md
c80c1d67c41d2f220c8ea4d3bcf91b3ba82208e0024adc2b1b08f00ea0aedd58  skills/ads/references/platform-specs.md
46a543c20c930ec62b2f60257c12b27a56e8cf0c1c98cdb40a241827c813765c  skills/ads/references/prompt-patterns.md
46ed3720c513ad7549931dfb96d731b572ba849fa8d8b8dc09ab670b1a2ee58f  skills/ads/references/reddit-audit.md
6b1bbb44c7cc237143051ce6fdb729fc4d94e534bea3deac60eecb7f15cbe65c  skills/ads/references/reddit-audit.md
65830c4d54252d768450ec709e8a6480fb04db828dbc28bcee775ffaa9c510a2  skills/ads/references/scoring-system.md
a425ce1aa550ddeac9de86eda465fb0247160897dbeaf1106653b946b725035d  skills/ads/references/snapchat-audit.md
bb5b345ce08b51f9b2f78e25cf162f947c2f60a8dc9cbc14c2dc9a6ffc29e1ea  skills/ads/references/snapchat-audit.md
4563012dd531092d2e5f80cd0202b5e5c739d103f3c0330eae77613511aa5d62  skills/ads/references/status-contract.md
dcf617715b2c807b84a52d076efc85c463e9ed3ed29ee8a02f07a8aaa5441bc6  skills/ads/references/thinking-framework.md
8858fd5749bcef308373d37ebc9d64c69eebd235318f1746258a0563bcd18c49  skills/ads/references/tiktok-audit.md
af5478f2b301dd8531f70f0a5c3da7fe1d882b5b9bfba72eb522f159612593d5  skills/ads/references/tiktok-audit.md
860d1aa9b7cd93b4ad621a35d3784ca162bc5e5c87164e672850421112ad0b96  skills/ads/references/tiktok-creative-specs.md
1ff93c3da63fb27278b7388c2de106163ed799be831399c6094463d0357aa8c5  skills/ads/references/voice-to-style.md
13a52217ef911eed17b61d503aba8b56c9ce45a20d1e83f02e367f1979ec8035  skills/ads/references/x-audit.md
92fa5a98ff1e0c1a43d8e7b667494cb49eedca53ae46db553f5c37195ad9e500  skills/ads/references/x-audit.md
4e43ee132eabfb01fdda79b4a9817eaf560a0e431cfc2a1b9fa45921e21b080c  skills/ads/references/youtube-audit.md
b795934abdc3a03118bcfc261b27d48c278fb1b8faf4d6fa2cfb8dd93daa7b70  skills/ads/references/youtube-audit.md
698ac98fcd9ad7c6cc6a61d4ff6682efeeff5f9a68b05a82d0b030037bd14c66  skills/ads/references/youtube-creative-specs.md
8caa670abf1d36dceccbbd5324227d4a4ca5008b9778f44b81aabe42d452ac83  skills/ads/requirements.lock
e0b1e2ef7cbd458533def98798bc6f6848d82bd28add7e28e6a41af7dbfbecd0  skills/ads/requirements.lock
236c2297438c9e063e426ed482b1cb6bb28f417e972ccf1c007c637e12b92361  skills/ads/requirements.txt
fb91198e1b101702d40bba0e6cf5bcf84cf8a89d2ad92725267ece09c78a2ad1  skills/ads/requirements.txt
5d17f8af6c22e74ae6c1c77c08ba4b4af8259365e6e7803827af354bd802f5e4  skills/ads/scripts/analyze_landing.py
ca1929589180d9c55a0f39059274d507486565dcd45d66a454abdb08ce70be3a  skills/ads/scripts/analyze_landing.py
aa673e31a2baa0f2c1b799fe1e439467838d361b7a4dd7052fcd7570ea6dd117  skills/ads/scripts/audit_dependencies.py
8da62ed66032c6d4f81296a597ee134b32bcb5a62dd15933632f1df311fe4c7c  skills/ads/scripts/audit_ecosystem_live.py
3cf11d3640830703df1c5f96d54fa704e5e4edd033bbe04721f49833bdd524d1  skills/ads/scripts/build_control_registry.py
46353b04707b1e047fde7d8626f061bb12f0f5494816033e44865be08972f10f  skills/ads/scripts/build_control_registry.py
cc55bf74cec052d2ed6b0e607a4338b6ca2adbe4bf085040ee679df5c4e1b24d  skills/ads/scripts/build_control_registry.py
c672f5f9d5890540ae09b7cd24face081bad6852be1ff83f94e85c381560fba8  skills/ads/scripts/capture_screenshot.py
5192e1b8128d3bc871ac57bb9168085b2c4a07a4dd77faf8f940e373f06ca7ad  skills/ads/scripts/claude_ads_core/__init__.py
9e1c9ae3b76661bb058606effc397b91c26286c1e54883e48b51c0c3f128f9d5  skills/ads/scripts/claude_ads_core/__init__.py
935a1c1166b0c1ea35a82256345000bf2c73ded718d77773bc27a71ecce28f7d  skills/ads/scripts/claude_ads_core/__main__.py
88445df2c19170b1b2cd62f2a70bc79ac639e6e2f4f48cec0964bfc092099cde  skills/ads/scripts/claude_ads_core/adapters/__init__.py
c7ee5bd71896a0d7cd73021473cb713925173046787419a0810b0f9024925528  skills/ads/scripts/claude_ads_core/adapters/base.py
b21b2b656d2163673afb5a6d38c34dfa6dd5c105dd8db366e14b186354c790c9  skills/ads/scripts/claude_ads_core/adapters/csv_export.py
6ba1cbd02eb2a5e5ad871f8ae2e40062555c6a3de8f3f679779f8d01f69760f0  skills/ads/scripts/claude_ads_core/adapters/mappings_v1.py
9d3183dbd52fd44a6743502d7b52154d8fde2cbc78cd7191ebbea352e28c96d9  skills/ads/scripts/claude_ads_core/adapters/mappings_v1.py
c9037e30e781d6e7225f0445afa6ff256d3c61f5fbcb4120e883796de8affbeb  skills/ads/scripts/claude_ads_core/adapters/mappings_v1.py
5863b07bf5426d233d659208591f08c4cc6f529683a347f98d3ed046372a34a3  skills/ads/scripts/claude_ads_core/adapters/native_export.py
d6b70ac75652f830122c8084bd20e4792b04f19cd49718667430b0c51bf5d53a  skills/ads/scripts/claude_ads_core/adapters/native_export.py
511d57f5a5e1ca817988b0b2a1e6becf2d74101e2bc52a51f4b5d3d544d49ff2  skills/ads/scripts/claude_ads_core/cli.py
6cdc0d4a84a1cd1c6aa53d9043648fde8ef63b17455de11804dba9c144514245  skills/ads/scripts/claude_ads_core/cli.py
fbbe68739e34cabb741fc0e3a9a743b04709cc692dc9c02c612bd93f436036a0  skills/ads/scripts/claude_ads_core/cockpit.py
cc86c9bc863412038f4c36c2b0b4436b76b1091c6fd259192f936ad5c992e4a5  skills/ads/scripts/claude_ads_core/cockpit_contracts.py
cc54d67d80230b24adfd5337777230d14f3684b31f9f88880efb7f339fad78bf  skills/ads/scripts/claude_ads_core/cockpit_demo.py
24e96a6a9ecdecb20e351673a500772666a85ae61025e42bc112deb181683bae  skills/ads/scripts/claude_ads_core/cockpit_io.py
81ee52bc1d1b027d4c196191ce388fdfbd53ea10de01c6c0726b0d0ffc01a67d  skills/ads/scripts/claude_ads_core/contracts.py
ab4e9a4ae952c5a41c2b0f13ef326eb7c12d999e257eb891d78b1b9c966311cd  skills/ads/scripts/claude_ads_core/contracts.py
62175daaf81bd91247f4a2114464a68a8cdde44a8d207aa8b5b3d445ca2f81f8  skills/ads/scripts/claude_ads_core/control_registry.py
ed800b9042d290cfa5cc4dce8f002abe12df15eb6e9f5fbafa8afda0a3b3a203  skills/ads/scripts/claude_ads_core/control_registry.py
3f599775d144f8fc6147f14b19a4cbe0a7c7491daf0a5d4b331e6a2388f8767e  skills/ads/scripts/claude_ads_core/models.py
8839ff71a749cf6746fff8e949affdb9098102568b3c54d709d4bc4070ee31f0  skills/ads/scripts/claude_ads_core/models.py
85360094e35ca420ac0d115d2ecde3fcf59e505658c62d36da56d2b05923c0c0  skills/ads/scripts/claude_ads_core/orchestration.py
deb917cc4ff4bc0a910f87afe3e171f6515455861ef7162e3fc9ebdc88b36f72  skills/ads/scripts/claude_ads_core/policy_root.py
02b4c32c16f9ca936ede8eaf4a10857f75117603004689964b11b02af2c1add7  skills/ads/scripts/claude_ads_core/product_status.py
c8f76c814b4cdf673ac3434f8e7cead823109c1249c2bf9dd67d3a8f6622e246  skills/ads/scripts/claude_ads_core/product_status.py
39f2f835e9c52d82f9f841f54ba42beb40dc04546823c056ba283da5dce91e14  skills/ads/scripts/claude_ads_core/report_policy.py
396e88d6d1e458db1d23760fd889831b9862ca879cd957e8f61a39f878dca9ef  skills/ads/scripts/claude_ads_core/reporting.py
b70b07356fb9ea1708f71bf15451bf51894d96d36530aef29c9b14fe355dc20a  skills/ads/scripts/claude_ads_core/reporting.py
f633474ed5463a10a45583bc40140a44811d557373b824b82bddcde73879ab03  skills/ads/scripts/claude_ads_core/reporting.py
0808e05bb8bab567dbf05f85fd41c21ea94240d0ebac0d1f0b532a9425e1ed23  skills/ads/scripts/claude_ads_core/schemas/v1/account-snapshot.schema.json
83b862e0d5d5e29ae0d9d8c35feb64e7473abdbfd651158a324085f5d795de73  skills/ads/scripts/claude_ads_core/schemas/v1/audit-worker-result.schema.json
0d0bad9901ce1b4f36933bbec2ee22f164edfafeda126fb077214a9d7267f967  skills/ads/scripts/claude_ads_core/schemas/v1/brand-profile.schema.json
0c84382ee610caed954c46ceeed848ff3bcdfc71dc0e9067853dfda93dd50c88  skills/ads/scripts/claude_ads_core/schemas/v1/cockpit-action-receipt.schema.json
4708a15c58ea2d6bd3a294a650f2e39438d923d30b9101b989b4da918f5c40d0  skills/ads/scripts/claude_ads_core/schemas/v1/cockpit-index.schema.json
e60d54979ad1783706c80dba3ca849f06c46545a3796d5ba355c825ae8e2bfce  skills/ads/scripts/claude_ads_core/schemas/v1/cockpit-snapshot.schema.json
653184c706fbbbdd11c2a4f9a57eeb26df6d1a8817e66887454b7e5d06783a89  skills/ads/scripts/claude_ads_core/schemas/v1/control-definition.schema.json
fc8e4b8982636afc082eca5a2e6ed021b88198fc0eb337b67fabe1cceedd437e  skills/ads/scripts/claude_ads_core/schemas/v1/creative-brief.schema.json
cd2166b4dfef05e33dabde64357403186bd481cbde3cf96de06c48c94e92fa53  skills/ads/scripts/claude_ads_core/schemas/v1/data-lifecycle.schema.json
425f41289f4ee32d84c349e813c93d32f4e847e08c9b1b36a1ba42c10616282c  skills/ads/scripts/claude_ads_core/schemas/v1/experiment-artifact.schema.json
4fe791da2f37aa251f56a34dada3e879dc03a7711bd5235fd1e2220926d669d7  skills/ads/scripts/claude_ads_core/schemas/v1/finding.schema.json
ff05ef16d14547584f9bf919ddc1a91b231c39e8763401d113d1aad682576251  skills/ads/scripts/claude_ads_core/schemas/v1/finding.schema.json
a474069bb82f8c5ece72bc9664c26096c652de03428ccfbc2d15e946e6ed1ab6  skills/ads/scripts/claude_ads_core/schemas/v1/generation-manifest.schema.json
5c023d99705492515349be10e4aaf1bded7a5c5092b3da38447f4c64bad22bd7  skills/ads/scripts/claude_ads_core/schemas/v1/media-plan.schema.json
95abe71e25107e981df2dae55a105d1f73300cddae04ac3a8cac432600ea0211  skills/ads/scripts/claude_ads_core/schemas/v1/monitoring-bundle.schema.json
02d99083c8e17adc79075bfd42b5240f192d4ed015017da58116e6cc1c501821  skills/ads/scripts/claude_ads_core/schemas/v1/mutation-plan.schema.json
0ff134d436a221bdf106c5b3f23fcd8d417ebbb7f6298f995fdba883ffe346ef  skills/ads/scripts/claude_ads_core/schemas/v1/orchestration-gate.schema.json
54154ae77b0661cc7a208705c4e9f2224f4ffe67d1a7b3f482be11a303122125  skills/ads/scripts/claude_ads_core/schemas/v1/orchestration-result.schema.json
84235696b31294efa8c479f07a449ea8f2094250edf7a054c007f8eba45a6893  skills/ads/scripts/claude_ads_core/schemas/v1/orchestration-run.schema.json
8aca6eb07bcdb82fb330c34c06ed4d304e078bff71265461916c6bcae992961a  skills/ads/scripts/claude_ads_core/schemas/v1/orchestration-task.schema.json
9c27275fdaf0fcdbda9c21e854c8fdcc02165b2d654709bfab7012f2e2fd98f7  skills/ads/scripts/claude_ads_core/schemas/v1/report-bundle.schema.json
d21df638d17cb7e624c9816670f090712a49f36f8d345ad2f72b8b0234196c0a  skills/ads/scripts/claude_ads_core/schemas/v1/run-manifest.schema.json
5b4a3f48896b5aecd98dfb16e5b69b4e0aa2939622d4cc5a674f3052d8949891  skills/ads/scripts/claude_ads_core/schemas/v1/setup-profile.schema.json
dc26803508e7ca1ec68ff146954c6585628a88f08a56308d0fb4b51dbf5a8012  skills/ads/scripts/claude_ads_core/schemas/v1/workflow-common.schema.json
28a031764e46e5668a04e2a13a9b0920ac06083df0afa4721330747455a9d11f  skills/ads/scripts/claude_ads_core/scoring.py
d03cf62ffdbb710fb5c2648d1fb92f5eaecd2b368fbf788b96810995f83da8b5  skills/ads/scripts/claude_ads_core/workflow_contracts.py
7767e500679ecfaf3125531a32224c037d0feeda055a0d9a10ca25111d87125d  skills/ads/scripts/claude_ads_core/workflow_models.py
e44dcc5763ae55efecc43cf4d69424923297a463e29237d17e0143b2d01e7397  skills/ads/scripts/claude_ads_core/workflow_models.py
0a89a45828479b685f46dbec8b5e5bad785243e90c0ab1562a0643c65beef3f1  skills/ads/scripts/fetch_page.py
711a421e050c1656c110aa2d0027d97b0c084f5e29c208b11bd2cb8f410056ee  skills/ads/scripts/fetch_page.py
c13965dcc22500b7814827657f0eed3907e399e197e0a9b5f763f4e4f476ab35  skills/ads/scripts/generate_image.py
d5524531d48327a7e67abd135de53e62743ea2f31c436808c33c163a9d47eeb2  skills/ads/scripts/generate_image.py
fba269a11da35334a2b967d0326131e3131c3e163c25e2399da50f08f86ad3f3  skills/ads/scripts/generate_image.py
07198043f81be5dd27242dd098a78a985db77c202ee32bd8b3e233e81bafae32  skills/ads/scripts/generate_report.py
2943ac5011b9b1ada9a50578a6d00c137a07f3c083b89c85766a634fab7caa22  skills/ads/scripts/generate_report.py
324b0fd5a42aae981f07cc4643848b5e08d0a72a601a10c559f20f3a0745d8d6  skills/ads/scripts/generate_report.py
5f3b9c99bb68642cafffad2a9dd2874e8c7b66db35da31e150bb72aa433482fe  skills/ads/scripts/generate_report.py
a9aaf7a97113dc962fca960e7694d70572cf16d7bbc68d53505e98cffa00be63  skills/ads/scripts/generate_report.py
45403023affe0330dcceb7d143cc279a0974c08457aaaad33ceff1bd0ac347c1  skills/ads/scripts/package_cockpit.py
3b40c92e38d469e29f42a90f9a0d69e618c7db9926ab6573c14cf6303641373b  skills/ads/scripts/release.py
4f4fd1ed2ee9242c025b96b9cdd8916f5a91fa6e427bfc6f6d96955bd9500145  skills/ads/scripts/release.py
d794f9d987d37d4e9bf9a82e6925e75003c400920b3f7dda8a3e6c9667b57e8d  skills/ads/scripts/release.py
d3403fd3f9efc06567f58530d7e9da1abc294eed5e76b133aa8926f573f16c00  skills/ads/scripts/review_evidence.py
417d4cf3e52051a9f437413731be0c67a1c82c033def1a1ee63139ff36082806  skills/ads/scripts/url_utils.py
84c467c7285b7969e6382930bd53b93db1e65ba1235cca59df4fa86eab2ff30b  skills/ads/scripts/verify_managed_install.py
1122739eeadaed9c6fbf94344473405d1788e8e70aec1bf8c2ed2e4ea6699b99  skills/ads/scripts/verify_target_lock.py
f33c00c3391eeb5bfc7769997a4f9272c712269b0c64b61c0d45c49e29f1d78d  skills/ads/scripts/verify_target_lock.py
25e5759cfea4484f4e92ea1557c6c8741627a476b1f4cd50c98f24b533f2cf5a  skills/ads/scripts/write_install_receipt.py
34074462d63d86cf250c78e55649cd27a757ff629110d5d377753811d64730ed  skills/ads/scripts/write_install_receipt.py
63e381070229df26dfef89fbea3f8be40ebc730d9ab857ad50fd3a76e997d814  skills/ads/scripts/write_install_receipt.py
"""


if __name__ == "__main__":
    raise SystemExit(main())
