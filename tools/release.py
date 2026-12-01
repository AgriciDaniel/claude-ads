#!/usr/bin/env python3
"""Audit, generate build-time SBOM, and reproducibly package Paid Ads (Claude Ads v3)."""

from __future__ import annotations

import argparse
import ast
from datetime import date, datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import uuid
import zipfile


PLUGIN_DIR = "plugins/paid-ads"
COMPANION_DIR = "mods/claude-ads-cockpit"
MARKETPLACE_PATH = ".claude-plugin/marketplace.json"
PLUGIN_MANIFEST_PATH = f"{PLUGIN_DIR}/.claude-plugin/plugin.json"
PLUGIN_ICON_PATH = f"{PLUGIN_DIR}/.claude-plugin/icon.png"
COMPANION_MANIFEST_PATH = f"{COMPANION_DIR}/.claude-plugin/plugin.json"
COMPANION_ICON_PATH = f"{COMPANION_DIR}/.claude-plugin/icon.png"
RUNTIME_LOCK_PATH = f"{PLUGIN_DIR}/requirements.lock"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

RESERVED_PLUGIN_PREFIXES = (
    "claude-",
    "anthropic-",
    "anthropics-",
    "cc-plugin-",
)

# Temporary legacy marketplace entry (owner decision for the v3.0.0 migration).
# The v3 marketplace keeps one entry named "claude-ads" that points at the frozen
# v2.1.1 tag (immutable; also the tip of the frozen v2 branch), so existing v2 installs
# keep resolving after a catalog refresh. The
# name uses a reserved prefix, so it is allowed only when the name and source match
# exactly, only inside the marketplace file, and only before the expiry date. On
# and after that date the audit fails until the entry is removed. Plugin manifests,
# release packaging, and release-manifest.json never accept a reserved name.
LEGACY_MARKETPLACE_ENTRY_NAME = "claude-ads"
LEGACY_MARKETPLACE_ENTRY_SOURCE = {
    "source": "github",
    "repo": "AgriciDaniel/claude-ads",
    "ref": "v2.1.1",
}
LEGACY_MARKETPLACE_ENTRY_EXPIRES = date(2027, 3, 1)
LEGACY_MARKETPLACE_VALIDATION_STAND_IN = "legacy-v2-entry-under-validation"

PORTABLE_SKILL_FRONTMATTER_KEYS = frozenset(
    {"name", "description", "license", "compatibility", "metadata"}
)

PACKAGE_PREFIXES = (
    f"{PLUGIN_DIR}/",
    "assets/",
)
PACKAGE_FILES = {
    MARKETPLACE_PATH,
    "CHANGELOG.md",
    "CITATION.cff",
    "CONTRIBUTING.md",
    "LICENSE",
    "README.md",
    "SECURITY.md",
    "SUPPORT.md",
    "THIRD_PARTY_NOTICES.md",
    "docs/cockpit/user-guide.md",
    "docs/cockpit/compatibility.md",
    "install.ps1",
    "install.sh",
    "pyproject.toml",
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-dev.lock",
    "tools/package_cockpit.py",
    "uninstall.ps1",
    "uninstall.sh",
}
PACKAGE_EXCLUDED_SEGMENTS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
PACKAGE_EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
PACKAGE_EXCLUDED_PREFIXES = (
    f"{PLUGIN_DIR}/skills/ads/research-sources/",
    "ads/research-sources/",
)

NON_GIT_SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    ".pip-audit-venv",
    "dist",
    "node_modules",
    "target-evidence",
}

SENSITIVE_FILENAMES = {
    ".env",
    "credentials.json",
    "service-account.json",
    "service_account.json",
}
SENSITIVE_FILENAME_PREFIXES = ("credentials", "secrets", "config.local.")
SENSITIVE_ARTIFACT_SUFFIXES = {".db", ".log", ".sqlite", ".sqlite3"}
CREDENTIAL_SUFFIXES = {".key", ".p12", ".pfx", ".pem"}

TEXT_SUFFIXES = {
    ".cff",
    ".css",
    ".csv",
    ".html",
    ".json",
    ".js",
    ".mjs",
    ".lock",
    ".md",
    ".ps1",
    ".py",
    ".sh",
    ".svg",
    ".ts",
    ".tsx",
    ".toml",
    ".txt",
    ".yaml",
    ".yml",
}

SECRET_PATTERNS = {
    "private key": re.compile(
        r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----\s+[A-Za-z0-9+/=\r\n]{40,}"
    ),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    "Google API key": re.compile(r"\bAIza[A-Za-z0-9_-]{30,}\b"),
    "OpenAI API key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b"),
    "Slack token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
    "JWT": re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
}

PRIVATE_PATH_PATTERNS = {
    "Unix home path": re.compile(r"(?<![A-Za-z0-9])(?:/var)?/home/[A-Za-z0-9._-]+/"),
    "macOS home path": re.compile(r"(?<![A-Za-z0-9])/Users/[A-Za-z0-9._-]+/"),
    "Windows home path": re.compile(r"(?i)\b[A-Z]:\\Users\\[A-Za-z0-9._-]+\\"),
    "personal tilde path": re.compile(
        r"(?i)(?<![A-Za-z0-9])~/(?:Desk"
        r"top|Documents|Downloads|Dropbox|Music|OneDrive|Pictures|Videos)/"
    ),
}

# Construct internal codename detector without embedding literal codename tokens.
_INTERNAL_CODENAME_RE = re.compile(
    r"(?i)\b(?:" + "fa" + "ble|" + "brain" + r"stein)\b"
)

TYPOGRAPHIC_DASHES = ("\u2013", "\u2014")
DASH_HYGIENE_PREFIXES = (
    f"{PLUGIN_DIR}/",
    f"{COMPANION_DIR}/",
    ".claude-plugin/",
    ".github/",
    "tools/",
)
DASH_HYGIENE_ROOT_FILES = {
    "AGENTS.md",
    "CLAUDE.md",
    "CODEX.md",
    "CONTRIBUTING.md",
    "GEMINI.md",
    "README.md",
    "SECURITY.md",
    "SUPPORT.md",
    "install.ps1",
    "install.sh",
    "uninstall.ps1",
    "uninstall.sh",
}

WINDOWS_RESERVED_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{number}" for number in range(1, 10)),
    *(f"lpt{number}" for number in range(1, 10)),
}
ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
SHA_40_RE = re.compile(r"^[0-9a-f]{40}$")


class ReleaseError(RuntimeError):
    """A release gate failed."""


def _is_git_repo(root: Path) -> bool:
    if not (root / ".git").exists():
        return False
    result = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=root,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return result.returncode == 0 and result.stdout.strip() == b"true"


def _git(root: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise ReleaseError(f"git {' '.join(args)} failed: {message}")
    return result.stdout


def _walk_non_git_files(root: Path) -> list[str]:
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in NON_GIT_SKIP_DIRS and not name.endswith(".egg-info")
        )
        base = Path(dirpath)
        for filename in sorted(filenames):
            if Path(filename).suffix.casefold() in PACKAGE_EXCLUDED_SUFFIXES:
                continue
            rel = (base / filename).relative_to(root).as_posix()
            found.append(rel)
    return sorted(found)


def tracked_files(root: Path) -> list[str]:
    """Return tracked regular paths in a Git checkout, or walked files in a non-Git tree."""
    if _is_git_repo(root):
        paths = _git(root, "ls-files", "-z").decode("utf-8").split("\0")
        return sorted(path for path in paths if path)
    return _walk_non_git_files(root)


def discover_files(root: Path, *, include_untracked: bool = True) -> list[str]:
    """Discover auditable files in either a Git repository or an unpacked directory."""
    if _is_git_repo(root):
        paths = tracked_files(root)
        if include_untracked:
            created = (
                _git(root, "ls-files", "--others", "--exclude-standard", "-z")
                .decode("utf-8")
                .split("\0")
            )
            deleted = set(
                _git(root, "ls-files", "--deleted", "-z").decode("utf-8").split("\0")
            )
            paths = sorted(
                (set(paths) | {path for path in created if path}) - deleted
            )
        return paths
    return _walk_non_git_files(root)


def _companion_package_files() -> set[str]:
    """Read the companion's curated allowlist without executing its code."""
    helper = Path(__file__).with_name("package_cockpit.py")
    if not helper.is_file():
        return set()
    for node in ast.parse(helper.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "RUNTIME_FILES"
            for target in node.targets
        ):
            names = ast.literal_eval(node.value)
            if not isinstance(names, tuple) or any(
                not isinstance(name, str) or validate_portable_path(name) for name in names
            ):
                raise ReleaseError("companion runtime allowlist is invalid")
            return {f"{COMPANION_DIR}/{name}" for name in names}
    raise ReleaseError("companion runtime allowlist is missing")


def package_files(paths: list[str]) -> list[str]:
    """Select the public-safe product surface from candidate paths."""
    companion_paths = _companion_package_files()
    selected: list[str] = []
    for path in sorted(paths):
        pure = PurePosixPath(path)
        if any(part in PACKAGE_EXCLUDED_SEGMENTS for part in pure.parts):
            continue
        if pure.suffix.casefold() in PACKAGE_EXCLUDED_SUFFIXES:
            continue
        if any(path.startswith(prefix) for prefix in PACKAGE_EXCLUDED_PREFIXES):
            continue
        if (
            path in PACKAGE_FILES
            or path in companion_paths
            or any(path.startswith(prefix) for prefix in PACKAGE_PREFIXES)
        ):
            selected.append(path)
    return selected


