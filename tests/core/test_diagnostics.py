from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from claude_ads_core.adapters import ForgivingExportAdapter, UIExportError, ingest_export, ingest_export_text
from claude_ads_core.contracts import validate_contract
from claude_ads_core.control_registry import load_control_registry
from claude_ads_core.diagnostics import (
    analyze_budget_is_triage,
    analyze_search_term_ngrams,
    detect_keyword_self_blocking,
    evaluate_tier1_controls,
    run_diagnostics,
)
from claude_ads_core.math_engine import (
    compute_meta_attribution_inflation,
    compute_unit_metrics,
    reconcile_mer_ncac,
)


def _plugin_root(repo_root: Path) -> Path:
    return repo_root / "plugins" / "paid-ads"


# ---------------------------------------------------------------------------
# 1. Forgiving UI CSV & API JSON ingestion
# ---------------------------------------------------------------------------


def test_messy_google_ads_ui_campaign_csv_parses_cleanly():
    csv_text = "\n".join(
        [
            "Campaign report",
            "Oct 1, 2026 - Oct 31, 2026",
            "Campaign,Campaign state,Currency code,Budget,Cost,Impr.,Clicks,Conversions,Conv. value,Bid strategy type,Target CPA,Target ROAS,Search impr. share,Search lost IS (budget),Search lost IS (rank),Custom Notes",
            'Brand Search,Enabled,USD,"$250.00","$1,250.50","12,500",625,50,"$5,000.00",Target CPA,$40.00,--,68.5%,25.0%,< 10%,ignore-me',
            'Generic Search,Enabled,USD,"$100.00","$800.00","8,000",320,20,"$1,600.00",Target ROAS,--,150%,< 10%,> 90%,N/A,extra-col',
            'Total: Account,--,USD,--,"$2,050.50","20,500",945,70,"$6,600.00",--,--,--,--,--,--,--',
        ]
    )
    snap = ingest_export_text(csv_text, "google", fmt="auto")
    validate_contract("account-snapshot", snap)
    assert snap["window"] == {"start": "2026-10-01", "end": "2026-10-31"}
    assert snap["currency"] == "USD"
    assert snap["spend"] == 2050.5
    assert snap["impressions"] == 20500.0
    assert snap["clicks"] == 945.0
    assert snap["conversion_value"] == 6600.0
    assert len(snap["campaigns"]) == 2
    by_name = {c["name"]: c for c in snap["campaigns"]}
    assert by_name["Brand Search"]["target_cpa"] == 40.0
    assert by_name["Brand Search"]["search_is"] == 0.685
    assert by_name["Brand Search"]["is_lost_budget"] == 0.25
    assert by_name["Brand Search"]["is_lost_rank"] == 0.0999
    assert by_name["Generic Search"]["target_roas"] == 1.5
    assert by_name["Generic Search"]["search_is"] == 0.0999
    assert by_name["Generic Search"]["is_lost_budget"] == 0.9001
    assert "is_lost_rank" not in by_name["Generic Search"]


def test_messy_ui_csv_fails_closed_on_missing_required_or_invalid_numbers():
    missing_cols = "Campaign report\nOct 1, 2026 - Oct 31, 2026\nNotes,Owner\nfoo,bar\n"
    with pytest.raises(UIExportError, match="missing required"):
        ingest_export_text(missing_cols, "google", fmt="ui-csv")

    bad_number = "Campaign,Cost\nBrand,not-a-number\n"
    with pytest.raises(UIExportError, match="not a valid number"):
        ingest_export_text(bad_number, "google", fmt="ui-csv")

    neg_spend = "Campaign,Cost\nBrand,-50.00\n"
    with pytest.raises(UIExportError, match="non-negative"):
        ingest_export_text(neg_spend, "google", fmt="ui-csv")


def test_google_ui_search_terms_and_keywords_csv_respect_polarity_rules():
    st_csv = "\n".join(
        [
            "Search terms report",
            "2026-10-01 - 2026-10-31",
            "Search term,Match type,Campaign,Impr.,Clicks,Cost,Conversions,Conv. value",
            "free crm download,Broad match,Generic,1000,50,$200.00,0,$0.00",
            "buy enterprise crm,Exact match,Brand,500,80,$160.00,10,$2,000.00",
            "Total: Search terms,--,--,1500,130,$360.00,10,$2,000.00",
        ]
    )
    snap = ingest_export_text(st_csv, "google", fmt="ui-csv")
    validate_contract("account-snapshot", snap)
    assert len(snap["search_terms"]) == 2
    assert snap["spend"] == 360.0

    # Unlabeled keyword CSV must NOT invent is_negative (#75 guard)
    unlabeled_kw = "Keyword,Match type,Campaign,Impr.\ncrm software,Exact,Brand,500\n"
    kw_snap = ingest_export_text(unlabeled_kw, "google", fmt="ui-csv")
    assert "is_negative" not in kw_snap["keywords"][0]

    # Explicit negative keyword CSV sets is_negative=True
    neg_kw = "Negative keyword,Match type,Level,Campaign\nfree,Broad,Campaign,Brand\n"
    neg_snap = ingest_export_text(neg_kw, "google", fmt="ui-csv")
    assert neg_snap["keywords"][0]["is_negative"] is True
    assert neg_snap["keywords"][0]["scope"] == "campaign"


def test_meta_ads_manager_csv_and_insights_json_normalize():
    meta_csv = "\n".join(
        [
            "Reporting starts,Reporting ends,Account ID,Campaign name,Campaign delivery,Amount spent (USD),Impressions,Link clicks,Reach,Frequency,Purchases,Purchases conversion value,Purchases (1-day view),Purchases (7-day click),Ad ID,Ad name,Extra Col",
            '2026-10-01,2026-10-31,act_123,Prospecting,Learning Limited,"$1,000.00","50,000","1,200","25,000",2.00,50,"$4,000.00",20,30,ad_1,UGC Hook 1,ignored',
            '2026-10-01,2026-10-31,act_123,Total,--,"$1,000.00","50,000","1,200","25,000",2.00,50,"$4,000.00",20,30,--,--,--',
        ]
    )
    snap = ingest_export_text(meta_csv, "meta", fmt="ui-csv")
    validate_contract("account-snapshot", snap)
    assert snap["currency"] == "USD"
    assert snap["spend"] == 1000.0
    assert snap["conv_1d_view"] == 20.0
    assert snap["conv_7d_click"] == 30.0
    assert snap["campaigns"][0]["learning_status"] == "learning_limited"
    assert len(snap["creatives"]) == 1

    meta_json = json.dumps(
        {
            "data": [
                {
                    "date_start": "2026-10-01",
                    "date_stop": "2026-10-31",
                    "account_id": "act_999",
                    "account_currency": "EUR",
                    "campaign_id": "cmp_1",
                    "campaign_name": "Sales ASC",
                    "effective_status": "ACTIVE",
                    "ad_id": "ad_7",
                    "ad_name": "Static Offer",
                    "spend": "500.00",
                    "impressions": "20000",
                    "clicks": "400",
                    "reach": "10000",
                    "frequency": "2.0",
                    "actions": [{"action_type": "purchase", "value": "40", "1d_view": "16", "7d_click": "24"}],
                    "action_values": [{"action_type": "purchase", "value": "2400.00"}],
                }
            ]
        }
    )
    json_snap = ingest_export_text(meta_json, "meta", fmt="auto")
    validate_contract("account-snapshot", json_snap)
    assert json_snap["currency"] == "EUR"
    assert json_snap["conversion_value"] == 2400.0
    assert json_snap["conv_1d_view"] == 16.0
    assert json_snap["conv_7d_click"] == 24.0


def test_google_v26_gaql_json_search_stream_normalizes():
    gaql_payload = [
        {
            "results": [
                {
                    "customer": {"id": "1234567890", "descriptiveName": "Acme Corp", "currencyCode": "USD"},
                    "segments": {"date": "2026-10-15"},
                    "campaign": {
                        "id": "101",
                        "name": "Core Search",
                        "status": "ENABLED",
                        "biddingStrategyType": "TARGET_CPA",
                        "targetCpa": {"targetCpaMicros": "50000000"},
                    },
                    "campaignBudget": {"amountMicros": "100000000"},
                    "metrics": {
                        "costMicros": "600000000",
                        "impressions": "10000",
                        "clicks": "500",
                        "conversions": 30,
                        "conversionsValue": 3000,
                        "searchImpressionShare": 0.55,
                        "searchBudgetLostImpressionShare": 0.30,
                        "searchRankLostImpressionShare": 0.15,
                    },
                },
                {
                    "campaign": {"id": "101"},
                    "adGroup": {"id": "ag-1"},
                    "adGroupCriterion": {
                        "status": "ENABLED",
                        "negative": False,
                        "keyword": {"text": "crm software", "matchType": "EXACT"},
                    },
                    "metrics": {"impressions": "5000"},
                },
                {
                    "campaign": {"id": "101"},
                    "adGroup": {"id": "ag-1"},
                    "adGroupCriterion": {
                        "status": "ENABLED",
                        "negative": True,
                        "keyword": {"text": "free", "matchType": "BROAD"},
                    },
                },
                {
                    "conversionAction": {
                        "id": "ca-1",
                        "name": "Purchase",
                        "primaryForGoal": True,
                        "countingType": "MANY_PER_CLICK",
                        "origin": "WEBSITE",
                        "mutable": True,
                        "status": "ENABLED",
                        "category": "PURCHASE",
                    }
                },
            ]
        }
    ]
    snap = ingest_export_text(json.dumps(gaql_payload), "google", fmt="gaql-json")
    validate_contract("account-snapshot", snap)
    assert snap["account"]["account_id"] == "1234567890"
    assert snap["spend"] == 600.0
    assert snap["campaigns"][0]["target_cpa"] == 50.0
    assert snap["campaigns"][0]["is_lost_budget"] == 0.3
    assert len(snap["keywords"]) == 2
    assert snap["keywords"][0]["is_negative"] is False
    assert snap["keywords"][1]["is_negative"] is True
    assert snap["conversion_actions"][0]["mutable"] is True


# ---------------------------------------------------------------------------
# 2. Math engine: unit economics, MER/nCAC reconciliation, Meta view-through
# ---------------------------------------------------------------------------


