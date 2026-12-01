# Contributing to Paid Ads (Claude Ads)

Paid Ads (Claude Ads) accepts focused, source-grounded changes that preserve
privacy, capability honesty, deterministic verification, and read-only defaults.

## Before changing code or guidance

1. Read `AGENTS.md`, `CLAUDE.md`, `plugins/paid-ads/control-plane/README.md`,
   and the relevant skill, implementation, fixtures, and tests.
2. Check current issues and recent commits so you do not duplicate reviewed work.
3. For platform, policy, API, regulation, benchmark, or specification changes,
   collect current official or primary evidence and update
   `plugins/paid-ads/control-plane/manifests/source-ledger.json` and
   `claim-ledger.json`.
4. For an external repository idea, record its license and provenance. Public
   does not mean reusable.

Never commit credentials, client/account exports, customer data, private
prompts, raw private research, local absolute paths, or agent transcripts.

## Repository layout

- `plugins/paid-ads/`: single-source shipping plugin root (`skills/`, `agents/`,
  `scripts/`, `claude_ads_core/`, `control-plane/`, `requirements.lock`,
  `.claude-plugin/plugin.json`).
- `mods/claude-ads-cockpit/`: optional local Cockpit companion plugin.
- `tools/`: repository-only release, dependency audit, packaging, and smoke-eval
  scripts (`release.py`, `audit_dependencies.py`, `eval_release_smoke.py`,
  `package_cockpit.py`).
- `.claude/agents/`: repository-only maintainer agents (not shipped to users).
- `tests/` and `evals/`: deterministic, security, installer, and smoke tests.

## Development setup

```bash
git clone https://github.com/AgriciDaniel/claude-ads.git
cd claude-ads
python3.12 -m venv .venv
.venv/bin/python -m pip install --no-deps -e .
.venv/bin/python -m pip install --require-hashes --only-binary=:all: -r plugins/paid-ads/requirements.lock
.venv/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-dev.lock
.venv/bin/python -m pip check
.venv/bin/python -m pytest -q
```

Install the current checkout into a standalone host only when needed:

```bash
bash install.sh --source=local
```

Or provision only the hash-locked managed `.venv` for a native plugin install:

```bash
bash install.sh --deps-only
```

Do not use curl-to-shell installation or silent global Python mutation.

## Pull requests and verification

- Create a focused branch and keep unrelated changes out.
- State the problem, evidence, public contract changes, risks, and verification.
- Add regression tests derived from the failure or intended capability.
- Preserve JSON schema compatibility or declare a major contract change.
- Update `plugins/paid-ads/control-plane/manifests/capability-manifest.json`
  only when implementation, fixtures, tests, and evidence justify the status.
- Never use em dashes or en dashes anywhere in prose, Markdown, code, comments,
  or commit/PR text. Use commas, colons, parentheses, or plain hyphens.

Run the required local checks before opening a PR:

```bash
python tools/release.py audit
python tools/eval_release_smoke.py --dry-run
claude plugin validate --strict --profile directory plugins/paid-ads
pip-audit -r plugins/paid-ads/requirements.lock --no-deps --disable-pip
bash -n install.sh uninstall.sh
python -m pytest -q
```

Required remote CI must pass; local success does not substitute for skipped or
blocked checks.

## Engineering and prompt discipline

- **Single-owner routing:** every `/ads <subcommand>` and contested natural
  language trigger maps to one owning skill under `plugins/paid-ads/skills/`.
- **Deterministic tools before prose:** run `claude-ads-core ingest-export`,
  `diagnose`, `math`, `score`, `validate`, and `render` (or
  `scripts/diagnose_portable.py` on Tier 2) before writing analytical narrative.
- **Lean progressive disclosure:** keep `SKILL.md` frontmatter to `name` and
  `description` only, stay within the ambient token budget, and place detailed
  controls, schemas, and dated API facts in `references/`.
- **Bounded generic workers:** keep shipped agents in `plugins/paid-ads/agents/`
  (`audit-platform.md`, `audit-cross-platform.md`) least-privilege, without
  model pins, returning schema-valid JSON while the conductor owns final
  artifacts.
- **No speculative abstractions:** solve the concrete failure or requirement
  cleanly without adding unused wrappers, flags, or dead scaffolding.
