# Amazon Ads control reference

**Verified:** 2026-11-27
**Refresh tier:** api_policy (90d)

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
- Verify marketplace, region, seller/vendor relationship, ad product, API access,
  attribution, reporting grain, and retail ownership before evaluation.
- The registered source below grounds API availability only. Current product,
  policy, metric, attribution, catalog, and format claims require additional dated
  official source IDs or account evidence.
- This reference is advisory and export-read only. It does not provide a live
  Amazon API reader or mutation adapter.

## Controls

| ID | Category | Evidence question |
| --- | --- | --- |
| AMZ-M01 | Measurement | Profile, marketplace, region, currency, timezone, and attribution window are explicit. |
| AMZ-M02 | Measurement | Orders, sales, ACOS, ROAS, TACOS, new-to-brand, and retail metrics are not conflated. |
| AMZ-M03 | Measurement | Async report lifecycle, status, download, pagination, and missing rows are validated. |
| AMZ-M04 | Measurement | Amazon Ads attribution is reconciled with Seller/Vendor and business-level outcomes. |
| AMZ-S01 | Structure | Portfolios, campaign types, targeting, and naming reflect product and objective ownership. |
| AMZ-S02 | Structure | Sponsored Products, Brands, Display, DSP, and video roles are separately evaluated. |
| AMZ-T01 | Targeting | Automatic, keyword, product, audience, and defensive targeting have explicit purposes. |
| AMZ-T02 | Targeting | Search-term harvesting and negatives are based on sufficient query and conversion evidence. |
| AMZ-R01 | Retail | Buy Box, inventory, price, reviews, detail-page quality, and suppression risks are checked. |
| AMZ-R02 | Retail | Catalog and variation relationships support the advertised ASINs and landing experience. |
| AMZ-C01 | Creative | Sponsored Brands, video, display, and Store assets match format and product promise. |
| AMZ-C02 | Creative | Materially different value propositions and formats are available for testing. |
| AMZ-B01 | Budget | Budget, bid, placement adjustments, and pacing reflect margin, stock, objective, and evidence. |
| AMZ-B02 | Budget | Automation changes respect profile/region scope, learning impact, and account ceilings. |
| AMZ-P01 | Policy | Product eligibility, claims, creative, audience, and marketplace policy constraints are checked. |
| AMZ-E01 | Experiment | Tests isolate one lever and account for retail, organic, price, and inventory changes. |

Use `pass`, `fail`, `unknown`, or `not_applicable`. Unknown controls reduce
coverage. Optional, beta, premium, unavailable, immutable, or ineligible features
are unscored opportunities.

## Registered official evidence

Checked 2026-11-27 (`CLM-0014`):

- **Unified Reporting (Ads API `v1`) adapter and Reporting API `v3` shutoff:**
  Amazon Ads documents Unified Reporting under **Ads API `v1`** alongside a
  scheduled **2027-06-30** shutoff for **Reporting API `v3`**. Paid Ads
  `v3.0.0` now ships a fixture-verified **Amazon Unified Reporting `v1`** native
  export adapter so operators can normalize Ads API `v1` Unified Reporting
  exports directly rather than building new dependencies on Reporting API `v3`.
- **Creative boundary:** The general creative requirements page exposes general
  requirements only (no placement-specific size table); obtain
  placement-specific official policy before enforcing a creative limit.

- `amazon-ads-api-official`: [Amazon Ads API overview](https://advertising.amazon.com/about-api/)

Official sources override this summary when they change. Unsupported controls stay
`unknown`; vendor case studies remain labeled and contextual.
