# Conversion Tracking and Measurement

**Verified:** 2026-12-01
**Refresh tier:** api_policy (90d)
**Refresh due:** 2027-02-25 for platform documentation
**Evidence status:** architecture and audit questions; implementation is account-specific

Tracking is acceptable only when the business event, consent state, browser and
server paths, platform configuration, and downstream business record reconcile.
The presence of a tag or API connection is not proof of accurate measurement.

## Canonical event contract

For every optimization and reporting event, record:

- Stable event name and business definition.
- Event time, timezone, source, and unique event ID.
- Order, lead, or opportunity ID where lawful and appropriate.
- Currency and value definition, including refunds and cancellations.
- Browser/server/offline origin and deduplication key.
- Consent state and allowed processing purpose.
- Platform conversion action, primary/secondary role, counting behavior,
  attribution window, and inclusion in bidding.
- CRM acceptance state and reconciliation result.

Do not send unnecessary personal or sensitive data. Hashing is not consent and
does not make otherwise prohibited collection lawful.

## Platform evidence

| Platform | Current first-party source | What it supports |
| --- | --- | --- |
| Google Ads | `google-consent-modeling-official`: [Consent mode modeling](https://support.google.com/google-ads/answer/10548233), `google-consent-mode-verification-official`: [Verify consent mode implementation](https://support.google.com/google-ads/answer/14218557), `google-consent-mode-improve-modeling-official`: [How to improve your modeling](https://support.google.com/google-ads/answer/12445060), `google-consent-modeling-improvement-official`: [impact results](https://support.google.com/google-ads/answer/11954524), `google-ads-enhanced-conversions-official`: [Enhanced conversions](https://support.google.com/google-ads/answer/9888656) | Consent Mode v2 EEA 4-parameter CMP (`ad_storage`, `analytics_storage`, `ad_user_data`, `ad_personalization`), modeling diagnostics, API `v26` Enhanced Conversions (`customer.conversion_tracking_setting.enablement_setting` / `customer.conversion_tracking_setting.effective_enablement_setting`), Data Manager API, and Google Tag Gateway (`CLM-0007`, `CLM-0104`) |
| TikTok Ads | `tiktok-events-api-official`: [About Events API](https://ads.tiktok.com/resources/help/article/events-api) and `tiktok-event-deduplication-official`: [About event deduplication](https://ads.tiktok.com/help/article/event-deduplication) | TikTok recommends Pixel plus Events API with event deduplication for web conversion clients; the deduplication page requires the same `event_id` and event parameters through both paths |
| LinkedIn Ads | `linkedin-conversions-api-official`: [Conversions API use cases](https://learn.microsoft.com/en-us/linkedin/marketing/conversions/conversions-usecase) | Insight Tag, Conversions API, and CSV conversion types; browser and server events sent with the same event ID are counted once, with the Insight Tag event retained |
| Microsoft Advertising | `microsoft-uet-official`: [Universal Event Tracking guide](https://learn.microsoft.com/en-us/advertising/guides/universal-event-tracking?view=bingads-13) and `microsoft-conversions-api-official`: [Conversions API guide](https://learn.microsoft.com/en-us/advertising/guides/uet-conversion-api-integration?view=bingads-13) | UET setup, conversion goals, the CAPI event-level `adStorageConsent` field (`G` granted, `D` denied; default granted), and UET + CAPI deduplication via shared `eventId` (`CLM-0011`); UET Consent Mode is not documented on the cited UET guide, so verify it separately |
| Meta | `meta-capi-deduplication-official`: [Handling duplicate Pixel and Conversions API events](https://developers.facebook.com/docs/marketing-api/conversions-api/deduplicate-pixel-and-server-events) | Conversions API is recommended alongside Meta Pixel as a redundant setup; deduplication matches the Pixel `eventID` to `event_id` and the Pixel event to `event_name`, or uses `fbp` and `external_id` consistently |

For Apple, Amazon, Reddit, Pinterest, Snapchat, X, and any platform detail
not represented by a current source-ledger entry, inspect the current official
account documentation and capability manifest during the run. Do not reuse a
different platform's event names or requirements by analogy.

### Google Ads `v26` Enhanced Conversions, Data Manager API, and Tag Gateway

- **Enhanced Conversions (`v26` breaking):** API `v26` removes
  `enhanced_conversions_for_leads_enabled`. Inspect `customer.conversion_tracking_setting.enablement_setting`
  and `customer.conversion_tracking_setting.effective_enablement_setting` (`ON`/`OFF`, MCC-aware) to verify
  enablement status (`CLM-0007`, `gaql-notes.md`).
- **2026 legacy API upload restrictions -> Data Manager API:** Legacy Google Ads
  API upload endpoints face 2026 restrictions (Customer Match from 2026-04-01;
  Offline Conversion Import and Enhanced Conversions for Leads from 2026-06-15;
  IP and session attributes from February 2026). Route server-side audience and
  offline conversion ingestion to `datamanager.googleapis.com` (Data Manager API).
- **Google Tag Gateway (first-party delivery):** Where supported by the
  advertiser's edge CDN or proxy (Cloudflare, Fastly, Akamai, or Google Cloud
  Load Balancing), evaluate Google Tag Gateway first-party tag serving alongside
  consent enforcement.
- **Consent Mode v2 (EEA):** For EEA traffic, verify CMP transmission of all
  four Consent Mode v2 parameters (`ad_storage`, `analytics_storage`,
  `ad_user_data`, `ad_personalization`).

### Google Consent Mode modeling threshold wording

Google's consent-mode pages word the modeling click threshold differently, and
Google does not reconcile them. Treat the figure as 700 ad clicks over seven days
per country/domain grouping: the modeling page calls it a daily threshold over a
seven-day period, while the implementation-verification page states 700 ad clicks
over 7 days for a domain and country grouping without the word daily. A third
page lists 100 clicks per day per country/domain grouping as a requirement for
basic consent mode only, not advanced. These readings are unreconciled, so cite
the page you used. The separate current impact-results page says additional
volume and modeling thresholds apply, but it does not publish another numeric
click threshold. Do not infer one. These are eligibility facts, not a universal
minimum account budget or a guarantee of modeled conversions. Use the active
configuration and current diagnostics.

## Audit sequence

1. Trace one real test event from user action to browser request, server request,
   platform receipt, deduplication, report, and CRM record.
2. Compare totals by event date and processing date over a lag-mature window.
3. Inspect duplicates, missing IDs, invalid values/currencies, clock skew, and
   events arriving before valid consent.
4. Confirm only intended business outcomes influence bidding.
5. Test refunds, cancellations, offline status changes, cross-domain flows, and
   payment-provider redirects where applicable.
6. Record platform diagnostics as vendor observations, then verify with raw
   payload logs and business records where access permits.

## Deduplication

Browser and server copies of the same business action must share the platform's
documented deduplication fields. Do not invent a universal field mapping. Check:

- Same action produces one accepted platform conversion.
- Distinct actions do not collide on an ID.
- Retries are idempotent.
- Late offline updates do not create a second sale or lead.
- Deduplication survives cross-domain and payment flows.

## Attribution and reconciliation

Keep these views separate:

- Platform-attributed conversions for delivery diagnostics.
- Analytics attribution for journey analysis.
- CRM/accounting outcomes for accepted business value.
- Experiment or model estimates for incrementality.

Never sum platform-attributed conversions across platforms as though they were
unique people or incremental outcomes. Disclose attribution windows, view-through
treatment, identity resolution, consent exclusions, and conversion lag.

## Severity guidance

Critical findings require observed impact, such as no primary event, confirmed
double counting, unauthorized sensitive-data transmission, materially wrong
value/currency, or bidding against a non-business event. A missing server-side
integration alone is an opportunity or coverage gap unless a current platform
requirement or observed measurement loss makes it more severe.

## Completion evidence

A tracking review is complete only when it identifies tested events, environments,
time window, consent states, payload evidence, platform diagnostics, CRM
reconciliation, gaps, confidence, and an owner for remediation. Never infer
health from configuration screenshots alone.
