# Google Ads audit control catalog

**Verified:** 2026-12-01
**Refresh tier:** cliff (30d) | api_policy (90d)

<!-- Catalog IDs preserved from the legacy runtime; current platform facts require dated source or account evidence. -->

## Runtime evaluation contract

- Start with objective, geography, account type, campaign type, data window, conversion lag, sample size, and feature access.
- Return `not_applicable` when the surface or requirement does not apply and `unknown` when the required evidence is absent.
- A conditional control can affect health only when current account evidence, owner-defined economics, and an applicable official source establish the expectation.
- Product adoption, availability, beta access, announcement awareness, and vendor-reported performance are not health controls. Record them only as unscored discovery.
- Do not use fixed platform-wide thresholds, broad benchmarks, launch dates, sunset dates, or universal network, bidding, budget, audience, creative, or attribution rules from this catalog.
- Validate mutable facts at run time. A confirmed policy, support-state, or migration requirement needs its own current claim coverage before it can create a finding.

## Source coverage boundary

The registered sources below cover only the measurement, API, and import foundations stated in the claim ledger. They do not support every named product or control in this catalog. Until a narrower current claim exists, treat those names as routing labels and gather fresh official or in-account evidence.

## Official evidence

- `google-ads-api-official`: [Google Ads API documentation](https://developers.google.com/google-ads/api/docs/get-started/introduction)
- `google-ads-conversion-goals-official`: [Google Ads conversion goals](https://support.google.com/google-ads/answer/10995103)
- `google-ads-enhanced-conversions-official`: [Google Ads enhanced conversions](https://support.google.com/google-ads/answer/9888656)
- `google-ads-dsa-ad-rank-official`: [About Dynamic Search Ads, Ad Rank, and performance](https://support.google.com/google-ads/answer/7018712)
- `google-ads-keyword-prioritization-official`: [About ad group and asset group prioritization within a Google Ads account](https://support.google.com/google-ads/answer/2756257)
- `google-ads-dsa-targets-official`: [About targets for Dynamic Search Ads](https://support.google.com/google-ads/answer/7334472)
- `google-ads-negative-keywords-official`: [About negative keywords](https://support.google.com/google-ads/answer/2453972)
- `google-ads-api-shared-sets-official`: [Google Ads API shared sets](https://developers.google.com/google-ads/api/docs/targeting/shared-sets)
- `google-ads-api-deprecations-official`: [Google Ads API deprecations](https://developers.google.com/google-ads/api/docs/deprecations)
- `google-ads-api-release-notes-official`: [Google Ads API release notes](https://developers.google.com/google-ads/api/docs/release-notes)
- `google-ads-api-developer-token-official`: [Developer token and API access levels](https://developers.google.com/google-ads/api/docs/api-policy/developer-token)
- `google-ads-demand-gen-min-budget-official`: [Minimum budget requirement for Demand Gen](https://developers.google.com/ads/blog/posts/2026/02/minimum-budget-requirement-for-demand)
- `google-ads-demand-gen-display-targeting-official`: [Display targeting changes in Demand Gen](https://developers.google.com/ads/blog/posts/2026/11/display-targeting-changes-in-demand-gen)
- `google-ads-call-ads-transition-official`: [Transition from call ads to call assets](https://support.google.com/google-ads/answer/16619010)
- `google-ads-vac-demand-gen-upgrade-official`: [Video Action Campaigns are being upgraded to Demand Gen](https://support.google.com/google-ads/answer/15110871)
- `google-ads-dsa-ai-max-timeline-official`: [Dynamic Search Ads upgrade to AI Max timeline](https://blog.google/products/ads-commerce/dsa-upgrade-to-ai-max-2026/)
- `google-ads-dsa-automigration-2026-06-official`: [Dynamic Search Ads (DSA) automigration, June 2026](https://developers.google.com/ads/blog/posts/2026/06/dynamic-search-ads-dsa-automigration)
- `google-ads-broad-match-dsa-migration-2026-08-official`: [Migrate campaign-level broad match and DSA, August 2026](https://developers.google.com/ads/blog/posts/2026/08/migrate-campaign-level-broad-match-and)

## Current API and platform changes verified 2026-12-01

### API lifecycle and twice-monthly cadence (`v26` / `v26.2`)
- Google Ads API follows a twice-monthly minor release cadence: `v26` (2026-10-14), `v26.1` (2026-10-28), and `v26.2` (2026-11-11) (`CLM-0223`). Google projects an optional `v26.3` for December 2026 and `v27` for January 2027.
- `v21` (sunset 2026-08-05) and `v22` (sunset 2026-10-07) are retired. `v23` is scheduled to sunset in **February 2027** (`cliff` tier; Google publishes the month only, so treat 2027-02-01 as the earliest day); flag any client pinned to `v23` for immediate upgrade. `v24` sunsets in May 2027.
- Developer tokens were sunset on 2026-09-09. Access levels attach to the Google Cloud project that owns the OAuth credentials or service account, and a developer-token header is optional and ignored. A Test-access project calling a production account returns `CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION` on `v25`+ (`ACTION_NOT_PERMITTED` on older versions). Do not treat a developer token as the access credential or its absence as a finding (`CLM-0222`).

### Enhanced Conversions (`G43`), Data Manager API, and Google Tag Gateway (`G44`, `G57`)
- **API `v26` breaking change (`G43`):** `enhanced_conversions_for_leads_enabled` is removed. Audit Enhanced Conversions enablement by querying `customer.conversion_tracking_setting.enablement_setting` and `customer.conversion_tracking_setting.effective_enablement_setting` (`ON`/`OFF`, MCC-aware) per `gaql-notes.md` (`CLM-0007`).
- **2026 legacy API upload restrictions:** Legacy Google Ads API upload paths face 2026 restrictions (Customer Match from 2026-04-01; Offline Conversion Import and Enhanced Conversions for Leads from 2026-06-15; IP and session attributes from February 2026). Direct new and migrated first-party data pipelines to the Data Manager API (`datamanager.googleapis.com`) and verify first-party **Google Tag Gateway** deployment (Cloudflare, Fastly, Akamai, or Cloud Load Balancing) where applicable.

### Performance Max (`G07`, `G-PM5`, `G-PM6`)
- **Channel performance reporting:** Audit PMax channel mix using `segments.ad_network_type` along with `ad_using_product_data` and `ad_using_video` rather than treating PMax as an opaque black box (`CLM-0201`, `gaql-notes.md`).
- **Negative keywords and search insights (`G-PM5`, `G-PM6`):** PMax supports up to 10,000 campaign-level negative keywords plus attached shared negative keyword lists, applied to **Search and Shopping inventory only** (`CLM-0213`). Use `campaign_search_term_insight` to review query themes.
- **Search vs PMax prioritization (`G07`):** Exact match keywords identical to the search term prioritize ahead of PMax, EXCEPT when the Search campaign is budget-limited or Google's AI relevance rules select another eligible candidate (`CLM-0210`). Check budget-limited Search campaigns before blaming PMax for query capture.

### AI Max for Search and imminent Jan/Feb 2027 DSA cutover (`G-AI1`, `G95`)
- **Urgent cutover (`cliff`):** Google's posts conflict on timing (`CLM-0225`). The June 11, 2026 developer post says new Dynamic Search Ads creation is removed in **January 2027** and automatic upgrades begin in **February 2027**; the August 12, 2026 developer post gives a **February 1 to 28, 2027** automigration window and says DSA ad group creation will be removed without giving a separate date. The posts also differ on the upgrade target (Performance Max or AI-powered Search in June, standard Search ad groups with AI Max in August), and the August post (`google-ads-broad-match-dsa-migration-2026-08-official`) schedules a reminder notification for **January 15, 2027**. Treat January 2027 as the earliest creation cutoff, state the conflict when reporting, and flag every active DSA campaign for pre-cutover readiness under `G95`. Automatic upgrades for Automatically Created Assets and campaign-level broad match started September 2026.
- **API `v26` AI Max inspection (`G-AI1`, `G95`):** Inspect `campaign.ai_max_setting.enable_ai_max`, `campaign.text_guidelines`, `segments.search_term_match_source`, and `ai_max_search_term_ad_combination_view` (see `gaql-notes.md`).

### Post-August 17, 2026 Smart Bidding shift (`G37`, `G39`)
- Following Google's August 17, 2026 bidding update, "Limited by budget" Target CPA and Target ROAS campaigns bid strictly to achieve the configured target instead of loosening targets to spend remaining daily budget (`CLM-0103`). Under-spending with a strict target is now expected behavior rather than a delivery bug; review target realism (`G37`) alongside budget headroom (`G39`).
- Document Smart Bidding Exploration eligibility on Shopping and Performance Max campaigns with product feeds (`G86`, `CLM-0102`, `bidding-strategies.md`).

### Demand Gen (`v26.2` + Dec 1 Display default) and Call-Only hard stop (`G54`)
- **Demand Gen Display targeting moves to ad groups (`cliff`):** From the week of **2026-12-01**, campaign-level `target_content_network` defaults to `true` on new Demand Gen campaigns and can no longer be set to `false`; trying returns `OPERATION_NOT_PERMITTED_FOR_CONTEXT` (`CLM-0226`). Display is controlled only by ad group channel controls (`demand_gen_ad_group_settings.channel_controls.selected_channels.display`, or `channel_strategy` `ALL_OWNED_AND_OPERATED_CHANNELS`). Existing opted-out campaigns are backfilled to `true` with ad group adjustments, and Display-only ad groups in those campaigns are set to `PAUSED`. Verify ad group channel controls so unintended Display spend does not leak into video or Discover budgets, and treat newly paused Display-only ad groups as an expected migration effect, not a fault.
- **Demand Gen `v26`/`v26.2` creative and budget controls:** API `v26` defaults Demand Gen video opt-in to `OPTED_IN`, and `v26.2` adds `OVERLAY_TEXT_ON_VIDEOS`. Minimum daily budget enforcement (`BUDGET_BELOW_DAILY_MINIMUM`, 5 USD or local equivalent since 2026-04-01) applies across active API versions (`v23` through `v26.2`; `v21` and `v22` are sunset). Existing campaigns already below the floor continue serving; this is an API enforcement floor, not a budget recommendation (`CLM-0226`).
- **Call-only ads (`CALL_AD`) February 2027 hard stop (`G54`, `cliff`):** Creation options were removed in February 2026 (API `v23` removed call ad support on 2026-01-28), and all existing `CALL_AD` creatives **stop receiving impressions in February 2027** (`CLM-0227`). Under `G54`, flag every active `CALL_AD` as an urgent migration risk to Responsive Search Ads with Call Assets.
- **Smart Campaigns and manual language criteria:** From 2026-09-23, the API no longer creates Smart Campaigns. Existing Smart Campaigns can continue serving and can still be updated or reported. `SmartCampaignSettingService.GeneratePMaxDraftCampaign` (`v25.2`, 2026-09-23) generates a paused, incomplete PMax draft with `validate_only` support (`CLM-0223`). From September 2026 (Google's deprecations page gives the month only; last-updated metadata 2026-09-30 is not a confirmed effective day, so cite September 2026), manual `CampaignCriterion.language` no longer applies to Search, AI Max for Search, or the Google Search portion of Performance Max, while it can still apply to other channels (`CLM-0215`).
- **Video Action Campaigns (`G-DG2`):** Automatically upgraded to Demand Gen by April 2026; original campaigns remain removed/paused with historical reporting, and upgraded campaigns do not count original spend (`CLM-0224`).
- **EU political advertising enforcement:** Since 2026-04-01, `contains_eu_political_advertising` is enforced in the API (streamlined in `v26`); see `compliance.md` and `compliance-requirements.md`.

## Keyword evidence

Before evaluating G03, G14, G15, G17, G18, G20 through G25, G-KW1, G-KW2,
G-WS1, or G97, build the separate positive and negative inventories in
`gaql-notes.md`. Count and recommend on positive keywords only. Apply the scoped,
match-type-aware conflict rules and plausibility guards before reporting a
self-blocking or zero-impression finding.

## Control registry

Disposition legend:
- `tier1-scored`: active scored health control in `scoring-profiles.json`; evaluate from current account evidence, otherwise return `unknown` or `not_applicable`.
- `conditional`: conditional evidence control; establish applicability and evaluate from current account evidence, otherwise return `unknown` or `not_applicable`.
- `discovery`: unscored source-refresh discovery watchlist; verify current official availability, account eligibility, and governance need (non-adoption is never a failure).

| ID | Audit intent | Runtime disposition |
|---|---|---|
| G42 | Conversion actions defined | `tier1-scored` |
| G43 | Enhanced conversions applicability and status via enablement settings | `tier1-scored`: query `customer.conversion_tracking_setting.enablement_setting` and `customer.conversion_tracking_setting.effective_enablement_setting` per `gaql-notes.md`. |
| G44 | Server-side tracking, Data Manager API, and Google Tag Gateway | `conditional` |
| G45 | Consent signals and regional requirements | `tier1-scored` |
| G46 | Conversion window appropriate | `conditional` |
| G47 | Micro vs macro separation | `conditional` |
| G48 | Attribution model | `conditional` |
| G49 | Conversion value assignment and value rules | `conditional` |
| G-CT1 | No duplicate counting | `tier1-scored` |
| G-CT2 | GA4 linked and flowing | `conditional` |
| G-CT3 | Google Tag firing | `conditional` |
| G13 | Search term audit recency | `conditional` |
| G14 | Negative-keyword governance | `tier1-scored`: inventory negatives by scope separately from positives and report self-blocking only when an in-scope negative matches a positive's text under the negative's match type, per `gaql-notes.md`. |
| G15 | Account-level negatives applied | `conditional` |
| G16 | Material irrelevant search-term spend | `tier1-scored` |
| G17 | Broad-match control | `conditional` |
| G18 | Close variant pollution | `conditional` |
| G19 | Search term visibility | `conditional` |
| G-WS1 | Zero-conversion keyword investigation | `conditional` |
| G01 | Campaign naming convention | `conditional` |
| G02 | Ad group naming convention | `conditional` |
| G03 | Ad-group theme coherence | `conditional` |
| G04 | Campaign fragmentation | `conditional` |
| G05 | Brand vs Non-Brand separation | `conditional` |
| G06 | Performance Max applicability | `conditional` |
| G07 | Search + PMax overlap and channel prioritization | `conditional`: use PMax channel reporting (`segments.ad_network_type`), search-term insights, and exact-match vs budget-limited-Search prioritization rules. |
| G08 | Budget allocation matches priority | `conditional` |
| G09 | Budget pacing | `conditional` |
| G10 | Ad schedule configured | `conditional` |
| G11 | Geographic targeting accuracy | `conditional` |
| G12 | Network settings | `conditional` |
| G20 | Average Quality Score | `conditional` |
| G21 | Critical QS keywords | `conditional` |
| G22 | Expected CTR component | `conditional` |
| G23 | Ad relevance component | `conditional` |
| G24 | Landing page experience | `conditional` |
| G25 | Top keyword QS | `conditional` |
| G-KW1 | Zero-impression keywords | `tier1-scored`: evaluate only the positive inventory joined to impression evidence for the same window and status scope; negatives never enter the count, per `gaql-notes.md`. |
| G-KW2 | Keyword-to-ad relevance | `conditional` |
| G26 | RSA per ad group | `conditional` |
| G27 | RSA headline count | `conditional` |
| G28 | RSA description count | `conditional` |
| G29 | RSA Ad Strength | `conditional` |
| G30 | RSA pinning strategy | `conditional` |
| G31 | PMax asset coverage | `conditional` |
| G32 | PMax video assets present | `conditional` |
| G33 | PMax asset group count | `conditional` |
| G34 | PMax final URL expansion | `conditional` |
| G35 | Ad copy relevance to keywords | `conditional` |
| G-AD1 | Ad freshness | `conditional` |
| G-AD2 | CTR context | `conditional` |
| G50 | Sitelink extensions | `conditional` |
| G51 | Callout extensions | `conditional` |
| G52 | Structured snippets | `conditional` |
| G53 | Image extensions | `conditional` |
| G54 | Call extensions and legacy call-only ad migration | `tier1-scored`: inspect both RSA call assets and any remaining legacy `CALL_AD` creatives approaching impression shutoff. |
| G55 | Lead form extensions | `conditional` |
| G56 | Audience segments applied | `conditional` |
| G57 | Customer Match lists | `conditional` |
| G58 | Placement exclusions | `conditional` |
| G59 | Landing page mobile speed | `conditional` |
| G60 | Landing page relevance | `conditional` |
| G61 | Landing page schema markup | `conditional` |
| G-PM1 | Audience signals configured | `conditional` |
| G-PM2 | PMax Ad Strength | `conditional` |
| G-PM3 | Brand incrementality review | `conditional` |
| G-PM4 | Search themes | `conditional` |
| G-PM5 | Negative keywords | `conditional`: verify campaign-level negatives and attached shared negative lists (Search and Shopping inventory only) per `gaql-notes.md`. |
| G-PM6 | PMax negative-keyword applicability | `conditional`: confirm negative keyword scope covers Search and Shopping inventory only without assuming Display or YouTube exclusion. |
| G-AI1 | AI Max for Search evaluation | `discovery`: verify `campaign.ai_max_setting.enable_ai_max`, `campaign.text_guidelines`, match-source reporting, and governance need. |
| G-DG1 | Demand Gen image assets and channel controls | `conditional`: evaluate image, video opt-in, text-overlay, and Display-network channel settings from current account evidence. |
| G-DG2 | Video Action Campaign upgrade reporting continuity | `conditional` |
| G-DG3 | Demand Gen frequency capping loss | `conditional` |
| G-CTV1 | CTV Floodlight tracking limitation | `conditional` |
| G36 | Smart bidding strategy active | `conditional` |
| G37 | Target CPA/ROAS reasonableness | `tier1-scored`: evaluate strict target bidding behavior on budget-limited campaigns alongside owner-defined economics. |
| G38 | Learning phase status | `conditional` |
| G39 | Budget constrained campaigns | `tier1-scored`: distinguish strict-target under-delivery from true budget exhaustion using current account evidence. |
| G40 | Manual CPC justification | `conditional` |
| G41 | Portfolio bid strategies | `conditional` |
| G81 | Ask Advisor governance | `discovery` |
| G82 | Business Agent for Leads eligibility | `discovery` |
| G83 | Direct Offers expansion | `discovery` |
| G84 | AI Mode ad-format readiness | `discovery` |
| G85 | Journey-aware bidding | `discovery` |
| G86 | Smart Bidding Exploration on PMax + Shopping | `discovery` |
| G87 | Campaign total budgets | `discovery` |
| G88 | Demand-led pacing | `discovery` |
| G89 | Meridian measurement applicability | `discovery` |
| G90 | Qualified Future Conversions | `discovery` |
| G91 | Attributed Branded Searches | `discovery` |
| G92 | Asset Studio Gemini Omni readiness | `discovery` |
| G93 | Demand Gen feature stack | `discovery` |
| G94 | Ads Advisor safety features | `discovery` |
| G95 | DSA migration-readiness evidence | `discovery`: verify active DSA inventory ahead of new-DSA retirement and automatic upgrade (the upgrade target conflicts, see `CLM-0225`), checking `campaign.text_guidelines` and `ai_max_search_term_ad_combination_view` readiness. |
| G96 | Same-campaign Search plus DSA overlap | `conditional`: establish applicability from current account evidence (an enabled Dynamic Search Ads ad group and enabled keyword-targeted ad groups in the same campaign, the dynamic ad target scope such as all webpages versus supplied URLs, and the search terms each ad group served), then evaluate whether the DSA ad group is serving terms the campaign's keywords also cover and whether the owner intends that routing; verify the current official keyword-versus-DSA selection rule (`google-ads-dsa-ad-rank-official`, `google-ads-keyword-prioritization-official`) at run time and do not describe the overlap as auction self-competition or Ad Rank dilution unless current evidence supports it. |
| G97 | Cross-campaign keyword duplication | `conditional`: establish applicability from current account evidence (identical keyword text and match type enabled in more than one campaign of the same account, including shared-budget, near-dormant, and geo-split campaigns), then evaluate which campaign actually triggers from search-term and impression evidence and whether the duplication is intentional; verify the current official in-account keyword prioritization rule (`google-ads-keyword-prioritization-official`) at run time and do not report duplication as self-bidding or inflated cost unless current evidence supports it. |

## Recommendation boundary

A recommendation must identify the observed evidence, account-specific baseline or owner threshold, expected mechanism, confidence, reversible next step, measurement window, and rollback condition. Do not infer a recommendation from the control name alone.