- **Strict plugin directory compliance:** the shipped plugin is named `paid-ads`
  under `plugins/paid-ads/` and must pass
  `claude plugin validate --strict --profile directory plugins/paid-ads` with
  zero errors.
- **Temporary legacy marketplace entry:** `.claude-plugin/marketplace.json` keeps
  one `claude-ads` entry pointing at the immutable `v2.1.1` tag until 2027-03-01.
  `tools/release.py` allowlists only that exact name and source, only in the
  marketplace file, and fails the audit from 2027-03-01 until the entry and its
  allowlist are removed. No other reserved name is accepted anywhere.

## Platform controls and sources

- Preserve stable control IDs once released.
- Model applicability, availability, geography, account maturity, required
  inputs, severity, source IDs, stability, and scoring behavior.
- Keep optional, beta, premium, unavailable, and ineligible features unscored.
- Do not duplicate penalties for one root problem.
- Do not add a precise threshold without source, scope, methodology, and expiry.
- Unknown and not-applicable are valid results, not failures to hide.

## Adapters and account changes

Every adapter implements capability discovery, read snapshot, draft, apply,
verify, and rollback interfaces. New adapters begin read-only.

A write capability requires sandbox fixtures, idempotency, exact object scope,
approval, ceilings, verification, audit, rollback, and adversarial tests.
Permanent deletion is unsupported.

## Contributors and acknowledgments

Paid Ads (Claude Ads) benefits from community bug reports, feature requests, and
proposed fixes. Thank you to the following contributors. Some proposals were
independently implemented or superseded; these credits recognize the
contribution without implying that every submitted patch was merged.

### v3.0.0

