# Control schema migration: v1 to v2 (and v3 status)

## Paid Ads v3.0.0 status

In Paid Ads v3.0.0, the redundant `ecosystem-dispositions`, `review-policy`,
`repository-review-ledger`, and external signed `independent-review-evidence`
scaffolding was removed in favor of streamlined repository verification
(`python tools/release.py audit`, `python tools/audit_dependencies.py`, and
`python tools/eval_release_smoke.py --dry-run`).

The `release-gate-report` schemas (`release-gate-report.v1.schema.json` and
`release-gate-report.schema.json`) remain retained under
`plugins/paid-ads/control-plane/schemas/` for backward compatibility with stored
v1/v2 gate artifacts.

## Historical v1 to v2 release-gate report migration

Version 2.0.0 of `release-gate-report.schema.json` added the
vulnerability-exception integrity check alongside the existing checks. Version 1
reports remain valid only against `release-gate-report.v1.schema.json`.
Consumers regenerating gate evidence should emit fresh reports under the active
v3 tooling rather than relabeling older artifacts.
