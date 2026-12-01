"""Typed public interfaces for the versioned JSON contracts."""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict


class AccountIdentity(TypedDict):
    platform: str
    account_id: str
    name: NotRequired[str]


class DateWindow(TypedDict):
    start: str
    end: str


class CampaignRecord(TypedDict, total=False):
    campaign_id: str
    name: str
    status: str
    channel_type: str
    spend: float | None
    impressions: float | None
    clicks: float | None
    conversions: float | None
    conversion_value: float | None
    bidding_strategy: str | None
    target_cpa: float | None
    target_roas: float | None
    search_is: float | None
    is_lost_budget: float | None
    is_lost_rank: float | None
    reach: float | None
    frequency: float | None
    conv_1d_view: float | None
    conv_7d_click: float | None
    learning_status: str | None
    attribution_setting: str | None
    call_assets_enabled: bool | None


class SearchTermRecord(TypedDict, total=False):
    search_term: str
    campaign_id: str
    campaign_name: str
    ad_group_id: str
    ad_group_name: str
    match_type: str
    impressions: float | None
    clicks: float | None
    spend: float | None
    conversions: float | None
    conversion_value: float | None


class KeywordRecord(TypedDict, total=False):
    keyword: str
    text: str
    is_negative: bool
    scope: str
    match_type: str
    campaign_id: str
    campaign_ids: list[str]
    ad_group_id: str
    criterion_id: str
    status: str
    impressions: float | None
    clicks: float | None
    spend: float | None
    conversions: float | None


class ConversionActionRecord(TypedDict, total=False):
    name: str
    action_id: str
    primary_for_goal: bool
    counting_type: str
    origin: str
    mutable: bool
    status: str
    category: str
    conversions: float | None
    conversion_value: float | None
    enhanced_conversions_enabled: bool | None


class ProductRecord(TypedDict, total=False):
    product_id: str
    title: str
    impressions: float | None
    clicks: float | None
    spend: float | None
    conversions: float | None
    conversion_value: float | None
    approval_status: str | None
    price_competitiveness: str | float | None


class PMaxChannelRecord(TypedDict, total=False):
    campaign_id: str
    campaign_name: str
    channel: str
    spend: float | None
    impressions: float | None
    clicks: float | None
    conversions: float | None
    conversion_value: float | None
    using_product_data: bool | None
    using_video: bool | None


class CreativeWindowRecord(TypedDict, total=False):
    creative_id: str
    creative_name: str
    entity_id: str | None
    spend_7d: float | None
    impressions_7d: float | None
    clicks_7d: float | None
    conversions_7d: float | None
    frequency_7d: float | None
    ctr_7d: float | None
    cpa_7d: float | None
    spend_28d: float | None
    frequency_28d: float | None
    ctr_28d: float | None
    cpa_28d: float | None


class AccountSnapshot(TypedDict):
    schema_version: Literal["1.0.0"]
    account: AccountIdentity
    window: DateWindow
    currency: str
    spend: NotRequired[float | None]
    campaigns: list[dict[str, Any]]
    creatives: list[dict[str, Any]]
    conversions: list[dict[str, Any]]
    budgets: list[dict[str, Any]]
    # Additive v2/v3 summary metrics and diagnostic inventories (all optional)
    impressions: NotRequired[float | None]
    clicks: NotRequired[float | None]
    conversion_value: NotRequired[float | None]
    reach: NotRequired[float | None]
    frequency: NotRequired[float | None]
    conv_1d_view: NotRequired[float | None]
    conv_7d_click: NotRequired[float | None]
    business_revenue: NotRequired[float | None]
    search_terms: NotRequired[list[dict[str, Any]]]
    keywords: NotRequired[list[dict[str, Any]]]
    conversion_actions: NotRequired[list[dict[str, Any]]]
    products: NotRequired[list[dict[str, Any]]]
    pmax_channels: NotRequired[list[dict[str, Any]]]
    creative_windows: NotRequired[list[dict[str, Any]]]
    account_signals: NotRequired[dict[str, Any]]


class AdapterRecord(TypedDict):
    platform: str
    mode: Literal["export", "live_read", "write_preview", "write_apply"]


class RunManifest(TypedDict):
    schema_version: Literal["1.0.0"]
    run_id: str
    started_at: str
    scopes: list[str]
    adapters: list[AdapterRecord]
    sources: list[str]
    privacy_class: Literal["public", "internal", "confidential", "restricted"]
    data_lifecycle: dict[str, Any]
    worker_status: dict[str, Literal["pending", "running", "completed", "failed", "skipped"]]
    completeness: Literal["complete", "partial", "failed"]


class ControlDefinition(TypedDict):
    schema_version: Literal["1.0.0"]
    control_id: str
    category: str
    severity: Literal["critical", "high", "medium", "informational"]
    required_inputs: list[str]
    source_ids: list[str]
    maturity: Literal[
        "inventory-baselined",
        "source-grounded",
        "domain-integrated",
        "eval-verified",
        "release-ready",
    ]
    geographies: list[str]
    expires_at: NotRequired[str | None]
    scoring_behavior: Literal["health", "opportunity", "watchlist"]
    stability: Literal["stable", "experimental"]


class Finding(TypedDict):
    schema_version: Literal["1.0.0"]
    control_id: str
    status: Literal["pass", "fail", "unknown", "not_applicable"]
    evidence: list[dict[str, Any]]
    confidence: Literal["high", "medium", "low", "none"]
    source_classification: NotRequired[Literal["evidence_based", "practitioner", "contested", "folklore"]]
    observation: str
    diagnosis: str
    recommendation: str
    score_contribution: NotRequired[float | None]


class AuditWorkerResult(TypedDict):
    schema_version: Literal["1.0.0"]
    status: Literal["ok", "needs_input", "blocked", "failed"]
    platform: str
    scope: list[str]
    findings: list[Finding]
    contradictions: list[str]
    missing_inputs: list[str]
    stale_sources: list[str]
    recovery_hints: list[str]


class ScoringOutput(TypedDict):
    health_score: float | None
    evidence_coverage: float
    status: Literal["normal", "provisional", "insufficient_evidence"]
    categories: list[dict[str, Any]]


class ReportBundle(TypedDict):
    schema_version: Literal["1.0.0"]
    run_manifest: RunManifest
    account_snapshot: AccountSnapshot
    control_definitions: list[ControlDefinition]
    findings: list[Finding]
    scoring: ScoringOutput