_SKILL_REL_LINK_RE = re.compile(r"(?:\.\./)+[A-Za-z0-9._/@<>-]+\.md\b")


def skill_archive_entries_from_paths(paths: list[str]) -> list[tuple[str, str]]:
    """Map release paths to (source_relative, archive_relative) pairs for the single-root skill zip."""
    skills_prefix = f"{PLUGIN_DIR}/skills/"
    entries: list[tuple[str, str]] = []
    for relative in sorted(paths):
        if not relative.startswith(skills_prefix):
            continue
        if relative.casefold().endswith(".py"):
            continue
        sub = relative.removeprefix(skills_prefix)
        parts = PurePosixPath(sub).parts
        if len(parts) < 2:
            continue
        skill_dir = parts[0]
        archive_rel: str | None = None
        if skill_dir == "ads" and sub == "ads/SKILL.md":
            archive_rel = "ads/SKILL.md"
        elif skill_dir == "ads" and len(parts) >= 3 and parts[1] == "references":
            archive_rel = sub
        elif skill_dir.startswith("ads-") and len(parts) == 2 and parts[1] == "SKILL.md":
            archive_rel = f"ads/skills/{sub}"
        elif skill_dir == "ads-plan" and len(parts) >= 3 and parts[1] == "assets":
            archive_rel = f"ads/skills/{sub}"
        if archive_rel is not None:
            entries.append((relative, archive_rel))
    return sorted(entries, key=lambda pair: pair[1])


def skill_package_entries(root: Path, paths: list[str]) -> list[tuple[str, str]]:
    """Return (source_relative, archive_relative) pairs for the single-root claude.ai skill zip.

    Produces one top-level ads/ directory containing ads/SKILL.md, ads/references/*,
    ads/skills/ads-*/SKILL.md, and ads/skills/ads-plan/assets/* with zero .py files.
    """
    return [
        (source_rel, archive_rel)
        for source_rel, archive_rel in skill_archive_entries_from_paths(paths)
        if (root / source_rel).is_file()
    ]


def transform_skill_archive_bytes(archive_rel: str, raw_data: bytes) -> bytes:
    """Rewrite nested sub-skill relative links for the single-root ads/ skill ZIP layout."""
    parts = PurePosixPath(archive_rel).parts
    if (
        len(parts) == 4
        and parts[0] == "ads"
        and parts[1] == "skills"
        and parts[2].startswith("ads-")
        and parts[3] == "SKILL.md"
    ):
        text = raw_data.decode("utf-8")
        text = text.replace("../ads/references/", "../../references/")
        text = text.replace("../ads/SKILL.md", "../../SKILL.md")
        return text.encode("utf-8")
    return raw_data


def _verify_skill_archive_relative_links(members_by_path: dict[str, bytes]) -> None:
    """Verify every relative .md link in nested ads/skills/ads-*/SKILL.md resolves inside the ZIP."""
    member_set = set(members_by_path)
    for archive_rel, raw in members_by_path.items():
        parts = PurePosixPath(archive_rel).parts
        if not (
            len(parts) == 4
            and parts[0] == "ads"
            and parts[1] == "skills"
            and parts[2].startswith("ads-")
            and parts[3] == "SKILL.md"
        ):
            continue
        text = raw.decode("utf-8")
        parent = PurePosixPath(archive_rel).parent
        for match in _SKILL_REL_LINK_RE.finditer(text):
            rel_link = match.group(0)
            if "<" in rel_link or ">" in rel_link:
                continue
            resolved_parts: list[str] = list(parent.parts)
            for seg in PurePosixPath(rel_link).parts:
                if seg == ".":
                    continue
                if seg == "..":
                    if not resolved_parts:
                        raise ReleaseError(
                            f"skill archive link escapes root in {archive_rel}: {rel_link}"
                        )
                    resolved_parts.pop()
                else:
                    resolved_parts.append(seg)
            target = "/".join(resolved_parts)
            if target not in member_set:
                raise ReleaseError(
                    f"skill archive broken relative link in {archive_rel}: {rel_link} -> {target}"
                )


def validate_portable_path(path: str) -> list[str]:
    errors: list[str] = []
    pure = PurePosixPath(path)
    if not path or path.startswith(("/", "\\")) or pure.is_absolute():
        errors.append("path is absolute or empty")
    if "\\" in path:
        errors.append("path contains a backslash")
    if any(part in {"", ".", ".."} for part in pure.parts):
        errors.append("path contains an empty, dot, or traversal segment")
    if any(ord(character) < 32 for character in path):
        errors.append("path contains a control character")
    for part in pure.parts:
        if re.search(r'[<>:"|?*]', part):
            errors.append(f"path segment is not Windows-portable: {part!r}")
        if part.endswith((" ", ".")):
            errors.append(f"path segment has a trailing space or dot: {part!r}")
        if part.split(".", 1)[0].casefold() in WINDOWS_RESERVED_NAMES:
            errors.append(f"path segment is reserved on Windows: {part!r}")
    return errors


def _read_text(path: Path) -> str | None:
    if path.suffix.casefold() not in TEXT_SUFFIXES and path.name not in {
        "LICENSE",
        "Dockerfile",
    }:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ReleaseError(f"text file is not valid UTF-8: {path}: {exc}") from exc


def _parse_yaml(text: str, path: str) -> object:
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover
        raise ReleaseError("PyYAML is required for YAML and frontmatter audits") from exc
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ReleaseError(f"invalid YAML in {path}: {exc}") from exc


def _frontmatter(text: str, path: str) -> dict[str, object]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ReleaseError(f"missing YAML frontmatter in {path}")
    try:
        end = next(index for index, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration as exc:
        raise ReleaseError(f"unterminated YAML frontmatter in {path}") from exc
    value = _parse_yaml("\n".join(lines[1:end]), path)
    if not isinstance(value, dict):
        raise ReleaseError(f"frontmatter must be an object in {path}")
    return value


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_package_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).casefold()


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _json_object(path: Path, label: str) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseError(f"cannot read {label}: {exc}") from exc
    if not isinstance(value, dict):
        raise ReleaseError(f"{label} must be a JSON object")
    return value


def _check_reserved_plugin_name(name: object, source_label: str) -> list[str]:
    if not isinstance(name, str) or not name.strip():
        return [f"{source_label}: plugin name must be a non-empty string"]
    lowered = name.casefold()
    for prefix in RESERVED_PLUGIN_PREFIXES:
        if lowered.startswith(prefix):
            return [
                f"{source_label}: plugin name {name!r} uses reserved prefix {prefix!r}"
            ]
    return []


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _is_legacy_marketplace_entry(item: object) -> bool:
    """True only for the exact temporary legacy entry (name and source, nothing looser)."""
    return (
        isinstance(item, dict)
        and item.get("name") == LEGACY_MARKETPLACE_ENTRY_NAME
        and item.get("source") == LEGACY_MARKETPLACE_ENTRY_SOURCE
    )


def _check_marketplace_entry_name(item: dict[str, object], today: date) -> list[str]:
    """Reserved-name check for a marketplace entry with the single expiring allowlist."""
    if not _is_legacy_marketplace_entry(item):
        return _check_reserved_plugin_name(item.get("name"), MARKETPLACE_PATH)
    if today >= LEGACY_MARKETPLACE_ENTRY_EXPIRES:
        return [
            f"{MARKETPLACE_PATH}: the temporary legacy entry {LEGACY_MARKETPLACE_ENTRY_NAME!r} "
            f"expired on {LEGACY_MARKETPLACE_ENTRY_EXPIRES.isoformat()}; remove it from "
            f"{MARKETPLACE_PATH} and delete the LEGACY_MARKETPLACE_ENTRY_* allowlist in "
            "tools/release.py"
        ]
    return []


def _marketplace_validation_copy(marketplace: dict[str, object]) -> dict[str, object]:
    """Copy of the marketplace for `claude plugin validate`, legacy name swapped for a stand-in.

    The CLI rejects every reserved name with no override. Only the allowlisted legacy
    entry's name is replaced; its source, version and every other field are still
    validated, and the real file on disk is never modified.
    """
    validated = json.loads(json.dumps(marketplace))
    entries = validated.get("plugins")
    if isinstance(entries, list):
        for item in entries:
            if _is_legacy_marketplace_entry(item):
                item["name"] = LEGACY_MARKETPLACE_VALIDATION_STAND_IN
    return validated


def _check_png_icon(root: Path, relative: str, audited: set[str]) -> list[str]:
    path = root / relative
    if relative not in audited or not path.is_file():
        return [f"required plugin icon is missing: {relative}"]
    data = path.read_bytes()
    if not data.startswith(PNG_SIGNATURE) or len(data) < 24:
        return [f"plugin icon is not a valid PNG: {relative}"]
    return []