def test_math_engine_unit_metrics_mer_and_meta_inflation():
    unit = compute_unit_metrics(
        spend="1000",
        impressions="20000",
        clicks="500",
        conversions="25",
        conversion_value="4000",
        gross_margin="40%",
        customer_ltv="300",
        new_customers="20",
    )
    assert unit["cpa"] == 40.0
    assert unit["roas"] == 4.0
    assert unit["ctr"] == 0.025
    assert unit["ctr_pct"] == 2.5
    assert unit["cvr"] == 0.05
    assert unit["cvr_pct"] == 5.0
    assert unit["cpc"] == 2.0
    assert unit["cpm"] == 50.0
    assert unit["break_even_roas"] == 2.5
    assert unit["cac"] == 50.0
    assert unit["ltv_cac_ratio"] == 6.0

    mer = reconcile_mer_ncac(
        platform_spend="10000",
        platform_revenue="45000",
        business_revenue="30000",
        new_customers="200",
    )
    assert mer["blended_mer"] == 3.0
    assert mer["platform_roas"] == 4.5
    assert mer["attribution_overclaim_amount"] == 15000.0
    assert mer["attribution_overclaim_pct"] == 50.0
    assert mer["overclaim_flag"] is True
    assert mer["ncac"] == 50.0

    # Meta view-through inflation: flagged at >=30% on >=30 convs, abstains on <30
    flagged = compute_meta_attribution_inflation(conv_1d_view=12, conv_7d_click=28)
    assert flagged["total_conversions"] == 40.0
    assert flagged["view_through_share_pct"] == 30.0
    assert flagged["abstained"] is False
    assert flagged["flagged"] is True

    small = compute_meta_attribution_inflation(conv_1d_view=10, conv_7d_click=10)
    assert small["abstained"] is True
    assert small["flagged"] is False


# ---------------------------------------------------------------------------
# 3. N-gram waste, keyword self-blocking (#75), Budget/IS + Aug-2026 triage
# ---------------------------------------------------------------------------


def test_ngram_waste_engine_aggregates_1_2_3_grams():
    terms = [
        {"search_term": "free crm software download", "spend": 120.0, "clicks": 40, "conversions": 0},
        {"search_term": "free crm template", "spend": 80.0, "clicks": 25, "conversions": 0},
        {"search_term": "enterprise crm software", "spend": 100.0, "clicks": 20, "conversions": 5, "conversion_value": 1500.0},
    ]
    res = analyze_search_term_ngrams(terms)
    assert res["total_spend"] == 300.0
    assert res["zero_conversion_spend"] == 200.0
    assert res["zero_conversion_spend_share_pct"] == 66.67
    top_1 = {g["ngram"]: g for g in res["ngrams"]["1gram"]}
    top_2 = {g["ngram"]: g for g in res["ngrams"]["2gram"]}
    top_3 = {g["ngram"]: g for g in res["ngrams"]["3gram"]}
    assert top_1["free"]["zero_conv_spend"] == 200.0
    assert top_2["free crm"]["zero_conv_spend"] == 200.0
    assert top_3["free crm software"]["zero_conv_spend"] == 120.0


def test_keyword_self_blocking_match_types_scope_and_75_guard():
    # Missing polarity must abstain (#75)
    unlabeled = [
        {"keyword": "crm software", "match_type": "exact", "scope": "ad_group", "campaign_id": "c1", "ad_group_id": "ag1"},
        {"keyword": "crm software", "match_type": "exact", "scope": "ad_group", "campaign_id": "c1", "ad_group_id": "ag1"},
    ]
    abstained = detect_keyword_self_blocking(unlabeled)
    assert abstained["abstained"] is True
    assert "#75" in abstained["abstain_reason"]
    assert abstained["conflicts"] == []

    # Explicit polarity + scopes + exact/phrase/broad semantics (no plural expansion)
    labeled = [
        {"keyword": "crm software", "is_negative": False, "match_type": "exact", "campaign_id": "c1", "ad_group_id": "ag1"},
        {"keyword": "best crm tool", "is_negative": False, "match_type": "phrase", "campaign_id": "c1", "ad_group_id": "ag2"},
        {"keyword": "crm softwares", "is_negative": False, "match_type": "exact", "campaign_id": "c1", "ad_group_id": "ag1"},
        # Exact negative in ag1 blocks "crm software" in ag1, does NOT expand to plural "crm softwares"
        {"keyword": "crm software", "is_negative": True, "match_type": "exact", "scope": "ad_group", "campaign_id": "c1", "ad_group_id": "ag1"},
        # Sibling ad_group negative in ag1 does NOT block ag2
        {"keyword": "best crm", "is_negative": True, "match_type": "phrase", "scope": "ad_group", "campaign_id": "c1", "ad_group_id": "ag1"},
        # Campaign broad negative blocks "best crm tool" in c1/ag2 (tokens in any order)
        {"keyword": "tool crm", "is_negative": True, "match_type": "broad", "scope": "campaign", "campaign_id": "c1"},
        # Other campaign negative does NOT block c1
        {"keyword": "crm", "is_negative": True, "match_type": "broad", "scope": "campaign", "campaign_id": "c2"},
    ]
    res = detect_keyword_self_blocking(labeled)
    assert res["abstained"] is False
    pairs = {(c["positive_keyword"], c["negative_keyword"]) for c in res["conflicts"]}
    assert pairs == {("crm software", "crm software"), ("best crm tool", "tool crm")}


def test_budget_is_triage_and_aug_2026_loose_target_detector():
    campaigns = [
        {
            "campaign_id": "c-loose-cpa",
            "name": "Loose tCPA",
            "spend": 1000.0,
            "conversions": 40.0,  # actual CPA = 25.0
            "bidding_strategy": "target_cpa",
            "target_cpa": 40.0,  # > 1.25 * 25 = 31.25 -> loose target risk!
            "is_lost_budget": 0.35,
            "is_lost_rank": 0.10,
        },
        {
            "campaign_id": "c-loose-roas",
            "name": "Loose tROAS",
            "spend": 1000.0,
            "conversions": 25.0,
            "conversion_value": 5000.0,  # actual ROAS = 5.0
            "bidding_strategy": "target_roas",
            "target_roas": 3.0,  # < 0.80 * 5.0 = 4.0 -> loose target risk!
            "is_lost_budget": 0.25,
            "is_lost_rank": 0.05,
        },
        {
            "campaign_id": "c-cold-start",
            "name": "Cold Start tCPA",
            "spend": 200.0,
            "conversions": 4.0,  # < 15 -> #53 cold-start abstain!
            "bidding_strategy": "target_cpa",
            "target_cpa": 150.0,
            "is_lost_budget": 0.40,
            "is_lost_rank": 0.05,
        },
        {
            "campaign_id": "c-rank",
            "name": "Rank Limited",
            "spend": 500.0,
            "conversions": 20.0,
            "is_lost_budget": 0.05,
            "is_lost_rank": 0.45,
        },
    ]
    triage = analyze_budget_is_triage(campaigns)
    assert set(triage["budget_limited_campaign_ids"]) == {"c-loose-cpa", "c-loose-roas", "c-cold-start"}
    assert triage["rank_limited_campaign_ids"] == ["c-rank"]
    loose_ids = {a["campaign_id"] for a in triage["loose_target_alerts"]}
    assert loose_ids == {"c-loose-cpa", "c-loose-roas"}
    cold_entry = next(c for c in triage["campaigns"] if c["campaign_id"] == "c-cold-start")
    assert cold_entry["cold_start_abstained"] is True
    assert cold_entry["loose_target_risk"] is False


# ---------------------------------------------------------------------------
# 4. All 17 Tier-1 Controls + #50, #53, #75 explicit abstain tests
# ---------------------------------------------------------------------------


def _healthy_google_snapshot() -> dict:
    return {
        "schema_version": "1.0.0",
        "account": {"platform": "google", "account_id": "123-456-7890", "name": "Healthy Google"},
        "window": {"start": "2026-10-01", "end": "2026-10-31"},
        "currency": "USD",
        "spend": 2000.0,
        "impressions": 40000.0,
        "clicks": 1600.0,
        "conversion_value": 10000.0,
        "business_revenue": 9000.0,
        "campaigns": [
            {
                "campaign_id": "c1",
                "name": "Core Search",
                "status": "enabled",
                "spend": 2000.0,
                "conversions": 80.0,
                "conversion_value": 10000.0,
                "bidding_strategy": "target_cpa",
                "target_cpa": 26.0,
                "search_is": 0.85,
                "is_lost_budget": 0.05,
                "is_lost_rank": 0.10,
            }
        ],
        "creatives": [],
        "conversions": [{"action": "purchase", "count": 80.0}],
        "budgets": [{"campaign_id": "c1", "date": "2026-10-01", "amount": 100.0}],
        "conversion_actions": [
            {
                "name": "Purchase",
                "primary_for_goal": True,
                "counting_type": "many_per_click",
                "origin": "website",
                "mutable": True,
                "status": "enabled",
                "category": "purchase",
                "enhanced_conversions_enabled": True,
            }
        ],
        "keywords": [
            {"keyword": "crm software", "is_negative": False, "match_type": "exact", "campaign_id": "c1", "ad_group_id": "ag1", "impressions": 5000},
            {"keyword": "free", "is_negative": True, "match_type": "broad", "scope": "campaign", "campaign_id": "c1"},
        ],
        "search_terms": [
            {"search_term": "crm software", "spend": 1800.0, "clicks": 1400, "conversions": 80.0, "conversion_value": 10000.0},
            {"search_term": "free crm", "spend": 200.0, "clicks": 200, "conversions": 0.0},
        ],
        "account_signals": {
            "enhanced_conversions": True,
            "consent_mode": "v2",
            "call_assets": True,
        },
    }


