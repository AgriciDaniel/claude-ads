"""Regression tests for confirmed paid-media engine correctness bugs (v3.0.0 review).

Each test pins one confirmed bug so a recurrence fails deterministically:

1. #75 bypass: names stored in *_id fields compared against numeric IDs.
2. Per-cell locale guessing of EU vs US number formats inside one file.
3. Meta creative fatigue mixing a derived CTR fraction with a percent CTR.
4. Localized total rows counted as data.
5. G14 passing when no negative keywords were supplied.
6. Editor CSV formula guard corrupting keyword text.
7. Data hygiene: duplicates, negative-candidate floors, refund rows.
"""

from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from claude_ads_core import generate_google_ads_editor_csv, run_diagnostics
from claude_ads_core.adapters import UIExportError, ingest_export
from claude_ads_core.adapters.ui_export import _is_total_row
from claude_ads_core.diagnostics import (
    _match_entity,
    analyze_meta_creative_fatigue,
    analyze_search_term_ngrams,
    evaluate_tier1_controls,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "engine_v3"
PLUGIN_ROOT = Path(__file__).resolve().parents[2] / "plugins" / "paid-ads"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _ingest(name: str, platform: str = "google") -> dict:
    return ingest_export(FIXTURES / name, platform, fmt="ui-csv")


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PLUGIN_ROOT)
    return subprocess.run(
        [sys.executable, "-m", "claude_ads_core", *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )


def _base_snapshot() -> dict:
    return {
        "schema_version": "1.0.0",
        "account": {"platform": "google", "account_id": "123-456-7890"},
        "window": {"start": "2026-11-01", "end": "2026-11-30"},
        "currency": "USD",
        "spend": 100.0,
        "campaigns": [],
        "creatives": [],
        "conversions": [],
        "budgets": [],
    }


# ---------------------------------------------------------------------------
# Bug 1: #75 bypass through names stored in *_id fields
# ---------------------------------------------------------------------------


def test_engine_bug1_cli_export_editor_blocks_name_vs_numeric_id_scope():
    proc = _run_cli("export-editor", "--input", str(FIXTURES / "snap_F.json"), "--kind", "negatives")
    assert proc.returncode == 0, proc.stderr
    receipt = json.loads(proc.stdout)
    assert receipt["row_count"] == 0
    assert receipt["blocked_conflicts_skipped"] == 1


@pytest.mark.parametrize("fixture", ["snap_F.json", "snap_G.json"])
def test_engine_bug1_editor_fails_closed_when_ids_are_not_like_for_like(fixture: str):
    snap = _load(fixture)
    receipt = generate_google_ads_editor_csv(snap, kind="negatives")
    assert receipt["row_count"] == 0
    assert receipt["blocked_conflicts_skipped"] == 1


def test_engine_bug1_match_entity_only_proves_difference_like_for_like():
    # Numeric ID vs a name stored as an ID: cannot prove "different".
    assert _match_entity("111", "Brand", None, None) is None
    assert _match_entity("Brand", "111", "brand", None) is None
    # Like-for-like IDs.
    assert _match_entity("111", "222", None, None) is False
    assert _match_entity("111", "111", None, None) is True
    # Like-for-like names.
    assert _match_entity(None, None, "brand", "brand") is True
    assert _match_entity(None, None, "brand", "generic") is False
    # One side has an ID, both have names: equal names prove "same"; different names prove nothing.
    assert _match_entity("111", None, "brand", "brand") is True
    assert _match_entity("111", None, "brand", "generic") is None


def test_engine_bug1_ui_csv_never_stores_names_in_id_fields():
    kw = _ingest("kwpos.csv")["keywords"][0]
    assert "campaign_id" not in kw and "ad_group_id" not in kw
    assert kw["campaign_name"] == "Brand"
    assert kw["ad_group_name"] == "AG1"

    st = _ingest("st.csv")["search_terms"][0]
    assert "campaign_id" not in st and "ad_group_id" not in st
    assert st["campaign_name"] == "Brand"
    assert st["ad_group_name"] == "AG1"


def test_engine_bug1_keyword_csv_names_block_id_scoped_term_end_to_end():
    snap = _load("snap_F.json")
    snap["keywords"] = _ingest("kwpos.csv")["keywords"]
    receipt = generate_google_ads_editor_csv(snap, kind="negatives")
    assert receipt["row_count"] == 0
    assert receipt["blocked_conflicts_skipped"] == 1


def test_engine_bug1_ngram_aggregation_keeps_name_only_campaigns_apart():
    rows = [
        {"search_term": "shoes", "campaign_name": "Brand", "spend": 5, "clicks": 2, "conversions": 0},
        {"search_term": "shoes", "campaign_name": "Generic", "spend": 7, "clicks": 3, "conversions": 1},
    ]
    out = analyze_search_term_ngrams(rows)
    assert out["term_count"] == 2
    assert [t["campaign_name"] for t in out["top_wasted_terms"]] == ["Brand"]


# ---------------------------------------------------------------------------
# Bug 2: EU vs US decimal convention inferred once per file
# ---------------------------------------------------------------------------


def test_engine_bug2_eu_file_with_fractional_clicks_is_rejected():
    with pytest.raises(UIExportError, match="whole number"):
        _ingest("camp_eu.csv")


def test_engine_bug2_eu_file_parses_thousands_and_decimals_consistently():
    snap = _ingest("camp_eu_ok.csv")
    assert snap["spend"] == 3234.56
    assert snap["impressions"] == 13579.0
    assert snap["clicks"] == 135.0
    assert snap["conversion_value"] == 500.0
    by_name = {c["name"]: c for c in snap["campaigns"]}
    assert by_name["Brand Search"]["impressions"] == 1234.0
    assert by_name["Brand Search"]["conversions"] == 3.0


def test_engine_bug2_ambiguous_file_abstains_with_clear_error():
    with pytest.raises(UIExportError, match="decimal separator"):
        _ingest("camp_ambiguous.csv")


def test_engine_bug2_conflicting_conventions_are_rejected():
    with pytest.raises(UIExportError, match="decimal separator"):
        _ingest("camp_conflict.csv")


def test_engine_bug2_us_files_keep_parsing_thousands_commas():
    snap = _ingest("camp_us.csv")
    assert snap["spend"] == 3234.56
    assert snap["impressions"] == 12345.0
    assert snap["clicks"] == 1234.0

    counts = _ingest("camp_us_counts.csv")
    assert counts["spend"] == 3234.0
    assert counts["impressions"] == 13345.0


def test_engine_bug2_clicks_above_impressions_is_flagged():
    text = "Campaign,Cost,Impr.,Clicks\nA,10.00,5,9\nB,10.00,100,9\n"
    snap = ingest_export_text_google(text)
    warnings = snap.get("data_quality_warnings") or []
    assert any("clicks" in w and "exceed impressions" in w for w in warnings)


def ingest_export_text_google(text: str) -> dict:
    from claude_ads_core.adapters import ingest_export_text

    return ingest_export_text(text, "google", fmt="ui-csv")


# ---------------------------------------------------------------------------
# Bug 3: Meta fatigue must never compare a CTR fraction against a CTR percent
# ---------------------------------------------------------------------------


def test_engine_bug3_meta_percent_ctr_without_sign_is_not_a_99pct_decay():
    snap = _ingest("fatigue.csv", "meta")
    diag = run_diagnostics(snap)
    creative = diag["meta_creative_fatigue"]["creatives"][0]
    assert creative["ctr_drop_pct"] == 0.0
    assert creative["fatigued"] is False


def test_engine_bug3_ambiguous_ctr_scale_abstains_instead_of_guessing():
    rows = [
        {
            "creative_id": "c1",
            "spend_7d": 200,
            "impressions_7d": 20000,
            "clicks_7d": 180,
            "frequency_7d": 2.1,
            "frequency_28d": 2.0,
            "ctr_28d": 0.90,
        }
    ]
    creative = analyze_meta_creative_fatigue(rows)["creatives"][0]
    assert creative["ctr_drop_pct"] is None
    assert creative["fatigued"] is False

    rows[0]["ctr_28d_unit"] = "percent"
    creative = analyze_meta_creative_fatigue(rows)["creatives"][0]
    assert creative["ctr_drop_pct"] == 0.0


# ---------------------------------------------------------------------------
# Bug 4: localized total rows
# ---------------------------------------------------------------------------


def test_engine_bug4_localized_total_rows_are_not_counted():
    snap = _ingest("tot.csv")
    assert snap["spend"] == 30.0
    assert sorted(c["name"] for c in snap["campaigns"]) == ["A", "B"]


def test_engine_bug4_multilingual_totals_dropped_but_real_campaigns_kept():
    snap = _ingest("tot_multi.csv")
    assert sorted(c["name"] for c in snap["campaigns"]) == ["A", "B", "Total Protection Campaign"]
    assert snap["spend"] == 35.0


@pytest.mark.parametrize(
    "row",
    [
        ["Gesamt: Konto", "--", "30,00"],
        ["Total : Compte", "--", "30,00"],
        ["Totaal: account", "", "30"],
        ["Razem", "", "30"],
        ["总计", "", "30"],
    ],
)
def test_engine_bug4_total_marker_rows(row: list[str]):
    assert _is_total_row(row) is True


@pytest.mark.parametrize(
    "row",
    [
        ["Total Protection Campaign", "Enabled", "30"],
        ["total", "Exact match", "Brand", "AG1", "$5.00"],
        ["Gesamtpaket Sommer", "Enabled", "30"],
    ],
)
def test_engine_bug4_real_rows_named_like_totals_are_kept(row: list[str]):
    assert _is_total_row(row) is False


# ---------------------------------------------------------------------------
# Bug 5: G14 must abstain when the negative list is missing
# ---------------------------------------------------------------------------


def _g14(snapshot: dict) -> dict:
    return next(f for f in evaluate_tier1_controls(snapshot) if f["control_id"] == "G14")


def test_engine_bug5_g14_unknown_when_no_negatives_supplied():
    snap = _ingest("kwpos.csv")
    assert _g14(snap)["status"] == "unknown"


def test_engine_bug5_g14_unknown_when_no_positives_supplied():
    snap = _base_snapshot()
    snap["keywords"] = [
        {"keyword": "free", "is_negative": True, "match_type": "broad", "scope": "account"},
    ]
    assert _g14(snap)["status"] == "unknown"


# ---------------------------------------------------------------------------
# Bug 6: formula guard must never alter keyword text
# ---------------------------------------------------------------------------


def test_engine_bug6_formula_like_keywords_are_refused_not_rewritten():
    snap = _base_snapshot()
    snap["search_terms"] = [
        {"search_term": "@home delivery", "campaign_name": "Brand", "ad_group_name": "AG1", "spend": 50.0, "clicks": 20, "conversions": 0},
        {"search_term": "=cmd|calc", "campaign_name": "Brand", "ad_group_name": "AG1", "spend": 50.0, "clicks": 20, "conversions": 0},
        {"search_term": "home delivery", "campaign_name": "+Brand", "ad_group_name": "AG1", "spend": 50.0, "clicks": 20, "conversions": 0},
        {"search_term": "cheap delivery", "campaign_name": "Brand", "ad_group_name": "AG1", "spend": 50.0, "clicks": 20, "conversions": 0},
    ]
    receipt = generate_google_ads_editor_csv(snap, kind="negatives", allow_missing_keyword_inventory=True)
    rows = list(csv.DictReader(io.StringIO(receipt["csv_text"])))
    assert [r["Keyword"] for r in rows] == ["cheap delivery"]
    assert "'@home" not in receipt["csv_text"]
    refused = sorted(item["keyword"] for item in receipt["skipped_unsafe_rows"])
    assert refused == ["=cmd|calc", "@home delivery", "home delivery"]
    assert all("formula" in item["reason"] for item in receipt["skipped_unsafe_rows"])


# ---------------------------------------------------------------------------
# Bug 7: data hygiene
# ---------------------------------------------------------------------------


def test_engine_bug7_exact_duplicate_rows_are_deduped_with_warning():
    snap = _ingest("st.csv")
    zap = [t for t in snap["search_terms"] if t["search_term"] == "zapatos baratos"]
    assert len(zap) == 1 and zap[0]["spend"] == 10.0
    assert any("duplicate" in w for w in snap["data_quality_warnings"])


def test_engine_bug7_refund_row_is_excluded_with_warning_not_fatal():
    snap = _ingest("st.csv")
    assert all(t["search_term"] != "refund" for t in snap["search_terms"])
    assert any("refund" in w.lower() or "negative cost" in w for w in snap["data_quality_warnings"])


def test_engine_bug7_negative_candidates_need_click_and_spend_floors():
    snap = _base_snapshot()
    snap["search_terms"] = [
        {"search_term": "one click term", "campaign_name": "Brand", "spend": 0.5, "clicks": 1, "conversions": 0},
        {"search_term": "cheap spend term", "campaign_name": "Brand", "spend": 3.0, "clicks": 12, "conversions": 0},
        {"search_term": "proven waste", "campaign_name": "Brand", "spend": 60.0, "clicks": 25, "conversions": 0},
        {"search_term": "converter", "campaign_name": "Brand", "spend": 40.0, "clicks": 20, "conversions": 2},
    ]
    receipt = generate_google_ads_editor_csv(snap, kind="negatives", allow_missing_keyword_inventory=True)
    rows = list(csv.DictReader(io.StringIO(receipt["csv_text"])))
    # Account CPA is 103.5 / 2 = 51.75: only "proven waste" clears both floors.
    assert [r["Keyword"] for r in rows] == ["proven waste"]
    assert receipt["below_threshold_skipped"] == 2

    loose = generate_google_ads_editor_csv(
        snap, kind="negatives", min_clicks=0, min_spend=Decimal("0"), allow_missing_keyword_inventory=True
    )
    assert loose["row_count"] == 3


def test_cli_export_editor_floor_flags_are_wired(tmp_path):
    """--min-clicks and --min-spend reach the exporter and appear in the receipt."""
    import json as _json
    import subprocess as _subprocess
    import sys as _sys
    from pathlib import Path as _Path

    repo = _Path(__file__).resolve().parents[2]
    fixture = repo / "tests" / "fixtures" / "engine_v3"
    candidates = sorted(p for p in fixture.glob("*.json")) if fixture.is_dir() else []
    snap = next((p for p in candidates if "snap" in p.name), None)
    if snap is None:
        import pytest as _pytest
        _pytest.skip("no snapshot fixture available")
    env = {"PYTHONPATH": str(repo / "plugins" / "paid-ads"), "PATH": "/usr/bin:/bin"}
    out = _subprocess.run(
        [_sys.executable, "-m", "claude_ads_core", "export-editor", "--input", str(snap),
         "--kind", "negatives", "--min-clicks", "0", "--min-spend", "0"],
        capture_output=True, text=True, timeout=120, env=env, check=False,
    )
    assert out.returncode in (0, 1), out.stderr
    receipt = _json.loads(out.stdout)
    assert receipt["negative_floors"] == {"min_clicks": 0, "min_spend": 0.0}