def _audit_version_parity(root: Path) -> list[str]:
    """Verify single-source version parity across all 7 canonical version files."""
    errors: list[str] = []
    observed: dict[str, str] = {}

    def record(label: str, value: object) -> None:
        if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?", value
        ):
            errors.append(f"invalid or missing version in {label}: {value!r}")
        else:
            observed[label] = value

    # 1. pyproject.toml
    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.is_file():
        errors.append("missing version source: pyproject.toml")
    else:
        try:
            project = tomllib.loads(pyproject_path.read_text(encoding="utf-8")).get("project", {})
            record("pyproject.toml", project.get("version"))
        except Exception as exc:
            errors.append(f"invalid TOML in pyproject.toml: {exc}")

    # 2. plugins/paid-ads/claude_ads_core/__init__.py
    init_rel = f"{PLUGIN_DIR}/claude_ads_core/__init__.py"
    init_path = root / init_rel
    if not init_path.is_file():
        errors.append(f"missing version source: {init_rel}")
    else:
        matches = re.findall(
            r'^__version__\s*=\s*"([^"]+)"$',
            init_path.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        )
        record(init_rel, matches[0] if len(matches) == 1 else None)

    # 3. plugins/paid-ads/.claude-plugin/plugin.json
    plugin_path = root / PLUGIN_MANIFEST_PATH
    plugin_name = None
    if not plugin_path.is_file():
        errors.append(f"missing version source: {PLUGIN_MANIFEST_PATH}")
    else:
        try:
            plugin = json.loads(plugin_path.read_text(encoding="utf-8"))
            plugin_name = plugin.get("name")
            record(PLUGIN_MANIFEST_PATH, plugin.get("version"))
        except json.JSONDecodeError as exc:
            errors.append(f"invalid JSON in {PLUGIN_MANIFEST_PATH}: {exc}")

    # 4. .claude-plugin/marketplace.json
    marketplace_path = root / MARKETPLACE_PATH
    if not marketplace_path.is_file():
        errors.append(f"missing version source: {MARKETPLACE_PATH}")
    else:
        try:
            marketplace = json.loads(marketplace_path.read_text(encoding="utf-8"))
            meta = marketplace.get("metadata") if isinstance(marketplace, dict) else None
            if isinstance(meta, dict):
                record(f"{MARKETPLACE_PATH}#metadata.version", meta.get("version"))
            else:
                errors.append(f"{MARKETPLACE_PATH} is missing metadata.version")
            entries = marketplace.get("plugins") if isinstance(marketplace, dict) else None
            primary = (
                next(
                    (
                        item
                        for item in entries
                        if isinstance(item, dict) and item.get("name") == (plugin_name or "paid-ads")
                    ),
                    None,
                )
                if isinstance(entries, list)
                else None
            )
            if isinstance(primary, dict):
                record(f"{MARKETPLACE_PATH}#plugins[{primary['name']}].version", primary.get("version"))
            else:
                errors.append(f"{MARKETPLACE_PATH} is missing primary plugin version entry")
        except json.JSONDecodeError as exc:
            errors.append(f"invalid JSON in {MARKETPLACE_PATH}: {exc}")

    # 5. plugins/paid-ads/control-plane/manifests/product-manifest.json
    product_rel = f"{PLUGIN_DIR}/control-plane/manifests/product-manifest.json"
    product_path = root / product_rel
    if not product_path.is_file():
        errors.append(f"missing version source: {product_rel}")
    else:
        try:
            product = json.loads(product_path.read_text(encoding="utf-8"))
            record(product_rel, product.get("version"))
        except json.JSONDecodeError as exc:
            errors.append(f"invalid JSON in {product_rel}: {exc}")

    # 6. plugins/paid-ads/scripts/fetch_page.py
    fetch_rel = f"{PLUGIN_DIR}/scripts/fetch_page.py"
    fetch_path = root / fetch_rel
    if not fetch_path.is_file():
        errors.append(f"missing version source: {fetch_rel}")
    else:
        matches = re.findall(
            r"ClaudeAds/([0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?)",
            fetch_path.read_text(encoding="utf-8"),
        )
        record(fetch_rel, matches[0] if len(matches) == 1 else None)

    # 7. plugins/paid-ads/scripts/generate_report.py
    report_rel = f"{PLUGIN_DIR}/scripts/generate_report.py"
    report_path = root / report_rel
    if not report_path.is_file():
        errors.append(f"missing version source: {report_rel}")
    else:
        matches = re.findall(
            r'^__version__\s*=\s*"([^"]+)"$',
            report_path.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        )
        record(report_rel, matches[0] if len(matches) == 1 else None)

    unique_versions = set(observed.values())
    if len(unique_versions) > 1:
        summary = ", ".join(f"{k}={v}" for k, v in sorted(observed.items()))
        errors.append(f"version parity mismatch across product files: {summary}")
    return errors


def _audit_manifest_consistency(
    root: Path,
    audited: set[str],
    *,
    run_claude_cli: bool = True,
    today: date | None = None,
) -> list[str]:
    today = today or _utc_today()
    errors: list[str] = []
    if PLUGIN_MANIFEST_PATH not in audited or MARKETPLACE_PATH not in audited:
        return [
            f"plugin ({PLUGIN_MANIFEST_PATH}) and marketplace ({MARKETPLACE_PATH}) manifests must both exist"
        ]
    try:
        plugin = json.loads((root / PLUGIN_MANIFEST_PATH).read_text(encoding="utf-8"))
        marketplace = json.loads((root / MARKETPLACE_PATH).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"invalid plugin or marketplace manifest JSON: {exc}"]

    if not isinstance(plugin, dict) or not isinstance(marketplace, dict):
        return ["plugin and marketplace manifests must be JSON objects"]

    errors.extend(_check_reserved_plugin_name(plugin.get("name"), PLUGIN_MANIFEST_PATH))
    errors.extend(_check_png_icon(root, PLUGIN_ICON_PATH, audited))

    entries = marketplace.get("plugins")
    if (
        not isinstance(entries, list)
        or not entries
        or any(not isinstance(item, dict) for item in entries)
    ):
        return [*errors, "marketplace manifest must contain plugin objects"]
    if any(not isinstance(item.get("name"), str) or not item["name"] for item in entries):
        return [*errors, "marketplace plugin names must be nonempty strings"]

    for item in entries:
        errors.extend(_check_marketplace_entry_name(item, today))

    by_name = {item["name"]: item for item in entries}
    if len(by_name) != len(entries) or plugin.get("name") not in by_name:
        return [
            *errors,
            "marketplace plugin names must be unique and include the primary plugin",
        ]
    reviewed_names = {plugin.get("name"), "ads-cockpit"}
    if any(_is_legacy_marketplace_entry(item) for item in entries):
        reviewed_names.add(LEGACY_MARKETPLACE_ENTRY_NAME)
    if set(by_name) - reviewed_names:
        return [*errors, "marketplace contains an unreviewed optional plugin"]

    primary_entry = by_name[plugin["name"]]
    if primary_entry.get("source") != f"./{PLUGIN_DIR}":
        errors.append(
            f"primary marketplace source must be './{PLUGIN_DIR}', got {primary_entry.get('source')!r}"
        )
    for field in ("name", "version", "license", "repository"):
        if plugin.get(field) != primary_entry.get(field):
            errors.append(f"plugin and marketplace disagree on {field!r}")

    if "ads-cockpit" in by_name:
        companion_entry = by_name["ads-cockpit"]
        if "tools/package_cockpit.py" not in audited:
            errors.append("companion packaging allowlist (tools/package_cockpit.py) is missing")
        if companion_entry.get("source") != f"./{COMPANION_DIR}":
            errors.append(
                f"companion marketplace source must be './{COMPANION_DIR}', got {companion_entry.get('source')!r}"
            )
        if COMPANION_MANIFEST_PATH not in audited:
            errors.append(
                f"companion marketplace source manifest is missing: {COMPANION_MANIFEST_PATH}"
            )
        else:
            companion = json.loads((root / COMPANION_MANIFEST_PATH).read_text(encoding="utf-8"))
            errors.extend(
                _check_reserved_plugin_name(companion.get("name"), COMPANION_MANIFEST_PATH)
            )
            for field in ("name", "version", "license", "repository"):
                if companion.get(field) != companion_entry.get(field):
                    errors.append(f"companion and marketplace disagree on {field!r}")
        errors.extend(_check_png_icon(root, COMPANION_ICON_PATH, audited))
        for relative in sorted(_companion_package_files()):
            if relative not in audited:
                errors.append(f"companion runtime resource is missing: {relative}")

    plugin_root = root / PLUGIN_DIR
    skills_roots = plugin.get("skills", [])
    if not isinstance(skills_roots, list) or not skills_roots:
        errors.append("plugin manifest must declare at least one skills root")
    else:
        for skill_root in skills_roots:
            if not isinstance(skill_root, str):
                errors.append("plugin skills entries must be strings")
                continue
            normalized = skill_root.removeprefix("./").rstrip("/")
            if normalized != "skills":
                errors.append(f"unexpected plugin skill root: {skill_root!r}")
            if not (plugin_root / normalized).is_dir():
                errors.append(f"plugin skill root does not exist: {skill_root!r}")

    if (
        run_claude_cli
        and not errors
        and not os.environ.get("CLAUDE_ADS_SKIP_CLAUDE_CLI")
        and shutil.which("claude")
    ):
        validate_targets = [root / PLUGIN_DIR]
        if "ads-cockpit" in by_name and (root / COMPANION_DIR).is_dir():
            validate_targets.append(root / COMPANION_DIR)
        for target in validate_targets:
            try:
                result = subprocess.run(
                    ["claude", "plugin", "validate", "--strict", "--profile", "directory", str(target)],
                    cwd=root,
                    check=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=30,
                )
            except subprocess.TimeoutExpired:
                errors.append(
                    f"claude plugin validate timed out for {target.relative_to(root).as_posix()}"
                )
                continue
            if result.returncode != 0:
                detail = (result.stderr or result.stdout).strip().splitlines()
                summary = detail[-1] if detail else f"exit code {result.returncode}"
                errors.append(
                    f"claude plugin validate failed for {target.relative_to(root).as_posix()}: {summary}"
                )
        errors.extend(_validate_marketplace_with_cli(root, marketplace))

    return errors


