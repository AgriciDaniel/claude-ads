"""Round 3 regression tests for the final independent review of the paid-media engine.

Each test pins one confirmed finding so a recurrence fails deterministically.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from claude_ads_core import generate_google_ads_editor_csv, run_diagnostics
from claude_ads_core.adapters import ingest_export, ingest_export_text
from claude_ads_core.adapters.ui_export import UIExportError
from claude_ads_core.editor_export import EditorExportError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "engine_v3"
PORTABLE = Path(__file__).resolve().parents[2] / "plugins" / "paid-ads" / "scripts" / "diagnose_portable.py"


def _ingest(name: str, platform: str = "google", **context) -> dict:
    return ingest_export(FIXTURES / name, platform, fmt="ui-csv", context=context or None)


def _text(text: str, platform: str = "google", **context) -> dict:
    return ingest_export_text(text, platform, fmt="ui-csv", context=context or None)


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
    row = {"search_term": term, "spend": 100.0, "clicks": 50, "impressions": 500, "conversions": 0,
           "campaign_name": "Brand", "ad_group_name": "AG1"}
    row.update(kw)
    return row


def _warnings(snap: dict) -> str:
    return " | ".join(snap.get("data_quality_warnings") or [])


# 1. An inventory without an enabled or paused positive is not an inventory ---------


def test_r3_item1_negative_only_inventory_fails_closed():
    snap = json.loads((FIXTURES / "snap_negonly.json").read_text())
    with pytest.raises(EditorExportError, match="#75"):
        generate_google_ads_editor_csv(snap, kind="negatives", min_spend=0)
    receipt = generate_google_ads_editor_csv(
        snap, kind="negatives", min_spend=0, allow_missing_keyword_inventory=True
    )
    assert receipt["row_count"] == 1


def test_r3_item1_removed_only_positives_fail_closed_but_paused_counts():
    removed = [{"keyword": "shoes", "is_negative": False, "match_type": "exact", "status": "removed",
                "campaign_name": "Brand"}]
    snap = _base(search_terms=[_st("cheap socks")], keywords=removed)
    with pytest.raises(EditorExportError, match="enabled or paused"):
        generate_google_ads_editor_csv(snap, kind="negatives")
    paused = [dict(removed[0], status="paused")]
    receipt = generate_google_ads_editor_csv(_base(search_terms=[_st("cheap socks")], keywords=paused), kind="negatives")
    assert receipt["row_count"] == 1


# 2. One date order per file ------------------------------------------------------


def test_r3_item2_day_first_banner_and_day_column():
    assert _ingest("uk_banner.csv")["window"] == {"start": "2026-11-01", "end": "2026-11-30"}
    assert _ingest("uk_days.csv")["window"] == {"start": "2026-11-01", "end": "2026-11-30"}


def test_r3_item2_month_first_is_applied_consistently():
    text = (
        "Day,Campaign,Campaign status,Currency code,Cost,Impr.,Clicks,Conversions\n"
        "11/01/2026,A,Enabled,USD,10.00,100,10,1\n"
        "11/02/2026,A,Enabled,USD,10.00,100,10,1\n"
        "11/30/2026,A,Enabled,USD,10.00,100,10,1\n"
    )
    assert _text(text)["window"] == {"start": "2026-11-01", "end": "2026-11-30"}


def test_r3_item2_all_ambiguous_dates_mark_window_unknown():
    text = (
        "Day,Campaign,Campaign status,Currency code,Cost,Impr.,Clicks,Conversions\n"
        "01/11/2026,A,Enabled,GBP,10.00,100,10,1\n"
        "02/11/2026,A,Enabled,GBP,10.00,100,10,1\n"
    )
    snap = _text(text)
    assert snap["window"]["start"] == "1970-01-01"
    assert "date order" in _warnings(snap)


def test_r3_item2_mixed_date_orders_are_refused():
    text = (
        "Day,Campaign,Campaign status,Currency code,Cost,Impr.,Clicks,Conversions\n"
        "13/11/2026,A,Enabled,GBP,10.00,100,10,1\n"
        "11/14/2026,A,Enabled,GBP,10.00,100,10,1\n"
    )
    with pytest.raises(UIExportError, match="date order"):
        _text(text)


# 3. Diagnostics JSON keeps the report's keyword protection ----------------------


def test_r3_item3_diagnostics_input_keeps_keyword_added_and_excluded_protection():
    snap = _ingest("st_excluded.csv")
    from_snapshot = generate_google_ads_editor_csv(snap, kind="negatives", min_spend=0)
    diagnostics = json.loads(json.dumps(run_diagnostics(snap)))
    from_diagnostics = generate_google_ads_editor_csv(diagnostics, kind="negatives", min_spend=0)
    terms = sorted(line.split(",")[2] for line in from_diagnostics["csv_text"].splitlines()[1:])
    assert terms == ["cheap running shoes", "free shoes"]
    assert from_diagnostics["csv_text"] == from_snapshot["csv_text"]
    blocked = sorted(c["candidate_negative"] for c in from_diagnostics["skipped_conflicts"])
    assert blocked == ["nike sale", "running shoes"]


def test_r3_item3_missing_inventory_message_does_not_ask_for_a_supplied_keyword_column():
    diagnostics = json.loads(json.dumps(run_diagnostics(_ingest("st_excluded.csv"))))
    diagnostics.pop("negative_keyword_protection", None)
    with pytest.raises(EditorExportError) as exc:
        generate_google_ads_editor_csv(diagnostics, kind="negatives", min_spend=0)
    message = str(exc.value)
    assert "includes the Keyword column" not in message
    assert "enabled or paused" in message


# 4. ID-only Campaign and Ad Group labels are refused ------------------------------


def test_r3_item4_numeric_id_labels_are_refused():
    receipt = generate_google_ads_editor_csv(_ingest("st_ids.csv"), kind="negatives")
    assert receipt["row_count"] == 0
    assert "12345678" not in receipt["csv_text"]
    refused = receipt["skipped_id_only_rows"]
    assert refused[0]["keyword"] == "free stuff"
    assert "name" in refused[0]["reason"]


def test_r3_item4_ad_group_id_without_name_is_refused():
    snap = _base(
        search_terms=[_st("cheap socks", ad_group_name=None, ad_group_id="999")],
        keywords=[{"keyword": "shoes", "is_negative": False, "match_type": "exact", "campaign_name": "Brand"}],
    )
    receipt = generate_google_ads_editor_csv(snap, kind="negatives")
    assert receipt["row_count"] == 0
    assert receipt["skipped_id_only_rows"][0]["keyword"] == "cheap socks"


# 5. Impression share is weighted by eligible impressions --------------------------


def test_r3_item5_ratios_weighted_by_eligible_impressions_package_and_portable():
    camp = _ingest("camp_elig.csv")["campaigns"][0]
    assert camp["search_is"] == pytest.approx(1100 / 3000, abs=1e-4)
    assert camp["is_lost_budget"] == pytest.approx(1900 / 3000, abs=1e-4)
    portable = _portable("camp_elig.csv")["budget_is_triage"]["campaigns"][0]
    assert portable["is_lost_budget"] == pytest.approx(1900 / 3000, abs=1e-4)


# Nits -----------------------------------------------------------------------------


def test_r3_nit_currency_flag_conflicting_with_file_code_warns():
    snap = _ingest("uk_banner.csv", currency="EUR")
    assert snap["currency"] == "GBP"
    assert "--currency" in _warnings(snap)


def test_r3_nit_editor_criterion_type_parses_polarity_and_match_type():
    keywords = {k["keyword"]: k for k in _ingest("kw_editor.csv")["keywords"]}
    assert keywords["running shoes"]["is_negative"] is False
    assert keywords["running shoes"]["match_type"] == "exact"
    assert keywords["free"]["is_negative"] is True and keywords["free"]["match_type"] == "exact"
    assert keywords["cheap"]["is_negative"] is True and keywords["cheap"]["match_type"] == "phrase"
    assert keywords["cheap"]["scope"] == "campaign"


def test_r3_nit_microsoft_copyright_footer_is_dropped():
    terms = [st["search_term"] for st in _ingest("msft.csv")["search_terms"]]
    assert terms == ["foo bar"]
    portable = _portable("msft.csv")
    assert portable["search_term_ngrams"]["term_count"] == 1


def test_r3_nit_blank_purchases_cell_falls_back_to_purchase_results():
    snap = _ingest("meta_blankpurch.csv", "meta")
    assert snap["campaigns"][0]["conversions"] == 10
    assert "Results" in _warnings(snap)


def test_r3_nit_bare_total_row_drop_is_warned():
    text = (
        "Search term,Campaign,Ad group,Currency code,Cost,Clicks,Conversions\n"
        "shoes,Brand,AG1,USD,10.00,10,1\n"
        "Total,,,USD,10.00,10,1\n"
    )
    snap = _text(text)
    assert [st["search_term"] for st in snap["search_terms"]] == ["shoes"]
    assert "Total" in _warnings(snap)
