# Paid Ads Control Plane

This directory is the public-safe contract layer for Paid Ads (Claude Ads) v3.
It records what the product is allowed to claim, what it can actually do, which
evidence supports it, how work is coordinated, and what must pass before release.

The design is a clean-room synthesis of source-first research discipline,
capability honesty, progressive disclosure, reversible operations, and
fresh-context verification. It contains no copied private prompts, captured
system text, account exports, credentials, or raw private corpus.

## Contracts

- `PRODUCT_BOUNDARIES.md`: buyer, promise, supported workflows (`/ads` and
  `/paid-ads:ads`), and explicit non-promises.
- `PUBLISHING_POLICY.md`: private/public classification and publication gate.
- `RELEASE_REQUIREMENTS.md`: maturity, testing, security, packaging, and remote
  CI requirements.
- `COCKPIT.md`: optional `ads-cockpit` 0.2.0 local producer and action contract.
- `REQUIREMENT_INDEX.md`: stable requirement IDs tracked across releases.
- `schemas/`: JSON Schema Draft 2020-12 contracts.
- `manifests/`: current product, evidence, capability, safety, orchestration,
  maturity, and scoring state.
- `manifests/data-lifecycle-policy.json`: versioned classification, minimum
  retention, encryption, access, deletion-verification, and incident rules. The
  matching schema is `schemas/data-lifecycle-policy.schema.json`; per-run values
  use `claude_ads_core/schemas/v1/data-lifecycle.schema.json`.
- `manifests/control-registry.json` and `manifests/scoring-profiles.json`: the
  exhaustive typed audit catalog and fail-closed platform health state. A named
  check is not scoreable unless its versioned profile is enabled.

Schema `$id` values use stable `urn:ai-marketing-hub:claude-ads:schema:*`
identifiers. They are identifiers, not network locations. The tracked files in
`plugins/paid-ads/claude_ads_core/schemas/v1/` and
`plugins/paid-ads/control-plane/schemas/` are the canonical validation resources.

## Doctrine

1. No source, no current claim.
2. No implementation, fixture, and test, no capability claim.
3. No approval and rollback, no account mutation.
4. No independent verification path, no release.
5. Staleness, security failures, or broken evaluations demote maturity.

Manifests are release inputs, not marketing copy. A planned capability must be
marked `declared` or `disabled`; only verified behavior may be marked
`fixture-verified` or `live-verified`.

The dependency-free core also validates strict v1 workflow artifacts for setup,
brand, planning, creative/copy, generation, monitoring, experiments, and mutation
plans. These contracts establish structure only; they do not prove source truth,
platform eligibility, provider availability, account authority, or approval.
File-backed orchestration uses immutable run, task, result, and artifact-only gate
packets. Reruns require an explicit `supersedes` chain.

## Scoring state

Tier-1 scoring profiles are enabled in `manifests/scoring-profiles.json` for
**Google Ads** (`google-health-v1`, 10 active controls across measurement,
keywords-and-queries, bidding-and-budgets, and extensions-and-assets) and
**Meta Ads** (`meta-health-v1`, 7 active controls across measurement,
delivery-and-learning, and attribution) with a 60% minimum evidence-coverage
gate. The ten Tier-2/3 platform profiles remain disabled until per-control
source support, severity decisions, typed inputs, weights, and regression
evidence are approved together.

## Verification commands

- Run `python tools/release.py audit` for repository, schema, privacy, and
  hygiene checks.
- Run `python tools/eval_release_smoke.py --dry-run` for the release smoke
  evaluation check.
- Run `python -m claude_ads_core status --root . --as-of YYYY-MM-DD` for the
  repository-artifact status, or replace `status` with `next` for exactly one
  deterministically selected blocker. Both commands are offline and fail closed.
