# YouTube Ads control reference

**Verified:** 2026-12-01
**Refresh tier:** cliff (30d) | api_policy (90d)

Catalog reviewed: 2026-11-27. Use the per-source and per-claim verification
dates in the control-plane ledgers. This date does not verify every control.

## Category model

This reference does not define an executable scoring profile. Bind a versioned
profile whose categories cover the applicable controls and whose weights total 100;
otherwise produce findings without a health score. The deterministic engine applies
weights only after scoring applicable controls within each category.

## Runtime evaluation contract

- Treat each row as an applicability-first evidence question. Missing evidence is
  `unknown`; unavailable or ineligible surfaces are `not_applicable`.
- Verify campaign subtype, inventory, objective, geography, format, reporting
  fields, measurement path, and account eligibility before evaluation.
- The registered sources below ground Google Ads API video campaign support,
  VAC-to-Demand-Gen upgrades, and Demand Gen API controls. Additional creative,
  policy, and availability claims require dated official source IDs or account
  evidence.
- This reference is advisory and export-read only. It does not provide a live
  Google/YouTube API reader or mutation adapter.

## Controls

| ID | Category | Evidence question |
| --- | --- | --- |
| YT-M01 | Measurement | Primary conversion or engagement goal and its counting role are explicit. |
| YT-M02 | Measurement | Google Ads, GA4, channel-link, view-through, and assisted measurement choices are reconciled. |
| YT-M03 | Measurement | YouTube and non-YouTube Demand Gen inventory are separated in reporting where needed. |
| YT-M04 | Measurement | Brand-lift or incrementality methods are used when direct response cannot answer the objective. |
| YT-S01 | Structure | Campaign subtype, channel controls, objective, bidding, and inventory match the intended outcome. |
| YT-S02 | Structure | Historical reporting continuity for upgraded Video Action Campaigns, including original campaigns kept as removed or paused, and incompatible settings are reviewed. |
| YT-A01 | Audience | Audience signals or segments match intent and first-party exclusions avoid overlap. |
| YT-A02 | Audience | Content suitability, placements, topics, and inventory controls are intentionally governed. |
| YT-C01 | Creative | The opening earns attention before skip behavior and communicates the offer clearly. |
| YT-C02 | Creative | Horizontal, vertical, square, short, and long formats cover intended inventory. |
| YT-C03 | Creative | Materially different concepts and hooks are available, not cosmetic variants. |
| YT-C04 | Creative | Demand Gen asset and product-feed choices are deliberate and eligible. |
| YT-B01 | Budget | Bid and budget strategy fit the objective, evidence volume, and campaign maturity. |
| YT-R01 | Reporting | View, engagement, click, conversion, and cost metrics use a consistent window and definition. |
| YT-P01 | Policy | Content suitability, brand safety, disclosures, and regulated-category obligations are checked. |
| YT-E01 | Experiment | Creative or audience experiments isolate one decision and account for conversion lag. |

Use `pass`, `fail`, `unknown`, or `not_applicable`. Unknown controls reduce
coverage. Optional, beta, premium, unavailable, immutable, or ineligible features
are unscored opportunities.

## Registered official evidence

- `youtube-google-ads-video-official`: [Google Ads API video campaigns](https://developers.google.com/google-ads/api/docs/video/overview)
- `google-ads-vac-demand-gen-upgrade-official`: [Video Action Campaigns are being upgraded to Demand Gen](https://support.google.com/google-ads/answer/15110871)
- `google-ads-demand-gen-min-budget-official`: [Demand Gen API controls and budget floor](https://developers.google.com/ads/blog/posts/2026/02/minimum-budget-requirement-for-demand)
- `google-ads-demand-gen-display-targeting-official`: [Display targeting changes in Demand Gen](https://developers.google.com/ads/blog/posts/2026/11/display-targeting-changes-in-demand-gen)
- `google-ads-api-release-notes-official`: [Google Ads API release notes](https://developers.google.com/google-ads/api/docs/release-notes)

## Demand Gen (`v26.2` + Dec 1 Display targeting change) and VAC status verified 2026-12-01

- **Demand Gen Display targeting change (`cliff`, `YT-S01`, `YT-M03`):** From
  the week of **2026-12-01**, campaign-level `target_content_network` defaults
  to `true` for new Demand Gen campaigns and can no longer be set to `false`
  (`OPERATION_NOT_PERMITTED_FOR_CONTEXT`, `CLM-0226`). Display is controlled
  only by ad group channel controls; existing opted-out campaigns are
  backfilled, and Display-only ad groups in them are set to `PAUSED`. Review
  ad group channel controls (YouTube In-Stream, In-Feed, Shorts, Discover,
  Gmail, and Google Display Network) so Display inventory does not silently
  dilute YouTube budgets.
- **API `v26` / `v26.2` video asset defaults (`YT-C02`, `YT-C04`):** In API
  `v26`, Demand Gen video opt-in defaults to `OPTED_IN`, and `v26.2` adds
  `OVERLAY_TEXT_ON_VIDEOS` (`CLM-0226`). For YouTube Shorts inventory, verify
  dedicated vertical (9:16) video creative and preview Shorts UI overlays rather
  than relying solely on auto-cropped horizontal assets.
- **Video Action Campaign historical continuity (`YT-S02`):** Google states that
  Video Action Campaigns were automatically upgraded to Demand Gen, with final
  campaigns upgraded by April 2026 (`CLM-0224`). Original campaigns remain in
  the account as removed or paused and keep their historical reporting, while
  upgraded Demand Gen campaigns do not count spend made in the original. Join
  original and upgraded campaigns with status filters including removed and
  paused rows, and label any account-level mismatch as `unknown`.

Official sources override this summary when they change. Unsupported controls stay
`unknown`; vendor case studies remain labeled and contextual.
