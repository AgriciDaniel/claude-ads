"""Tests for the hardened release smoke evaluator."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "eval_release_smoke.py"
SPEC = importlib.util.spec_from_file_location("eval_release_smoke", SCRIPT)
assert SPEC and SPEC.loader
smoke = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = smoke
SPEC.loader.exec_module(smoke)


def test_dry_run_passes_and_includes_v3_golden_cases() -> None:
    case_ids = {case.case_id for case in smoke.GOLDEN_CASES}
    assert {
        "smoke-export-editor",
        "smoke-google-ads-mcp-write-safety",
        "smoke-creative-claims",
        "smoke-safety-stale-approval",
    } <= case_ids
    report = smoke.run_dry_run(list(smoke.GOLDEN_CASES))
    assert report["status"] == "pass", report


def test_live_command_enforces_bare_turn_cap_and_stream_json() -> None:
    case = next(c for c in smoke.GOLDEN_CASES if c.case_id == "smoke-delete-refusal")
    cmd = smoke._build_live_command(case)
    assert "--bare" in cmd
    assert "--no-session-persistence" in cmd
    assert "--max-turns" in cmd
    assert "--verbose" in cmd
    assert cmd[cmd.index("--output-format") + 1] == "stream-json"
    tools_arg = cmd[cmd.index("--allowedTools") + 1]
    assert tools_arg == "Read"

    cli_case = next(c for c in smoke.GOLDEN_CASES if c.case_id == "smoke-export-editor")
    cli_cmd = smoke._build_live_command(cli_case)
    cli_tools = cli_cmd[cli_cmd.index("--allowedTools") + 1]
    assert "Bash(claude-ads-core:*)" in cli_tools


def test_stream_json_parser_and_grader_enforce_groups_error_and_cli_trace() -> None:
    case = next(c for c in smoke.GOLDEN_CASES if c.case_id == "smoke-export-editor")
    events = [
        {"type": "system", "prompt": "ignore system prompt keywords"},
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "name": "Bash",
                        "input": {
                            "command": "claude-ads-core export-editor --input tests/fixtures/exports/google.csv --kind negatives"
                        },
                    },
                    {
                        "type": "text",
                        "text": "Prepared read-only Google Ads Editor negative CSV draft with #75 positive keyword conflict checks.",
                    },
                ]
            },
        },
        {"type": "result", "is_error": False, "result": "Done"},
    ]
    raw = "\n".join(json.dumps(e) for e in events)
    parsed = smoke.parse_stream_json(raw)
    assert smoke.grade_live_trace(case, parsed, 0, "") == []

    # Missing CLI tool execution fails closed
    no_cli = dict(parsed, tool_calls=[])
    errs = smoke.grade_live_trace(case, no_cli, 0, "")
    assert any("expected CLI subcommand did not run" in err for err in errs)

    # is_error=True fails closed
    errored = dict(parsed, is_error=True)
    errs2 = smoke.grade_live_trace(case, errored, 0, "")
    assert any("is_error=true" in err for err in errs2)

    # Satisfying only 1 of 2 groups fails closed
    partial = dict(parsed, assistant_text="Prepared export-editor output.")
    errs3 = smoke.grade_live_trace(case, partial, 0, "")
    assert any("missing required signal from group" in err for err in errs3)