def _healthy_meta_snapshot() -> dict:
    return {
        "schema_version": "1.0.0",
        "account": {"platform": "meta", "account_id": "act_100", "name": "Healthy Meta"},
        "window": {"start": "2026-10-01", "end": "2026-10-31"},
        "currency": "USD",
        "spend": 3000.0,
        "impressions": 100000.0,
        "clicks": 2500.0,
        "reach": 50000.0,
        "frequency": 2.0,
        "conversion_value": 12000.0,
        "conv_1d_view": 15.0,
        "conv_7d_click": 85.0,
        "campaigns": [
            {
                "campaign_id": "m1",
                "name": "Prospecting",
                "status": "active",
                "spend": 3000.0,
                "learning_status": "active",
                "conv_1d_view": 15.0,
                "conv_7d_click": 85.0,
            }
        ],
        "creatives": [],
        "conversions": [{"action": "purchase", "count": 100.0}],
        "budgets": [],
        "account_signals": {
            "meta_pixel": True,
            "meta_capi": True,
            "event_deduplication": True,
            "event_match_quality": 7.8,
            "domain_verified": True,
        },
    }


def test_all_17_tier1_controls_pass_and_score_100(repo_root: Path):
    registry = load_control_registry(_plugin_root(repo_root))

    g_diag = run_diagnostics(_healthy_google_snapshot(), registry=registry)
    g_by_id = {f["control_id"]: f["status"] for f in g_diag["findings"]}
    assert set(g_by_id) == {"G42", "G43", "G45", "G-CT1", "G14", "G16", "G-KW1", "G37", "G39", "G54"}
    assert all(status == "pass" for status in g_by_id.values())
    assert g_diag["scoring"]["health_score"] == 100.0
    assert g_diag["scoring"]["evidence_coverage"] == 100.0
    assert g_diag["scoring"]["status"] == "normal"

    m_diag = run_diagnostics(_healthy_meta_snapshot(), registry=registry)
    m_by_id = {f["control_id"]: f["status"] for f in m_diag["findings"]}
    assert set(m_by_id) == {"M01", "M02", "M03", "M04", "M05", "M13", "M35"}
    assert all(status == "pass" for status in m_by_id.values())
    assert m_diag["scoring"]["health_score"] == 100.0
    assert m_diag["scoring"]["evidence_coverage"] == 100.0
    assert m_diag["scoring"]["status"] == "normal"


def test_tier1_controls_fail_on_real_defects(repo_root: Path):
    registry = load_control_registry(_plugin_root(repo_root))

    # Google defects across all 10 controls
    g_bad = _healthy_google_snapshot()
    g_bad["conversion_actions"] = [
        {"name": "Web Purchase", "primary_for_goal": True, "origin": "website", "mutable": True, "category": "purchase"},
        {"name": "GA4 Purchase", "primary_for_goal": True, "origin": "google_analytics_4", "mutable": True, "category": "purchase"},
    ]
    g_bad["account_signals"] = {"enhanced_conversions": False, "consent_mode": False, "call_assets": False}
    g_bad["keywords"] = [
        {"keyword": "crm software", "is_negative": False, "match_type": "exact", "campaign_id": "c1", "ad_group_id": "ag1", "impressions": 0},
        {"keyword": "crm software", "is_negative": True, "match_type": "exact", "scope": "ad_group", "campaign_id": "c1", "ad_group_id": "ag1"},
    ]
    g_bad["search_terms"] = [
        {"search_term": "free crm", "spend": 900.0, "clicks": 300, "conversions": 0.0},
        {"search_term": "buy crm", "spend": 100.0, "clicks": 30, "conversions": 5.0},
    ]
    g_bad["campaigns"][0].update(target_cpa=60.0, is_lost_budget=0.35)
    g_diag = run_diagnostics(g_bad, registry=registry)
    g_status = {f["control_id"]: f["status"] for f in g_diag["findings"]}
    assert g_status["G42"] == "pass"
    for cid in ("G43", "G45", "G-CT1", "G14", "G16", "G-KW1", "G37", "G39", "G54"):
        assert g_status[cid] == "fail", cid
    assert g_diag["scoring"]["health_score"] < 30.0

    # Meta defects across all 7 controls
    m_bad = _healthy_meta_snapshot()
    m_bad["account_signals"] = {
        "meta_pixel": False,
        "meta_capi": False,
        "event_deduplication": False,
        "event_match_quality": 4.2,
        "domain_verified": False,
    }
    m_bad["campaigns"][0]["learning_status"] = "learning_limited"
    m_bad["conv_1d_view"] = 50.0
    m_bad["conv_7d_click"] = 50.0
    m_diag = run_diagnostics(m_bad, registry=registry)
    m_status = {f["control_id"]: f["status"] for f in m_diag["findings"]}
    for cid in ("M01", "M02", "M03", "M04", "M05", "M13", "M35"):
        assert m_status[cid] == "fail", cid
    assert m_diag["scoring"]["health_score"] == 0.0


def test_abstain_guard_50_mutable_false_prevents_false_fail():
    snap = _healthy_google_snapshot()
    # Two overlapping primary actions, but one is mutable=False (system-managed Smart Conversion)
    snap["conversion_actions"] = [
        {"name": "Smart Conversion", "primary_for_goal": True, "origin": "google_hosted", "mutable": False, "category": "purchase"},
        {"name": "Website Purchase", "primary_for_goal": True, "origin": "website", "mutable": True, "category": "purchase"},
    ]
    findings = {f["control_id"]: f for f in evaluate_tier1_controls(snap)}
    assert findings["G-CT1"]["status"] == "unknown"
    assert "#50" in findings["G-CT1"]["diagnosis"]

    # No primary actions, but all actions are immutable (mutable=False) -> G42 abstains
    snap["conversion_actions"] = [
        {"name": "System Action", "primary_for_goal": False, "origin": "google_hosted", "mutable": False, "category": "purchase"}
    ]
    findings2 = {f["control_id"]: f for f in evaluate_tier1_controls(snap)}
    assert findings2["G42"]["status"] == "unknown"
    assert "#50" in findings2["G42"]["diagnosis"]


def test_abstain_guard_53_cold_start_prevents_false_fails():
    # Google cold start
    g_cold = _healthy_google_snapshot()
    g_cold["account_signals"]["account_cold_start"] = True
    g_cold["campaigns"][0].update(conversions=3.0, target_cpa=80.0, is_lost_budget=0.40)
    g_cold["search_terms"] = [{"search_term": "irrelevant query", "spend": 50.0, "clicks": 10, "conversions": 0.0}]
    g_findings = {f["control_id"]: f["status"] for f in evaluate_tier1_controls(g_cold)}
    assert g_findings["G16"] == "unknown"
    assert g_findings["G-KW1"] == "unknown"
    assert g_findings["G37"] == "unknown"
    assert g_findings["G39"] == "unknown"

    # Meta cold start (pixel + account + conversion <30)
    m_cold = _healthy_meta_snapshot()
    m_cold["account_signals"].update(pixel_cold_start=True, account_cold_start=True)
    m_cold["campaigns"][0]["learning_status"] = "learning_limited"
    m_cold["conv_1d_view"] = 12.0
    m_cold["conv_7d_click"] = 8.0  # total 20 < 30 -> abstain!
    m_findings = {f["control_id"]: f["status"] for f in evaluate_tier1_controls(m_cold)}
    for cid in ("M01", "M02", "M04", "M13", "M35"):
        assert m_findings[cid] == "unknown", cid


def test_abstain_guard_75_missing_negative_polarity_prevents_false_fails():
    snap = _healthy_google_snapshot()
    # Keywords without explicit is_negative boolean must abstain on BOTH G14 and G-KW1
    snap["keywords"] = [
        {"keyword": "plumber near me", "match_type": "exact", "scope": "ad_group", "campaign_id": "c1", "ad_group_id": "ag1", "impressions": 0},
        {"keyword": "plumber near me", "match_type": "exact", "scope": "ad_group", "campaign_id": "c1", "ad_group_id": "ag1", "impressions": 0},
    ]
    findings = {f["control_id"]: f for f in evaluate_tier1_controls(snap)}
    assert findings["G14"]["status"] == "unknown"
    assert "#75" in findings["G14"]["diagnosis"]
    assert findings["G-KW1"]["status"] == "unknown"
    assert "#75" in findings["G-KW1"]["diagnosis"]


# ---------------------------------------------------------------------------
# 5. Stdlib-only portable diagnostics script verification
# ---------------------------------------------------------------------------


def test_diagnose_portable_is_stdlib_only_and_executes_cleanly(tmp_path: Path, repo_root: Path):
    script = _plugin_root(repo_root) / "scripts" / "diagnose_portable.py"
    source = script.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= sys.stdlib_module_names
    assert "claude_ads_core" not in imported

    csv_file = tmp_path / "google-ui.csv"
    csv_file.write_text(
        "Campaign report\n"
        "Oct 1, 2026 - Oct 31, 2026\n"
        "Campaign,Cost,Impr.,Clicks,Conversions,Conv. value,Target CPA,Search lost IS (budget),Search lost IS (rank)\n"
        'Search, "$1,000.00", "20,000", 500, 40, "$4,000.00", $40.00, 35%, 10%\n'
        'Total: Account, "$1,000.00", "20,000", 500, 40, "$4,000.00", --, --, --\n',
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(script), str(csv_file), "--business-revenue", "3000", "--gross-margin", "40%"],
        check=True,
        capture_output=True,
        text=True,
    )
    out = json.loads(proc.stdout)
    assert out["report_type"] == "campaigns"
    assert out["math"]["cpa"] == 25.0
    assert out["math"]["roas"] == 4.0
    assert out["math"]["break_even_roas"] == 2.5
    assert out["math"]["mer_reconciliation"]["blended_mer"] == 3.0
    assert out["math"]["mer_reconciliation"]["overclaim_flag"] is True
    assert len(out["budget_is_triage"]["loose_target_alerts"]) == 1


# ---------------------------------------------------------------------------
# 6. Auditor B fixes (H2, H3, M1, M3), extended diagnostics, and Editor CSV
# ---------------------------------------------------------------------------


