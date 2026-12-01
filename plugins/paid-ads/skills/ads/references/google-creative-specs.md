# Google Ads creative generation contract

**Verified:** 2026-12-01
**Refresh tier:** cliff (30d) | api_policy (90d)

Use this reference for generation planning across Google Ads surfaces, including
asset-based, search, feed, video, and Demand Gen campaigns. It intentionally does
not freeze dimensions, character limits, asset counts, feature names, or format
availability: those are current platform claims and must come from dated official
evidence and the target account.

## Specification gate

Before generating, create a placement matrix with:

- campaign type, objective, network, placement, geography, and account eligibility;
- official source ID, retrieval date, and refresh date for every required asset;
- accepted file type, ratio, pixel range, byte limit, copy limit, and asset count;
- crop behavior, logo/text restrictions, policy constraints, and approval state;
- whether the item is required, recommended, optional, automatically generated, or
  unavailable for the selected campaign.

If a load-bearing specification is absent or stale, return `needs_input`. A familiar
canvas size is not proof that an upload will be accepted. Do not describe announced,
beta, premium, or account-ineligible automation as enabled.

## Google-specific review

- Separate Search copy, asset-group images and logos, feed assets, Demand Gen
  assets, and YouTube assets (In-Stream, In-Feed, and Shorts); requirements and
  cropping are not interchangeable.
- **Demand Gen `v26`/`v26.2` and Display targeting change (`CLM-0226`):**
  From the week of 2026-12-01, campaign-level `target_content_network` is
  always `true` and Display is chosen only through ad group channel controls
  (YouTube, Discover, Gmail, and Display). Verify those controls, Demand Gen
  `v26` `OPTED_IN` video defaults, and `v26.2` `OVERLAY_TEXT_ON_VIDEOS`
  behavior before approving final creative layouts.
- **YouTube Shorts vertical inventory:** Provide native vertical (9:16) video
  assets with safe-area preview checks against current Shorts UI overlays when
  Shorts channel inventory is enabled; do not rely on unreviewed auto-crops of
  16:9 videos.
- **Call-only ads hard stop (`CLM-0227`):** Do not draft new `CALL_AD` copy.
  Existing call-only ads stop receiving impressions in February 2027; direct
  call-focused creative to Responsive Search Ads paired with Call Assets.
- Validate the landing page, product feed, business name, logo ownership, and policy
  claims before generating assets around them.
- Produce materially different concepts, not only crops or color changes, when the
  brief calls for creative testing.
- Keep critical subjects within the official placement safe areas and preview every
  supported crop. Do not assume text or logos are universally forbidden or allowed.
- Treat automatic asset creation, `campaign.text_guidelines` (AI Max), final-URL
  behavior, and generated copy as governed account settings. Record their current
  state and owner intent.

## Output contract

Each asset-manifest entry records concept ID, source IDs, placement, ratio,
dimensions, format, size, checksum, copy fields, rights/provenance, safety review,
preview result, and account eligibility. A generated file is a draft until its
manifest validates and the operator approves it. Generation does not imply upload
or live Google Ads write support.
