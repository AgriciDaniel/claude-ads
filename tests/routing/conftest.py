"""Routing test fixtures bound to plugins/paid-ads/skills/."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_NAME_RE = re.compile(r"^name:\s*(.+)$", re.MULTILINE)
_DESC_RE = re.compile(r'^description:\s*"(.+?)"\s*$', re.MULTILINE | re.DOTALL)


def _parse_frontmatter(text: str) -> dict[str, str]:
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}
    fm = match.group(1)
    out: dict[str, str] = {}
    name_match = _NAME_RE.search(fm)
    if name_match:
        out["name"] = name_match.group(1).strip()
    desc_match = _DESC_RE.search(fm)
    if desc_match:
        out["description"] = desc_match.group(1).strip()
    return out


@pytest.fixture(scope="session")
def plugin_root(repo_root: Path) -> Path:
    return repo_root / "plugins" / "paid-ads"


@pytest.fixture(scope="session")
def skill_descriptions(plugin_root: Path) -> dict[str, str]:
    """Return {skill_name: description_text} for every SKILL.md under plugins/paid-ads/skills/."""
    result: dict[str, str] = {}
    for path in sorted((plugin_root / "skills").glob("*/SKILL.md")):
        fm = _parse_frontmatter(path.read_text(encoding="utf-8"))
        if "name" in fm and "description" in fm:
            result[fm["name"]] = fm["description"]
    return result