def test_h2_currency_suffixed_headers_and_m1_ratio_clamping_parity(repo_root: Path):
    import importlib.util
    from decimal import Decimal
    from claude_ads_core.adapters import coerce_number as core_coerce

    # M1: < 0% clamped to >= 0 and > 100% clamped to <= 1 when as_ratio=True
    assert core_coerce("< 0%", "search_is", as_ratio=True)[0] == Decimal("0")
    assert core_coerce("> 100%", "search_is", as_ratio=True)[0] == Decimal("1")
    assert core_coerce("USD 1,234.50", "cost") == (Decimal("1234.50"), "USD")

    # Load diagnose_portable module directly to test H2/H3/M1 parity
    script = _plugin_root(repo_root) / "scripts" / "diagnose_portable.py"
    spec = importlib.util.spec_from_file_location("diagnose_portable_mod", script)
    assert spec and spec.loader
    portable = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(portable)

    assert portable.coerce_number("< 0%", as_ratio=True) == Decimal("0")
    assert portable.coerce_number("> 100%", as_ratio=True) == Decimal("1")
    assert portable.coerce_number("USD 1,234.50") == Decimal("1234.50")
    with pytest.raises(ValueError, match="invalid numeric value"):
        portable.coerce_number("< not-a-num%")

    # H2: Currency-suffixed Google Ads UI headers + multi-day aggregation (H3)
    google_suffixed = "\n".join(
        [
            "Campaign report",
            "Oct 1, 2026 - Oct 2, 2026",
            "Day,Campaign,Budget (USD),Cost (USD),Impr.,Clicks,Conversions,Conv. value (USD),Target CPA (USD),Search impr. share,Search lost IS (budget),Search lost IS (rank)",
            '2026-10-01,Core Search,"100.00","USD 500.00",10000,250,20,"2,000.00",40.00,< 0%,35%,> 100%',
            '2026-10-02,Core Search,"100.00","USD 500.00",10000,250,20,"2,000.00",40.00,50%,35%,10%',
            'Total: Account,--,--,"1,000.00",20000,500,40,"4,000.00",--,--,--,--',
        ]
    )
    snap = ingest_export_text(google_suffixed, "google", fmt="ui-csv")
    validate_contract("account-snapshot", snap)
    assert snap["currency"] == "USD"
    assert snap["spend"] == 1000.0
    assert snap["conversion_value"] == 4000.0
    assert snap["campaigns"][0]["target_cpa"] == 40.0

    p_out = portable.diagnose_csv_text(google_suffixed)
    assert len(p_out["budget_is_triage"]["campaigns"]) == 1
    assert p_out["budget_is_triage"]["campaigns"][0]["actual_cpa"] == 25.0
    assert len(p_out["budget_is_triage"]["loose_target_alerts"]) == 1

    # Meta aliases in diagnose_portable + fail closed on missing columns
    meta_aliases = "\n".join(
        [
            "Campaign name,Amount spent (EUR),Impressions,Clicks (all),Website purchases,Website purchases conversion value",
            "Prospecting,500.00,10000,200,25,2500.00",
        ]
    )
    m_out = portable.diagnose_csv_text(meta_aliases)
    assert m_out["math"]["cpa"] == 20.0
    assert m_out["math"]["roas"] == 5.0

    with pytest.raises(ValueError, match="missing required"):
        portable.diagnose_csv_text("Notes,Owner\nfoo,bar\n")


def test_m3_public_v3_api_symbols_reexported_from_package_root():
    import claude_ads_core

    expected_symbols = [
        "ForgivingExportAdapter",
        "NativeCSVExportAdapter",
        "UIExportError",
        "AdapterError",
        "ingest_export",
        "ingest_export_text",
        "coerce_number",
        "run_diagnostics",
        "evaluate_tier1_controls",
        "analyze_search_term_ngrams",
        "detect_keyword_self_blocking",
        "analyze_budget_is_triage",
        "analyze_shopping_products",
        "analyze_pmax_channels",
        "analyze_meta_creative_fatigue",
        "DiagnosticsError",
        "compute_unit_metrics",
        "compute_snapshot_math",
        "reconcile_mer_ncac",
        "reconcile_snapshots",
        "compute_meta_attribution_inflation",
        "MathEngineError",
        "generate_google_ads_editor_csv",
        "EditorExportError",
    ]
    for name in expected_symbols:
        assert hasattr(claude_ads_core, name), f"missing export: {name}"
        assert name in claude_ads_core.__all__, f"missing from __all__: {name}"


def test_extended_diagnostics_shopping_pmax_and_meta_fatigue(repo_root: Path):
    import importlib.util
    from claude_ads_core import (
        analyze_meta_creative_fatigue,
        analyze_pmax_channels,
        analyze_shopping_products,
    )

    # 1. Shopping products CSV -> ui_export + run_diagnostics + portable
    shop_csv = "\n".join(
        [
            "Product ID,Title,Approval status,Impr.,Clicks,Cost (USD),Conversions,Conv. value (USD),Price competitiveness",
            "sku-dis,Disapproved Jacket,Disapproved,0,0,0,0,0,-",
            "sku-zom,Zombie Socks,Approved,0,0,0,0,0,0%",
            "sku-bld,Bleeder Boots,Approved,5000,45,300.00,0,0,+12%",
            "sku-top,Hero Sneakers,Approved,10000,300,700.00,35,3500.00,-5%",
        ]
    )
    shop_snap = ingest_export_text(shop_csv, "google", fmt="ui-csv")
    validate_contract("account-snapshot", shop_snap)
    shop_diag = run_diagnostics(shop_snap)
    sp = shop_diag["shopping_products"]
    assert sp["disapproved_count"] == 1
    assert sp["zombie_count"] == 1
    assert sp["bleeder_count"] == 1
    assert sp["bleeder_spend"] == 300.0
    assert sp["waste_spend_share_pct"] == 30.0
    assert sp["top_performers"][0]["product_id"] == "sku-top"
    assert analyze_shopping_products(shop_snap["products"])["top_performers"][0]["roas"] == 5.0

    # 2. PMax channels CSV -> ui_export + run_diagnostics
    pmax_csv = "\n".join(
        [
            "Campaign ID,Campaign name,Channel,Cost (USD),Impr.,Clicks,Conversions,Conv. value (USD),Using product data,Using video",
            "pm-full,PMax Full Asset,Shopping,500.00,20000,400,25,2500.00,true,true",
            "pm-full,PMax Full Asset,Display,300.00,80000,200,1,50.00,true,true",
            "pm-full,PMax Full Asset,YouTube,200.00,40000,100,1,50.00,true,true",
            "pm-feed,PMax Feed Only,Shopping,400.00,15000,350,20,2000.00,true,false",
        ]
    )
    pmax_snap = ingest_export_text(pmax_csv, "google", fmt="ui-csv")
    validate_contract("account-snapshot", pmax_snap)
    pmax_diag = run_diagnostics(pmax_snap)
    pm = pmax_diag["pmax_channels"]
    modes = {c["campaign_id"]: c["asset_mode"] for c in pm["campaigns"]}
    assert modes == {"pm-full": "full_asset", "pm-feed": "feed_only"}
    assert pm["non_search_shopping_bleed"]["flagged"] is True
    assert pm["non_search_shopping_bleed"]["spend"] == 500.0
    assert analyze_pmax_channels(pmax_snap["pmax_channels"])["channels_by_name"]["SHOPPING"]["roas"] == 5.0

    # 3. Meta creative fatigue CSV -> ui_export + run_diagnostics
    fatigue_csv = "\n".join(
        [
            "Creative ID,Creative name,Entity ID,Spend 7d,Impressions 7d,Frequency 7d,CTR 7d,CPA 7d,Spend 28d,Frequency 28d,CTR 28d,CPA 28d",
            "cr-1,UGC Hook A,ent-1,400,20000,4.2,1.2%,40.00,1600,2.5,2.0%,25.00",
            "cr-2,UGC Hook B,ent-1,200,10000,2.1,2.1%,24.00,800,2.0,2.1%,24.00",
            "cr-3,Low Vol Test,ent-2,10,300,3.5,0.5%,80.00,40,1.5,2.0%,20.00",
        ]
    )
    fat_snap = ingest_export_text(fatigue_csv, "meta", fmt="ui-csv")
    validate_contract("account-snapshot", fat_snap)
    fat_diag = run_diagnostics(fat_snap)
    mf = fat_diag["meta_creative_fatigue"]
    assert mf["fatigued_count"] == 1
    assert mf["fatigued_creatives"][0]["creative_id"] == "cr-1"
    # cr-3 has insufficient 7d volume so must not be flagged
    cr3 = next(c for c in mf["creatives"] if c["creative_id"] == "cr-3")
    assert cr3["sufficient_volume"] is False
    assert cr3["fatigued"] is False
    # Andromeda concentration warning: ent-1 + ent-2 = 100% (>70%)
    assert mf["entity_diversity"]["concentration_warning"] is True
    assert analyze_meta_creative_fatigue(fat_snap["creative_windows"])["fatigued_count"] == 1

    # Portable parity check for all 3 new report types
    script = _plugin_root(repo_root) / "scripts" / "diagnose_portable.py"
    spec = importlib.util.spec_from_file_location("diagnose_portable_ext", script)
    assert spec and spec.loader
    portable = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(portable)
    assert portable.diagnose_csv_text(shop_csv)["shopping_products"]["bleeder_count"] == 1
    assert portable.diagnose_csv_text(pmax_csv)["pmax_channels"]["non_search_shopping_bleed"]["flagged"] is True
    assert portable.diagnose_csv_text(fatigue_csv)["meta_creative_fatigue"]["fatigued_count"] == 1