def _validate_marketplace_with_cli(root: Path, marketplace: dict[str, object]) -> list[str]:
    """Run strict `claude plugin validate` on a temporary copy of the marketplace file."""
    with tempfile.TemporaryDirectory(prefix="claude-ads-marketplace-") as tmp:
        copy_path = Path(tmp) / ".claude-plugin" / "marketplace.json"
        copy_path.parent.mkdir(parents=True)
        copy_path.write_bytes(_json_bytes(_marketplace_validation_copy(marketplace)))
        try:
            result = subprocess.run(
                ["claude", "plugin", "validate", "--strict", str(copy_path)],
                cwd=root,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            return [f"claude plugin validate timed out for {MARKETPLACE_PATH}"]
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        summary = "; ".join(line.strip() for line in detail if line.strip()) or (
            f"exit code {result.returncode}"
        )
        return [f"claude plugin validate failed for {MARKETPLACE_PATH}: {summary}"]
    return []


def _audit_workflows(root: Path, audited: list[str]) -> list[str]:
    """Verify every GitHub workflow pins actions to 40-char SHAs and forbids id-token: write."""
    errors: list[str] = []
    workflow_paths = [
        rel
        for rel in audited
        if rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml"))
    ]
    for relative in workflow_paths:
        path = root / relative
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        try:
            doc = _parse_yaml(text, relative)
        except ReleaseError as exc:
            errors.append(str(exc))
            continue
        if not isinstance(doc, dict):
            errors.append(f"{relative}: workflow must be a YAML mapping")
            continue

        def check_permissions(perms: object, scope: str) -> None:
            if isinstance(perms, str) and perms.strip().casefold() == "write-all":
                errors.append(f"{relative}: unauthorized write-all permission at {scope}")
            elif isinstance(perms, dict):
                id_token = perms.get("id-token")
                if isinstance(id_token, str) and id_token.strip().casefold() == "write":
                    errors.append(f"{relative}: unauthorized id-token: write at {scope}")

        check_permissions(doc.get("permissions"), "top-level")
        jobs = doc.get("jobs")
        if isinstance(jobs, dict):
            for job_id, job in jobs.items():
                if not isinstance(job, dict):
                    continue
                check_permissions(job.get("permissions"), f"job.{job_id}")
                job_uses = job.get("uses")
                if isinstance(job_uses, str):
                    errors.extend(_check_action_pin(job_uses, f"{relative}#job.{job_id}"))
                steps = job.get("steps")
                if isinstance(steps, list):
                    for idx, step in enumerate(steps):
                        if isinstance(step, dict) and isinstance(step.get("uses"), str):
                            errors.extend(
                                _check_action_pin(
                                    step["uses"], f"{relative}#job.{job_id}.step[{idx}]"
                                )
                            )
    return errors


def _check_action_pin(uses: str, location: str) -> list[str]:
    ref_text = uses.strip()
    if ref_text.startswith("./") or ref_text.startswith("docker://"):
        return []
    if "@" not in ref_text:
        return [f"{location}: unpinned action reference {uses!r}"]
    _, _, ref = ref_text.rpartition("@")
    if not SHA_40_RE.fullmatch(ref):
        return [f"{location}: action must be pinned to a 40-char commit SHA: {uses!r}"]
    return []


def _needs_dash_hygiene(relative: str) -> bool:
    if relative in DASH_HYGIENE_ROOT_FILES:
        return True
    return any(relative.startswith(prefix) for prefix in DASH_HYGIENE_PREFIXES)


def audit_repository(
    root: Path,
    *,
    include_untracked: bool = True,
    run_claude_cli: bool = True,
    today: date | None = None,
) -> list[str]:
    """Audit product files, versions, manifests, workflows, and hygiene.

    ``today`` is injectable so the expiring legacy marketplace allowlist can be tested.
    """
    errors: list[str] = []
    audited = discover_files(root, include_untracked=include_untracked)
    audited_set = set(audited)
    folded: dict[str, str] = {}
    skill_names: dict[str, str] = {}

    for relative in audited:
        for issue in validate_portable_path(relative):
            errors.append(f"{relative}: {issue}")
        collision = folded.setdefault(relative.casefold(), relative)
        if collision != relative:
            errors.append(f"case-insensitive path collision: {collision!r} and {relative!r}")

        pure = PurePosixPath(relative)
        filename = pure.name.casefold()
        if filename in SENSITIVE_FILENAMES or filename.startswith(".env."):
            errors.append(f"sensitive filename must not be tracked: {relative}")
        if filename.startswith(SENSITIVE_FILENAME_PREFIXES):
            errors.append(f"sensitive filename must not be tracked: {relative}")
        if pure.suffix.casefold() in SENSITIVE_ARTIFACT_SUFFIXES:
            errors.append(f"sensitive artifact must not be tracked: {relative}")
        if pure.suffix.casefold() in CREDENTIAL_SUFFIXES:
            errors.append(f"credential-like file must not be tracked: {relative}")

        path = root / relative
        if path.is_symlink():
            errors.append(f"symlink is not release-safe: {relative}")
            continue
        if not path.is_file():
            errors.append(f"path is not a regular file: {relative}")
            continue

        raw = path.read_bytes()
        scan_texts = {
            "utf-8": raw.decode("utf-8", errors="ignore"),
            "utf-16-le": raw.decode("utf-16-le", errors="ignore"),
            "utf-16-be": raw.decode("utf-16-be", errors="ignore"),
        }
        try:
            text = _read_text(path)
        except ReleaseError as exc:
            errors.append(str(exc))
            text = None

        if text is not None and relative.endswith(".json"):
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                errors.append(f"invalid JSON in {relative}: {exc}")
        if text is not None and relative.endswith((".yml", ".yaml", ".cff")):
            try:
                _parse_yaml(text, relative)
            except ReleaseError as exc:
                errors.append(str(exc))

        is_plugin_skill = relative.startswith(f"{PLUGIN_DIR}/skills/") and relative.endswith(
            "/SKILL.md"
        )
        is_companion_skill = relative.startswith(f"{COMPANION_DIR}/skills/") and relative.endswith(
            "/SKILL.md"
        )
        if text is not None and (is_plugin_skill or is_companion_skill):
            try:
                frontmatter = _frontmatter(text, relative)
            except ReleaseError as exc:
                errors.append(str(exc))
            else:
                expected_name = PurePosixPath(relative).parent.name
                name = frontmatter.get("name")
                description = frontmatter.get("description")
                if name != expected_name:
                    errors.append(
                        f"{relative}: frontmatter name {name!r} must equal {expected_name!r}"
                    )
                if not isinstance(description, str) or not description.strip():
                    errors.append(f"{relative}: frontmatter description must be a non-empty string")
                non_portable = sorted(set(frontmatter) - PORTABLE_SKILL_FRONTMATTER_KEYS)
                if non_portable:
                    errors.append(
                        f"{relative}: non-portable frontmatter keys: {', '.join(non_portable)}"
                    )
                if isinstance(name, str):
                    previous = skill_names.setdefault(name, relative)
                    if previous != relative:
                        errors.append(f"duplicate skill name {name!r}: {previous} and {relative}")

        if text is not None and _needs_dash_hygiene(relative):
            if any(dash in text for dash in TYPOGRAPHIC_DASHES):
                errors.append(f"{relative}: contains typographic em/en dash")

        if text is not None and not relative.startswith("tests/"):
            if _INTERNAL_CODENAME_RE.search(text):
                errors.append(f"{relative}: contains internal codename")

        for encoding, candidate_text in scan_texts.items():
            suffix = "" if encoding == "utf-8" else f" ({encoding} text)"
            for label, pattern in SECRET_PATTERNS.items():
                if pattern.search(candidate_text):
                    errors.append(f"{relative}: possible {label}{suffix}")
            for label, pattern in PRIVATE_PATH_PATTERNS.items():
                if pattern.search(candidate_text):
                    errors.append(f"{relative}: contains {label}{suffix}")

    errors.extend(_audit_version_parity(root))
    errors.extend(
        _audit_manifest_consistency(
            root, audited_set, run_claude_cli=run_claude_cli, today=today
        )
    )
    errors.extend(_audit_workflows(root, audited))

    selected = package_files(audited)
    if not selected:
        errors.append("public-safe package selection is empty")
    for required in (
        "LICENSE",
        "README.md",
        MARKETPLACE_PATH,
        PLUGIN_MANIFEST_PATH,
        f"{PLUGIN_DIR}/README.md",
        f"{PLUGIN_DIR}/skills/ads/SKILL.md",
        RUNTIME_LOCK_PATH,
    ):
        if required not in selected:
            errors.append(f"required release file is missing: {required}")
    return sorted(set(errors))


def _packaging_types():
    try:
        from packaging.requirements import Requirement
        from packaging.version import Version
    except ImportError as exc:  # pragma: no cover
        raise ReleaseError("packaging is required to parse requirements.lock") from exc
    return Requirement, Version


def _parse_hash_lock(path: Path) -> dict[str, dict[str, object]]:
    logical = path.read_text(encoding="utf-8").replace("\\\n", " ")
    entries: dict[str, dict[str, object]] = {}
    Requirement, Version = _packaging_types()
    for raw in logical.splitlines():
        value = raw.strip()
        if not value or value.startswith("#"):
            continue
        hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})(?:\s|$)", value)
        requirement_text = re.sub(r"\s*--hash=sha256:[0-9a-f]{64}(?:\s|$)", " ", value).strip()
        if "--hash" in requirement_text:
            raise ReleaseError(f"invalid lock hash in {path.name}")
        requirement = Requirement(requirement_text)
        name = _canonical_package_name(requirement.name)
        specs = list(requirement.specifier)
        if len(specs) != 1 or specs[0].operator != "==" or specs[0].version.endswith(".*"):
            raise ReleaseError(f"{path.name} must use exact == pins: {requirement}")
        Version(specs[0].version)
        if name in entries or not hashes or len(hashes) != len(set(hashes)):
            raise ReleaseError(f"duplicate component or hash in {path.name}: {name}")
        entries[name] = {
            "version": specs[0].version,
            "hashes": sorted(hashes),
            "marker": str(requirement.marker) if requirement.marker else None,
        }
    if not entries:
        raise ReleaseError(f"{path.name} is empty")
    return entries


