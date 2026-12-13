"""Current primary-source API changes remain accurately scoped and dated."""

from __future__ import annotations

from pathlib import Path


def _text(repo_root: Path, name: str) -> str:
    path = repo_root / "plugins" / "paid-ads" / "skills" / "ads" / "references" / name
    return " ".join(path.read_text(encoding="utf-8").split())


def test_google_v26_lifecycle_and_deprecations_are_current(repo_root):
    text = _text(repo_root, "google-audit.md")
    for fragment in (
        "**Verified:** 2026-12-01",
        "`v26` (2026-10-14)",
        "`v26.1` (2026-10-28)",
        "`v26.2` (2026-11-11)",
        "`v21` (sunset 2026-08-05)",
        "`v22` (sunset 2026-10-07)",
        "February 2027",
        "Customer.enablement_setting",
        "Customer.effective_enablement_setting",
        "datamanager.googleapis.com",
        "Google Tag Gateway",
        "segments.ad_network_type",
        "ad_using_product_data",
        "ad_using_video",
        "campaign_search_term_insight",
        "campaign.ai_max_setting.enable_ai_max",
        "campaign.text_guidelines",
        "segments.search_term_match_source",
        "ai_max_search_term_ad_combination_view",
        "January 2027",
        "August 17, 2026",
        "2026-12-01",
        "target_content_network",
        "OPTED_IN",
        "OVERLAY_TEXT_ON_VIDEOS",
        "CALL_AD",
        "contains_eu_political_advertising",
        "2026-09-23",
        "Existing Smart Campaigns can continue serving",
        "2026-09-30",
        "Google Search portion of Performance Max",
        "still apply to other channels",
    ):
        assert fragment in text, f"missing {fragment!r} in google-audit.md"


def test_google_developer_token_and_migration_notes_are_scoped(repo_root):
    text = _text(repo_root, "google-audit.md")
    for fragment in (
        "Developer tokens were sunset on 2026-09-09",
        "optional and ignored",
        "CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION",
        "GeneratePMaxDraftCampaign",
        "cite September 2026",
        "February 2027",
    ):
        assert fragment in text
    assert "developer token is required" not in text.lower()


def test_microsoft_guidance_covers_soap_consent_mode_and_api_revision(repo_root):
    text = _text(repo_root, "microsoft-audit.md")
    for fragment in (
        "through 2027-01-31",
        "do not report SOAP as unsupported or REST-only before the deadline",
        "Api-Revision",
        "UET Consent Mode",
        "ad_storage",
        "adStorageConsent",
    ):
        assert fragment in text
    assert "Verify UET Consent Mode (`ad_storage`)" not in text


def test_reddit_guidance_distinguishes_active_and_imminent_contracts(repo_root):
    text = _text(repo_root, "reddit-audit.md")
    for fragment in (
        "2026-09-30",
        "410 Gone",
        "existing ads using onsite forms are paused",
        "2026-09-23",
        "enhancements.user_generated_content.enroll_status",
        "2026-12-08",
        "unsupported breakdown combinations",
        "2026-09-21",
        "use_catalog",
        "more than seven days",
        "400 Bad Request",
        "not an already-active response contract",
        "retroactive conversion refresh",
    ):
        assert fragment in text


def test_linkedin_guidance_updates_to_202611_and_202601_cliff(repo_root):
    text = _text(repo_root, "linkedin-audit.md")
    for fragment in (
        "`202611`",
        "`202510`",
        "`202511`",
        "retired",
        "`202601`",
        "2027-01-15",
        "legacy Geo",
        "2026-08-31",
    ):
        assert fragment in text


def test_pinterest_snapchat_tiktok_amazon_x_and_apple_guidance_are_current(repo_root):
    pinterest = _text(repo_root, "pinterest-audit.md")
    assert "not the active policy" not in pinterest
    assert "Agency Owned Ad Account" in pinterest
    assert "Ad Object Access Authorization" not in pinterest
    assert "PINNER_DATA_ACCESS_DENIED" not in pinterest
    assert "2026-11-12" not in pinterest
    assert "2027-02-01" in pinterest

    snap = _text(repo_root, "snapchat-audit.md")
    for fragment in ("interstitial placements", "no effective date", "Automated Rules", "Conversions API `v3` is active"):
        assert fragment in snap
    assert "2027-02-15" not in snap

    tiktok = _text(repo_root, "tiktok-audit.md")
    for fragment in ("2027-01-01", "Legacy Manual Flow", "Upgraded Smart+ APIs", "GMV Max", "CLM-0230", "Lead Generation"):
        assert fragment in tiktok

    apple = _text(repo_root, "apple-audit.md")
    for fragment in ("2027-01-26", "Apple Ads Platform API", "api.ads.apple.com/v1/", "tapInstalls", "metadata.adAccountId"):
        assert fragment in apple
    assert "v3.0.1" not in apple

    amazon = _text(repo_root, "amazon-audit.md")
    for fragment in ("Unified Reporting", "Ads API `v1`", "Reporting API `v3`", "2027-06-30"):
        assert fragment in amazon

    x_text = _text(repo_root, "x-audit.md")
    for fragment in ("`v12`", "ads-api.x.com/12/", "twclid", "HTTP 403"):
        assert fragment in x_text


def test_meta_guidance_covers_v27_active_enforcements_and_cold_start(repo_root):
    meta = _text(repo_root, "meta-audit.md")
    for fragment in (
        "`v27.0`",
        "2026-11-04",
        "Product Showcase opt-out",
        "items_batch",
        "is_ai_generated",
        "`v26.0`",
        "2026-07-29",
        "2026-10-27",
        "`v24.0`",
        "advantage_audience",
        "Cold-start intake rules",
    ):
        assert fragment in meta
