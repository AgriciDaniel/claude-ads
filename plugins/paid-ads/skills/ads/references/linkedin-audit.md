# LinkedIn Ads audit control catalog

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

- `linkedin-marketing-api-official`: [LinkedIn Marketing Developer Platform](https://learn.microsoft.com/en-us/linkedin/marketing/overview)
- `linkedin-conversion-tracking-official`: [LinkedIn conversion tracking](https://learn.microsoft.com/en-us/linkedin/marketing/integrations/ads-reporting/conversion-tracking)
- `linkedin-conversions-api-official`: [LinkedIn Conversions API use cases](https://learn.microsoft.com/en-us/linkedin/marketing/conversions/conversions-usecase)
- `linkedin-marketing-api-changes-official`: [Recent LinkedIn Marketing API changes](https://learn.microsoft.com/en-us/linkedin/marketing/integrations/recent-changes)

## API version status verified 2026-12-01

LinkedIn Marketing API version `202611` is the latest release (`CLM-0217`).
Versions `202510` (sunset 2026-10-15) and `202511` (sunset 2026-11-16) are
**retired**. Version `202601` is scheduled to sunset on **2027-01-15** (`cliff`
tier). Flag any client pinned to `202510` or `202511` as broken/retired, and
flag any client pinned to `202601` for imminent migration before 2027-01-15. Do
not report `202601` as already removed before the effective date.

LinkedIn also states that legacy Geo targeting support ended on 2026-08-31:
creating a campaign with legacy geo fails with a `400` error
(`INVALID_VALUE_FOR_FIELD`), and the replacement is the Bing geo scheme in
LinkedIn's migration guide. Check existing campaigns and integrations for legacy
geo before reporting a targeting finding.

From **2026-12-15** (`cliff`, `CLM-0217`), on every API version:

- creating publisher lists (`/adPublisherRestrictions`) on version `202610` or
  earlier returns `400` `SURFACE_AWARE_API_VERSION_REQUIRED`; use `202611` or
  later;
- updating a legacy publisher list (`surface` is `BOTH` or absent) returns `400`
  `LEGACY_PUBLISHER_LIST_UPDATE_NOT_ALLOWED`, and campaigns accept only lists
  whose `surface` matches their placement type;
- EU-targeted campaigns created without a `politicalIntent` declaration are
  rejected with `400`.

Before 2026-12-15, report these as imminent changes rather than active errors.

## Control registry

Disposition legend:
- `tier1-scored`: active scored health control in `scoring-profiles.json`; evaluate from current account evidence, otherwise return `unknown` or `not_applicable` (none active on Tier-2 LinkedIn).
- `conditional`: conditional evidence control; establish applicability and evaluate from current account evidence, otherwise return `unknown` or `not_applicable`.
- `discovery`: unscored source-refresh discovery watchlist; verify current official availability, account eligibility, and governance need (non-adoption is never a failure).

| ID | Audit intent | Runtime disposition |
|---|---|---|
| L01 | Insight Tag installed | `conditional` |
| L02 | Conversions API applicability and status | `conditional` |
| L03 | Job title targeting precision | `conditional` |
| L04 | Company size filtering | `conditional` |
| L05 | Seniority level targeting | `conditional` |
| L06 | Matched Audiences | `conditional` |
| L07 | ABM company-list applicability | `conditional` |
| L08 | Audience expansion setting | `conditional` |
| L09 | Predictive audiences | `conditional` |
| L10 | Thought Leader Ads applicability | `conditional` |
| L11 | Ad format diversity | `conditional` |
| L12 | Video ads present | `conditional` |
| L13 | Creative refresh cadence | `conditional` |
| L14 | Lead Gen Form friction | `conditional` |
| L15 | Lead Gen Form CRM integration | `conditional` |
| L16 | Bid strategy appropriate | `conditional` |
| L17 | Budget sufficiency | `conditional` |
| L18 | Ad Set objective alignment | `conditional` |
| L19 | A/B testing active | `conditional` |
| L20 | Frequency monitoring | `conditional` |
| L21 | CTR benchmark | `conditional` |
| L22 | CPC benchmark | `conditional` |
| L23 | Lead quality tracking | `conditional` |
| L24 | Conversion tracking attribution | `conditional` |
| L25 | Demographics report review | `conditional` |
| L-CRM1 | CRM integration for revenue attribution | `conditional` |
| L-EU1 | EU Sponsored Messaging compliance | `conditional` |
| L28 | Off-Platform Event Ads | `discovery` |
| L29 | Campaign Manager terminology rename trap | `discovery` |
| L30 | Accelerate auto-campaign creation | `discovery` |
| L31 | AI Ad Variants | `discovery` |
| L32 | Career Journey targeting | `discovery` |
| L33 | Reserved Ads | `discovery` |
| L34 | First Impression Ads | `discovery` |
| L35 | BrandLink expansion | `discovery` |
| L36 | Wire | `discovery` |
| L37 | Thought Leader Event Ads | `discovery` |
| L38 | CTV expansion | `discovery` |
| L39 | Company Attribution in Revenue Attribution Report | `discovery` |
| L40 | MRC accreditation for video metrics | `discovery` |
| L41 | Company Intelligence API | `discovery` |
| L42 | Flexible Ad Creation availability | `discovery` |
| L43 | SMB Auto-targeting + Draft with AI | `discovery` |
| L44 | Real-time CRM data in Campaign Manager | `discovery` |
| L45 | Ads Agency Certification | `discovery` |
| L46 | Organic-signal relevance | `discovery` |

## Recommendation boundary

A recommendation must identify the observed evidence, account-specific baseline or owner threshold, expected mechanism, confidence, reversible next step, measurement window, and rollback condition. Do not infer a recommendation from the control name alone.