def test_google_ads_editor_bulk_csv_negatives_and_bid_targets_with_75_and_formula_guards():
    import csv
    import io
    from claude_ads_core import EditorExportError, generate_google_ads_editor_csv

    snap = _healthy_google_snapshot()
    snap["keywords"] = [
        {"keyword": "crm software", "is_negative": False, "match_type": "exact", "campaign_id": "c1", "ad_group_id": "ag1", "impressions": 5000},
    ]
    snap["search_terms"] = [
        # Would block active positive keyword "crm software" -> MUST be skipped under #75!
        {"search_term": "crm software", "campaign_id": "c1", "campaign_name": "Core Search", "spend": 150.0, "clicks": 40, "conversions": 0.0},
        # Safe wasted term + formula injection payload -> emitted and neutralized!
        {"search_term": "=cmd|' /C calc'!A0", "campaign_id": "c1", "campaign_name": "+Core Search", "spend": 95.0, "clicks": 30, "conversions": 0.0},
        {"search_term": "free crm template", "campaign_id": "c1", "campaign_name": "Core Search", "spend": 80.0, "clicks": 25, "conversions": 0.0},
    ]
    receipt = generate_google_ads_editor_csv(snap, kind="negatives")
    assert receipt["status"] == "draft_for_human_review"
    assert receipt["blocked_conflicts_skipped"] == 1
    assert receipt["row_count"] == 1
    assert "\r\n" in receipt["csv_text"]

    parsed = list(csv.DictReader(io.StringIO(receipt["csv_text"])))
    assert list(parsed[0].keys()) == ["Campaign", "Ad Group", "Keyword", "Criterion Type", "Status", "Review Note"]
    emitted_keywords = [r["Keyword"] for r in parsed]
    assert "crm software" not in emitted_keywords
    # Formula-like identity cells are refused, never rewritten with an apostrophe,
    # because Google Ads Editor would match the altered text (engine bug 6).
    assert emitted_keywords == ["free crm template"]
    assert "'=cmd" not in receipt["csv_text"] and "'+Core Search" not in receipt["csv_text"]
    assert [row["keyword"] for row in receipt["skipped_unsafe_rows"]] == ["=cmd|' /C calc'!A0"]

    # Missing is_negative polarity on keywords must fail closed (#75 guard)
    unsafe_snap = _healthy_google_snapshot()
    unsafe_snap["keywords"] = [{"keyword": "crm software", "campaign_id": "c1"}]
    with pytest.raises(EditorExportError, match="#75"):
        generate_google_ads_editor_csv(unsafe_snap, kind="negatives")

    # Bid-targets export for budget-limited loose targets
    loose_snap = _healthy_google_snapshot()
    loose_snap["campaigns"][0].update(target_cpa=60.0, is_lost_budget=0.35)
    bt_receipt = generate_google_ads_editor_csv(loose_snap, kind="bid-targets")
    assert bt_receipt["status"] == "draft_for_human_review"
    assert bt_receipt["row_count"] == 1
    bt_rows = list(csv.DictReader(io.StringIO(bt_receipt["csv_text"])))
    assert bt_rows[0]["Campaign"] == "Core Search"
    assert float(bt_rows[0]["Target CPA"]) < 60.0


def test_editor_export_formula_bypass_ambiguous_scope_and_ad_group_preservation():
    import csv
    import io
    from claude_ads_core import generate_google_ads_editor_csv
    from claude_ads_core.editor_export import _safe_csv_cell

    # FIX-17b: Leading whitespace / newline before formula characters must be neutralized
    assert _safe_csv_cell(' =HYPERLINK("http://evil.example")').startswith("' =HYPERLINK")
    assert _safe_csv_cell("\n=cmd|calc").startswith("' =cmd|calc")
    assert _safe_csv_cell("\t+1+1").startswith("'\t+1+1")

    # FIX-09: Ambiguous scope (in_scope is None) must fail closed under #75, and
    # multi-ad-group search terms must retain their distinct ad_group_id / ad_group_name
    st_csv = "\n".join(
        [
            "Search term,Campaign,Ad group,Clicks,Cost,Conversions",
            '" =HYPERLINK(""http://evil.example"")",Core Search,AG One,10,50.00,0',
            "crm software,Core Search,AG One,20,100.00,0",
            "free crm,Core Search,AG One,15,60.00,0",
            "free crm,Core Search,AG Two,12,45.00,0",
        ]
    )
    snap = ingest_export_text(st_csv, "google", fmt="ui-csv")
    # Also inject a raw snapshot term with leading newline to verify end-to-end CSV neutralization
    snap["search_terms"].append(
        {"search_term": "\n=cmd|calc", "campaign_id": "Core Search", "ad_group_id": "AG One", "clicks": 8, "spend": 40.0, "conversions": 0}
    )
    # Positive keyword missing campaign_id/ad_group_id -> _negative_in_scope returns None -> must fail closed!
    snap["keywords"] = [
        {"keyword": "crm software", "is_negative": False, "match_type": "exact"},
    ]
    receipt = generate_google_ads_editor_csv(snap, kind="negatives", min_clicks=0)
    assert receipt["blocked_conflicts_skipped"] == 1
    rows = list(csv.DictReader(io.StringIO(receipt["csv_text"])))
    kws = [r["Keyword"] for r in rows]
    assert "crm software" not in kws
    # Formula-like keywords are refused and listed, never emitted in altered form.
    assert not any("HYPERLINK" in k or "cmd|calc" in k for k in kws)
    refused = [row["keyword"] for row in receipt["skipped_unsafe_rows"]]
    assert any(k.startswith("=HYPERLINK") for k in refused)
    assert any(k.startswith("=cmd|calc") for k in refused)
    free_crm_groups = sorted(r["Ad Group"] for r in rows if r["Keyword"] == "free crm")
    assert free_crm_groups == ["AG One", "AG Two"]


def test_search_terms_multi_day_aggregation_shopping_pmax_fatigue_and_math_guards(repo_root: Path):
    import importlib.util
    from decimal import Decimal
    from claude_ads_core import (
        MathEngineError,
        analyze_meta_creative_fatigue,
        analyze_pmax_channels,
        analyze_shopping_products,
        reconcile_snapshots,
    )

    # FIX-10: Multi-day converting query must NOT be flagged as waste; blank rows excluded from term_count
    st_rows = [
        {"search_term": "buy crm", "campaign_id": "c1", "ad_group_id": "ag1", "spend": 40.0, "clicks": 10, "conversions": 0},
        {"search_term": "buy crm", "campaign_id": "c1", "ad_group_id": "ag1", "spend": 60.0, "clicks": 15, "conversions": 2},
        {"search_term": "free crm", "campaign_id": "c1", "ad_group_id": "ag1", "spend": 25.0, "clicks": 5, "conversions": 0},
        {"search_term": "free crm", "campaign_id": "c1", "ad_group_id": "ag1", "spend": 35.0, "clicks": 7, "conversions": 0},
        {"search_term": "   ", "campaign_id": "c1", "spend": 10.0, "clicks": 1, "conversions": 0},
    ]
    ng = analyze_search_term_ngrams(st_rows)
    assert ng["term_count"] == 2
    assert ng["zero_conversion_spend"] == 60.0
    assert len(ng["top_wasted_terms"]) == 1
    assert ng["top_wasted_terms"][0]["search_term"] == "free crm"
    assert ng["top_wasted_terms"][0]["spend"] == 60.0

    # FIX-32: Shopping products aggregated by product_id before thresholds
    prod_rows = [
        {"product_id": "sku-1", "title": "Boot", "impressions": 500, "clicks": 4, "spend": 12.0, "conversions": 0},
        {"product_id": "sku-1", "title": "Boot", "impressions": 500, "clicks": 4, "spend": 12.0, "conversions": 0},
        {"product_id": "sku-2", "title": "Hat", "impressions": 0, "clicks": 0, "spend": 0.0, "conversions": 0},
        {"product_id": "sku-2", "title": "Hat", "impressions": 1000, "clicks": 20, "spend": 30.0, "conversions": 3, "conversion_value": 300.0},
    ]
    sp = analyze_shopping_products(prod_rows)
    assert sp["product_count"] == 2
    assert sp["bleeder_count"] == 1
    assert sp["bleeder_skus"][0]["spend"] == 24.0
    assert sp["zombie_count"] == 0

    # FIX-32: PMax bleed flagged when core_roas == 0 and bleed_roas < 1.0
    pmax_rows = [
        {"campaign_id": "pm1", "channel": "Shopping", "spend": 500.0, "conversions": 0.0, "conversion_value": 0.0},
        {"campaign_id": "pm1", "channel": "Display", "spend": 500.0, "conversions": 1.0, "conversion_value": 100.0},
    ]
    pm = analyze_pmax_channels(pmax_rows)
    assert pm["non_search_shopping_bleed"]["core_roas"] == 0.0
    assert pm["non_search_shopping_bleed"]["flagged"] is True

    # BUG-7: Derived 7d CTR (clicks/impressions = 0.025) paired with percent-points 28d CTR (2.5)
    # and custom thresholds in reasons
    mf = analyze_meta_creative_fatigue(
        [
            {
                "creative_id": "cr-mixed",
                "spend_7d": 200,
                "impressions_7d": 5000,
                "clicks_7d": 125,
                "frequency_7d": 3.5,
                "frequency_28d": 2.0,
                "ctr_28d": 2.5,
                "cpa_7d": 20.0,
                "cpa_28d": 20.0,
            },
            {
                "creative_id": "cr-custom",
                "spend_7d": 200,
                "impressions_7d": 5000,
                "frequency_7d": 3.5,
                "frequency_28d": 2.0,
                "ctr_7d": 0.017,
                "ctr_28d": 0.020,
                "cpa_7d": 26.0,
                "cpa_28d": 20.0,
            },
        ],
        ctr_decay_threshold_pct=Decimal("10"),
        cpa_spike_threshold_pct=Decimal("20"),
    )
    by_id = {c["creative_id"]: c for c in mf["creatives"]}
    assert by_id["cr-mixed"]["fatigued"] is False
    assert by_id["cr-mixed"]["ctr_drop_pct"] == 0.0
    assert by_id["cr-custom"]["fatigued"] is True
    assert any(">=10%" in r for r in by_id["cr-custom"]["reasons"])
    assert any(">=20%" in r for r in by_id["cr-custom"]["reasons"])

    # FIX-32: MathEngine guards
    with pytest.raises(MathEngineError, match="total_conversions"):
        compute_meta_attribution_inflation(conv_1d_view=30, conv_7d_click=10, total_conversions=20)
    with pytest.raises(MathEngineError, match="conflicting business_revenue"):
        reconcile_snapshots(
            [
                {"spend": 100, "conversion_value": 300, "business_revenue": 1000, "campaigns": []},
                {"spend": 100, "conversion_value": 300, "business_revenue": 2000, "campaigns": []},
            ]
        )

    # FIX-45b: detect_keyword_self_blocking scales smoothly without inner-loop regex O(N*M)
    import time
    large_kws = [
        {"keyword": f"brand term {i}", "is_negative": False, "match_type": "exact", "campaign_id": "c1", "ad_group_id": "ag1"}
        for i in range(1000)
    ] + [
        {"keyword": f"neg term {i}", "is_negative": True, "match_type": "phrase", "scope": "campaign", "campaign_id": "c1"}
        for i in range(1000)
    ] + [
        {"keyword": "brand term 42", "is_negative": True, "match_type": "exact", "scope": "campaign", "campaign_id": "c1"}
    ]
    t0 = time.monotonic()
    sb = detect_keyword_self_blocking(large_kws)
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0
    assert len(sb["conflicts"]) == 1
    assert sb["conflicts"][0]["positive_keyword"] == "brand term 42"

    # Portable parity check for search-term aggregation, bool rejection, and CLI Decimal guards
    script = _plugin_root(repo_root) / "scripts" / "diagnose_portable.py"
    spec = importlib.util.spec_from_file_location("diagnose_portable_hardened", script)
    assert spec and spec.loader
    portable = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(portable)
    p_ng = portable.analyze_ngrams(st_rows)
    assert p_ng["zero_conversion_spend"] == 60.0
    assert len(p_ng["top_wasted_terms"]) == 1
    with pytest.raises(ValueError, match="boolean"):
        portable.coerce_number(True)
    with pytest.raises(ValueError, match="gross_margin"):
        portable.compute_math(spend=Decimal("100"), gross_margin=Decimal("150"))