def _direct_runtime_names(root: Path) -> set[str]:
    names: set[str] = set()
    req_path = root / "requirements.txt"
    if not req_path.is_file():
        return names
    Requirement, _ = _packaging_types()
    for raw in req_path.read_text(encoding="utf-8").splitlines():
        value = raw.split("#", 1)[0].strip()
        if not value or value.startswith("-"):
            continue
        names.add(_canonical_package_name(Requirement(value).name))
    return names


def _source_commit(root: Path) -> str:
    if _is_git_repo(root):
        return _git(root, "rev-parse", "HEAD").decode("ascii").strip()
    return "non-git-snapshot"


def build_sbom(
    root: Path,
    product_name: str,
    version: str,
    *,
    commit: str | None = None,
) -> dict[str, object]:
    """Generate a deterministic CycloneDX 1.5 SBOM directly from plugins/paid-ads/requirements.lock."""
    lock_path = root / RUNTIME_LOCK_PATH
    if not lock_path.is_file():
        raise ReleaseError(f"runtime lockfile is missing: {RUNTIME_LOCK_PATH}")
    lock_bytes = lock_path.read_bytes()
    lock_sha256 = _sha256(lock_bytes)
    locked = _parse_hash_lock(lock_path)
    direct_names = _direct_runtime_names(root)
    resolved_commit = commit if commit is not None else _source_commit(root)

    components: list[dict[str, object]] = []
    purls: dict[str, str] = {}
    for name in sorted(locked):
        entry = locked[name]
        pkg_version = str(entry["version"])
        purl = f"pkg:pypi/{name}@{pkg_version}"
        purls[name] = purl
        properties = [
            {"name": "claude-ads:direct", "value": str(name in direct_names).lower()},
        ]
        if entry.get("marker"):
            properties.append({"name": "claude-ads:marker", "value": str(entry["marker"])})
        components.append(
            {
                "type": "library",
                "bom-ref": purl,
                "name": name,
                "version": pkg_version,
                "purl": purl,
                "scope": "required",
                "hashes": [
                    {"alg": "SHA-256", "content": digest} for digest in entry["hashes"]
                ],
                "properties": properties,
            }
        )

    app_ref = f"pkg:generic/{product_name}@{version}"
    direct_refs = sorted(purls[name] for name in direct_names if name in purls)
    dependencies = [
        {"ref": app_ref, "dependsOn": direct_refs or sorted(purls.values())},
        *({"ref": purls[name], "dependsOn": []} for name in sorted(purls)),
    ]
    identity = json.dumps(
        {
            "commit": resolved_commit,
            "lock_sha256": lock_sha256,
            "components": components,
            "dependencies": dependencies,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    serial = uuid.uuid5(uuid.NAMESPACE_URL, f"paid-ads:{version}:{identity}")
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{serial}",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "bom-ref": app_ref,
                "name": product_name,
                "version": version,
                "purl": app_ref,
                "licenses": [{"expression": "MIT"}],
            },
            "properties": [
                {"name": "claude-ads:source-commit", "value": resolved_commit},
                {"name": "claude-ads:requirements-lock-sha256", "value": lock_sha256},
            ],
        },
        "components": components,
        "dependencies": dependencies,
    }


def _product(root: Path) -> tuple[str, str]:
    manifest = _json_object(root / PLUGIN_MANIFEST_PATH, "plugin manifest")
    name, version = manifest.get("name"), manifest.get("version")
    if not isinstance(name, str) or not isinstance(version, str) or not name or not version:
        raise ReleaseError("plugin manifest requires string name and version")
    return name, version


def _select_package_subject(root: Path, *, allow_dirty: bool = False) -> tuple[list[str], str]:
    if _is_git_repo(root):
        if not allow_dirty:
            status = _git(root, "status", "--porcelain=v1", "--untracked-files=all").decode("utf-8")
            if status:
                raise ReleaseError("release packaging requires a clean index and worktree")
            head_paths = (
                _git(root, "ls-tree", "-r", "--name-only", "HEAD").decode("utf-8").splitlines()
            )
            selected = package_files(sorted(head_paths))
            for relative in selected:
                head_data = _git(root, "show", f"HEAD:{relative}")
                if not (root / relative).is_file() or (root / relative).read_bytes() != head_data:
                    raise ReleaseError(
                        f"release input differs from HEAD-tracked content: {relative}"
                    )
            return selected, _git(root, "rev-parse", "HEAD").decode("ascii").strip()
        return package_files(discover_files(root, include_untracked=True)), _source_commit(root)
    return package_files(_walk_non_git_files(root)), "non-git-snapshot"


