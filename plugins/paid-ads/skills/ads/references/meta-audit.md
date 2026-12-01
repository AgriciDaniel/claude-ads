# Meta Ads audit control catalog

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

The October 7, 2026 baseline refresh verified the exact public Conversions API,
Insights, and campaign Insights reference pages (`CLM-0008` and `CLM-0202`),
and the subsequent `2026-11-27` refresh verified Graph API and Marketing API
`v27.0` lifecycle and active cross-version enforcements (`CLM-0221`). Daily
Insights rows require `time_increment=1`; the native scalar projection excludes
action arrays. Documentation and fixtures do not establish an authenticated
account request, consent state, matching quality, deduplication health, or
account health.

The general Marketing API overview and Reels source remain unverified
for current claims. Meta engineering architecture sources were checked
separately and do not prove measurement or creative requirements.

The registered sources below cover only the measurement, API, and import foundations stated in the claim ledger. They do not support every named product or control in this catalog. Until a narrower current claim exists, treat those names as routing labels and gather fresh official or in-account evidence.

## Official evidence

- `meta-marketing-api-official`: [Meta Marketing APIs documentation](https://developers.facebook.com/docs/marketing-apis/)
- `meta-conversions-api-official`: [Meta Conversions API overview](https://developers.facebook.com/documentation/ads-commerce/conversions-api)
- `meta-capi-deduplication-official`: [Handling duplicate Pixel and Conversions API events](https://developers.facebook.com/docs/marketing-api/conversions-api/deduplicate-pixel-and-server-events)
- `meta-graph-api-versions-official`: [Graph API and Marketing API versions](https://developers.facebook.com/docs/graph-api/changelog/versions)
- `meta-marketing-api-changelog-official`: [Marketing API changelog](https://developers.facebook.com/docs/marketing-api/marketing-api-changelog)
- `meta-graph-api-v26-changelog-official`: [v26.0 changelog](https://developers.facebook.com/docs/graph-api/changelog/version26.0)
- `meta-v26-launch-blog-official`: [Introducing Graph API v26.0 and Marketing API v26.0](https://developers.facebook.com/blog/post/2026/07/29/introducing-graph-api-v26-and-marketing-api-v26/)

- `meta-insights-reporting-official`: [Meta Insights reporting](https://developers.facebook.com/documentation/ads-commerce/marketing-api/insights)
- `meta-campaign-insights-reference-official`: [Meta campaign Insights reference](https://developers.facebook.com/documentation/ads-commerce/marketing-api/reference/ad-campaign-group/insights)

## API version status verified 2026-12-01

Meta released Graph API and Marketing API `v27.0` on 2026-11-04, following
`v26.0` on 2026-07-29 (`CLM-0221`). Key `v27.0` additions include Sales mobile
device expansion, Product Showcase opt-out, `items_batch`, and `is_ai_generated`
disclosure signaling.

Marketing API `v24.0` has expired, but Meta's pages disagree on the date: the
Marketing API changelog lists 2026-11-10 and the versions page lists 2026-10-06
(the versions page Graph API table also stops at `v26.0`). Either way, do not
treat a pinned `v24.0` integration as supported (`CLM-0221`).

**Upcoming cliff (`CLM-0231`):** the Marketing API changelog lists `v25.0` as
available until **2027-02-23** (the versions page still shows TBD). Flag any
integration pinned to `v25.0` for migration to `v26.0` or `v27.0` before that
date, and report it as upcoming, not expired. The cross-version changes effective 2026-10-27
(Messenger Stories placement value, web-only destinations on Website and App
campaigns, and poll-ad creation restrictions) are now **active** across all
remaining Marketing API versions. Verify the pinned API version before
interpreting an integration error or deprecation finding.

From `v26.0` onward, creating Housing, Employment, or Financial Products and
Services (special category) ad sets with relaxable targeting in a non-broad
setup requires `targeting_automation.advantage_audience` to be set explicitly to
`1` or `0`; omission is rejected. Meta's launch post limits this to ad set
creation, not to updates of existing ad sets, and earlier versions follow only
after `v25.0` is deprecated, so do not report a missing flag on an existing ad
set as a failure. The Pixel redundancy and deduplication wording (matching
`event_id` and `event_name`) is on the deduplication page, not the Conversions
API overview (`CLM-0008`).

## Cold-start intake rules

When auditing a new, relaunched, or low-history Meta ad account that lacks
lag-mature conversion data (for example, pre-launch accounts or accounts with
insufficient conversion volume to evaluate fatigue, frequency decay, or
historical learning resets):

1. **Collect mandatory cold-start intake before evaluating controls:**
   - Business model, product/offer economics (AOV, gross margin, LTV, and
     owner-approved target CPA or ROAS ceiling).
   - Daily and monthly budget ceilings and whether spend can realistically
     sustain initial optimization learning without splitting across too many ad
     sets.
   - Measurement readiness: verified domain, Meta Pixel + Conversions API
     redundancy, `event_id`/`event_name` deduplication, and test-event receipt
     in Events Manager.
   - Creative inventory readiness: count of materially distinct concepts, hooks,
     and aspect ratios (Feed, Stories, Reels) rather than minor color crops.
   - Destination readiness: landing page load speed, mobile checkout/lead-form
     friction, policy compliance, and special-ad-category applicability.
2. **Scope historical controls cleanly:** Mark history-dependent controls
   (`M14` learning resets, `M28` creative fatigue, `M-CR1` creative freshness,
   `M-CR2`/`M-CR3` prospecting/retargeting frequency decay, `M-CR4` CTR
   benchmark, `M20` custom audience freshness, `M58` historical baseline
   comparability) as `not_applicable` or `unknown` with an explicit cold-start
   rationale. Never penalize a cold-start account for missing historical metrics.
3. **Prioritize launch-readiness blockers:** Focus initial findings on signal
   integrity (`M01`-`M05`, `M07`), objective/event alignment (`M18`), special-category
   compliance (`v26.0`+ `advantage_audience` creation rule), and creative/landing
   readiness (`M25`-`M27`).

## Control registry

Disposition legend:
- `tier1-scored`: active scored health control in `scoring-profiles.json`; evaluate from current account evidence, otherwise return `unknown` or `not_applicable`.
- `conditional`: conditional evidence control; establish applicability and evaluate from current account evidence, otherwise return `unknown` or `not_applicable`.
- `discovery`: unscored source-refresh discovery watchlist; verify current official availability, account eligibility, and governance need (non-adoption is never a failure).

| ID | Audit intent | Runtime disposition |
|---|---|---|
| M01 | Meta Pixel installed | `tier1-scored` |
| M02 | Conversions API applicability and status | `tier1-scored` |
| M03 | Event deduplication | `tier1-scored` |
| M04 | Event Match Quality diagnostics | `tier1-scored` |
| M05 | Domain verification | `tier1-scored` |
| M06 | Aggregated measurement applicability | `conditional` |
| M07 | Standard events vs custom | `conditional` |
| M08 | CAPI Gateway | `conditional` |
| M09 | iOS attribution window | `conditional` |
| M10 | Data freshness | `conditional` |
| M25 | Creative format diversity | `conditional` |
| M26 | Creative concept coverage | `conditional` |
| M27 | Video aspect ratios | `conditional` |
| M28 | Creative fatigue detection | `conditional` |
| M29 | Hook rate | `conditional` |
| M30 | Social proof utilization | `conditional` |
| M31 | UGC / social-native content | `conditional` |
| M32 | Advantage+ Creative | `conditional` |
| M-CR1 | Creative freshness | `conditional` |
| M-CR2 | Frequency: Prospecting | `conditional` |
| M-CR3 | Frequency: Retargeting | `conditional` |
| M-CR4 | CTR benchmark | `conditional` |
| M11 | Campaign fragmentation | `conditional` |
| M12 | Campaign- versus ad-set-budget control | `conditional` |
| M13 | Learning phase status | `tier1-scored` |
| M14 | Learning phase resets | `conditional` |
| M15 | Advantage+ Sales campaign | `conditional` |
| M16 | Ad set consolidation | `conditional` |
| M17 | Budget distribution | `conditional` |
| M18 | Campaign objective alignment | `conditional` |
| M33 | Advantage+ Placements | `conditional` |
| M34 | Placement performance review | `conditional` |
| M35 | Attribution setting | `tier1-scored` |
| M36 | Bid strategy appropriateness | `conditional` |
| M37 | Frequency cap monitoring | `conditional` |
| M38 | Breakdown reporting | `conditional` |
| M39 | UTM parameters | `conditional` |
| M40 | A/B testing active | `conditional` |
| M-ST1 | Budget adequacy | `conditional` |
| M-ST2 | Budget utilization | `conditional` |
| M19 | Audience overlap | `conditional` |
| M20 | Custom Audience freshness | `conditional` |
| M21 | Lookalike source quality | `conditional` |
| M22 | Advantage+ Audience testing | `conditional` |
| M23 | Exclusion audiences | `conditional` |
| M24 | First-party data utilization | `conditional` |
| M-AN1 | Andromeda creative diversity | `discovery` |
| M-AT1 | Attribution window post | `conditional` |
| M-IA1 | Incremental Attribution testing | `discovery` |
| M-TH1 | Threads placement evaluation | `discovery` |
| M51 | Meta Ads MCP server inventory | `discovery` |
| M52 | MCP paused-by-default enforcement | `discovery` |
| M53 | MCP write-action governance | `discovery` |
| M54 | Click-through metric-definition evidence | `discovery` |
| M55 | Engage-through attribution column | `discovery` |
| M56 | Engaged-view threshold | `discovery` |
| M57 | Default attribution windows | `discovery` |
| M58 | Historical baseline comparability | `discovery` |
| M59 | View-through integration | `discovery` |
| M60 | GEM claim provenance | `discovery` |
| M61 | Lattice claim provenance | `discovery` |
| M62 | Andromeda claim provenance | `discovery` |
| M63 | ARM readiness | `discovery` |
| M64 | Incremental Attribution as reporting view | `discovery` |
| M65 | Ad-level placement control | `discovery` |
| M66 | AI-generated Instant Forms | `discovery` |
| M67 | Purchase audience retention governance | `discovery` |
| M68 | Pixel auto-include detailed info governance | `discovery` |
| M69 | Advantage+ Creative Image Generation Categories | `discovery` |
| M70 | Automotive market-code migration evidence | `discovery` |
| M71 | Digital Services Tax pass-through | `discovery` |
| M72 | CAPI one-click setup + EMQ | `discovery` |

## Recommendation boundary

A recommendation must identify the observed evidence, account-specific baseline or owner threshold, expected mechanism, confidence, reversible next step, measurement window, and rollback condition. Do not infer a recommendation from the control name alone.