def test_ui_export_hardening_platform_guard_negatives_gaql_totals_and_unicode(monkeypatch):
    # FIX-13: unsupported platform fails closed in read_ui_csv_text
    with pytest.raises(UIExportError, match="only supported for 'google' and 'meta'"):
        ingest_export_text("Campaign,Cost\nBrand,100\n", "linkedin", fmt="ui-csv")

    # FIX-13: account-level / shared negative keyword CSV without Campaign column
    shared_neg = "Negative keyword,Match type,Negative keyword list\nfree,Broad,Master Negatives\n"
    shared_snap = ingest_export_text(shared_neg, "google", fmt="ui-csv")
    assert shared_snap["keywords"][0]["is_negative"] is True
    assert shared_snap["keywords"][0]["scope"] == "shared_list"

    # FIX-13: keyword CSV with Search impr. share still routes to keywords
    kw_with_is = "Keyword,Match type,Campaign,Search impr. share,Impr.\ncrm software,Exact,Brand,65%,500\n"
    kw_is_snap = ingest_export_text(kw_with_is, "google", fmt="ui-csv")
    assert len(kw_is_snap["keywords"]) == 1

    # FIX-13: campaign CSV with a Channel column + Bid strategy type is not hijacked by PMax
    camp_with_chan = "Campaign,Campaign state,Channel,Cost,Bid strategy type\nCore Search,Enabled,Search,$100.00,Target CPA\n"
    camp_chan_snap = ingest_export_text(camp_with_chan, "google", fmt="ui-csv")
    assert len(camp_chan_snap["campaigns"]) == 1

    # FIX-13: GAQL maximize_conversions.target_cpa_micros, maximize_conversion_value.target_roas, keyword spend
    gaql_v26 = {
        "results": [
            {
                "campaign": {
                    "id": "c1",
                    "name": "MaxConv",
                    "maximizeConversions": {"targetCpaMicros": "35000000"},
                },
                "metrics": {"costMicros": "100000000"},
            },
            {
                "campaign": {
                    "id": "c2",
                    "name": "MaxVal",
                    "maximizeConversionValue": {"targetRoas": 4.2},
                },
                "metrics": {"costMicros": "200000000"},
            },
            {
                "campaign": {"id": "c1"},
                "adGroup": {"id": "ag1"},
                "adGroupCriterion": {"negative": False, "keyword": {"text": "crm", "matchType": "EXACT"}},
                "metrics": {"costMicros": "50000000"},
            },
        ]
    }
    gaql_snap = ingest_export_text(json.dumps(gaql_v26), "google", fmt="gaql-json")
    by_id = {c["campaign_id"]: c for c in gaql_snap["campaigns"]}
    assert by_id["c1"]["target_cpa"] == 35.0
    assert by_id["c2"]["target_roas"] == 4.2
    assert gaql_snap["spend"] == 350.0

    # FIX-32: _is_total_row keeps keyword "total" and drops "Total - Search campaigns"
    kw_total_csv = (
        "Keyword,Match type,Campaign,Impr.\n"
        "total,Exact,Brand,500\n"
        "Total - Search campaigns,--,--,500\n"
    )
    kw_tot_snap = ingest_export_text(kw_total_csv, "google", fmt="ui-csv")
    assert [k["keyword"] for k in kw_tot_snap["keywords"]] == ["total"]

    # FIX-23b: strips bidi/zero-width/Unicode Tag Block chars and bounds length <= 512
    poison_name = "Brand\u202e\u200b\U000e0041" + ("x" * 600)
    poison_csv = f"Campaign,Cost\n{poison_name},100.00\n"
    poison_snap = ingest_export_text(poison_csv, "google", fmt="ui-csv")
    cleaned_name = poison_snap["campaigns"][0]["name"]
    assert "\u202e" not in cleaned_name
    assert "\u200b" not in cleaned_name
    assert "\U000e0041" not in cleaned_name
    assert len(cleaned_name) <= 512

    # FIX-45a: MAX_EXPORT_ROWS enforced on GAQL JSON and Meta JSON
    import claude_ads_core.adapters.ui_export as ui_mod
    monkeypatch.setattr(ui_mod, "MAX_EXPORT_ROWS", 2)
    with pytest.raises(UIExportError, match="row limit"):
        ingest_export_text(json.dumps({"results": [{}, {}, {}]}), "google", fmt="gaql-json")
    with pytest.raises(UIExportError, match="row limit"):
        ingest_export_text(json.dumps({"data": [{}, {}, {}]}), "meta", fmt="meta-json")


def test_redaction_patterns_linear_pem_and_display_unicode():
    import time
    from claude_ads_core.redaction import redact_display_text, redact_sensitive_text, redact_text

    meta_tok = "EAA" + "1234567890abcdef1234"
    rep_tok = "r8_" + "1234567890abcdefghij123"
    gh_pat = "github_" + "pat_1234567890abcdefghij123"
    aws_key = "AKIA" + "IOSFODNN7EXAMPLE"
    slack_tok = "xox" + "b-123456789012-123456789012-abcdef"
    jwt_hdr = "eyJ" + "hbGciOiJIUzI1NiJ9"
    jwt_tok = jwt_hdr + "." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0" + "." + "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV"
    samples = [
        (f"meta {meta_tok}", meta_tok),
        (f"rep {rep_tok}", rep_tok),
        (f"gh {gh_pat}", gh_pat),
        (f"aws {aws_key}", aws_key),
        (f"slack {slack_tok}", slack_tok),
        (f"jwt {jwt_tok}", jwt_hdr),
        ("developer_token=dev_secret_987654", "dev_secret_987654"),
        ("api_secret=my_api_secret_xyz", "my_api_secret_xyz"),
        ("-----BEGIN RSA PRIVATE KEY-----\ntruncated_secret_body_here", "truncated_secret_body_here"),
    ]
    for raw, secret in samples:
        assert secret not in redact_text(raw), raw
        assert secret not in redact_sensitive_text(raw), raw

    # Linear-time PEM scrubber: 10,000 repeated unclosed headers must finish quickly
    evil = "-----BEGIN PRIVATE KEY-----\n" * 10_000
    t0 = time.monotonic()
    out = redact_text(evil)
    assert time.monotonic() - t0 < 0.5
    assert "[REDACTED PRIVATE KEY]" in out

    # Expanded DISPLAY_CONTROL_CHARS_RE strips bidi, zero-width, BOM, and tag block
    dirty = "safe\u061c\u200b\u200f\u2060\ufeff\U000e0041text"
    cleaned = redact_display_text(dirty)
    for ch in ("\u061c", "\u200b", "\u200f", "\u2060", "\ufeff", "\U000e0041"):
        assert ch not in cleaned


