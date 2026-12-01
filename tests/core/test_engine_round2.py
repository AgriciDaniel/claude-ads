"""Round 2 regression tests for confirmed paid-media engine bugs (adversarial re-review).

Each test pins one confirmed bug so a recurrence fails deterministically.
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
from claude_ads_core.adapters import ingest_export, ingest_export_text
from claude_ads_core.diagnostics import _tokens, analyze_search_term_ngrams
from claude_ads_core.editor_export import EditorExportError
from claude_ads_core.math_engine import MathEngineError, compute_unit_metrics

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "engine_v3"
PLUGIN_ROOT = Path(__file__).resolve().parents[2] / "plugins" / "paid-ads"
PORTABLE = PLUGIN_ROOT / "scripts" / "diagnose_portable.py"


def _ingest(name: str, platform: str = "google") -> dict:
    return ingest_export(FIXTURES / name, platform, fmt="ui-csv")


def _cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PLUGIN_ROOT)
    return subprocess.run(
        [sys.executable, "-m", "claude_ads_core", *args],
        capture_output=True, text=True, timeout=60, env=env, check=False,
    )


def _portable(name: str) -> dict:
    proc = subprocess.run(
        [sys.executable, "-I", str(PORTABLE), str(FIXTURES / name)],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _base(**extra) -> dict:
    snap = {
        "schema_version": "1.0.0",
        "account": {"platform": "google", "account_id": "1"},
        "window": {"start": "2026-11-01", "end": "2026-11-30"},
        "currency": "USD",
        "spend": 1000.0,
        "campaigns": [],
        "creatives": [],
        "conversions": [],
        "budgets": [],
    }
    snap.update(extra)
    return snap


def _st(term: str, **kw) -> dict:
    row = {"search_term": term, "spend": 100.0, "clicks": 50, "impressions": 500, "conversions": 0}
    row.update(kw)
    return row


def _pos(text: str, **kw) -> dict:
    row = {"keyword": text, "is_negative": False, "match_type": "exact", "status": "enabled"}
    row.update(kw)
    return row


def _rows(receipt: dict) -> list[dict]:
    return list(csv.DictReader(io.StringIO(receipt["csv_text"])))


# 1. Search terms report Keyword / Added columns and missing inventory -------------


def test_r2_item1_added_and_triggering_keyword_terms_never_become_negatives():
    snap = _ingest("st_added.csv")
    receipt = generate_google_ads_editor_csv(snap, kind="negatives")
    keywords = [r["Keyword"] for r in _rows(receipt)]
    assert "buy running shoes" not in keywords
    assert keywords == ["free shoes"]


def test_r2_item1_cli_st_added_does_not_emit_added_exact_keyword():
    proc = _cli("export-editor", "--input", str(FIXTURES / "st_added.csv"), "--kind", "negatives")
    assert proc.returncode == 0, proc.stderr
    assert "buy running shoes" not in json.loads(proc.stdout)["csv_text"]


def test_r2_item1_no_keyword_inventory_fails_closed_unless_opted_in(tmp_path: Path):
    snap = _base(search_terms=[_st("cheap shoes", campaign_name="C", ad_group_name="AG")])
    with pytest.raises(EditorExportError, match="keyword"):
        generate_google_ads_editor_csv(snap, kind="negatives")
    receipt = generate_google_ads_editor_csv(snap, kind="negatives", allow_missing_keyword_inventory=True)
    assert receipt["row_count"] == 1
    assert any("#75" in w for w in receipt["warnings"])

    path = tmp_path / "st.csv"
    path.write_text("Search term,Campaign,Ad group,Clicks,Impr.,Cost,Conversions\ncheap shoes,C,AG,50,500,100.00,0\n")
    proc = _cli("export-editor", "--input", str(path), "--kind", "negatives")
    assert proc.returncode == 2 and "keyword inventory" in proc.stdout + proc.stderr
    opted = _cli("export-editor", "--input", str(path), "--kind", "negatives", "--allow-missing-keyword-inventory")
    assert opted.returncode == 0 and json.loads(opted.stdout)["row_count"] == 1


# 2. Unknown conversions are unknown, never zero -----------------------------------


@pytest.mark.parametrize(("fixture", "metric"), [("st_allconv.csv", "all conv."), ("st_byconvtime.csv", "conversions (by conv. time)")])
def test_r2_item2_alternate_conversion_columns_are_recognized(fixture: str, metric: str):
    snap = _ingest(fixture)
    assert snap["search_terms"][0]["conversions"] == 15.0
    assert snap["conversion_metric"] == metric
    ng = analyze_search_term_ngrams(snap["search_terms"])
    assert ng["conversions_known"] is True
    assert ng["zero_conversion_spend"] == 0.0


def test_r2_item2_missing_conversions_column_is_unknown_everywhere():
    snap = _ingest("st_noconv.csv")
    assert "conversions" not in snap["search_terms"][0]
    assert any("conversion" in w for w in snap["data_quality_warnings"])
    ng = analyze_search_term_ngrams(snap["search_terms"])
    assert ng["zero_conversion_spend"] is None
    assert ng["zero_conversion_spend_share_pct"] is None
    assert ng["top_wasted_terms"] == []
    g16 = next(f for f in run_diagnostics(snap)["findings"] if f["control_id"] == "G16")
    assert g16["status"] == "unknown"
    port = _portable("st_noconv.csv")
    assert port["search_term_ngrams"]["zero_conversion_spend"] is None


# 3. Real campaigns whose names start with a total marker --------------------------


def test_r2_item3_campaigns_named_like_totals_are_kept():
    snap = _ingest("camp_total_name.csv")
    assert sorted(c["name"] for c in snap["campaigns"]) == ["Generic", "Sum: Promo Sale", "Total - Brand"]
    assert snap["spend"] == 5000.0
    assert _portable("camp_total_name.csv")["math"]["spend"] == 5000.0


# 4. Meta Results only count with a conversion Result indicator --------------------


def test_r2_item4_meta_results_need_conversion_indicator():
    snap = _ingest("meta_mixed.csv", "meta")
    by_name = {c["name"]: c for c in snap["campaigns"]}
    assert by_name["Sales"]["conversions"] == 3.0
    assert "conversions" not in by_name["Traffic"]
    assert snap["conversions"] == []
    assert any("Result indicator" in w for w in snap["data_quality_warnings"])


# 5. Currency resolution ------------------------------------------------------------


def test_r2_item5_header_currency_beats_dollar_symbol():
    assert _ingest("camp_mxn.csv")["currency"] == "MXN"


def test_r2_item5_dollar_or_no_symbol_is_not_silently_usd():
    snap = ingest_export_text("Campaign,Cost\nA,$10.00\n", "google", fmt="ui-csv")
    assert snap["currency"] == "XXX"
    assert any("currency" in w.lower() for w in snap["data_quality_warnings"])
    eu = _ingest("camp_de.csv")
    assert eu["currency"] == "XXX"
    forced = ingest_export_text("Campaign,Cost\nA,$10.00\n", "google", fmt="ui-csv", context={"currency": "cad"})
    assert forced["currency"] == "CAD"


def test_r2_item5_real_symbol_prefixes_parse():
    snap = _ingest("camp_br.csv")
    assert snap["currency"] == "BRL"
    assert snap["spend"] == 1234.56


# 6. Window never fabricated as today ----------------------------------------------


def test_r2_item6_localized_banner_parsed_and_unknown_window_flagged():
    assert _ingest("camp_de.csv")["window"] == {"start": "2026-11-01", "end": "2026-11-30"}
    snap = ingest_export_text("Campaign,Cost\nA,10.00\n", "google", fmt="ui-csv")
    assert snap["window_known"] is False
    assert snap["window"]["start"] == "1970-01-01"
    assert any("window" in w for w in snap["data_quality_warnings"])


# 7. Campaign rows with the same name but different identity -----------------------


def test_r2_item7_same_name_different_status_stays_separate():
    snap = _ingest("camp_dupname.csv")
    assert len(snap["campaigns"]) == 2
    statuses = sorted(c["status"] for c in snap["campaigns"])
    assert statuses == ["enabled", "paused"]
    enabled = next(c for c in snap["campaigns"] if c["status"] == "enabled")
    assert enabled["is_lost_budget"] == 0.4


def test_r2_item7_day_segmented_ratios_are_eligible_impression_weighted_not_last_wins():
    text = (
        "Day,Campaign,Clicks,Impr.,Cost,Conversions,Search impr. share,Target CPA\n"
        "2026-11-01,Brand,10,900,10.00,1,50.00%,40.00\n"
        "2026-11-02,Brand,10,100,10.00,1,90.00%,60.00\n"
    )
    camp = ingest_export_text(text, "google", fmt="ui-csv")["campaigns"][0]
    # Round 3: weights are eligible impressions (900 / 0.5 = 1800 and 100 / 0.9 = 111.1),
    # so share = 1000 / 1911.1, not the impression-weighted 0.54.
    assert camp["search_is"] == pytest.approx(1000 / (1800 + 100 / 0.9), abs=1e-6)
    assert "target_cpa" not in camp


# 8. Shared text normalizer --------------------------------------------------------


def test_r2_item8_turkish_and_devanagari_tokens_and_aggregation():
    assert _tokens("İstanbul otel") == ("istanbul", "otel")
    assert _tokens("सस्ते जूते") == ("सस्ते", "जूते")
    snap = _base(
        search_terms=[_st("istanbul otel", campaign_id="1", ad_group_id="10")],
        keywords=[_pos("İstanbul otel", campaign_id="1", ad_group_id="10")],
    )
    assert generate_google_ads_editor_csv(snap, kind="negatives")["row_count"] == 0
    ng = analyze_search_term_ngrams([
        _st("ﬁt shoes", campaign_id="1"),
        _st("fit  Shoes", campaign_id="1", conversions=3),
    ])
    assert ng["term_count"] == 1 and ng["top_wasted_terms"] == []


# 9. Scope-less search terms -------------------------------------------------------


def test_r2_item9_no_campaign_scope_is_refused_not_account_level():
    snap = _base(search_terms=[_st("cheap shoes")], keywords=[_pos("shoes", campaign_id="1")])
    receipt = generate_google_ads_editor_csv(snap, kind="negatives")
    assert receipt["row_count"] == 0
    assert "Account Negative" not in receipt["csv_text"]
    assert receipt["skipped_unscoped_rows"][0]["keyword"] == "cheap shoes"


# 10. Paused positives are protected -----------------------------------------------


def test_r2_item10_paused_positive_keywords_are_protected():
    snap = _base(
        # Round 3: an Editor row needs names, so the term carries them besides the IDs.
        search_terms=[_st("shoes", campaign_id="1", ad_group_id="10", campaign_name="Brand", ad_group_name="AG")],
        keywords=[_pos("shoes", status="paused", campaign_id="1", ad_group_id="10")],
    )
    receipt = generate_google_ads_editor_csv(snap, kind="negatives")
    assert receipt["row_count"] == 0 and receipt["blocked_conflicts_skipped"] == 1


# 11. Gross margin input rule ------------------------------------------------------


def test_r2_item11_gross_margin_fraction_or_explicit_percent_only():
    assert compute_unit_metrics(spend=1, gross_margin="0.25")["break_even_roas"] == 4.0
    assert compute_unit_metrics(spend=1, gross_margin=1)["break_even_roas"] == 1.0
    assert compute_unit_metrics(spend=1, gross_margin="25%")["break_even_roas"] == 4.0
    for bad in ("1.01", "25", 40):
        with pytest.raises(MathEngineError, match="ambiguous"):
            compute_unit_metrics(spend=1, gross_margin=bad)
    proc = _cli("math", "--spend", "10", "--gross-margin", "40")
    assert proc.returncode == 2 and "ambiguous" in proc.stdout + proc.stderr
    assert json.loads(_cli("math", "--spend", "10", "--gross-margin", "40%").stdout)["unit_metrics"]["break_even_roas"] == 2.5


# 13. Bid strategy labels match Google Ads Editor ----------------------------------


def test_r2_item13_bid_strategy_label_is_editor_exact():
    snap = _base(campaigns=[{
        "campaign_id": "1", "name": "Core", "status": "enabled", "spend": 3000.0,
        "conversions": 100.0, "bidding_strategy": "target_cpa", "target_cpa": 60.0, "is_lost_budget": 0.35,
    }])
    rows = _rows(generate_google_ads_editor_csv(snap, kind="bid-targets"))
    assert rows[0]["Bid Strategy Type"] == "Target CPA"
