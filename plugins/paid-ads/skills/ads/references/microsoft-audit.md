# Microsoft Advertising audit control catalog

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

- `microsoft-advertising-api-official`: [Microsoft Advertising API overview](https://learn.microsoft.com/en-us/advertising/guides/?view=bingads-13)
- `microsoft-uet-official`: [Microsoft Advertising Universal Event Tracking guide](https://learn.microsoft.com/en-us/advertising/guides/universal-event-tracking?view=bingads-13)
- `microsoft-conversions-api-official`: [Microsoft Conversions API guide](https://learn.microsoft.com/en-us/advertising/guides/uet-conversion-api-integration?view=bingads-13)
- `microsoft-google-import-official`: [Microsoft Google Ads import mapping](https://learn.microsoft.com/en-us/advertising/msa-help/hlp_ba_conc_importwhatinfo)
- `microsoft-ads-soap-rest-migration-official`: [Microsoft Advertising SOAP-to-REST migration](https://learn.microsoft.com/en-us/advertising/guides/migrate-to-rest?view=bingads-13)

## API transport and consent status verified 2026-12-01

- **SOAP deprecation (`cliff`, `CLM-0011`):** Microsoft states that existing
  SOAP integrations remain supported, including feature and enhancement access,
  through 2027-01-31. SOAP is scheduled for full deprecation on **2027-01-31**.
  Recommend migration planning and current SDK checks, but do not report SOAP as
  unsupported or REST-only before the deadline.
- **REST `Api-Revision` header:** REST API integrations should declare and track
  the `Api-Revision` header explicitly so contract changes remain auditable.
- **Consent signals (`MS-CM1`):** The Conversions API documents an optional
  event-level `adStorageConsent` field (`G` granted, `D` denied). Events default
  to granted, and `D` events are not used for advertising, attribution, or
  retargeting (`CLM-0011`, page updated 2026-10-29). For CAPI senders, verify
  that CMP consent maps to `adStorageConsent` on every event. The cited UET guide
  does not document UET Consent Mode or `ad_storage`; verify any UET Consent
  Mode setup for EEA, UK, and Switzerland traffic against Microsoft's current
  help page before scoring it.

## Control registry

Disposition legend:
- `tier1-scored`: active scored health control in `scoring-profiles.json`; evaluate from current account evidence, otherwise return `unknown` or `not_applicable` (none active on Tier-2 Microsoft).
- `conditional`: conditional evidence control; establish applicability and evaluate from current account evidence, otherwise return `unknown` or `not_applicable`.
- `discovery`: unscored source-refresh discovery watchlist; verify current official availability, account eligibility, and governance need (non-adoption is never a failure).

| ID | Audit intent | Runtime disposition |
|---|---|---|
| MS01 | UET tag installed | `conditional` |
| MS02 | Enhanced conversions | `conditional` |
| MS03 | Google Ads import validation | `conditional` |
| MS04 | Brand syndication control | `conditional` |
| MS05 | Audience Network settings | `conditional` |
| MS06 | Bid strategy alignment | `conditional` |
| MS07 | New-customer optimization applicability | `conditional` |
| MS08 | Campaign structure | `conditional` |
| MS09 | Budget allocation | `conditional` |
| MS10 | LinkedIn profile targeting applicability | `conditional` |
| MS11 | RSA asset count | `conditional` |
| MS12 | Multimedia Ads | `conditional` |
| MS13 | Ad copy uniqueness | `conditional` |
| MS19 | Action Extension | `conditional` |
| MS20 | Filter Link Extension | `conditional` |
| MS14 | Copilot and new-placement applicability | `conditional` |
| MS15 | Conversion goals | `conditional` |
| MS16 | Cross-platform CPC context | `conditional` |
| MS17 | Conversion rate comparison | `conditional` |
| MS18 | Impression share | `conditional` |
| MS-SI1 | Scheduled import status | `conditional` |
| MS-CM1 | Consent Mode compliance | `conditional` |
| MS-CT1 | CTV ad inventory coverage | `conditional` |
| MS-VD1 | Video ad inventory utilization | `conditional` |
| MS25 | AI Max for Search applicability | `discovery` |
| MS26 | Offer Highlights in Copilot | `discovery` |
| MS27 | Audience Generation | `discovery` |
| MS28 | PMax Final URL reporting | `discovery` |
| MS29 | Clarity AI Visibility | `discovery` |
| MS30 | Brand Agents on commerce platforms | `discovery` |
| MS31 | UCP in Merchant Center | `discovery` |
| MS32 | Copilot Checkout | `discovery` |
| MS33 | Rewarded Portals | `discovery` |
| MS34 | Import Center | `discovery` |
| MS35 | Automated bidding + custom columns | `discovery` |
| MS36 | Performance Shift Root Cause Analysis | `discovery` |
| MS37 | Conversion Tracking Diagnostics | `discovery` |
| MS38 | Data-Driven Attribution adoption | `discovery` |
| MS39 | Conversion API | `discovery` |
| MS40 | Ad Studio Brand Kit | `discovery` |
| MS41 | API transport migration evidence | `discovery` |

## Recommendation boundary

A recommendation must identify the observed evidence, account-specific baseline or owner threshold, expected mechanism, confidence, reversible next step, measurement window, and rollback condition. Do not infer a recommendation from the control name alone.