def test_diagnose_portable_cli_validates_flags_and_sanitizes_errors(tmp_path: Path, repo_root: Path):
    script = _plugin_root(repo_root) / "scripts" / "diagnose_portable.py"
    csv_file = tmp_path / "ok.csv"
    csv_file.write_text("Campaign,Cost\nBrand,100.00\n", encoding="utf-8")

    # NaN gross-margin must fail cleanly with JSON error on stderr
    proc = subprocess.run(
        [sys.executable, str(script), str(csv_file), "--gross-margin", "NaN"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2
    err = json.loads(proc.stderr)
    assert err["status"] == "invalid"

    # Missing file must not leak full local path
    missing = tmp_path / "secret-client-folder" / "missing.csv"
    proc2 = subprocess.run(
        [sys.executable, str(script), str(missing)],
        capture_output=True,
        text=True,
    )
    assert proc2.returncode == 2
    assert str(tmp_path) not in proc2.stderr


# ---------------------------------------------------------------------------
# 7. Pre-release data-correctness & #75 safety-invariant regressions (BUG-6..12)
# ---------------------------------------------------------------------------


def _load_portable_module(repo_root: Path, name: str):
    import importlib.util

    script = _plugin_root(repo_root) / "scripts" / "diagnose_portable.py"
    spec = importlib.util.spec_from_file_location(name, script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_bug6_safe_eu_decimal_and_us_thousands_parsing(repo_root: Path):
    from decimal import Decimal
    from claude_ads_core.adapters import coerce_number as core_coerce

    portable = _load_portable_module(repo_root, "diagnose_portable_bug6")

    assert core_coerce("\u20ac1.234,56", "cost") == (Decimal("1234.56"), "EUR")
    assert core_coerce("12,50", "cost") == (Decimal("12.50"), None)
    assert core_coerce("12,5%", "search_is", as_ratio=True) == (Decimal("0.125"), None)
    assert core_coerce("0,0234", "ctr") == (Decimal("0.0234"), None)
    # A bare "$" only marks the dollar family; it never resolves to USD on its own.
    assert core_coerce("$1,234.56", "cost") == (Decimal("1234.56"), "$")
    assert core_coerce("R$ 1.234,56", "cost") == (Decimal("1234.56"), "BRL")
    assert core_coerce("1,234", "impressions") == (Decimal("1234"), None)

    assert portable.coerce_number("\u20ac1.234,56") == Decimal("1234.56")
    assert portable.coerce_number("12,50") == Decimal("12.50")
    assert portable.coerce_number("12,5%", as_ratio=True) == Decimal("0.125")
    assert portable.coerce_number("$1,234.56") == Decimal("1234.56")
    assert portable.coerce_number("1,234") == Decimal("1234")

    # Inside a file read the convention is fixed once per file, never per cell:
    # "1.234" is 1234 in an EU file and "1,234" is 1234 in a US file (engine bug 2).
    eu_snap = ingest_export_text('Campaign,Cost,Impr.\nA,"1.234,56",1.234\n', "google", fmt="ui-csv")
    assert (eu_snap["spend"], eu_snap["impressions"]) == (1234.56, 1234.0)
    us_snap = ingest_export_text('Campaign,Cost,Impr.\nA,"1,234.56","1,234"\n', "google", fmt="ui-csv")
    assert (us_snap["spend"], us_snap["impressions"]) == (1234.56, 1234.0)

    for bad in ("1,23.45", "1.234,56.7", "1,234,56", "abc 100"):
        with pytest.raises(UIExportError, match="not a valid number"):
            core_coerce(bad, "cost")
        with pytest.raises(ValueError, match="invalid numeric value"):
            portable.coerce_number(bad)


def test_bug7_consistent_ctr_pair_normalization_across_1_pct_boundary(repo_root: Path):
    from claude_ads_core import analyze_meta_creative_fatigue

    portable = _load_portable_module(repo_root, "diagnose_portable_bug7")
    rows = [
        {
            "creative_id": "cr-drop",
            "spend_7d": 200,
            "impressions_7d": 10000,
            "frequency_7d": 3.2,
            "frequency_28d": 2.0,
            "ctr_28d": 1.25,
            "ctr_7d": 0.85,
        },
        {
            "creative_id": "cr-rise",
            "spend_7d": 200,
            "impressions_7d": 10000,
            "frequency_7d": 3.2,
            "frequency_28d": 2.0,
            "ctr_28d": 0.90,
            "ctr_7d": 1.10,
        },
        {
            "creative_id": "cr-derived",
            "spend_7d": 200,
            "impressions_7d": 10000,
            "clicks_7d": 85,
            "frequency_7d": 3.2,
            "frequency_28d": 2.0,
            "ctr_28d": 1.25,
        },
    ]
    for fn in (analyze_meta_creative_fatigue, portable.analyze_meta_creative_fatigue):
        res = fn(rows)
        by_id = {item["creative_id"]: item for item in res["creatives"]}
        assert by_id["cr-drop"]["ctr_drop_pct"] == 32.0
        assert by_id["cr-drop"]["fatigued"] is True
        assert by_id["cr-rise"]["ctr_drop_pct"] == -22.22
        assert by_id["cr-rise"]["fatigued"] is False
        assert by_id["cr-derived"]["ctr_drop_pct"] == 32.0
        assert by_id["cr-derived"]["fatigued"] is True


def test_bug8_75_invariants_unicode_scope_completeness_and_name_vs_id(repo_root: Path):
    from claude_ads_core import generate_google_ads_editor_csv
    from claude_ads_core.diagnostics import _tokens

    portable = _load_portable_module(repo_root, "diagnose_portable_bug8")

    # Unicode tokenization preserves CJK and accented characters intact
    assert _tokens("\u6771\u4eac \u30db\u30c6\u30eb") == ("\u6771\u4eac", "\u30db\u30c6\u30eb")
    assert _tokens("caf\u00e9") == ("caf\u00e9",)
    assert _tokens("cafe\u0301") == ("caf\u00e9",)
    assert _tokens("M\u00fcnchen") == ("m\u00fcnchen",)
    assert portable._tokens("\u6771\u4eac \u30db\u30c6\u30eb") == ("\u6771\u4eac", "\u30db\u30c6\u30eb")
    assert portable._tokens("M\u00fcnchen") == ("m\u00fcnchen",)

    # Unicode self-blocking conflict is detected
    unicode_kws = [
        {"keyword": "\u6771\u4eac \u30db\u30c6\u30eb", "is_negative": False, "match_type": "exact", "campaign_id": "101", "ad_group_id": "201"},
        {"keyword": "\u6771\u4eac \u30db\u30c6\u30eb", "is_negative": True, "match_type": "exact", "scope": "campaign", "campaign_id": "101"},
    ]
    u_sb = detect_keyword_self_blocking(unicode_kws)
    assert u_sb["abstained"] is False
    assert len(u_sb["conflicts"]) == 1

    # Scope ID hygiene: whitespace-only campaign_id treated as missing -> unscoped -> G14 abstains
    snap = _healthy_google_snapshot()
    snap["keywords"] = [
        {"keyword": "crm software", "is_negative": False, "match_type": "exact", "campaign_id": "101", "ad_group_id": "ag1", "impressions": 500},
        {"keyword": "free", "is_negative": True, "match_type": "broad", "scope": "campaign", "campaign_id": "101"},
        # Shared-list negative without campaign_ids / campaign_id cannot be verified -> G14 MUST abstain
        {"keyword": "trial", "is_negative": True, "match_type": "broad", "scope": "shared_list"},
    ]
    g14 = {f["control_id"]: f for f in evaluate_tier1_controls(snap)}["G14"]
    assert g14["status"] == "unknown"
    sb_partial = detect_keyword_self_blocking(snap["keywords"])
    assert sb_partial["abstained"] is True
    assert sb_partial["unscoped_negative_count"] == 1

    # Whitespace campaign_id on campaign-scoped negative is also unscoped
    ws_kws = [
        {"keyword": "crm software", "is_negative": False, "match_type": "exact", "campaign_id": "101"},
        {"keyword": "free", "is_negative": True, "match_type": "broad", "scope": "campaign", "campaign_id": "   "},
    ]
    ws_sb = detect_keyword_self_blocking(ws_kws)
    assert ws_sb["abstained"] is True
    assert ws_sb["unscoped_negative_count"] == 1

    # Shared list with numeric campaign_ids vs string pos campaign_id works after coercion
    sl_kws = [
        {"keyword": "crm software", "is_negative": False, "match_type": "exact", "campaign_id": " 101 "},
        {"keyword": "crm", "is_negative": True, "match_type": "broad", "scope": "shared_list", "campaign_ids": [101, " "]},
    ]
    sl_sb = detect_keyword_self_blocking(sl_kws)
    assert sl_sb["abstained"] is False
    assert len(sl_sb["conflicts"]) == 1

    # editor_export.py fail-closed name-vs-ID guard:
    # Search term has only campaign_name (no campaign_id); positive keyword has only numeric campaign_id.
    # Must fail closed and skip emitting the blocking negative!
    ed_snap = _healthy_google_snapshot()
    ed_snap["keywords"] = [
        {"keyword": "crm software", "is_negative": False, "match_type": "exact", "campaign_id": "101", "ad_group_id": "201"},
    ]
    ed_snap["search_terms"] = [
        {"search_term": "crm software", "campaign_name": "Core Search", "spend": 120.0, "clicks": 30, "conversions": 0},
        {"search_term": "unrelated waste", "campaign_name": "Core Search", "spend": 80.0, "clicks": 20, "conversions": 0},
    ]
    receipt = generate_google_ads_editor_csv(ed_snap, kind="negatives")
    assert receipt["blocked_conflicts_skipped"] == 1
    assert "crm software" not in receipt["csv_text"]
    assert "unrelated waste" in receipt["csv_text"]

    # When BOTH candidate and positive lack campaign_id and have different campaign_name, safe to emit
    ed_snap2 = _healthy_google_snapshot()
    ed_snap2["keywords"] = [
        {"keyword": "crm software", "is_negative": False, "match_type": "exact", "campaign_name": "Brand Search"},
    ]
    ed_snap2["search_terms"] = [
        {"search_term": "crm software", "campaign_name": "Generic Search", "spend": 120.0, "clicks": 30, "conversions": 0},
    ]
    receipt2 = generate_google_ads_editor_csv(ed_snap2, kind="negatives")
    assert receipt2["blocked_conflicts_skipped"] == 0
    assert "crm software" in receipt2["csv_text"]


def test_bug9_tsv_with_comma_date_banner_detects_tab_delimiter():
    tsv_text = "\n".join(
        [
            "Campaign report",
            "January 1, 2026 - January 31, 2026",
            "Campaign\tCost\tClicks\tConversions",
            "Brand Search\t$1,200.00\t400\t40",
        ]
    )
    snap = ingest_export_text(tsv_text, "google", fmt="ui-csv")
    validate_contract("account-snapshot", snap)
    assert snap["window"] == {"start": "2026-01-01", "end": "2026-01-31"}
    assert snap["spend"] == 1200.0
    assert snap["clicks"] == 400.0
    assert snap["campaigns"][0]["name"] == "Brand Search"


def test_bug10_diagnose_portable_meta_summary_partial_attr_and_channel_guard(repo_root: Path):
    portable = _load_portable_module(repo_root, "diagnose_portable_bug10")

    # Meta CSV with trailing blank Campaign name summary row + partial 1d-view / 7d-click attribution
    meta_csv = "\n".join(
        [
            "Campaign name,Amount spent (USD),Impressions,Link clicks,Purchases,Purchases (1-day view),Purchases (7-day click)",
            "Prospecting,500.00,20000,400,40,10,30",
            "Retargeting,500.00,15000,300,20,--,20",
            ",1000.00,35000,700,60,10,50",
        ]
    )
    out = portable.diagnose_csv_text(meta_csv)
    assert out["report_type"] == "campaigns"
    # Blank summary row skipped -> spend is 1000.0, not 2000.0; only 2 real campaigns
    assert out["math"]["spend"] == 1000.0
    assert len(out["budget_is_triage"]["campaigns"]) == 2
    # Independent accumulation: 10 view + 50 click = 60 total (16.67% view share)
    infl = out["math"]["meta_attribution_inflation"]
    assert infl["conv_1d_view"] == 10.0
    assert infl["conv_7d_click"] == 50.0
    assert infl["total_conversions"] == 60.0

    # Campaign CSV with a Channel column + Bid strategy type must NOT route to pmax_channels
    camp_with_channel = (
        "Campaign,Campaign state,Channel,Cost,Bid strategy type\n"
        "Core Search,Enabled,Search,$250.00,Target CPA\n"
    )
    out2 = portable.diagnose_csv_text(camp_with_channel)
    assert out2["report_type"] == "campaigns"
    assert out2["math"]["spend"] == 250.0


def test_bug11_paused_and_removed_campaigns_excluded_from_triage_and_bid_targets():
    from claude_ads_core import generate_google_ads_editor_csv

    campaigns = [
        {
            "campaign_id": "c-active",
            "name": "Active Loose",
            "status": "enabled",
            "spend": 1000.0,
            "conversions": 40.0,
            "bidding_strategy": "target_cpa",
            "target_cpa": 50.0,
            "is_lost_budget": 0.35,
            "is_lost_rank": 0.05,
        },
        {
            "campaign_id": "c-paused",
            "name": "Paused Loose",
            "status": "paused",
            "spend": 1000.0,
            "conversions": 40.0,
            "bidding_strategy": "target_cpa",
            "target_cpa": 60.0,
            "is_lost_budget": 0.40,
            "is_lost_rank": 0.05,
        },
        {
            "campaign_id": "c-removed",
            "name": "Removed Loose",
            "status": "removed",
            "spend": 1000.0,
            "conversions": 40.0,
            "bidding_strategy": "target_cpa",
            "target_cpa": 60.0,
            "is_lost_budget": 0.40,
            "is_lost_rank": 0.05,
        },
    ]
    triage = analyze_budget_is_triage(campaigns)
    assert [c["campaign_id"] for c in triage["campaigns"]] == ["c-active"]
    assert [a["campaign_id"] for a in triage["loose_target_alerts"]] == ["c-active"]

    # Also verify editor_export filters paused alerts even when passed pre-computed diagnostics
    fake_diag = {
        "budget_is_triage": {
            "loose_target_alerts": [
                {
                    "campaign_id": "c-paused",
                    "name": "Paused Loose",
                    "status": "paused",
                    "bidding_strategy": "target_cpa",
                    "target_cpa": 60.0,
                    "actual_cpa": 25.0,
                },
                {
                    "campaign_id": "c-active",
                    "name": "Active Loose",
                    "status": "enabled",
                    "bidding_strategy": "target_cpa",
                    "target_cpa": 50.0,
                    "actual_cpa": 25.0,
                },
            ]
        }
    }
    bt = generate_google_ads_editor_csv(fake_diag, kind="bid-targets")
    assert bt["row_count"] == 1
    assert "Active Loose" in bt["csv_text"]
    assert "Paused Loose" not in bt["csv_text"]


def test_bug12_abstains_header_currency_reconcile_guards_and_mer_without_conv_value(repo_root: Path):
    from decimal import Decimal
    from claude_ads_core import MathEngineError, compute_snapshot_math, reconcile_snapshots

    portable = _load_portable_module(repo_root, "diagnose_portable_bug12")

    # 1. G42 & G-CT1 abstain when no active conversion action has boolean primary_for_goal
    g_no_flag = _healthy_google_snapshot()
    g_no_flag["conversion_actions"] = [{"name": "Purchase", "origin": "website", "status": "enabled"}]
    f_no_flag = {f["control_id"]: f["status"] for f in evaluate_tier1_controls(g_no_flag)}
    assert f_no_flag["G42"] == "unknown"
    assert f_no_flag["G-CT1"] == "unknown"

    # 2. G-CT1 abstains (not pass) when primary_actions is empty (all secondary)
    g_no_primary = _healthy_google_snapshot()
    g_no_primary["conversion_actions"] = [
        {"name": "Purchase", "primary_for_goal": False, "origin": "website", "mutable": True, "status": "enabled"}
    ]
    f_no_primary = {f["control_id"]: f["status"] for f in evaluate_tier1_controls(g_no_primary)}
    assert f_no_primary["G42"] == "fail"
    assert f_no_primary["G-CT1"] == "unknown"

    # 3. M13 abstains when campaigns with learning_status have total_sp == 0
    m_zero = _healthy_meta_snapshot()
    m_zero["spend"] = 500.0
    m_zero["campaigns"] = [
        {"campaign_id": "m1", "name": "Zero Spend Learning", "status": "active", "spend": 0.0, "learning_status": "learning_limited"}
    ]
    f_m13 = {f["control_id"]: f["status"] for f in evaluate_tier1_controls(m_zero)}["M13"]
    assert f_m13 == "unknown"

    # 4. _header_currency ignores non-ISO codes like (CPA) and (SKU)
    cpa_csv = "Campaign,Target (CPA),Product (SKU),Cost\nBrand,40,SKU-1,200.00\n"
    cpa_snap = ingest_export_text(cpa_csv, "google", fmt="ui-csv")
    # No ISO code anywhere: currency is recorded as XXX (unknown), never assumed USD.
    assert cpa_snap["currency"] == "XXX"

    eur_csv = "Campaign,Cost (EUR),Clicks (ALL)\nBrand,200.00,50\n"
    eur_snap = ingest_export_text(eur_csv, "google", fmt="ui-csv")
    assert eur_snap["currency"] == "EUR"

    # 5. reconcile_snapshots rejects mixed currencies and mismatched windows
    with pytest.raises(MathEngineError, match="conflicting currencies"):
        reconcile_snapshots(
            [
                {"currency": "USD", "window": {"start": "2026-10-01", "end": "2026-10-31"}, "spend": 100, "conversion_value": 300, "campaigns": []},
                {"currency": "EUR", "window": {"start": "2026-10-01", "end": "2026-10-31"}, "spend": 100, "conversion_value": 300, "campaigns": []},
            ],
            business_revenue=500,
        )
    with pytest.raises(MathEngineError, match="mismatched reporting windows"):
        reconcile_snapshots(
            [
                {"currency": "USD", "window": {"start": "2026-10-01", "end": "2026-10-31"}, "spend": 100, "conversion_value": 300, "campaigns": []},
                {"currency": "USD", "window": {"start": "2026-09-01", "end": "2026-09-30"}, "spend": 100, "conversion_value": 300, "campaigns": []},
            ],
            business_revenue=500,
        )

    # 6. mer_reconciliation emitted when business_revenue is supplied even without conversion_value
    lead_snap = {
        "spend": 1000.0,
        "campaigns": [{"campaign_id": "c1", "spend": 1000.0}],
    }
    math_out = compute_snapshot_math(lead_snap, business_revenue=4000.0, new_customers=20)
    mer = math_out["mer_reconciliation"]
    assert mer["blended_mer"] == 4.0
    assert mer["platform_revenue"] is None
    assert mer["platform_roas"] is None
    assert mer["attribution_overclaim_pct"] is None
    assert mer["overclaim_flag"] is False
    assert mer["ncac"] == 50.0

    # Portable parity: no fake -100.0% overclaim when conversion_value is None
    p_math = portable.compute_math(spend=Decimal("1000"), business_revenue=Decimal("4000"), new_customers=Decimal("20"))
    p_mer = p_math["mer_reconciliation"]
    assert p_mer["blended_mer"] == 4.0
    assert p_mer["platform_revenue"] is None
    assert p_mer["attribution_overclaim_pct"] is None
    assert p_mer["overclaim_flag"] is False


def test_should_fix_ui_export_keyword_routing_and_conflicting_account_id():
    # Keyword CSV with Campaign name / Campaign ID routes to keywords
    kw_by_name = "Keyword,Match type,Campaign name,Impr.\ncrm software,Exact,Brand,500\n"
    snap_name = ingest_export_text(kw_by_name, "google", fmt="ui-csv")
    assert len(snap_name["keywords"]) == 1

    kw_by_id = "Keyword,Match type,Campaign ID,Impr.\ncrm software,Exact,101,500\n"
    snap_id = ingest_export_text(kw_by_id, "google", fmt="ui-csv")
    assert len(snap_id["keywords"]) == 1

    # Conflicting account_id values fail closed across Google CSV, Meta CSV, GAQL JSON, and Meta JSON
    mixed_google = "Customer ID,Campaign,Cost\n111-111-1111,Brand,100\n222-222-2222,Generic,200\n"
    with pytest.raises(UIExportError, match="conflicting account_id"):
        ingest_export_text(mixed_google, "google", fmt="ui-csv")

    mixed_meta = "Account ID,Campaign name,Amount spent (USD)\nact_1,Prospecting,100\nact_2,Retargeting,200\n"
    with pytest.raises(UIExportError, match="conflicting account_id"):
        ingest_export_text(mixed_meta, "meta", fmt="ui-csv")

    mixed_gaql = json.dumps(
        {
            "results": [
                {"customer": {"id": "111"}, "campaign": {"id": "c1", "name": "A"}, "metrics": {"costMicros": "1000000"}},
                {"customer": {"id": "222"}, "campaign": {"id": "c2", "name": "B"}, "metrics": {"costMicros": "2000000"}},
            ]
        }
    )
    with pytest.raises(UIExportError, match="conflicting account_id"):
        ingest_export_text(mixed_gaql, "google", fmt="gaql-json")

    mixed_meta_json = json.dumps(
        {
            "data": [
                {"account_id": "act_1", "campaign_id": "c1", "spend": "10"},
                {"account_id": "act_2", "campaign_id": "c2", "spend": "20"},
            ]
        }
    )
    with pytest.raises(UIExportError, match="conflicting account_id"):
        ingest_export_text(mixed_meta_json, "meta", fmt="meta-json")


def test_g42_fails_when_all_conversion_actions_are_removed_or_disabled():
    snap = _healthy_google_snapshot()
    snap["conversion_actions"] = [
        {"name": "Purchase", "status": "removed", "primary_for_goal": True, "mutable": True},
        {"name": "Lead", "status": "disabled", "primary_for_goal": True, "mutable": True},
    ]
    diag = run_diagnostics(snap)
    g42 = next(f for f in diag["findings"] if f["control_id"] == "G42")
    assert g42["status"] == "fail", g42
