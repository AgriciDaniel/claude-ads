# TikTok Ads audit control catalog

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

On October 7, 2026, the exact public v1.3 BASIC reporting, dimension, and
metric pages were verified for the selected `AUCTION` / `AUCTION_AD` native
projection. CLM-0204 covers its listed daily identifiers, names, spend, and
`conversion` fields. The conversion metric counts the selected optimization
event; it is not interchangeable with other conversion definitions.
Documentation and fixtures do not establish an authenticated report request.
No v1.3 removal date was verified. Pixel and Events API measurement guidance
was reverified separately; use identical event and event_id values when
deduplicating copies of the same event.

The registered sources below cover only the measurement, API, and import foundations stated in the claim ledger. They do not support every named product or control in this catalog. Until a narrower current claim exists, treat those names as routing labels and gather fresh official or in-account evidence.

## Official evidence

- `tiktok-business-api-official`: [TikTok API for Business](https://business-api.tiktok.com/portal)
- `tiktok-smart-plus-api-official`: [TikTok API for Business Create a campaign (v1.3) with Legacy Manual Flow banner](https://business-api.tiktok.com/portal/docs/create-a-campaign/v1.3)
- `tiktok-events-api-official`: [TikTok Events API](https://ads.tiktok.com/resources/help/article/events-api)
- `tiktok-pixel-official`: [TikTok Pixel](https://ads.tiktok.com/resources/help/article/tiktok-pixel)
- `tiktok-integrated-reporting-official`: [TikTok API for Business v1.3 basic reporting documentation](https://business-api.tiktok.com/portal/docs/basic-reports/v1.3)
- `tiktok-basic-report-dimensions-v13-official`: [TikTok v1.3 basic-report supported dimensions](https://business-api.tiktok.com/portal/docs/basic-reports-supported-dimensions/v1.3)
- `tiktok-basic-report-metrics-v13-official`: [TikTok v1.3 basic-report supported metrics](https://business-api.tiktok.com/portal/docs/basic-reports-supported-metrics/v1.3)

## API migration cliff verified 2026-12-12

- **2027-01-01 Legacy Manual Flow cutoff (`cliff`, `CLM-0230`):** A banner on
  TikTok API for Business schedules a **2027-01-01** Legacy Manual Flow cutoff
  for creating or copying **non-Search** campaigns, and creating ad groups or
  ads under them, through `/campaign/create/`, `/campaign/copy/task/create/`,
  `/adgroup/create/`, `/ad/create/`, and `/ad/aco/create/` for the **Sales, App
  Promotion, and Lead Generation** objectives, directing integrations to the
  **Upgraded Smart+ APIs**. The banner does not mention **GMV Max**; verify
  TikTok Shop routing separately before advising on it.
- Flag any API automation or campaign-creation workflow still calling those
  Legacy Manual Flow endpoints for non-Search Sales, App Promotion, or Lead
  Generation campaigns ahead of 2027-01-01. Active `v1.3` BASIC reporting
  (`CLM-0204`) remains separate and supports `ad_id_v2` across Manual Ads,
  Smart+, and Upgraded Smart+ campaigns.

## Control registry

Disposition legend:
- `tier1-scored`: active scored health control in `scoring-profiles.json`; evaluate from current account evidence, otherwise return `unknown` or `not_applicable` (none active on Tier-2 TikTok).
- `conditional`: conditional evidence control; establish applicability and evaluate from current account evidence, otherwise return `unknown` or `not_applicable`.
- `discovery`: unscored source-refresh discovery watchlist; verify current official availability, account eligibility, and governance need (non-adoption is never a failure).

| ID | Audit intent | Runtime disposition |
|---|---|---|
| T05 | Creative test capacity | `conditional` |
| T06 | Vertical video format | `conditional` |
| T07 | Native-looking content | `conditional` |
| T08 | Hook strategy | `conditional` |
| T09 | Creative fatigue | `conditional` |
| T10 | Spark Ads applicability | `conditional` |
| T20 | TikTok Shop integration | `conditional` |
| T21 | Video Shopping Ads | `conditional` |
| T22 | Caption SEO | `conditional` |
| T23 | Sound/music usage | `conditional` |
| T24 | CTA button | `conditional` |
| T25 | Safe zone compliance | `conditional` |
| T01 | TikTok Pixel installed | `conditional` |
| T02 | Events API + ttclid | `conditional` |
| T11 | Bid strategy | `conditional` |
| T12 | Budget sufficiency | `conditional` |
| T13 | Learning evidence | `conditional` |
| T03 | Campaign structure | `conditional` |
| T04 | Smart+ applicability | `conditional` |
| T14 | Search Ads applicability | `conditional` |
| T15 | Placement selection | `conditional` |
| T16 | Dayparting | `conditional` |
| T17 | CTR benchmark | `conditional` |
| T18 | CPA target | `conditional` |
| T19 | Video completion rate | `conditional` |
| T-SR1 | Search Ads alongside In-Feed | `conditional` |
| T-GM1 | GMV Max for Shop campaigns | `conditional` |
| T-EA1 | Events API Gateway setup | `conditional` |
| T29 | TikTok Ads MCP Server | `discovery` |
| T30 | TikTok Ads Skills | `discovery` |
| T31 | Smart+ One Buying Experience module control | `discovery` |
| T32 | Smart+ Music Autofix | `discovery` |
| T33 | Smart+ creative reporting + multi-URL | `discovery` |
| T34 | Smart+ for app objectives | `discovery` |
| T35 | TopReach + Creative Sequencing | `discovery` |
| T36 | Branded Buzz | `discovery` |
| T37 | Search Hubs | `discovery` |
| T38 | Symphony AI creative stack | `discovery` |
| T39 | TikTok GO booking integration | `discovery` |
| T40 | Mini Series & Mini Games | `discovery` |
| T41 | Collage Carousel availability | `discovery` |
| T42 | One Asset Manager | `discovery` |
| T43 | View+ for Pulse Core Max | `discovery` |
| T44 | TikTok Market Scope | `discovery` |
| T45 | TikTok Real + UK Ad-Free Subscription | `discovery` |
| T46 | GMV Max market expansion | `discovery` |

## Recommendation boundary

A recommendation must identify the observed evidence, account-specific baseline or owner threshold, expected mechanism, confidence, reversible next step, measurement window, and rollback condition. Do not infer a recommendation from the control name alone.