| Contributor | Contribution | Discussion |
| --- | --- | --- |
| [@GrzegorzAgree](https://github.com/GrzegorzAgree) | Python 3.13/3.12/3.11 and `uv` interpreter discovery for systems with newer default `python3` | Mirror PR #16 |

### v2.1.0

| Contributor | Contribution | Discussion |
| --- | --- | --- |
| [@aleps001](https://github.com/aleps001) | Vulnerable Pillow and urllib3 lock report | [#88](https://github.com/AgriciDaniel/claude-ads/issues/88) |
| [@bq9kpv2h98-max](https://github.com/bq9kpv2h98-max) | Report that the release grounding test pinned a fixed date | [#79](https://github.com/AgriciDaniel/claude-ads/issues/79) |
| [@haruntekin89](https://github.com/haruntekin89) | Report that agents pinned a subagent model | [#78](https://github.com/AgriciDaniel/claude-ads/issues/78) |
| [@reikjarloekl](https://github.com/reikjarloekl) | Report that negative keywords were counted as enabled keywords | [#75](https://github.com/AgriciDaniel/claude-ads/issues/75) |
| [@osilova](https://github.com/osilova) | Invalid release zip report | [#51](https://github.com/AgriciDaniel/claude-ads/issues/51) |
| [@Nath24591](https://github.com/Nath24591) | Proposed fixes for the grounding date, model pins, and keyword inventory | [#82](https://github.com/AgriciDaniel/claude-ads/pull/82), [#83](https://github.com/AgriciDaniel/claude-ads/pull/83), [#84](https://github.com/AgriciDaniel/claude-ads/pull/84) |
| [@sistemasond-ux](https://github.com/sistemasond-ux) | Evidence refresh and portability proposal | [#85](https://github.com/AgriciDaniel/claude-ads/pull/85) |

### v2.0.2

| Contributor | Contribution | Discussion |
| --- | --- | --- |
| [@principisimone-sys](https://github.com/principisimone-sys) | Search and DSA overlap request | [#65](https://github.com/AgriciDaniel/claude-ads/issues/65) |
| [@HarKro753](https://github.com/HarKro753) | Meta account, Pixel, and conversion cold-start request | [#53](https://github.com/AgriciDaniel/claude-ads/issues/53) |
| [@plcosta](https://github.com/plcosta) | Marketplace case-normalization report and proposed documentation fix | [#17](https://github.com/AgriciDaniel/claude-ads/issues/17), [#18](https://github.com/AgriciDaniel/claude-ads/pull/18) |
| [@ulises2k](https://github.com/ulises2k) | Stale marketplace-alias installation report | [#56](https://github.com/AgriciDaniel/claude-ads/issues/56) |
| [@kutzki](https://github.com/kutzki) | Windows dependency-lock and older-install update report | [#57](https://github.com/AgriciDaniel/claude-ads/issues/57) |
| [@SamaEducationalCo](https://github.com/SamaEducationalCo) | Misleading grades after failed landing-page analysis | [#61](https://github.com/AgriciDaniel/claude-ads/issues/61) |
| [@Bortlesboat](https://github.com/Bortlesboat) | Proposed landing-page analysis failure fix | [#66](https://github.com/AgriciDaniel/claude-ads/pull/66) |
| [@gabbyran2026-gif](https://github.com/gabbyran2026-gif) | Proposed target-lock test subprocess fix | [#58](https://github.com/AgriciDaniel/claude-ads/pull/58) |
| [@AbundantASG](https://github.com/AbundantASG) | Proposed scoped target-lock test subprocess fix | [#59](https://github.com/AgriciDaniel/claude-ads/pull/59) |
| [@hendrixfreire](https://github.com/hendrixfreire) | Sensitive-file ignore-pattern report | [#32](https://github.com/AgriciDaniel/claude-ads/issues/32) |
| [@josefresco](https://github.com/josefresco) | Non-actionable Smart Conversions removal advice report | [#50](https://github.com/AgriciDaniel/claude-ads/issues/50) |
| [@dead-simba](https://github.com/dead-simba) | Request to revisit Meta architecture guidance | [#15](https://github.com/AgriciDaniel/claude-ads/issues/15) |
| [@c6zks4gssn-droid](https://github.com/c6zks4gssn-droid) | Repository-tooling proposal, including CodeQL | [#29](https://github.com/AgriciDaniel/claude-ads/pull/29) |

### v2.0.0

| Contributor | Contribution | Discussion |
| --- | --- | --- |
| [@kershrita](https://github.com/kershrita) | PowerShell 5.1 installer failure cases | [#2](https://github.com/AgriciDaniel/claude-ads/pull/2) |
| [@popey](https://github.com/popey) | Validation checkpoints and compact progressive disclosure | [#12](https://github.com/AgriciDaniel/claude-ads/pull/12) |
| [@xiaolai](https://github.com/xiaolai) | Removing the silent package fallback and curl-to-shell guidance | [#19](https://github.com/AgriciDaniel/claude-ads/pull/19), [#20](https://github.com/AgriciDaniel/claude-ads/pull/20) |
| [@seojcarlos](https://github.com/seojcarlos) | Output directory path traversal cases | [#34](https://github.com/AgriciDaniel/claude-ads/pull/34) |
| [@reikjarloekl](https://github.com/reikjarloekl) | Installer repository URL and clone error fix | [#39](https://github.com/AgriciDaniel/claude-ads/pull/39) |
| [@botbikamordehai2-sketch](https://github.com/botbikamordehai2-sketch) | URL parser SSRF bypass regression | [#44](https://github.com/AgriciDaniel/claude-ads/pull/44) |

## Security reports

Do not open a public issue for a vulnerability. Use the repository's private
[GitHub Security Advisory](https://github.com/AgriciDaniel/claude-ads/security/advisories/new)
channel and include the affected version, reproduction, and impact.

## Release work

Release candidates must pass source freshness, deterministic and smoke
evaluations, security/privacy/license scans, installation matrices,
reproducible packaging, SBOM/checksum generation, and fresh-context
verification.

Paid Ads (Claude Ads) has an MIT public distribution at
`AgriciDaniel/claude-ads`. The former private development/community repository
`AI-Marketing-Hub/claude-ads` is archived and read-only. Public distribution does not make private
development inputs, review evidence, or future release candidates public. Each
new release, publication, or visibility change requires the owner's explicit
approval and the public-release gates in
[`plugins/paid-ads/control-plane/PUBLISHING_POLICY.md`](plugins/paid-ads/control-plane/PUBLISHING_POLICY.md).
Contributors do not publish releases or change repository visibility.

Maintainers follow the step-by-step release runbook in
[`docs/RELEASING.md`](https://github.com/AgriciDaniel/claude-ads/blob/main/docs/RELEASING.md),
which marks every step that changes GitHub or the website.
