"""Parity between the claude_ads_core package and the stdlib-only portable script.

One shared fixture corpus runs through both engines. For inputs both accept, every
key the portable output shares with the package diagnostics must hold the same
value (recursively). For inputs the package rejects, the portable script must
also exit non-zero. Keyword exports must never be read as campaign reports.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from claude_ads_core import run_diagnostics
from claude_ads_core.adapters import AdapterError, ingest_export

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "engine_v3"
PORTABLE = REPO_ROOT / "plugins" / "paid-ads" / "scripts" / "diagnose_portable.py"

# (fixture, platform, expected outcome for BOTH engines)
CORPUS = [
    ("camp_us.csv", "google", "ok"),
    ("camp_us_counts.csv", "google", "ok"),
    ("camp_eu_ok.csv", "google", "ok"),
    ("tot.csv", "google", "ok"),
    ("tot_multi.csv", "google", "ok"),
    ("st.csv", "google", "ok"),
    ("inj.csv", "google", "ok"),
    ("fatigue.csv", "meta", "ok"),
    ("camp_total_name.csv", "google", "ok"),
    ("camp_dupname.csv", "google", "ok"),
    ("camp_mxn.csv", "google", "ok"),
    ("camp_br.csv", "google", "ok"),
    ("camp_de.csv", "google", "ok"),
    ("meta_mixed.csv", "meta", "ok"),
    ("st_noconv.csv", "google", "ok"),
    ("st_allconv.csv", "google", "ok"),
    ("st_byconvtime.csv", "google", "ok"),
    ("st_added.csv", "google", "ok"),
    ("camp_eu.csv", "google", "error"),
    ("camp_ambiguous.csv", "google", "error"),
    ("camp_conflict.csv", "google", "error"),
    ("multicur.csv", "google", "error"),
    ("camp_hdr_conflict.csv", "google", "error"),
    ("camp_hdr_col_conflict.csv", "google", "error"),
    ("camp_hdr_ok.csv", "google", "ok"),
    ("uk_days.csv", "google", "ok"),
    ("msft.csv", "google", "ok"),
    ("camp_elig.csv", "google", "ok"),
    ("meta_blankpurch.csv", "meta", "ok"),
    ("st_excluded.csv", "google", "ok"),
    ("st1.csv", "google", "ok"),
    ("kw.csv", "google", "keywords"),
    ("kwpos.csv", "google", "keywords"),
]


# Snapshot-level metadata (currency, reporting window) exists only in the package;
# the portable script emits no currency or window, so those notes are not compared.
_PACKAGE_ONLY_NOTES = ("currency unknown", "reporting window unknown", "date order ambiguous", "--currency ")


def _package(name: str, platform: str) -> tuple[dict[str, Any] | None, str | None]:
    try:
        snapshot = ingest_export(FIXTURES / name, platform, fmt="ui-csv")
    except AdapterError as exc:
        return None, str(exc)
    result = run_diagnostics(snapshot)
    notes = [n for n in result.get("data_quality_warnings", []) if not n.startswith(_PACKAGE_ONLY_NOTES)]
    result.pop("data_quality_warnings", None)
    if notes:
        result["data_quality_warnings"] = notes
    return result, None


def _portable(name: str) -> tuple[dict[str, Any] | None, str | None]:
    proc = subprocess.run(
        [sys.executable, "-I", str(PORTABLE), str(FIXTURES / name)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        return None, proc.stderr
    return json.loads(proc.stdout), None


def _assert_overlap_equal(pkg: Any, port: Any, path: str, compared: list[str]) -> None:
    if isinstance(pkg, dict) and isinstance(port, dict):
        for key in sorted(set(pkg) & set(port)):
            _assert_overlap_equal(pkg[key], port[key], f"{path}.{key}", compared)
        return
    if isinstance(pkg, list) and isinstance(port, list):
        assert len(pkg) == len(port), f"{path}: package has {len(pkg)} items, portable has {len(port)}"
        for idx, (left, right) in enumerate(zip(pkg, port)):
            _assert_overlap_equal(left, right, f"{path}[{idx}]", compared)
        return
    compared.append(path)
    assert pkg == port, f"{path}: package={pkg!r} portable={port!r}"


@pytest.mark.parametrize(("fixture", "platform", "expected"), CORPUS, ids=[c[0] for c in CORPUS])
def test_engine_parity_package_and_portable_agree(fixture: str, platform: str, expected: str):
    pkg, pkg_error = _package(fixture, platform)
    port, port_error = _portable(fixture)

    if expected == "error":
        assert pkg is None, f"package accepted {fixture}"
        assert port is None, f"portable accepted {fixture}: {port}"
        assert '"status": "invalid"' in port_error
        return

    assert pkg_error is None, pkg_error
    assert port_error is None, port_error

    if expected == "keywords":
        # Neither engine may turn keyword rows into campaign spend or bid triage.
        assert pkg["math"]["unit_metrics"]["spend"] is not None
        assert "budget_is_triage" not in pkg and "budget_is_triage" not in port
        assert "math" not in port
        assert "keyword_self_blocking" in pkg
        assert port["report_type"] == "keywords"
        assert port["keyword_self_blocking"]["abstained"] is True
        return

    shared = sorted((set(pkg) & set(port)) - {"report_type"})
    assert shared, f"no shared report keys for {fixture}: package={sorted(pkg)} portable={sorted(port)}"
    compared: list[str] = []
    for key in shared:
        _assert_overlap_equal(pkg[key], port[key], key, compared)
    assert compared, f"overlap for {fixture} compared no leaf values"
    assert ("data_quality_warnings" in pkg) == ("data_quality_warnings" in port)