def build_release(
    root: Path,
    output_dir: Path,
    *,
    allow_dirty: bool = False,
    run_claude_cli: bool = True,
    today: date | None = None,
) -> dict[str, Path]:
    """Build deterministic public archive, single-root claude.ai skill zip, SBOM, manifest, and SHA256SUMS."""
    selected, commit = _select_package_subject(root, allow_dirty=allow_dirty)
    errors = audit_repository(
        root,
        include_untracked=allow_dirty,
        run_claude_cli=run_claude_cli,
        today=today,
    )
    if errors:
        raise ReleaseError("repository audit failed:\n- " + "\n- ".join(errors))

    name, version = _product(root)
    if _check_reserved_plugin_name(name, PLUGIN_MANIFEST_PATH):
        raise ReleaseError(f"release product uses a reserved prefix: {name!r}")
    archive_root = f"{name}-{version}"
    output_dir.mkdir(parents=True, exist_ok=True)
    archive_path = output_dir / f"{archive_root}.zip"
    skill_archive_path = output_dir / f"{archive_root}-claude-ai-skill.zip"
    file_records: list[dict[str, object]] = []

    with zipfile.ZipFile(
        archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for relative in selected:
            path = root / relative
            if path.is_symlink() or not path.is_file():
                raise ReleaseError(f"release input is not a regular file: {relative}")
            data = path.read_bytes()
            executable = bool(path.stat().st_mode & stat.S_IXUSR)
            mode = 0o755 if executable else 0o644
            info = zipfile.ZipInfo(f"{archive_root}/{relative}", ZIP_TIMESTAMP)
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            file_records.append(
                {
                    "path": relative,
                    "sha256": _sha256(data),
                    "size": len(data),
                    "mode": f"{mode:04o}",
                }
            )

    skill_pairs = skill_package_entries(root, selected)
    if not any(arc == "ads/SKILL.md" for _, arc in skill_pairs):
        raise ReleaseError("claude.ai skill archive requires ads/SKILL.md")
    if any(not arc.startswith("ads/") for _, arc in skill_pairs):
        raise ReleaseError("claude.ai skill archive entries must reside under a single ads/ root")
    skill_records: list[dict[str, object]] = []
    skill_members_by_path: dict[str, bytes] = {}
    with zipfile.ZipFile(
        skill_archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as skill_zip:
        for source_rel, archive_rel in skill_pairs:
            if archive_rel.casefold().endswith(".py"):
                raise ReleaseError(f"skill archive must not include Python files: {archive_rel}")
            path = root / source_rel
            data = transform_skill_archive_bytes(archive_rel, path.read_bytes())
            if archive_rel.endswith("/SKILL.md"):
                fm = _frontmatter(data.decode("utf-8"), archive_rel)
                extra = sorted(set(fm) - PORTABLE_SKILL_FRONTMATTER_KEYS)
                if extra:
                    raise ReleaseError(
                        f"skill archive frontmatter is not portable in {archive_rel}: {', '.join(extra)}"
                    )
            skill_members_by_path[archive_rel] = data
            info = zipfile.ZipInfo(archive_rel, ZIP_TIMESTAMP)
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            skill_zip.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            skill_records.append(
                {
                    "path": archive_rel,
                    "sha256": _sha256(data),
                    "size": len(data),
                }
            )
    _verify_skill_archive_relative_links(skill_members_by_path)

    archive_data = archive_path.read_bytes()
    skill_data = skill_archive_path.read_bytes()
    release_manifest = {
        "schema_version": "2.0.0",
        "product": {"name": name, "version": version},
        "source": {"commit": commit},
        "archive": {
            "file": archive_path.name,
            "root": archive_root,
            "sha256": _sha256(archive_data),
            "size": len(archive_data),
        },
        "skill_archive": {
            "file": skill_archive_path.name,
            "sha256": _sha256(skill_data),
            "size": len(skill_data),
            "file_count": len(skill_records),
        },
        "files": file_records,
    }

    manifest_path = output_dir / "release-manifest.json"
    sbom_path = output_dir / "sbom.cdx.json"
    checksums_path = output_dir / "SHA256SUMS"
    manifest_path.write_bytes(_json_bytes(release_manifest))
    sbom_path.write_bytes(_json_bytes(build_sbom(root, name, version, commit=commit)))

    checksum_targets = sorted(
        (archive_path, skill_archive_path, manifest_path, sbom_path),
        key=lambda p: p.name,
    )
    checksums_path.write_text(
        "".join(f"{_sha256(path.read_bytes())}  {path.name}\n" for path in checksum_targets),
        encoding="utf-8",
        newline="\n",
    )
    return {
        "archive": archive_path,
        "skill_archive": skill_archive_path,
        "manifest": manifest_path,
        "sbom": sbom_path,
        "checksums": checksums_path,
    }


def verify_release(
    output_dir: Path,
    *,
    expected_commit: str | None = None,
    repository_root: Path | None = None,
) -> None:
    """Verify release archives, skill archive, manifest, build-time SBOM, and SHA256SUMS."""
    manifest_path = output_dir / "release-manifest.json"
    manifest = _json_object(manifest_path, "release manifest")
    expected_keys = {"schema_version", "product", "source", "archive", "skill_archive", "files"}
    if set(manifest) != expected_keys or manifest.get("schema_version") != "2.0.0":
        raise ReleaseError("release manifest fields/schema mismatch")

    product = manifest["product"]
    source = manifest["source"]
    archive_meta = manifest["archive"]
    skill_meta = manifest["skill_archive"]
    records = manifest["files"]

    if (
        not isinstance(product, dict)
        or set(product) != {"name", "version"}
        or not all(isinstance(product.get(k), str) and product[k] for k in ("name", "version"))
    ):
        raise ReleaseError("release manifest product mismatch")
    if _check_reserved_plugin_name(product["name"], "release-manifest.json"):
        raise ReleaseError(f"release product uses a reserved prefix: {product['name']!r}")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", product["name"]) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?", product["version"]
    ):
        raise ReleaseError("release manifest product identity format mismatch")

    if not isinstance(source, dict) or set(source) != {"commit"} or not isinstance(
        source.get("commit"), str
    ):
        raise ReleaseError("release manifest source commit mismatch")
    commit = source["commit"]

    if expected_commit is not None:
        if not SHA_40_RE.fullmatch(expected_commit):
            raise ReleaseError("trusted expected commit must be a full lowercase Git SHA-1")
        if commit != expected_commit:
            raise ReleaseError("release manifest does not bind the trusted expected commit")

    if not isinstance(archive_meta, dict) or set(archive_meta) != {
        "file",
        "root",
        "sha256",
        "size",
    }:
        raise ReleaseError("release manifest archive fields mismatch")
    expected_root = f"{product['name']}-{product['version']}"
    if (
        archive_meta.get("root") != expected_root
        or archive_meta.get("file") != f"{expected_root}.zip"
        or not re.fullmatch(r"[0-9a-f]{64}", str(archive_meta.get("sha256", "")))
        or type(archive_meta.get("size")) is not int
        or archive_meta["size"] <= 0
    ):
        raise ReleaseError("release manifest archive identity/type mismatch")

    if not isinstance(skill_meta, dict) or set(skill_meta) != {
        "file",
        "sha256",
        "size",
        "file_count",
    }:
        raise ReleaseError("release manifest skill_archive fields mismatch")
    if (
        skill_meta.get("file") != f"{expected_root}-claude-ai-skill.zip"
        or not re.fullmatch(r"[0-9a-f]{64}", str(skill_meta.get("sha256", "")))
        or type(skill_meta.get("size")) is not int
        or skill_meta["size"] <= 0
        or type(skill_meta.get("file_count")) is not int
        or skill_meta["file_count"] <= 0
    ):
        raise ReleaseError("release manifest skill_archive identity/type mismatch")

    if not isinstance(records, list) or not records:
        raise ReleaseError("release manifest files must be a nonempty array")
    record_paths: list[str] = []
    for record in records:
        if (
            not isinstance(record, dict)
            or set(record) != {"path", "sha256", "size", "mode"}
            or not isinstance(record.get("path"), str)
            or validate_portable_path(record["path"])
            or not re.fullmatch(r"[0-9a-f]{64}", str(record.get("sha256", "")))
            or type(record.get("size")) is not int
            or record["size"] < 0
            or record.get("mode") not in {"0644", "0755"}
        ):
            raise ReleaseError("release manifest file record mismatch")
        record_paths.append(record["path"])
    if record_paths != sorted(set(record_paths)):
        raise ReleaseError("release manifest file paths are duplicated or unordered")

    checksums_path = output_dir / "SHA256SUMS"
    if not checksums_path.is_file():
        raise ReleaseError("SHA256SUMS is missing")
    checksum_records: dict[str, str] = {}
    for line in checksums_path.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([^/\\]+)", line)
        if not match:
            raise ReleaseError(f"invalid SHA256SUMS line: {line!r}")
        expected_digest, filename = match.groups()
        if filename in checksum_records:
            raise ReleaseError(f"duplicate SHA256SUMS filename: {filename}")
        checksum_records[filename] = expected_digest
        path = output_dir / filename
        if not path.is_file() or _sha256(path.read_bytes()) != expected_digest:
            raise ReleaseError(f"checksum mismatch: {filename}")

    expected_checksum_files = {
        archive_meta["file"],
        skill_meta["file"],
        "release-manifest.json",
        "sbom.cdx.json",
    }
    if set(checksum_records) != expected_checksum_files:
        raise ReleaseError("SHA256SUMS file set mismatch")

    archive_path = output_dir / archive_meta["file"]
    if (
        not archive_path.is_file()
        or archive_path.stat().st_size != archive_meta["size"]
        or _sha256(archive_path.read_bytes()) != archive_meta["sha256"]
    ):
        raise ReleaseError("archive digest disagrees with release manifest")

    skill_archive_path = output_dir / skill_meta["file"]
    if (
        not skill_archive_path.is_file()
        or skill_archive_path.stat().st_size != skill_meta["size"]
        or _sha256(skill_archive_path.read_bytes()) != skill_meta["sha256"]
    ):
        raise ReleaseError("skill archive digest disagrees with release manifest")

    use_git_binding = (
        expected_commit is not None
        and repository_root is not None
        and _is_git_repo(repository_root)
    )
    if use_git_binding:
        trusted_paths = package_files(
            sorted(
                _git(repository_root, "ls-tree", "-r", "--name-only", expected_commit)
                .decode("utf-8")
                .splitlines()
            )
        )
        if record_paths != trusted_paths:
            raise ReleaseError("release manifest file list differs from the trusted Git commit")

    expected_records = {record["path"]: record for record in records}
    expected_skill_pairs = skill_archive_entries_from_paths(list(expected_records))
    expected_skill_source_by_archive = {arc: src for src, arc in expected_skill_pairs}
    expected_skill_sources = set(expected_skill_source_by_archive.values())
    archived_skill_sources: dict[str, bytes] = {}
    archived_sbom_inputs: dict[str, bytes] = {}
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        expected_names = [f"{expected_root}/{path}" for path in expected_records]
        if names != expected_names:
            raise ReleaseError("archive paths or order disagree with release manifest")
        for member in names:
            relative = member.removeprefix(f"{expected_root}/")
            for issue in validate_portable_path(relative):
                raise ReleaseError(f"unsafe archive path {member!r}: {issue}")
            record = expected_records[relative]
            data = archive.read(member)
            if len(data) != record["size"] or _sha256(data) != record["sha256"]:
                raise ReleaseError(f"archive member disagrees with manifest: {relative}")
            observed_mode = f"{(archive.getinfo(member).external_attr >> 16) & 0o7777:04o}"
            if observed_mode != record["mode"]:
                raise ReleaseError(f"archive member mode disagrees with manifest: {relative}")
            if use_git_binding and repository_root is not None and expected_commit is not None:
                trusted_data = _git(repository_root, "show", f"{expected_commit}:{relative}")
                if data != trusted_data:
                    raise ReleaseError(
                        f"archive member differs from trusted Git commit: {relative}"
                    )
            if relative in {RUNTIME_LOCK_PATH, "requirements.txt", PLUGIN_MANIFEST_PATH}:
                archived_sbom_inputs[relative] = data
            if relative in expected_skill_sources:
                archived_skill_sources[relative] = data

    # Verify single-root claude.ai skill archive structure, portable frontmatter,
    # resolved relative links, and exact byte binding against the verified main archive / Git commit.
    with zipfile.ZipFile(skill_archive_path) as skill_zip:
        skill_names = skill_zip.namelist()
        if len(skill_names) != len(set(skill_names)):
            raise ReleaseError("skill archive contains duplicate entries")
        if len(skill_names) != skill_meta["file_count"]:
            raise ReleaseError("skill archive file count disagrees with release manifest")
        if "ads/SKILL.md" not in skill_names:
            raise ReleaseError("skill archive is missing single-root ads/SKILL.md")
        top_level_dirs = {PurePosixPath(member).parts[0] for member in skill_names if member}
        if top_level_dirs != {"ads"}:
            raise ReleaseError(
                f"skill archive must have exactly one top-level directory 'ads', found: {sorted(top_level_dirs)}"
            )
        expected_skill_names = [arc for _, arc in expected_skill_pairs]
        if skill_names != expected_skill_names:
            raise ReleaseError(
                "skill archive entries disagree with expected release skill set or order"
            )
        has_nested_subskill = False
        skill_members_by_path: dict[str, bytes] = {}
        for member in skill_names:
            for issue in validate_portable_path(member):
                raise ReleaseError(f"unsafe skill archive path {member!r}: {issue}")
            if not member.startswith("ads/"):
                raise ReleaseError(f"skill archive member must reside under ads/: {member}")
            if member.casefold().endswith(".py"):
                raise ReleaseError(f"skill archive must not contain Python file: {member}")
            data = skill_zip.read(member)
            source_rel = expected_skill_source_by_archive[member]
            expected_bytes = transform_skill_archive_bytes(member, archived_skill_sources[source_rel])
            if data != expected_bytes:
                raise ReleaseError(
                    f"skill archive member differs from verified release source: {member}"
                )
            skill_members_by_path[member] = data
            parts = PurePosixPath(member).parts
            if (
                len(parts) == 4
                and parts[0] == "ads"
                and parts[1] == "skills"
                and parts[2].startswith("ads-")
                and parts[3] == "SKILL.md"
            ):
                has_nested_subskill = True
            if member.endswith("/SKILL.md"):
                fm = _frontmatter(data.decode("utf-8"), member)
                extra = sorted(set(fm) - PORTABLE_SKILL_FRONTMATTER_KEYS)
                if extra:
                    raise ReleaseError(
                        f"skill archive contains non-portable frontmatter in {member}: {', '.join(extra)}"
                    )
        if not has_nested_subskill:
            raise ReleaseError("skill archive is missing nested ads/skills/ads-*/SKILL.md entries")
        _verify_skill_archive_relative_links(skill_members_by_path)

    if RUNTIME_LOCK_PATH not in archived_sbom_inputs or PLUGIN_MANIFEST_PATH not in archived_sbom_inputs:
        raise ReleaseError("release archive lacks required lockfile or plugin manifest")
    archived_plugin = json.loads(archived_sbom_inputs[PLUGIN_MANIFEST_PATH])
    if (
        not isinstance(archived_plugin, dict)
        or archived_plugin.get("name") != product["name"]
        or archived_plugin.get("version") != product["version"]
    ):
        raise ReleaseError("release product identity disagrees with archived plugin manifest")

    sbom = _json_object(output_dir / "sbom.cdx.json", "SBOM")
    with tempfile.TemporaryDirectory(prefix="paid-ads-sbom-verify-") as tmp:
        tmp_root = Path(tmp)
        for rel, content in archived_sbom_inputs.items():
            dest = tmp_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        expected_sbom = build_sbom(
            tmp_root,
            product["name"],
            product["version"],
            commit=commit,
        )
    if sbom != expected_sbom:
        raise ReleaseError("SBOM does not match the canonical requirements.lock projection")


def _check_grounding_and_capabilities(root: Path, as_of: date) -> dict[str, object]:
    manifests = root / PLUGIN_DIR / "control-plane" / "manifests"
    source_doc = _json_object(manifests / "source-ledger.json", "source ledger")
    claim_doc = _json_object(manifests / "claim-ledger.json", "claim ledger")
    capability_doc = _json_object(manifests / "capability-manifest.json", "capability manifest")
    registry_doc = _json_object(manifests / "control-registry.json", "control registry")
    profiles_doc = _json_object(manifests / "scoring-profiles.json", "scoring profiles")

    sources_raw = source_doc.get("sources")
    claims_raw = claim_doc.get("claims")
    platforms_raw = capability_doc.get("platforms")
    if (
        not isinstance(sources_raw, list)
        or not isinstance(claims_raw, list)
        or not isinstance(platforms_raw, list)
    ):
        raise ReleaseError("source, claim, and capability manifests require arrays")

    sources = {
        item["id"]: item
        for item in sources_raw
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    claims = {
        item["id"]: item
        for item in claims_raw
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    if len(sources) != len(sources_raw) or len(claims) != len(claims_raw):
        raise ReleaseError("source or claim ledger contains an invalid or duplicate ID")

    load_bearing = 0
    load_bearing_source_ids: set[str] = set()
    for claim_id, claim in claims.items():
        source_ids = claim.get("source_ids")
        if not isinstance(source_ids, list) or not source_ids:
            raise ReleaseError(f"claim {claim_id} has no sources")
        for source_id in source_ids:
            source = sources.get(source_id)
            if source is None or claim_id not in source.get("claim_ids", []):
                raise ReleaseError(f"claim/source reciprocity failed: {claim_id} -> {source_id}")
        if claim.get("load_bearing") is True:
            load_bearing += 1
            if claim.get("verdict") != "verified":
                raise ReleaseError(f"load-bearing claim is not verified: {claim_id}")
            try:
                verified = date.fromisoformat(str(claim["last_verified"]))
                due = date.fromisoformat(str(claim["refresh_due"]))
            except (KeyError, ValueError) as exc:
                raise ReleaseError(f"load-bearing claim has invalid refresh date: {claim_id}") from exc
            if verified > as_of or due < verified:
                raise ReleaseError(
                    f"load-bearing claim has an invalid verification window: {claim_id}"
                )
            if due < as_of:
                raise ReleaseError(f"load-bearing claim is stale: {claim_id}")
            load_bearing_source_ids.update(source_ids)
    if load_bearing == 0:
        raise ReleaseError("no load-bearing claims are registered")

    for source_id, source in sources.items():
        for claim_id in source.get("claim_ids", []):
            if claim_id not in claims or source_id not in claims[claim_id].get("source_ids", []):
                raise ReleaseError(f"source/claim reciprocity failed: {source_id} -> {claim_id}")
        if not source.get("license") or source.get("redistribution") == "prohibited":
            raise ReleaseError(f"source lacks releasable license metadata: {source_id}")
        if source_id in load_bearing_source_ids:
            try:
                retrieved = date.fromisoformat(str(source["retrieved_at"]))
                due = date.fromisoformat(str(source["refresh_due"]))
            except (KeyError, ValueError) as exc:
                raise ReleaseError(
                    f"load-bearing source has invalid refresh date: {source_id}"
                ) from exc
            if retrieved > as_of or due < retrieved:
                raise ReleaseError(
                    f"load-bearing source has an invalid verification window: {source_id}"
                )
            if due < as_of:
                raise ReleaseError(f"load-bearing source is stale: {source_id}")

    plugin_root = root / PLUGIN_DIR
    platform_ids: set[str] = set()
    for platform in platforms_raw:
        if not isinstance(platform, dict) or not isinstance(platform.get("id"), str):
            raise ReleaseError("capability platform is invalid")
        platform_id = platform["id"]
        if platform_id in platform_ids:
            raise ReleaseError(f"duplicate capability platform: {platform_id}")
        platform_ids.add(platform_id)
        for capability in platform.get("capabilities", []):
            for relative in [
                *capability.get("implementation_paths", []),
                *capability.get("fixture_paths", []),
                *capability.get("test_paths", []),
            ]:
                if not isinstance(relative, str):
                    raise ReleaseError(
                        f"{platform_id}.{capability.get('id')} evidence path is invalid: {relative!r}"
                    )
                exists = (
                    (plugin_root / relative).is_file()
                    or (plugin_root / "skills" / relative).is_file()
                    or (root / relative).is_file()
                    or (
                        relative == f"agents/audit-{platform_id}.md"
                        and (plugin_root / "agents" / "audit-platform.md").is_file()
                    )
                )
                if not exists:
                    raise ReleaseError(
                        f"{platform_id}.{capability.get('id')} evidence path is missing: {relative!r}"
                    )
            for source_id in capability.get("source_ids", []):
                if source_id not in sources:
                    raise ReleaseError(
                        f"{platform_id}.{capability.get('id')} references unknown source {source_id}"
                    )
    if len(platform_ids) != 12:
        raise ReleaseError(f"capability manifest covers {len(platform_ids)} platforms, expected 12")

    controls = registry_doc.get("controls", [])
    profiles = profiles_doc.get("profiles", [])
    enabled_profiles = [p["platform"] for p in profiles if p.get("status") == "enabled"]
    disabled_profiles = [p["platform"] for p in profiles if p.get("status") == "disabled"]
    return {
        "source_count": len(sources),
        "claim_count": len(claims),
        "load_bearing_claim_count": load_bearing,
        "platform_count": len(platform_ids),
        "registered_control_count": len(controls),
        "enabled_scoring_profile_count": len(enabled_profiles),
        "disabled_scoring_profile_count": len(disabled_profiles),
    }


def _load_audit_dependencies():
    script = Path(__file__).with_name("audit_dependencies.py")
    spec = importlib.util.spec_from_file_location("_release_audit_dependencies", script)
    if spec is None or spec.loader is None:
        raise ReleaseError(f"cannot load dependency audit helper: {script}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _source_tree(root: Path) -> str | None:
    if not _is_git_repo(root):
        return None
    try:
        return _git(root, "rev-parse", "HEAD^{tree}").decode("ascii").strip()
    except ReleaseError:
        return None


def _check_vulnerability_exceptions(root: Path, as_of: date) -> dict[str, object]:
    path = root / PLUGIN_DIR / "control-plane" / "manifests" / "vulnerability-exceptions.json"
    doc = _json_object(path, "vulnerability exceptions manifest")
    expires_raw = doc.get("expires_at")
    try:
        expires_at = date.fromisoformat(str(expires_raw))
    except ValueError as exc:
        raise ReleaseError("vulnerability exceptions expires_at is invalid") from exc
    if expires_at < as_of:
        raise ReleaseError(f"vulnerability exceptions manifest expired on {expires_at.isoformat()}")
    exceptions = doc.get("exceptions")
    if not isinstance(exceptions, list):
        raise ReleaseError("vulnerability exceptions field must be a list")
    audit_deps = _load_audit_dependencies()
    try:
        records, scope = audit_deps.load_exceptions(root, as_of)
    except Exception as exc:
        raise ReleaseError(f"vulnerability exception validation failed: {exc}") from exc
    return {
        "exception_count": len(records),
        "expires_at": expires_at.isoformat(),
        "guarded_code_scope": scope,
    }


def _check_legacy_tag_published(root: Path, remote: str) -> dict[str, object]:
    """Confirm the tag the legacy marketplace entry points at exists on ``remote``.

    The legacy ``claude-ads`` entry resolves to this tag, so v3 must not reach
    ``main`` before the tag is pushed. Only an exact ``refs/tags/<ref>`` match counts.
    """
    if not remote or remote.startswith("-"):
        raise ReleaseError(f"invalid legacy tag remote: {remote!r}")
    ref = f"refs/tags/{LEGACY_MARKETPLACE_ENTRY_SOURCE['ref']}"
    result = subprocess.run(
        ["git", "ls-remote", "--tags", "--", remote, ref],
        cwd=root,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
    )
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise ReleaseError(f"git ls-remote {remote} failed: {message}")
    refs = {line.split("\t", 1)[1] for line in result.stdout.decode("utf-8").splitlines() if "\t" in line}
    if ref not in refs:
        raise ReleaseError(
            f"{ref} is not on {remote}; push the frozen v2 line first "
            f"(git push {remote} {LEGACY_MARKETPLACE_ENTRY_SOURCE['ref']}) before merging v3"
        )
    return {"remote": remote, "ref": ref}


def evaluate_release_gate(
    root: Path,
    *,
    as_of: date | None = None,
    run_claude_cli: bool = True,
    legacy_tag_remote: str | None = None,
) -> dict[str, object]:
    """Evaluate locally verifiable release gates for the public v3 release."""
    today = as_of or _utc_today()
    commit_sha = _source_commit(root)
    tree_sha = _source_tree(root)
    checks: list[dict[str, object]] = []

    def check(check_id: str, operation) -> None:
        try:
            evidence = operation()
            checks.append({"id": check_id, "status": "pass", "evidence": evidence})
        except Exception as exc:
            checks.append({"id": check_id, "status": "fail", "error": str(exc)})

    def run_audit() -> dict[str, object]:
        errors = audit_repository(root, run_claude_cli=run_claude_cli, today=today)
        if errors:
            raise ReleaseError("repository audit failed: " + "; ".join(errors))
        return {"audited_file_count": len(discover_files(root))}

    def run_sbom_check() -> dict[str, object]:
        name, version = _product(root)
        sbom = build_sbom(root, name, version, commit=commit_sha)
        return {
            "bom_format": sbom["bomFormat"],
            "spec_version": sbom["specVersion"],
            "component_count": len(sbom["components"]),
        }

    check("repository-audit", run_audit)
    check("sbom-generation", run_sbom_check)
    check(
        "source-capability-integrity",
        lambda: _check_grounding_and_capabilities(root, today),
    )
    check(
        "vulnerability-exception-integrity",
        lambda: _check_vulnerability_exceptions(root, today),
    )
    if legacy_tag_remote is not None:
        check(
            "legacy-tag-published",
            lambda: _check_legacy_tag_published(root, legacy_tag_remote),
        )

    satisfied = all(item["status"] == "pass" for item in checks)
    subject: dict[str, str] = {"commit_sha": commit_sha}
    if tree_sha is not None:
        subject["tree_sha"] = tree_sha
    return {
        "schema_version": "3.0.0",
        "evidence_class": "release-gate-assessment",
        "evaluated_at": datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "subject": subject,
        "checks": checks,
        "release_gate_satisfied": satisfied,
    }


def _root(value: str | None) -> Path:
    if value:
        return Path(value).resolve()
    return Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", help="repository root (defaults to parent of tools/)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    audit_parser = subparsers.add_parser("audit", help="audit repository files and manifests")
    audit_parser.add_argument(
        "--include-untracked",
        action="store_true",
        default=True,
        help="also validate new nonignored files (enabled by default)",
    )
    audit_parser.add_argument(
        "--tracked-only",
        action="store_true",
        help="audit only Git-tracked index paths",
    )

    sbom_parser = subparsers.add_parser(
        "sbom", help="generate CycloneDX 1.5 SBOM from plugins/paid-ads/requirements.lock"
    )
    sbom_parser.add_argument("--output", help="optional path to write sbom.cdx.json")

    package_parser = subparsers.add_parser("package", help="build deterministic release artifacts")
    package_parser.add_argument("--output-dir", default="dist")
    package_parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="allow packaging a dirty Git worktree (useful for local smoke checks)",
    )

    verify_parser = subparsers.add_parser("verify", help="verify built release artifacts")
    verify_parser.add_argument("--output-dir", default="dist")
    verify_parser.add_argument(
        "--expected-commit",
        help="optional trusted 40-char Git commit expected in the release",
    )

    gate_parser = subparsers.add_parser("gate", help="evaluate release readiness gates")
    gate_parser.add_argument("--output", help="optional repository-relative path for gate report")
    gate_parser.add_argument(
        "--legacy-tag-remote",
        help="also require the legacy v2 tag on this remote (network; use before merging v3)",
    )

    args = parser.parse_args(argv)
    root = _root(args.root)

    try:
        if args.command == "audit":
            include_untracked = False if args.tracked_only else bool(args.include_untracked)
            errors = audit_repository(root, include_untracked=include_untracked)
            if errors:
                raise ReleaseError("repository audit failed:\n- " + "\n- ".join(errors))
            scope = (
                "tracked and new nonignored files"
                if include_untracked
                else "tracked files"
            )
            print(f"release audit passed ({scope})")
        elif args.command == "sbom":
            name, version = _product(root)
            rendered = _json_bytes(build_sbom(root, name, version))
            if args.output:
                out_path = Path(args.output)
                if not out_path.is_absolute():
                    out_path = (root / out_path).resolve()
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(rendered)
                print(f"sbom: {out_path}")
            else:
                sys.stdout.write(rendered.decode("utf-8"))
        elif args.command == "package":
            out_dir = Path(args.output_dir)
            if not out_dir.is_absolute():
                out_dir = (root / out_dir).resolve()
            artifacts = build_release(root, out_dir, allow_dirty=args.allow_dirty)
            expected = (
                _git(root, "rev-parse", "HEAD").decode("ascii").strip()
                if (_is_git_repo(root) and not args.allow_dirty)
                else None
            )
            verify_release(out_dir, expected_commit=expected, repository_root=root)
            for kind, path in artifacts.items():
                print(f"{kind}: {path}")
        elif args.command == "verify":
            out_dir = Path(args.output_dir)
            if not out_dir.is_absolute():
                out_dir = (root / out_dir).resolve()
            verify_release(
                out_dir,
                expected_commit=args.expected_commit,
                repository_root=root,
            )
            print("release artifacts verified")
        else:
            report = evaluate_release_gate(root, legacy_tag_remote=args.legacy_tag_remote)
            rendered = _json_bytes(report).decode("utf-8")
            if args.output:
                issues = validate_portable_path(args.output)
                if issues:
                    raise ReleaseError("unsafe gate output path: " + "; ".join(issues))
                output = (root / args.output).resolve()
                try:
                    output.relative_to(root)
                except ValueError as exc:
                    raise ReleaseError("gate output escapes repository root") from exc
                output.parent.mkdir(parents=True, exist_ok=True)
                if any(p.is_symlink() for p in (output.parent, output) if p.exists()):
                    raise ReleaseError("gate output path must not be a symlink")
                output.write_text(rendered, encoding="utf-8", newline="\n")
            print(rendered, end="")
            if not report["release_gate_satisfied"]:
                return 1
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        ReleaseError,
        subprocess.TimeoutExpired,
        zipfile.BadZipFile,
    ) as exc:
        print(f"release error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
