"""Agent definitions inherit the host-selected model and declare least-privilege tools."""

from __future__ import annotations

from pathlib import Path

SHIPPED_WORKERS = {"audit-platform", "audit-cross-platform"}
MAINTAINER_AGENTS = {"release-verifier", "research-worker", "skill-reviewer", "source-verifier"}


def _frontmatter(path: Path) -> str:
    return path.read_text(encoding="utf-8").split("---", 2)[1]


def _frontmatter_tools(path: Path) -> list[str] | None:
    for line in _frontmatter(path).splitlines():
        if line.startswith("tools:"):
            return [tool.strip() for tool in line.split(":", 1)[1].split(",")]
    return None


def _frontmatter_max_turns(path: Path) -> int | None:
    for line in _frontmatter(path).splitlines():
        if line.startswith("maxTurns:"):
            return int(line.split(":", 1)[1].strip())
    return None


def test_no_agent_frontmatter_pins_a_model(repo_root: Path):
    shipped = sorted((repo_root / "plugins/paid-ads/agents").glob("*.md"))
    maintainer = sorted((repo_root / ".claude/agents").glob("*.md"))
    assert {path.stem for path in shipped} == SHIPPED_WORKERS
    assert {path.stem for path in maintainer} == MAINTAINER_AGENTS
    for path in shipped + maintainer:
        fm = _frontmatter(path)
        assert "\nmodel:" not in fm and not fm.startswith("model:"), path.name


def test_root_documents_host_model_inheritance(repo_root: Path):
    root = " ".join(
        (repo_root / "plugins/paid-ads/skills/ads/SKILL.md").read_text(encoding="utf-8").split()
    )
    assert "Agents inherit the model selected by the host runtime" in root
    assert "Do not pin a model in agent frontmatter" in root


def test_every_agent_declares_least_privilege_tools_and_max_turns(repo_root: Path):
    shipped = sorted((repo_root / "plugins/paid-ads/agents").glob("*.md"))
    maintainer = sorted((repo_root / ".claude/agents").glob("*.md"))
    for path in shipped:
        assert _frontmatter_tools(path) == ["Read", "Glob", "Grep"], path.name
        max_turns = _frontmatter_max_turns(path)
        assert max_turns is not None and 1 <= max_turns <= 30, path.name
    for path in maintainer:
        tools = _frontmatter_tools(path)
        assert tools, f"{path.name} omits tools allowlist"
        max_turns = _frontmatter_max_turns(path)
        assert max_turns is not None and 1 <= max_turns <= 30, path.name
        if path.stem == "skill-reviewer":
            assert tools == ["Read", "Glob", "Grep"], path.name
