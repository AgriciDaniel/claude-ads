"""Apple Ads Platform API v1 campaign report projection matches Apple's documented keys.

Apple documents ``POST https://api.ads.apple.com/v1/reports/apps/campaigns/query``
(Campaigns Report). Each result row holds a ``metadata`` object (``id``,
``name``, ``adAccountId``, ``status``), ``totalMetrics``, and a
``granularMetrics`` array whose daily entries carry ``date``, ``localSpend``
(``amount``/``currency``), ``impressions``, ``taps``, and ``tapInstalls``.
The sanitized fixture flattens one daily ``granularMetrics`` entry by JSON path,
the same convention the legacy v5 projection uses.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from claude_ads_core.adapters import (
    NativeCSVExportAdapter,
    NativeExportError,
    get_native_profile,
    ingest_export,
)
from claude_ads_core.contracts import validate_contract

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "native_exports" / "apple_v1.csv"

DOCUMENTED_V1_COLUMNS = {
    "granularMetrics.date",
    "metadata.id",
    "metadata.name",
    "metadata.adAccountId",
    "metadata.status",
    "granularMetrics.localSpend.amount",
    "granularMetrics.localSpend.currency",
    "granularMetrics.impressions",
    "granularMetrics.taps",
    "granularMetrics.tapInstalls",
}

UNDOCUMENTED_V1_KEYS = {"campaignName", "campaignStatus", "installs", "impressionShare"}


def test_default_apple_profile_uses_documented_v1_report_keys():
    profile = get_native_profile("apple")
    assert profile.profile_id == "apple-ads-api-v1-campaign-daily-v1"
    assert set(profile.expected_headers) == DOCUMENTED_V1_COLUMNS
    assert not UNDOCUMENTED_V1_KEYS & set(profile.allowed_headers)
    assert profile.required_context == ()
    assert profile.conversion_action == "tap_installs"
    assert (
        "https://developer.apple.com/documentation/apple-ads-platform-api/get-app-campaign-reports"
        in profile.source_urls
    )
    assert "apple-ads-platform-api-official" in profile.source_ids


def test_fixture_is_shaped_like_apple_documented_campaign_report_row():
    with FIXTURE.open(encoding="utf-8", newline="") as handle:
        headers = set(csv.DictReader(handle).fieldnames or [])
    assert headers == DOCUMENTED_V1_COLUMNS


def test_documented_v1_row_normalizes_without_context_flags():
    snapshot = NativeCSVExportAdapter("apple", {}).read_snapshot(FIXTURE)
    validate_contract("account-snapshot", snapshot)
    assert snapshot["account"] == {"platform": "apple", "account_id": "demo-apple-account"}
    assert snapshot["currency"] == "USD"
    assert snapshot["window"] == {"start": "2026-06-15", "end": "2026-06-15"}
    assert snapshot["spend"] == 36.5
    assert snapshot["impressions"] == 12400.0
    assert snapshot["clicks"] == 410.0
    assert snapshot["conversions"] == [{"action": "tap_installs", "count": 6.0}]
    campaign = snapshot["campaigns"][0]
    assert campaign["campaign_id"] == "demo-apple-campaign"
    assert campaign["name"] == "Sanitized App Campaign"
    assert campaign["status"] == "enabled"

    auto = ingest_export(FIXTURE, "apple", fmt="auto")
    assert auto["conversions"] == [{"action": "tap_installs", "count": 6.0}]


def test_old_undocumented_camelcase_projection_is_rejected(tmp_path: Path):
    legacy_guess = tmp_path / "apple_guess.csv"
    legacy_guess.write_text(
        "date,campaignId,campaignName,campaignStatus,localSpend,impressions,taps,installs,impressionShare\n"
        "2026-06-15,demo-apple-campaign,Sanitized App Campaign,ENABLED,36.50,12400,410,6,0.42\n",
        encoding="utf-8",
    )
    with pytest.raises(NativeExportError):
        NativeCSVExportAdapter("apple", {}).read_snapshot(legacy_guess)
