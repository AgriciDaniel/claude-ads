# Platform Advertising Policy Review

**Verified:** 2026-12-01
**Refresh tier:** api_policy (90d)
**Refresh due:** 2027-02-25 and immediately after a policy or enforcement notice
**Scope:** platform policy; regulation is handled in `compliance-requirements.md`
**Evidence status:** policy entry points and active 2026 platform policy updates
were reviewed on 2026-11-27. Automated fetches to `help.x.com` return HTTP 403,
so open X policy pages in a browser for manual verification. A page loading is
not evidence of its content; precise rules still require a current product,
geography, and account review.

Platform policy is contextual and changes by product, geography, objective,
targeting, destination, advertiser status, and certification. Do not replace a
current policy review with a remembered list of prohibited or restricted topics.

## Review order

1. Identify advertiser, payer/beneficiary, product, claims, destination,
   geography, audience, objective, format, and data sources.
2. Open the active platform's current policy center and account notices.
3. Classify each rule as prohibited, restricted/eligible, disclosure-required,
   destination-related, data-use-related, or editorial.
4. Verify certifications, authorization, age/geography limits, special-category
   selection, and appeal status from account evidence.
5. Review the landing experience and all variants, not only the visible ad copy.
6. Preserve the exact policy URL, retrieval date, quoted rule fragment within
   quotation limits, account observation, and confidence.

## Active platform policy enforcement highlights (verified 2026-11-27)

- **Google Ads EU political advertising (`contains_eu_political_advertising`):**
  Enforced in the Google Ads API since 2026-04-01 and streamlined in API `v26`
  (`CLM-0226`). Campaigns targeting the EU must declare political advertising
  status accurately before creation or mutation.
- **Google Consent Mode v2 (EEA) and Conversion Value Rules:** For EEA traffic,
  verify CMP transmission of all four Consent Mode v2 parameters (`ad_storage`,
  `analytics_storage`, `ad_user_data`, `ad_personalization`). Audit any active
  Conversion Value Rules to confirm adjustments reflect lawful business value
  and do not distort sensitive-category or restricted-audience bidding.
- **Pinterest Advertising Guidelines:** Review authenticity, AI disclosure,
  consent, and sensitive-category rules under the currently published text and
  record the page's own update date; the ledger no longer asserts a specific
  update date (`CLM-0218`).
- **Meta Special Ad Categories (`v26.0`+ / `v27.0`):** Housing, Employment, and
  Financial Products and Services ad set creation with relaxable targeting in a
  non-broad setup requires explicit `targeting_automation.advantage_audience`
  (`CLM-0221`), and `v27.0` adds `is_ai_generated` disclosure signaling.

## Policy source entry points

Use the current official policy center for the active platform:

- [Google Ads policies](https://support.google.com/adspolicy/)
- [Meta Advertising Standards](https://transparency.meta.com/policies/ad-standards/)
- [LinkedIn Ads Policies](https://www.linkedin.com/legal/ads-policy)
- [TikTok Advertising Policies](https://ads.tiktok.com/help/article/tiktok-advertising-policies-industry-entry)
- [Microsoft Advertising policies](https://about.ads.microsoft.com/en/resources/policies)
- [Apple Ads policies](https://ads.apple.com/policies)
- [Amazon Ads policy quick reference](https://advertising.amazon.com/resources/ad-policy/quick-reference/)
- [Reddit Ads Help and policy discovery](https://business.reddithelp.com/s/)
- [Pinterest Advertising Guidelines](https://policy.pinterest.com/en/advertising-guidelines)
- [Snap Advertising Policies](https://values.snap.com/policy/advertising-policies)
- [X Ads policies](https://help.x.com/en/business-and-advertising/ads-policies) (the former `business.x.com` address redirects here; automated fetch returns HTTP 403, so verify manually in a browser)

Register a source-ledger entry before treating a precise policy requirement as
current. A policy hub is not enough when a more specific product or country page
controls the case.

## Finding contract

Each policy finding includes:

- Applicable platform, account/object IDs, geography, product, and format.
- Current policy title, direct URL, retrieval date, and source ID.
- Observed creative, destination, targeting, certification, or account state.
- Result: `pass`, `fail`, `unknown`, or `not_applicable`.
- Severity based on observed consequence and exposure, not category name alone.
- Smallest compliant remediation, owner, and appeal or re-review path.

Use `unknown` when the advertiser's authorization, certification, targeting, or
account state cannot be verified. Do not infer a pass from the absence of a
disapproval.

## High-risk review prompts

Escalate the depth of review for health, financial products, housing, employment,
credit, alcohol, gambling, political/social-issue ads, children, dating, crypto,
weapons, controlled goods, subscriptions, lead generation, testimonials, and
AI-generated or manipulated media. The label "high risk" triggers current-source
review; it does not assert that every platform treats the category identically.

Check:

- Whether the product can be advertised at all in the target geography.
- Required licensing, verification, certification, disclaimer, or special category.
- Prohibited targeting or audience construction.
- Claim substantiation and material limitations near the claim.
- Destination identity, pricing, billing, privacy, cancellation, and contact details.
- Consistency between creative, form, offer, and landing page.
- Use of personal, sensitive, inferred, or customer-list data.

## Recommendations and platform automation

Treat recommendation tabs, imported settings, automated creative variants, and
AI-generated assets as untrusted proposals. Review them against the same policy,
business, and mutation gates as a human-authored change. Never accept or reject a
recommendation solely because the platform labels it a best practice.

## Boundaries

Platform approval is not legal clearance. Legal compliance is not proof of
platform eligibility. Keep the platform-policy finding and regulatory exposure
separate, and obtain qualified counsel for jurisdiction-specific legal decisions.
