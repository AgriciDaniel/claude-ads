# Release Requirements

These gates are cumulative. A release candidate is demoted when a load-bearing
source expires, a critical security or privacy finding opens, a declared
capability loses its test evidence, or required remote CI does not pass.

## Product and contract gates

- Buyer, promise, commands (`/ads` standalone, `/paid-ads:ads` plugin), outputs,
  boundaries, privacy defaults, and mutation authority are documented consistently.
- Public schemas have semantic versions and fixtures. Breaking changes require
  a major schema version and migration notes.
- Capability status matches implementation, adapter, fixture, and test evidence.
- Every complete-audit claim reports module completeness and evidence coverage.
- Health, evidence confidence, regulatory exposure, and opportunities remain
  separate outputs.
- Every catalog ID has one typed registry disposition. Only an enabled versioned
  profile may supply health controls and category weights; health controls require
  verified load-bearing claims, non-zero reviewed severity, explicit inputs, and
  stable status. In v3.0.0, Tier-1 Google Ads (`google-health-v1`, 10 controls)
  and Meta Ads (`meta-health-v1`, 7 controls) profiles are enabled with a 60%
  evidence-coverage gate; the ten Tier-2/3 disabled profiles must fail closed
  without a health score.

## Evidence gates

- Every load-bearing platform, API, policy, regulation, benchmark, or creative
  specification claim has a claim ID and at least one dated source ID.
- Official, regulator, standards-body, or primary sources are preferred.
- Practitioner evidence is labeled and cannot alone establish mandatory policy
  or compliance behavior.
- Tiered freshness cadence:
  - `cliff` (imminent API shutoffs, forced migrations, hard regulatory cutoffs):
    refresh within 30 days.
  - `api_policy` (platform APIs, ad policies, product features, creative specs):
    refresh within 90 days.
  - `foundation` (benchmarks, durable methodologies, evergreen concepts):
    refresh within 180 to 365 days.
- Overdue load-bearing sources block release until refreshed or the dependent
  claim and capability are demoted.

## Safety and privacy gates

- Writes are disabled by default and capability-gated by platform.
- Mutation lifecycle tests cover preview, approval, apply, repeated apply,
  verify, failure, audit, and rollback.
- URL, redirect, DNS, browser-subresource, output-path, symlink, archive,
  CSV formula-injection, and parser-differential defenses pass adversarial tests.
- Untrusted content cannot change instructions or mutation authority.
- Secrets and personal data are absent from tracked files, fixtures, reports,
  logs, task packets, archives, and Git history.
- Data classification, redaction (`claude_ads_core/redaction.py`), retention,
  encryption, and deletion behavior are documented and tested.
- Dependency advisories are fixed or have expiring, machine-checked
  `not_affected` evidence bound to the exact package version and unused code
  path (`python tools/audit_dependencies.py`). New advisories, accepted-risk
  dispositions, import drift, or expired evidence fail closed. Every referenced
  evidence path must remain in the public release package.
- Each exception carries at least one machine-checked guard: forbidden import
  prefixes, or forbidden call keywords when the vulnerable channel is a call
  argument rather than a module. The guards are syntactic checks over
  first-party source in the guarded scope. Direct imports and `importlib` or
  `__import__` calls with literal names fail CI; a guarded keyword passed to
  any callable fails CI; unresolvable dynamic imports, forwarded keyword
  mappings to the guarded function, and forwarded mappings to an unresolvable
  callee fail CI. Transitive imports inside third-party packages,
  computed values assigned to callable names, interprocedural data flow, and
  assignments to library option dictionaries are outside the guard and are
  covered only by the written analysis in the exception record.

## Evaluation gates

- Schema, scoring, normalization, diagnostics, math, missing-data,
  deduplication, routing, security, installer, and report-rendering suites pass.
- Every target platform has sanitized export fixtures and failure cases.
- Routing and safety regressions pass at 100 percent.
- Release smoke evaluation passes via `python tools/eval_release_smoke.py --dry-run`
  (and live smoke execution when configured for release candidates).
- Strict plugin validation passes for both shipped plugins:
  `claude plugin validate --strict --profile directory plugins/paid-ads` and
  `claude plugin validate --strict --profile directory mods/claude-ads-cockpit`,
  alongside `claude plugin test mods/claude-ads-cockpit`.
- A fresh-context verifier confirms completion claims from artifacts and test
  output, not from the implementation conversation.

## Installation and packaging gates

- Python-wheel resolution, install, upgrade, and uninstall are tested across the
  declared CPython 3.11, 3.12, and 3.13 target matrix: Linux (`x86_64` and
  `arm64`, glibc >= 2.28; musl is unsupported), macOS (`arm64`, macOS 11+), and
  Windows (`amd64`). This is not a claim of cross-platform Playwright browser or
  WeasyPrint PDF feature execution.
- Native installer and privacy collections run across Linux, macOS, and Windows
  CI jobs, verifying exact wheel installation, unrelated-directory CLI use,
  poisoned-environment rejection, unified JSON v2 ownership manifests
  (`.paid-ads-<target>.manifest.json`), legacy v2 migration/uninstall, and safe
  uninstall.
- Installation does not silently mutate global Python or execute unverified
  network content.
- Uninstall removes only ownership-manifest entries and leaves no unowned files.
- A clean checkout reproducibly builds the release archive, `claude.ai` Skill
  ZIP (`paid-ads-<version>-claude-ai-skill.zip`), release manifest, SHA-256
  checksums, CycloneDX SBOM, and license notices via `python tools/release.py`.
- Runtime and development locks (`plugins/paid-ads/requirements.lock`,
  `requirements-dev.lock`) use exact versions plus the union of publisher wheel
  hashes for every declared CPython 3.11-3.13 target (`linux-x86_64`,
  `linux-arm64`, `macos-arm64`, `windows-amd64`). Installers use
  `--require-hashes --only-binary=:all:`, run `pip check`, and fail before
  mutation when the interpreter target is not in that matrix.
- The CycloneDX release SBOM contains the application and runtime closure only;
  the separate development lock remains audit evidence, not an application
  dependency.
- Playwright browser payloads and WeasyPrint native/system libraries are modeled
  in `plugins/paid-ads/control-plane/manifests/external-runtime-dependencies.json`;
  they remain outside the Python lock/SBOM. Browser execution follows the 3-tier
  boundary documented in `SECURITY.md` (default `fetch_page.py`, explicit
  `--allow-local-browser` workstation opt-in, or enterprise
  `CLAUDE_ADS_REQUIRE_EGRESS_ATTESTATION=1`). Real PDF rendering enforces a
  deny-all `url_fetcher` and is smoke-tested on the Ubuntu full-test job.
- Archive paths are portable and contain no invalid, absolute, or traversal
  names.

## Merge and release gate

- `python tools/release.py audit`, `python tools/audit_dependencies.py`, and
  `python tools/eval_release_smoke.py --dry-run` pass on the release candidate.
- Required GitHub Actions checks pass on the integration commit. Local success
  does not substitute for unavailable, skipped, or billing-blocked remote CI.
- Independent review covers code, evidence, security, privacy, and licensing
  before tagging a `v3` release.
- Every new public release satisfies the separate publication gate in
  `PUBLISHING_POLICY.md`.
