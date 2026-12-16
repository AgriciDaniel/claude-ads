# Changelog

All notable changes to claude-ads are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

* **Atlas Cloud image adapter (ported from #60):** the local image fallback CLI
  accepts an explicit `--provider atlas` with `ATLASCLOUD_API_KEY` and a
  required `--model`. It submits one request, polls with a fixed limit, and
  downloads only a bounded, validated PNG without forwarding the key. Atlas
  does not state the output format, so a non-PNG or redirected output fails
  the run instead of being saved. Thanks to `@binyangzhu000-sudo` for the
  original adapter and tests.
* **Adversarial eval pack:** 37 behavior cases in
  `evals/adversarial-injection-evals.json` cover instructions hidden in exports,
  landing pages, MCP manifests and results, file names, and OCR text, plus
  pressure to bypass approval, deletion, secret, and evidence rules. Every CSV
  fixture is checked against the v3 importer.

### Changed

* **Evidence refresh (#106):** re-verified the LinkedIn, TikTok and Google DSA
  cliff claims flagged by the freshness canary on 2026-12-12. TikTok's
  2027-01-01 Legacy Manual Flow cutoff is now scoped to the Sales, App
  Promotion and Lead Generation objectives, and the Google DSA claim records a
  second conflict on the upgrade target. The Google audit reference also notes
  the 2027-01-15 reminder from the August post. The Reddit Ads API history
  claim (`CLM-0216`) was not re-verified and still needs a check.
  Source-grounding tests now accept a partial cliff snapshot.
* **Skill routing:** the Google, optimize, setup, and attribution descriptions now
  name requests that previously loaded no skill, so their rules never applied:
  starter negative lists, campaign deletion scripts, install one-liners, stored
  tokens, and blended ROAS.
* **Report validation:** `ads-report` now refuses requests to skip validation.

### Fixed

* **PDF reports on macOS Homebrew installs (#105):** when WeasyPrint is
  installed but Pango and GLib live in the Homebrew library folder, PDF
  rendering now retries in a child process with `DYLD_FALLBACK_LIBRARY_PATH`
  set, and the error now names the missing native libraries instead of asking
  to install WeasyPrint. Thanks to `@juliandickie` for the report and the
  confirmed workaround.

### Community

* **Performance-marketing proposal (#47):** thanks to `@pankajthakur1907` for the
  full-funnel performance-marketing agent proposal. Its unit-economics metrics
  (MER, nCAC, LTV:CAC, break-even ROAS) are already covered, since 3.0.0, by the
  `claude-ads-core math` engine and the `ads-math` skill, so the standalone
  agent was not merged.

## [3.0.0] - 2026-12-02

### Breaking changes

* **Plugin slug rename:** the Claude Code plugin is now `paid-ads` (was
  `claude-ads`) in the same `ai-marketing-hub-claude-ads` marketplace. Plugin
  commands move from `/claude-ads:*` to `/paid-ads:*` (for example
  `/paid-ads:ads audit google`). Standalone installs keep `/ads`. Saved v2 plugin
  options do not carry over.
* **Agents consolidated:** the 17 v2 `audit-*` workers and the 4 creative agents
  (`copy-writer`, `creative-strategist`, `format-adapter`, `visual-designer`) are
  removed in favor of 2 generic workers (`audit-platform`, `audit-cross-platform`).
  Maintainer-only agents moved to `.claude/agents/` and no longer ship.
* **macOS Intel wheels dropped:** managed Python dependencies are published for
  Apple silicon only. Intel Macs install the skills with `--no-deps`.
* **Temporary legacy entry:** the marketplace keeps a `claude-ads` entry that points
  at the immutable `v2.1.1` tag (the final v2 release) so existing v2 installs keep working. It
  expires on 2027-03-01, and the release audit fails from that date until the
  entry is removed.
* **Cockpit runs do not cross versions:** run directories and report bundles made
  by Claude Ads v2 do not open in the v3 Cockpit, and the v2 core does not read v3
  runs. Re-run the audit with Paid Ads 3 in a new run directory; the Cockpit error
  now says so instead of only reporting a policy mismatch. Update the Cockpit mod
  to 0.2.0 too: Cockpit 0.1.0 rejects the v3 snapshot, which gained fields.
* **Negatives export fails closed without a keyword list:** `export-editor --kind
  negatives` refuses to emit negatives when no positive keyword inventory is
  available (a keyword export, or the Keyword and Added/Excluded columns of a search
  terms report). Pass `--allow-missing-keyword-inventory` to keep the old
  warn-and-export behavior.
* **Stricter inputs:** `math --gross-margin` accepts a fraction (`0.4`) or an explicit
  percent (`40%`); a bare value above 1 is rejected as ambiguous. UI CSV and API JSON
  imports are limited to 250,000 rows. Files with no currency code record currency
  `XXX` with a warning instead of assuming USD, and an unparseable date banner sets
  `window_known: false` instead of using today's date.

### Upgrading

See [Upgrading from v2](README.md#upgrading-from-v2) in the README for the exact
commands: switch plugin installs to `paid-ads`, pin the `v2` marketplace to stay
on v2 after 2027-03-01, or re-run the v3 standalone installer.

### Added

* **Plugin rename and clean plugin root (Issue #98):** renamed the shipped plugin
  to `paid-ads` under a single-source `plugins/paid-ads/` root (`skills/`,
  `agents/`, `scripts/`, `claude_ads_core/`, `control-plane/`,
  `requirements.lock`, `.claude-plugin/plugin.json`) with 512x512 plugin icons
  for strict `claude plugin validate --strict --profile directory` compliance.
  The `v2` branch is frozen at `v2.1.x` (2.1.1 is the final v2 release).
* **`claude.ai` Skill ZIP distribution (Issue #51):** added the portable,
  Markdown-only `paid-ads-3.0.0-claude-ai-skill.zip` release artifact (skills
  and references only, with no `.py` files for Anthropic uploader
  compatibility). In `claude.ai` chat, audits use `<=25`-row inline arithmetic
  with explicit totals (or optional separate upload of zero-dependency
  `scripts/diagnose_portable.py` in Code Execution), while local `--no-deps` or
  checkout users can run `scripts/diagnose_portable.py` directly without a
  `.venv`.
* **Paid-Media MVP (`claude-ads-core`):** added `AccountSnapshot v2`, forgiving
  Google Ads and Meta Ads UI-CSV and GAQL ingestion (`ingest-export`),
  deterministic `diagnose` checks (search-term N-gram waste, Shopping
  zombie/bleeder SKU and PMax channel-mix triage, Meta creative-fatigue
  detection, Budget-IS loss, and August 2026 Smart Bidding readiness), `math`
  engine (MER, nCAC, break-even ROAS, pacing), reviewed Google Ads Editor
  bulk-CSV export (`draft_for_human_review` with CSV formula-injection
  protection), and **17 active Tier-1 scored controls** (10 Google Ads, 7 Meta
  Ads) safe against Issues #50, #53, and #75.
* **Apple Ads Platform API `v1` and Amazon Unified Reporting `v1` adapters:**
  shipped fixture-verified native export adapters for Apple Ads Platform API
  `v1` (ahead of the 2027-01-26 `v5` shutoff) and Amazon Ads Unified Reporting
  `v1` (ahead of the 2027-06-30 Reporting API `v3` shutoff).
* **Cockpit 0.2.0 operator views and draft export (`ads-cockpit`):** added
  optional `operator_insights` (Top Wasted Spend for search-term bleed,
  zombie/bleeder SKUs, and fatigued creatives; Platform vs Blended MER with
  attribution overclaim warning) to Overview and a local `export-editor` action
  with `draft_for_human_review` receipts and CSV formula-injection protection.
* **Hybrid stdlib installer (`plugins/paid-ads/scripts/manage_install.py`):**
  consolidated ~2,650 LOC of duplicated Bash and PowerShell install/uninstall
  logic into one Python 3.9+ stdlib manager behind slim pre-trust shell and
  PowerShell wrappers, adding `--deps-only`, `--dry-run`, `--target=agents`,
  unified atomic JSON v2 ownership manifests (`.paid-ads-<target>.manifest.json`)
  with legacy v2 TSV and JSON v1 uninstall/migration support, Python 3.13+
  `scripts/__pycache__` selective bytecode cleanup, and `linux-arm64` support.
* **Smart Python interpreter discovery:** added `$CLAUDE_ADS_PYTHON` ->
  `python3.13` -> `python3.12` -> `python3.11` -> `uv python find --system --no-project`
  -> `python3` probing (and `py -3.13`/`3.12`/`3.11` on Windows) so hosts whose
  default `python3` is `3.14` still pick an installed supported interpreter
  (thanks to `@GrzegorzAgree` for the Python selection idea in
  AI-Marketing-Hub/claude-ads#16).

### Changed

* **Platform evidence and cutoffs:** updated Google Ads references for API
  `v26`/`v26.2`, reclassified `google-ads-mcp` write-safety posture, and
  refreshed platform API cutoffs across 11 additional advertising platforms.
* **Ambient context and agent consolidation:** cut the always-loaded skill
  description text by 52% (11,619 to 5,582 characters across the 34 skills) and consolidated per-platform workers into two generic parameterized
  workers (`agents/audit-platform.md` and `agents/audit-cross-platform.md`),
  moving maintainer-only agents to `.claude/agents/`.
* **Governance and evaluation simplification:** removed ~26.5k LOC of redundant
  governance/eval scaffolding in favor of streamlined `tools/` release checks
  and `tools/eval_release_smoke.py`.
* **Supported wheel matrix:** added `linux-arm64` (`runtime-linux-arm64-cp311..313`)
  and CPython 3.13 (`cp313`), and dropped `macos-x86_64` from the managed wheel
  target matrix.

### Fixed

* **Negative keyword self-blocking (#75):** campaign and ad group names are kept in
  their own fields instead of being stored as IDs, and scope is proven different only
  when like-for-like identifiers differ; anything else counts as unknown and blocks
  the negative. Search terms that are already Added keywords, or equal their
  triggering keyword, are never proposed. Paused positive keywords are protected
  (only removed keywords are ignored), search terms without any campaign scope are
  refused (`skipped_unscoped_rows`) instead of becoming account-level negatives, and
  one shared Unicode normalizer (NFKC, Turkish dotted I, combining marks kept) drives
  tokens, aggregation and the safety check.
* **Unknown conversions stay unknown:** common conversion columns (Conversions,
  Conv., All conv., Conversions (by conv. time), Purchases and localized names) are
  recognized and recorded as `conversion_metric`. When conversions are missing, no
  zero-conversion waste, negatives, bleeder or fatigue calls are made. Meta Results
  count as conversions only when the Result indicator is a conversion type.
* **Real campaigns named like totals are kept:** a row is treated as a summary only
  when its marker sits in a dimension cell and every other dimension cell is empty,
  so campaigns such as `Total - Brand` are no longer dropped.
* **Currency, window and campaign identity:** explicit currency codes in headers or a
  Currency code column win over symbols (`R$`, `C$`, `A$` parse), localized date
  banners parse, same-name campaigns with different statuses stay separate, impression
  share is impression-weighted across rows, and Editor bid strategy labels use the
  exact Editor values (for example `Target CPA`).
* **Memory:** n-gram totals are stored compactly and only the top terms are kept;
  150,000 unique search terms now peak near 560 MB instead of 1.66 GB.
* **Final safety review fixes:** a keyword list counts as protection only when it has
  an enabled or paused positive keyword; day-first dates (`01/11/2026`) are detected
  once per file and mixed date orders are refused; diagnostics JSON passed to
  `export-editor` keeps the report's keyword and Excluded protections; Editor rows
  whose Campaign or Ad Group is only a numeric ID are refused (`skipped_id_only_rows`);
  impression share and lost impression share are weighted by eligible impressions;
  Editor-style keyword exports (`Negative exact` criterion types) are parsed; and a
  `--currency` that conflicts with the file's own code produces a warning.
* **Number parsing:** the decimal convention (for example `1.234,56` versus
  `1,234.56`) is detected once per file from unambiguous metric cells, and mixed
  or ambiguous files raise an error instead of being guessed per cell. Count
  columns (impressions, clicks, conversions where whole numbers are expected) must
  be whole numbers.
* **Localized total rows:** summary rows such as `Gesamt` or `Total : Compte` are
  removed before diagnostics instead of being counted as campaigns.
* **Meta CTR units:** a 28-day CTR exported as a percent without the `%` sign is
  normalized before the fatigue check, removing false "CTR decayed 99%" findings.
* **G14 abstains:** the negative keyword control returns `unknown` instead of a
  high pass when no negative keyword data was supplied.
* **Editor CSV safety:** identity cells that look like spreadsheet formulas are
  refused rather than rewritten, and are reported in `skipped_unsafe_rows`.
* **Data quality:** exact duplicate rows are dropped and negative cost refund rows
  are handled, each reported in `data_quality_warnings`.
* **Negative candidate evidence floors:** a zero-conversion search term becomes a
  negative candidate only after `--min-clicks` (default 10) and `--min-spend`
  (default one account-average CPA).
* **Portable diagnostics parity:** `diagnose_portable.py` now mirrors the package's
  core checks, fails closed on mixed currencies, and abstains on keyword exports. A
  parity test runs it and `claude-ads-core` on one fixture corpus and enforces the
  shared outputs. The earlier "full parity" claim is withdrawn.
* **Installer upgrades:** re-running the installer prunes files from the previous
  version that this version no longer ships (including v2 agents), verified
  against the `file_sha256` key now recorded in the ownership manifest or a known
  v2 release digest. Edited files that are no longer shipped are kept and listed;
  an edited file that is still shipped is saved as `<name>.user-<timestamp>.bak`
  before the new version is installed. Uninstall deletes
  recursively only inside the managed `.venv`.
* **Installer safety on uninstall:** a file is deleted only when its bytes match the
  hash recorded at install (or a known v2 release digest, now including 2.1.1);
  manifest entries without a hash are kept and listed, and the managed environment
  must contain exactly the locked packages before the receipt is written. A
  manifest may only claim the `ads/` and `ads-*/` skill folders and known agent
  names, install and uninstall take a lock so overlapping runs cannot corrupt the
  environment, Ctrl-C during the environment build restores the previous state,
  and an interrupted first copy completes on the next run.
* **Python discovery:** pre-release interpreters (such as Ubuntu 22.04's
  `python3.11` 3.11.0rc1) are skipped, pip older than 22.2 fails with a clear
  message instead of a usage dump, CPython 3.11 virtual environments no longer keep
  the unlocked setuptools seed, and install guidance is specific to each distro.
* **Safer script outputs:** `--output` paths are refused when any segment is a dot
  directory or an agent control file (`.claude/`, `.git/`, `.github/`, `.mcp.json`,
  `CLAUDE.md`, `AGENTS.md`, `AGENTS.override.md`, `settings.json` and similar,
  including Unicode lookalikes and NTFS stream names), and outputs are written
  atomically without following symlinks, so fetched web content cannot be written
  into files an agent later loads.
* **Installer portability:** Windows profile paths with parentheses install, the
  PowerShell wrappers use `-LiteralPath`, the shell wrappers run on bash 3.2 and
  BSD tools (stock macOS), and messages for unsupported Python, old glibc, musl,
  and Intel Macs say what to do next. A symlinked skills directory inside your home
  (GNU Stow, chezmoi) is accepted when you own it and it is not world-writable.
* **Redaction coverage:** Google OAuth access and refresh tokens (`ya29.`, `1//`),
  OAuth client secrets (`GOCSPX-`), provider API tokens, every `Authorization`
  scheme (not only Bearer), and camelCase credential keys such as
  `GoogleAdsDeveloperToken` and `bearerToken` are redacted, along with URL
  credentials (`https://user:pass@host`), Slack and Discord webhook URLs, Groq keys,
  Amazon Ads `Atzr|`/`Atza|` tokens and URL-encoded secrets, while ordinary ad
  metrics such as `phone_calls` and `email_opt_in_rate` and ad copy stay readable.
* **Cockpit export messages:** when every candidate is below the evidence floor or
  refused as unsafe, the Cockpit says so instead of blaming #75.
* **CI coverage:** CPython 3.11 now runs in the installer and managed install
  matrices, and the glibc 2.28 floor job (official `manylinux_2_28` image pinned by
  digest) proves managed installs on the documented minimum Linux.
* **WeasyPrint 70:** PDF rendering passes a deny-all `URLFetcher` object, so the
  fetcher stays deny-all on WeasyPrint 70.
* **Hermetic release tests:** release test fixtures run git with global and system
  config ignored and signing disabled, so they pass on machines with commit
  signing enabled.

* **Cockpit portability and launcher safety:** fixed `launcher.mjs` handling of
  Windows UNC paths and Aurora/macOS symlinked install directories.
* **Report and fetcher hardening:** enforced a deny-all `url_fetcher` in
  WeasyPrint PDF rendering, capped `fetch_page.py` response bodies at 10 MiB,
  and replaced binary local-browser flags with a 3-tier `--allow-local-browser`
  policy.

### Content refresh

* Refreshed every cliff tier claim and source to verified 2026-12-01, next
  review due 2026-12-31.
* Corrected Google Demand Gen guidance: `target_content_network` is now always
  true, and Display reach is controlled by ad group channel controls.
* The Apple Ads Platform API v1 adapter ships in v3.0.0 and reads Apple's
  documented Campaigns Report keys; the v5 profile is deprecated until its
  2027-01-26 shutoff.
* Added the LinkedIn 2026-12-15, Reddit 2027-02-08 and 2027-02-10, and Meta
  Marketing API v25.0 (2027-02-23) deadlines.
* Updated EU AI Act guidance: the Article 50(2) grace period ends on
  2 December 2026, and the new Article 5 prohibitions apply from that date.
* Removed unsupported claims: the Snap 2027-02-15 date, the Pinterest AOAA error
  trigger, and the Microsoft UET `ad_storage` requirement (now the documented
  CAPI `adStorageConsent` field).
* Flagged conflicting vendor dates for the Google DSA retirement and the Meta
  v24.0 expiry instead of picking one.

## [2.1.0] - 2026-10-16

### Added

* Optional Claude Ads Cockpit companion (`ads-cockpit`, not enabled by default):
  a local workbench for reading a registered run, its evidence and inputs,
  comparing a baseline, and recording validation and report receipts. Includes
  strict snapshot, index and receipt contracts, a `cockpit` core CLI, an isolated
  synthetic demo, and a separate packaging path. All scoring profiles stay
  disabled. Native host acceptance is pending.

### Changed

* Refresh platform references and evidence ledgers as of 2026-10-12: Apple Campaign
  Management API sunset (2027-01-26), Meta Marketing API v26.0, LinkedIn versions
  202609 and 202511, Google Ads developer-token sunset, Demand Gen and AI Max
  timing, EU AI Act Article 50 transition, Reddit objective enums, Meta and Pinterest
  MCP servers, and a clearer consent-mode threshold caveat.
* Route every `/ads` command to a named skill, give each contested trigger phrase one
  owner, and restrict the copy, strategy and format agents to read-only tools.
* Installers clean up temporary directories on every exit path, expand a leading `~`,
  and describe git installs as unpinned and releases as checksummed, not signed.
* Rewrite the README in plain language with light and dark visual sets (banner, three steps,
  platforms with brand marks, trust). Motion plays once on load, the cursor blinks, and
  reduced-motion preferences switch it off. The old animated banner, command-discovery GIF,
  and diagrams are removed because they showed a 0 to 100 health score and a nine-category
  model that the disabled scoring profiles do not produce. Technical detail moves into a
  collapsed section, and contributor credits move to `CONTRIBUTING.md`.
* Describe the product as producing deterministic findings and evidence coverage in the plugin,
  marketplace and citation metadata. Every scoring profile is disabled, so no score is produced.
  The README links the three reference documents that were not reachable from any page.
* README gains a status box, a quickstart and an experimental caveat for non-Claude
  hosts. CI runner and installer-test changes from 2.0.2 follow-up work are covered
  by the existing hardening entries.
* Correct Microsoft SOAP support through January 31, 2027. Record the September
  Google Smart Campaign and Search language-targeting changes, Reddit onsite
  lead-form retirement and reporting changes, and the scheduled LinkedIn API
  sunset. Evidence retrieval gaps retain explicit verification limits.
* Verify the exact public Meta Conversions API and campaign Insights contracts
  and TikTok v1.3 BASIC reporting fields. Restore the existing native export
  fixture maturity without claiming authenticated API execution or health scores.
* Reconcile public and development tracker metadata and disposition overlapping
  repairs once. New providers and other capability additions remain deferred.
* Replace the moving repository-audit CI dependency install with a reviewed hash
  lock. Dependency and target evidence changes require matching inventory and
  support-policy verification.
* Upgrade Pillow to 12.3.0, urllib3 to 2.8.0, and WeasyPrint to 70.0, with
  regenerated target evidence, inventory, publisher hashes, notices, and verifier
  bindings. Managed Linux dependencies require glibc 2.28 or later after the
  separate owner approval of that support change. Retain three fresh guarded
  cryptography dispositions for the macOS Intel-compatible 48.0.1 pin.
* Clarify public MIT distribution and private development publication boundaries.
  A new release still requires explicit approval and exact-candidate release
  evidence.
* Cockpit screens fit the pane: nothing scrolls, long lists page, Checks can be
  filtered, and a short pane keeps the verdict, coverage, topics and first fixes. The
  Overview shows how much of the audit could be judged, a meter per platform and per
  topic, and what to fix first. An opened check reads as a three sentence card. Fixes a
  defect where an unset style value erased the tone colour on coloured lines.
* Refresh the LinkedIn API lifecycle claim after the 202510 sunset date (2026-10-16).
  The official page lists the schedule only, so the text does not claim removal.

### Fixed

* `install.sh --source=git` no longer refuses its own clone on macOS, where the default
  temporary directory sits under the `/var` symlink. The installer resolves the physical
  path first; a regression test reaches `TMPDIR` through a symlink.
* Name the author in `LICENSE` and `CITATION.cff` (Daniel Agrici, handle AgriciDaniel).
* Separate positive Google keyword inventory from ad-group, campaign, shared-list,
  and account negatives. Conflict review uses match type and applicable scope;
  missing or implausible inventory evidence produces an unknown result.
* Respect the host or invocation model selection by removing package-level agent
  model pins. Audit workers emit versioned envelopes with canonical findings.
* Validate historical release-report v1 and current v2 independently. Reject
  unknown versions, inconsistent checks, aggregates, and subjects.
* Gate public scoring and report operations through canonical controls and
  profiles. Resolve policy resources in source and standalone layouts, with an
  explicit `--policy-root` override.
* Install only the shared curated public runtime resources and record ownership.
  Check standalone commands from unrelated directories and preserve unrelated
  skills during upgrades and uninstall.
* Accept standard managed virtual-environment links while binding reused Python
  executables to the selected host interpreter before any installation mutation.
  Remove only recognized owned-module bytecode during uninstall and preserve
  unknown cache content.
* Evaluate evidence freshness at the current UTC date and exercise synthetic
  expiry boundaries. Packaging fixtures support managed worktrees and
  case-insensitive filesystems without weakening the clean-subject release gate.

## [2.0.2] - 2026-09-10

### Added

* **Google Search overlap controls** (public issue 65): `G96` (same-campaign
  Search plus Dynamic Search Ads overlap) and `G97` (cross-campaign keyword
  duplication) join the Google catalog as conditional evidence controls. Both
  are grounded in the current official in-account prioritization and DSA Ad
  Rank pages, which state that eligible keywords targeting the same domain do
  not compete with each other in the auction, so the controls describe traffic
  routing and budget restriction rather than self-bidding or Ad Rank dilution.
* **Meta cold-start contract in planning and creation** (public issue 53):
  `/ads plan` and `/ads create` now collect the account, Pixel, and conversion
  cold-start dimensions defined by `ads-meta` before proposing Meta budgets,
  learning-phase expectations, forecasts, or creative benchmarks, and the root
  intake asks for Pixel and conversion-signal history.

### Changed

* **Ecosystem ledger refresh**: reviewed the public tracker as of 2026-09-10,
  added dispositions for public issues 63 and 65 and pull request 66, and
  removed public pull request 45, which GitHub no longer serves.
* **Microsoft Conversions API claim**: re-verified against the current
  Microsoft Learn page and reworded from "in pilot" to a documented product
  with a public endpoint, payload schema, partner integrations, and UET
  deduplication.
* **Source refresh 2026-09-10**: re-verified 61 platform, API, policy, and
  regulator sources and 40 dependent claims against their current pages, with
  no contradictions found; the Microsoft API claim now records the REST-only
  cutover on 2026-10-01 and the SOAP deprecation scheduled for 2027-01-31, and
  the TikTok reporting source points at the v1.3 basic-reports reference.
* **Legacy install preflight** (public issue 57): `install.sh` and
  `install.ps1` now detect an existing Claude Ads install that has no
  ownership manifest (any install older than v2.0.0), print one message naming
  the detected files and every path the installer would own, and exit before
  any destination write instead of failing once per file. `uninstall.sh`
  states the same v2.0.0 boundary when the manifest is missing. Managed v2
  installs still upgrade in place.
* **Marketplace alias note** (public issue 56): the README explains that
  marketplaces added before v2.0.0 keep the stale `agricidaniel-claude-ads`
  alias and shows the remove, add, and install commands.
* **Live ecosystem gate modes**: `audit_ecosystem_live.py` now runs in
  default mode on push and pull_request, failing only on an invalid ledger, a
  mismatched review candidate, ledger items GitHub no longer serves, and
  unrecorded items created on or before the snapshot date. Post-snapshot
  items, head drift, metadata drift, and pull requests merged after the
  snapshot are reported as structured findings and GitHub warning
  annotations. `--strict` (workflow_dispatch) keeps exact reconciliation, and
  release verification accepts only a strict workflow_dispatch run. On runs
  without a pull request event the candidate is derived from the commit under
  test: the open pull request whose head it is, or the merged pull request
  whose merge commit it is.
* **Dependency audit import guard**: `importlib.import_module` and
  `__import__` are now recognised under from-import, alias, `builtins`,
  `getattr`, and subscript spellings, and any call whose module name is not a
  string literal, or any importer referenced outside a direct call, fails the
  audit as an unresolvable dynamic import. The guard is a syntactic check over
  first-party source in the guarded scope; it does not see transitive imports
  inside third-party packages or loaders other than importlib.
* **Vulnerability exceptions re-verified** on 2026-09-10 against the current
  import graph and OSV records, with a new `not_affected` record for
  WeasyPrint PYSEC-2026-3940 (the product never passes `stylesheets` or
  `xmp_metadata` to `write_pdf` or `render`). Exception records may now carry a
  machine-checked `forbidden_call_keywords` guard for advisories whose
  vulnerable channel is a call argument; a guarded keyword passed to any
  callable, or a forwarded keyword mapping to the guarded function or an
  unresolvable callee, fails the audit. The CI pip-audit lock now includes
  `typing_extensions`, which `cyclonedx-python-lib` requires on CPython 3.12.

* **Evidence and ecosystem review**: reconciled the load-bearing claim set
  against current primary sources, corrected an unreachable repository evidence
  SHA, qualified Google conversion-goal bidding exceptions, and refreshed the
  supported Meta architecture claims through August 2026. The Google
  consent-mode modeling threshold was re-verified against the current official
  page and now carries a second source noting that no further figure is
  published. Frozen review ledgers now have a remote gate that reconciles
  current tracker state and excludes only the exact review candidate.
* **Control contract migration**: versioned the ecosystem-disposition and
  release-gate report contracts at 2.0.0, retained the 1.0.0 schemas for stored
  evidence compatibility, and documented the migration boundary.
* **CI supply chain**: pinned current major releases of checkout, Python setup,
  and Dependabot metadata actions by verified commit SHA, and added the
  aggregate `validate` job required by branch protection. The Dependabot
  workflow is now read-only, leaving approval and merge to a human.
* **Test toolchain isolation**: JSON Schema test tooling installs from a
  dedicated six-package hash lock (`.github/requirements-schema-tests.lock`) in
  core and full CI jobs and in the documented local setup, so fresh
  environments no longer fail test collection.
* **Model evaluation subject binding**: the external model execution packet
  now binds every task to the exact candidate commit and tree resolved at plan
  generation time, alongside the pinned retained-v1 subject.

### Fixed

* **Dependency guard aliases**: literal imports of importer modules are followed,
  and forwarded keyword mappings through simple callable aliases are checked.
  Simple alias cycles fail closed; computed alias values and interprocedural
  data flow remain outside this syntactic first-party guard.

* **Microsoft native export conversions**: the AdPerformanceReport profile
  now maps `ConversionsQualified`; Microsoft documents the legacy
  `Conversions` column as deprecated since 2022 and always zero, so exports
  built on it under-reported conversions as zero.
* **PDF report markup boundary**: the health score caption now escapes the
  score and grade values with the same helper used for all other report text,
  closing a ReportLab markup injection route reachable through `build_pdf`
  callers, and the regression test now exercises every caption route with a
  markup payload.
* **Release audit encoding coverage**: the secret and private-path scan now
  also decodes tracked files as UTF-16 LE and BE, so tokens in UTF-16 files
  can no longer pass. Live tracker query failures report the HTTP status and
  endpoint path.
* **Landing-page audit integrity**: `analyze_landing.py` now exits nonzero and
  withholds audit grades when browser validation, navigation, or page analysis
  fails. JSON failures remain machine-readable without presenting missing
  observations as failed landing-page controls.
* **Cross-installer safety**: the Bash and PowerShell installers now reject each
  other's ownership manifests before any mutation. Bash also redirects Windows
  dependency installs to PowerShell, with focused recovery guidance and
  regression coverage.
* **Release verification**: load-bearing source dates now fail closed alongside
  claim dates, public tracker coverage must exactly match the reviewed snapshot,
  the remote CI gate reconciles current issue and pull-request metadata and
  exact heads, and target-lock tests no longer replace unrelated subprocess calls.
* **Image provider validation**: generated images must be complete, bounded PNG
  responses with matching output extensions before any provider result can be
  written or reported as successful.
* **Platform edge cases**: Meta planning now classifies account, Pixel, and
  conversion cold starts independently. Google and Microsoft recommendations
  now require verified operation capability before suggesting a setting change,
  and the public marketplace command uses the normalized lowercase repository
  identifier.
* **Product metadata**: generated PDF reports use the 2.0.2 product version
  while the Python core correctly retains its independent 2.0.0 version.
* **Legacy report markup boundary**: user-controlled Markdown, section titles,
  and brand names are escaped before the constrained ReportLab formatting tags
  are introduced, preventing raw ReportLab markup from reaching the renderer.

### Security

* **Dependency VEX gate**: added 16 expiring `not_affected` dispositions for
  current cryptography and Pillow advisories. Each is bound to exact lock
  versions, upstream advisory IDs, evidence paths, and prohibited imports;
  any new advisory, execution-path drift, accepted risk, or expiry fails CI.
  The release retains every referenced evidence path. CI installs the current
  pinned `pip-audit` 2.10.1 patch release and its full dependency closure from
  a CPython 3.12 Linux hash lock in an isolated environment.
* **Code scanning**: added a least-privilege Python CodeQL workflow using the
  `security-extended` query suite and exact action commit pins.
* **Sensitive artifact defense**: expanded ignore and release-audit coverage for
  logs, local databases, credential catch-alls, local configuration, and token
  patterns embedded in binary files.

## [2.0.1] - 2026-07-13

Documentation and metadata patch on top of v2.0.0 for the public mirror
release. No code-contract, scoring, catalog, or behavior changes.

### Changed

* **Public release surface**: user-facing repository links in the README
  install paths, `SUPPORT.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`,
  `CONTRIBUTING.md`, the issue templates, `CITATION.cff`, and the plugin and
  marketplace manifests now point to the public `AgriciDaniel/claude-ads`
  repository, so installation, issues, discussions, and private vulnerability
  reporting work without AI-Marketing-Hub org access. The community mirror
  stays documented for AI Marketing Hub Pro members.
* **Installer default clone source** (`install.sh`, `install.ps1`) retargeted
  from the private org repository to the public repository so remote-source
  installs can clone it without org credentials.
* **Runtime attribution URLs**: the PDF report footer (`generate_report.py`)
  and the page-fetch User-Agent contact URL (`fetch_page.py`) now reference
  the public repository. Signed review-evidence provenance
  (`review_evidence.py`, review templates) intentionally keeps the canonical
  org subject.
* **README**: added the dual-distribution note and the native Claude Code
  plugin install commands.

## [2.0.0] - 2026-07-12

Major architecture release for professional paid-media operations.

### Added

* First-class platform contracts for Reddit, Pinterest, Snapchat, and X, bringing
  the platform surface to twelve dedicated skills, references, audit workers, and
  catalog entries.
* Lifecycle skills for setup, launch, monitor, optimize, research refresh,
  validation/status, and JSON-first report rendering.
* Versioned account snapshot, run manifest, control, finding, and report contracts
  plus a dependency-light CLI.
* Deterministic category-first scoring with severity-weighted evidence coverage,
  provisional and insufficient-evidence states, and spend-aware portfolio scoring.
* Hybrid source, claim, capability, safety, maturity, orchestration, publishing,
  issue, and pull-request control plane.
* Capability-led adapter framework, sanitized export fixtures, portable interface
  metadata, research/source/skill/release verifier agents, and expanded routing
  evaluations.

### Changed

* Rebuilt the main and platform prompts around progressive disclosure, explicit
  precedence, untrusted-input boundaries, schema-valid worker results, partial
  failure semantics, and artifact-backed completion claims.
* Replaced fixed report filenames and prose-only aggregation with unique run
  manifests and versioned JSON as the system of record.
* Reclassified optional, beta, premium, unavailable, and ineligible features as
  unscored opportunities rather than account-health penalties.
* Removed universal CPA, budget, learning-phase, attribution, and feature-adoption
  rules from the runtime prompts.
* Installation now uses authenticated/local sources, a managed environment,
  generated counts, and an exact ownership manifest.
* Installed the intended animated cover banner and the four animated
  architecture, how-it-works, platform-coverage, and health-score diagrams from
  the canonical design source. Every SVG is self-contained, with no scripts,
  event handlers, external requests, or remote assets.
* Reworked the README around a concise quick start, twelve-platform coverage,
  canonical commands, safety defaults, and evidence-led scoring, with a
  no-empty-cell platform table and a user-facing privacy section.
* Retained `assets/demo.gif` and labeled its original command-discovery
  interface as historical.
* Consolidated public-safe research support in the dated source and claim
  ledgers. Raw research transcripts and private working notes now stay outside
  the product repository.
* Replaced dead HTTP JSON Schema identifiers with stable URNs and documented
  the tracked canonical schema locations.
* Extended repository auditing to reject personal tilde-home folders used for
  documents and downloads while retaining portable install examples.
* Added explicit progressive-disclosure routes for the adjacent-platform
  reference and the bounded research and fresh-context review workers.

### Removed

* Removed orphaned legacy banners, static placeholder diagrams, and the obsolete
  reusable branding prompt. Several old diagrams carried stale counts or
  instructions that conflicted with v2 installation, scoring, privacy, and
  capability policy.
* Removed tracked raw research corpora that contained local-machine paths or
  duplicated material already represented by the public-safe control plane.
* Removed the orphaned brand DNA prose template, which contradicted the strict
  v1 brand-profile schema and had no runtime route.

### Security

* Added pre-dispatch SSRF controls for HTTP and Playwright navigation, redirects,
  frames, and subresources; service workers and downloads are disabled.
* Added safe output-root and symlink containment, credential redaction, private
  corpus boundaries, prompt-injection rules, and fail-closed mutation gates.
* Uninstall refuses namespace globs, tampered manifests, unowned files, and
  canonical-path escapes.

### Breaking

* v2 JSON contracts and run-directory outputs replace v1 fixed report files.
* Permanent account-object deletion is unsupported; live writes remain disabled
  until each exact platform operation passes capability-specific release gates.

## [1.8.1] - 2026-05-27

Documentation and metadata patch on top of v1.8.0. No code, check-catalog, or
behavior changes; 59/59 pytest still green. (Caught by a post-ship review.)

### Fixed

* **README "What's new" section** updated from v1.7.0 (Wave 2) to v1.8.0 (Wave 3): the +91 checks (catalog 300), the new `audit-regulatory-compliance` agent, and the agentic-era reference docs. It had been left headlining the prior release.
* **Stale test count corrected: 41 to 59** (actual pytest collected and passing) in README, `CITATION.cff`, `plugin.json`, and `marketplace.json`. The v1.7.0 CHANGELOG entry retains 41 (accurate for that release).
* **Roadmap framing** refreshed: v1.8.0 is shipped / current, not "in active development"; removed the inaccurate "v1.8.0 visual system" diagram alt-text.

### Added

* **Limitations section** in the README (manual data input, catalog scope, point-in-time 2026 benchmarks, experimental non-Claude hosts) with a table-of-contents entry.

## [1.8.0] - 2026-05-26

Substantive Wave 3 release. Adds 91 net-new catalog-tracked platform checks across the five
catalog platforms (Google, Meta, TikTok, LinkedIn, Microsoft), a new regulatory-compliance
audit agent (C01-C29 + C-MCP-1..6 + C-iOS-1), three new reference docs rewritten for the
agentic / MCP / regulatory era, seven per-platform research notes, and a regulatory-exposure
scoring band. Sourced from `research/RESEARCH-NOTES-MAY-2026.md` (primary-source cited).

### Added

#### `/ads google` — Google Marketing Live 2026 (May 20, 2026) addendum (G81-G95, +15 checks)

* Ask Advisor governance, Business Agent for Leads, Direct Offers, AI Mode ad formats (G81-G84)
* Journey-aware bidding, Smart Bidding Exploration on PMax + Shopping, total budgets, demand-led pacing (G85-G88)
* Meridian in GA360, Qualified Future Conversions, Attributed Branded Searches, Asset Studio Gemini Omni, Demand Gen stack, Ads Advisor 3 (G89-G94)
* **G95: DSA → AI Max forced migration P0 gate (September 2026)** — no opt-out; pre-migration AI Brief / FUE / brand-exclusion readiness check

#### `/ads meta` — MCP + March 3 attribution rebuild + Q1 2026 AI-stack refresh (M51-M72, +22 checks)

* Meta Ads MCP (`mcp.facebook.com/ads`, 29 tools), paused-by-default, **MCP write-action governance** with the SurfaceLabs cautionary tale (M51-M53)
* March 3, 2026 attribution rebuild: link-clicks-only click-through, engage-through column, 10s→5s engaged-view, new default windows, YoY-not-comparable warning (M54-M59)
* Q1 2026 AI-stack metrics + **ARM (Adaptive Ranking Model)** + Incremental Attribution Q4 2025 model (M60-M64)
* Ad-level placement control, AI Instant Forms, **730-day audience + Pixel auto-include governance flags**, Advantage+ Creative Categories (M65-M69)
* **M70: Comscore Markets P0 gate — June 22, 2026 automotive cutoff** (`dma_code` → `comscore_market_codes`); DST fees; CAPI one-click + EMQ ≥ 7 (M70-M72)

#### `/ads tiktok` — TikTok World 2026 (May 13-15, 2026) (T29-T46, +18 checks)

* TikTok Ads MCP + Ads Skills; **Smart+ One Buying Experience module-level automation classifier** (T29-T31)
* Music Autofix, creative reporting, TopReach + Creative Sequencing, Branded Buzz, Search Hubs, Symphony / Dreamina, TikTok GO, Mini Series, Collage Carousel, One Asset Manager, View+, Market Scope, TikTok Real, GMV Max (T32-T46)

#### `/ads linkedin` — Off-Platform Event Ads + Campaign Manager rename (L28-L46, +19 checks)

* **L28: Off-Platform Event Ads** (no LinkedIn Event Page; Cvent / ON24 / Integrate)
* **L29: Campaign Manager terminology rename trap** (UI "Campaign Group"→"Campaign" vs unchanged API; UTM mismatch warning)
* Career Journey, Reserved / First Impression Ads, BrandLink, Wire, Thought Leader, CTV, Company Attribution, Company Intelligence API, Agency Certification, Depth Score organic algorithm (L30-L46)

#### `/ads microsoft` — AI Max for Search + Activate 2026 (MS25-MS41, +17 checks)

* **MS25: Microsoft AI Max for Search** (Copilot Search / Answers / Bing; distinct from Google)
* Offer Highlights, Audience Generation, PMax transparency, Clarity AI Visibility, Brand Agents, UCP in Merchant Center, Copilot Checkout, Rewarded Portals, Import Center, diagnostics, DDA, CAPI, Brand Kit, **SOAP API deprecation** (MS26-MS41)

#### `/ads compliance` — NEW `audit-regulatory-compliance` agent (C01-C29 + C-MCP-1..6 + C-iOS-1, +36 checks)

A new parallel audit agent dedicated to the regulatory surface, dispatched by `/ads audit`
alongside the existing agents.

* **C01-C05**: EU AI Act Article 50 — Aug 2, 2026 baseline; Dec 2, 2026 watermarking grandfathered; €15M / 3% penalties; multi-layered watermarking; provider vs deployer obligations
* **C06-C17**: US state privacy — 22 states; 12-state GPC list; CCPA §7025(c)(6) visible confirmation; Connecticut neural data (July 1, 2026); Maryland MODPA; CA Delete Act DROP
* **C18-C21**: Privacy Sandbox October 17, 2025 retirement; remaining CHIPS / FedCM / Private State Tokens; UK CMA 85% inaccuracy / 30% revenue-decline citation
* **C-iOS-1**: iOS 26 ATFP / Link Tracking Protection — server-side tracking mandatory for >5% iOS Safari traffic
* **C22-C29**: DSA enforcement / HIPAA / LegitScript / Special Ad Categories / PIPL / LGPD / DPDPA / TCF v2.3 + GPP
* **C-MCP-1..6**: MCP write-action governance — read-only-first, human approval gate, paused-by-default, rate-limit, no autonomous budget loops, ≥90-day audit-log retention

#### Cross-platform 2026 landscape (X01-X25, research notes)

* Reddit Max / Dual Attribution / App Event Optimization; Pinterest tvScientific + CTV Audiences; Snap Smart Solutions / AI Sponsored Snaps; CTV/OTT shifts; Universal Commerce Protocol (NRF + AP2 → FIDO); IAB Tech Lab AAMP + Agent Registry. Documented in `research/RESEARCH-NOTES-MAY-2026.md`; surfaced via `/ads attribution`, `/ads server-side-tracking`, and the orchestrator (narrative/awareness, not yet catalog-tracked).

#### `/ads amazon` + `/ads apple` deltas (inline)

* Amazon: Unified Campaign Manager, Ads/Creative Agents, Full-Funnel Campaigns, MTA, Sponsored Brands Collections (Jan 28, 2026), SP/SB Prompts GA (March 25, 2026), Brand+ / Performance+, Prime Video expansion, Complete TV (AMZ-new-1..17, inline in `skills/ads-amazon/SKILL.md`)
* Apple: Multiple Search Ad Placements (no position-level reporting), AdAttributionKit refresh, Custom Product Pages, iOS 26 ATFP/LTP, WWDC 2026 watch list (A36-A42, inline in `skills/ads-apple/SKILL.md`)

#### New reference + research docs

* `references/mcp-integration.md` — full rewrite for the agentic era (Google / Amazon / Meta / Microsoft / TikTok MCPs, IAB AAMP + Agent Registry, write-action governance policy + SurfaceLabs precedent)
* `references/compliance-requirements.md` — EU AI Act + 22-state US privacy + Privacy Sandbox + iOS 26 + DSA + HIPAA / LegitScript + global frameworks
* `references/meta-ai-stack.md` — consolidated Andromeda + GEM + Lattice + ARM with Q1 2026 metrics + the four operational principles
* `research/RESEARCH-NOTES-MAY-2026.md` + `research/notes-{google,meta,tiktok,linkedin,microsoft,apple,amazon}.md` — per-platform research notes with primary-source citations
* `references/automation-tier-classifier.md` — module-level automation classification (Smart+ One Buying Experience, Advantage+, AI Max, Accelerate, Microsoft AI Max)

### Changed

* **Compliance agent split** — `audit-compliance` renamed to `audit-policy-compliance` (platform ad policy, Special Ad Categories, deprecated features, performance benchmarks); new `audit-regulatory-compliance` added for the regulatory surface. Agents 10 → **11** (7 audit + 4 creative). Sub-skill count is **unchanged at 22** (the new compliance unit is an audit agent, not a sub-skill).
* **`tests/fixtures/check-catalog.yaml`** — 5-platform catalog extended from 209 to **300** verified checks (Google 95, Meta 72, LinkedIn 46, TikTok 46, Microsoft 41), bidirectionally enforced by the eval harness. Apple, Amazon, the X01-X25 landscape, and attribution + server-side remain inline pending Wave 3.x catalog extraction.
* **`scoring-system.md`** — adds the **regulatory-exposure band** (P0/P1/P2 → severity multipliers, scored at 100% aggregate weight) and the five hard regulatory clocks; refreshed Total Check Counts table to v1.8.0.
* **README.md** — "250+ checks" → "300+ checks"; "10 agents" → "11 agents (7 audit + 4 creative)"; `/ads audit` now spawns 7 parallel subagents incl. `audit-regulatory-compliance`.
* **Version metadata** — `plugin.json`, `marketplace.json`, `CITATION.cff`, and `scripts/generate_report.py` bumped to 1.8.0.

### Deprecated

* References to Privacy Sandbox APIs as a future tracking direction (October 17, 2025 retirement)
* Pre-March-3-2026 Meta YoY comparison framing in `audit-meta` reporting

### Fixed

* Citation accuracy captured in `research/notes-amazon.md`: the "+143% click-attributed sales" figure is re-attributed from Sponsored Brands Collections to Sponsored Brands Reserve Share of Voice (per Amazon's official Reserve Share of Voice page); Google AI Max case studies flagged as vendor-supplied (JumpFly April 2026 independent analysis shows neutral-to-negative)

### Security

* MCP write-action governance defaults documented in `references/mcp-integration.md` and enforced by `audit-regulatory-compliance` (C-MCP-1..6): paused-by-default, ≤200 calls/hour, ≥90-day audit-log retention, human approval gate for budget changes above a configurable threshold. Encodes the SurfaceLabs April 2026 permanent-account-ban precedent.

---

## [1.7.1] - 2026-05-18

Patch release covering the post-v1.7.0 polish wave: a comprehensive README
rewrite to SSS+ tier (graded 64 → 81 → 94 → 96+ across three independent
review passes), a brand-new animated SVG banner (~25× smaller than the
previous PNG with 22 live SMIL animations), the relocation of the canonical
repo to the AI-Marketing-Hub private org (with the prior `AgriciDaniel/claude-ads`
location preserved as the public mirror), and deep verification of every
quantified factual claim across the platform sub-skills.

No new sub-skills, no new agents, no script behavior changes; this is
docs + assets + branding + housekeeping.

### Added

- **Animated SVG banner** (`assets/banner.svg`) replacing the static PNG.
  13.9 KB optimized, 22 SMIL animations (logo gradient breathing, drift
  scanline, divider pulse, 7-command scanning highlight with cursor blinks,
  status-bar pulse dots). Vector-crisp at any zoom; text-searchable and
  screen-reader friendly via `role="img"` + descriptive aria-label and
  `<title>`/`<desc>`. The previous static PNG remains at `assets/banner.png`
  as a fallback for viewers that strip SVG.
- **Branding kit** (`branding/banner-template.html`, `branding/AGENT-PROMPT.md`)
  parameterized HTML template for cloning the terminal-style banner across
  other repos in the same brand family (claude-seo, claude-blog, etc.).
  AGENT-PROMPT ships five pre-built palette presets (warm orange / teal /
  purple / cobalt / crimson), the figlet ANSI-Shadow generation steps, and
  a reproducible Playwright render snippet.
- **`assets/banner-pre-v1.7.0.png`** preserved backup of the prior flat
  banner for anyone referencing the older design.
- **README sections** for the SSS+ rewrite:
  - **Pain-point hero** ("manual audit takes 4-6 hours of senior PPC time;
    Claude Ads runs it in 10-15 minutes") replacing the previous 80-word
    opening paragraph.
  - **"Who this is for"** block with three concrete personas (PPC agency
    lead, in-house marketer, freelance consultant).
  - **"What's new in v1.7.0"** highlights box above the fold.
  - **Sample output** preview, a realistic `/ads audit` JSON excerpt
    showing health score, per-platform breakdown, top findings with
    severity / impact / action / ETA, and quick wins.
  - **Comparison table** (Claude Ads vs manual audit vs agency engagement
    vs commercial PPC audit tool) covering time, cost, repeatability,
    output format, data residency, lock-in, and platform-feature awareness.
  - **Use cases** with three specific workflow patterns.
  - **Financial-KPI FAQ entry** mapping ROAS / CPA / ACOS / TACOS / LTV:CAC
    / MER to the commands that handle each.
  - **Maintenance & support FAQ entry** disclosing the single-maintainer
    model with a 48-hour bug-response commitment.
  - **"Two versions of this skill"** callout explaining the public vs
    community-private dual-repo structure.
  - **Project info** section linking CHANGELOG, CONTRIBUTING, CODE OF
    CONDUCT, SECURITY, SUPPORT inline from README.

### Changed

- **Canonical repo location** moved to `AI-Marketing-Hub/claude-ads` (private
  org repo). The prior `AgriciDaniel/claude-ads` location is preserved as
  the public mirror and is referenced from the new README as the "stable
  open-source" lane. All install commands, badges, citation fields, and
  documentation paths swept across 15 files.
- **README rewritten** from "competent documentation" to a conversion-grade
  artifact, graded by independent reviewers at 64 → 81 → 94 → 96+ across
  three passes. Major rewrites to hero, features section, FAQ structure
  (now `<details>` blocks for 8 questions), and all H2 headings for
  keyword + clarity.
- **Em dashes removed throughout README** (54 occurrences) per house style.
  Replaced contextually with colons (definition / label), semicolons
  (independent clauses), commas (mid-sentence flow), parentheses
  (parenthetical clauses), or middle dots (table footnotes).
- **Comparison-table platform-features cell** sharpened from "2026-current"
  to specific feature names + dates ("Andromeda (Oct 2025), AI Max
  (May 2025), AdAttributionKit + WWDC25 configurable windows, Consent
  Mode V2").
- **Public-repo cross-references** added; README now leads with a Pro
  community badge and a dual-version callout pointing non-members at the
  public open-source repo.
- **Badges retargeted** to the public repo (`AgriciDaniel/claude-ads`) for
  Version + CI, since shields.io cannot read private repos. New "AI
  Marketing Hub Pro community" badge added.
- **Repo references** updated across `.github/ISSUE_TEMPLATE/`,
  `CITATION.cff`, `SECURITY.md`, `SUPPORT.md`, `CODE_OF_CONDUCT.md`,
  `CONTRIBUTING.md`, `install.sh`, `install.ps1`, plugin / marketplace
  manifests, and the two scripts that include UA strings or version refs.
- **Script file modes** normalized: 5 CLI scripts at 755 (was 775
  group-writable on author's umask), `url_utils.py` correctly stays 644
  as a library.

### Fixed

- **Factual claims cited against primary sources.** Ten quantified claims
  across `ads-meta`, `ads-apple`, `ads-budget`, `ads-google`,
  `ads-microsoft`, and `ads-creative` were verified or corrected against
  vendor / first-party documentation:
  - Andromeda 10,000× capacity (Meta Engineering, Dec 2024)
  - Confect 60% similarity threshold (confect.io)
  - WWDC25 AAK configurable windows (Apple Developer session 221)
  - AppTweak CPP +8% / +6.6% conversion lift (AppTweak benchmark)
  - SoundCloud 58% CR / 39% CPI case study (AppTweak case study)
  - 78% Personalized-Ads-off App Store search (Apple Q1 2022 data,
    via 9to5Mac)
  - Google AI Max 14% conversion lift (Google Ads blog, May 2025)
  - Microsoft Copilot 73% CTR lift (Microsoft Advertising blog, Aug 2025)
  - TikTok platform median ROAS 1.41–1.67 (reworded from a Smart+-specific
    framing the original wording falsely implied)
  - Demand Gen "20% more conversions" clarified to video+image vs
    video-only at same CPA
- **Stale `(latest: v1.5.1)` references** corrected after the public push
  brought the public repo to v1.7.0 content.
- **README badges** that were pointing at the private org repo and
  rendering "no releases or repo not found"; retargeted to the public
  mirror.
- **Stale URL references** in 15 files swept from `AgriciDaniel/claude-ads`
  to `AI-Marketing-Hub/claude-ads` and the corresponding plugin slug form
  (`agricidaniel-claude-ads` → `ai-marketing-hub-claude-ads`).

### Notes

- **`presentations/v1.7.0-release/`** intentionally untracked (release-
  marketing WIP, not shipped with the skill itself).
- **In-progress visual representations** (5 architecture diagrams × A/B/C
  variants = 15 new SVGs, plus a `branding/diagrams-preview.html` comparison
  tool and `branding/scripts/` render automation) currently live in the
  working tree and are NOT part of this release. They will land in a future
  visual-system release once the variant selection is finalized.
- **Repo location**: the canonical development location is now the private
  `AI-Marketing-Hub/claude-ads` repo; `AgriciDaniel/claude-ads` is preserved
  as the public mirror. Subsequent in-development work happens on the
  private repo first.

## [1.7.0] - 2026-05-17

Wave 2 of the 90-day "category leader" plan. Ships the cross-runtime install
matrix, the trust-moat eval harness, deep platform rewrites for the AI Max
and Andromeda eras, and three new sub-skills covering attribution, server-
side tracking, and Amazon retail media.

### Added

- **Cross-runtime install matrix** — `install.sh` / `install.ps1` now accept
  `--target={claude,codex,cursor,windsurf,gemini,goose}` with strict whitelist
  validation. Per-host path tables in a single source of truth; pip install
  gated to Claude Code + Codex CLI only. Optional `--skill-dir` / `--agent-dir`
  overrides validated against `; & | $ ( ) < >` backtick, leading dashes, `..`
  traversal, and UNC-style paths. `uninstall.sh` / `uninstall.ps1` match.
- **Pytest eval harness** in `tests/` — 41 tests covering:
  - **Routing snapshots** (3 tests): every documented trigger phrase routes to
    its expected sub-skill via `evals/creative-evals.json`.
  - **Check-catalog coverage** (4 tests): bidirectional verification between
    `tests/fixtures/check-catalog.yaml` (209 IDs across G/M/L/T/MS) and every
    audit reference file under `ads/references/`. No orphan IDs, no untracked
    rows, total count ≥ 209 baseline.
  - **Scoring math** (6 tests): re-implements the weighted-score algorithm
    from `scoring-system.md` and asserts determinism across 10 runs, correct
    severity weighting, NA exclusion.
  - **SSRF regression** (28 tests): 14 IPv4/IPv6 private/internal blocklist
    cases (including `::/128` from v1.6.0), 5 non-HTTP scheme blocks, DNS
    fail-closed, valid public URL passthrough, plus 6 credential-redaction
    sanitize_error cases and benign-message passthrough.
- **`tests/fixtures/check-catalog.yaml`** — canonical 209-check catalog with
  severity multipliers and result-points table, derived directly from the
  reference files via grep.
- **`requirements-dev.txt`** — pytest ^8 + pyyaml ^6 (test-only, production
  users never need these).
- **CI integration** (`.github/workflows/ci.yml`) — new "Run eval harness
  (pytest)" step between install and pip-audit. Tests fail the build on any
  regression.
- **Outbound Network Destinations table** in `SECURITY.md` — every endpoint
  reachable by every script is now documented with its gating mechanism.
- **3 new sub-skills**:
  - `ads-attribution`: cross-platform attribution audit covering iOS
    AdAttributionKit (view-through 24h post-impression, WWDC 2025 configurable
    windows, ATT opt-in monitoring), web (GA4 attribution model, Google Ads
    attribution, cross-channel auto-tagging), Consent Mode V2 Advanced
    enforcement, server-side stitching, MMP health, cross-device matching.
  - `ads-server-side-tracking`: server-side pipeline audit covering sGTM
    (custom domain, Conversion Linker), Meta CAPI / CAPI Gateway, event_id
    deduplication, ≥80% server / client hit ratio, 6-event pixel debug
    walkthrough, lowercased + trimmed SHA-256 PII hashing discipline.
  - `ads-amazon`: Amazon Ads audit covering Sponsored Products (auto vs
    manual + search-term harvesting), Sponsored Brands (HSA + SB Video),
    Sponsored Display (audience vs contextual), ACOS / TACOS targets per
    contribution margin, bid + budget management, Brand Analytics integration.
- **Multi-host README** — hero reframed for Agent Skills compatibility,
  cross-host install matrix table with per-host path mapping, experimental-
  target warning, host-support badge row (Claude verified, others
  experimental), new "Eval Harness" Features section.
- **Updated repo About-field text** and **Topics list** in
  `research/distribution-prep-v1.7.0.md` to reflect Wave 2 changes.
- **10-Principle Thinking Framework** (`ads/references/thinking-framework.md`)
  — load-on-demand thinking discipline (OBSERVE × 2 / LISTEN / THINK /
  CONNECT × 2 / FEEL / ACCEPT / CREATE / GROW) referenced by the
  orchestrator and four thinking-heavy sub-skills (`ads-audit`, `ads-plan`,
  `ads-create`, `ads-dna`). Maps each principle to concrete ad-work behavior
  + anti-pattern + example workflow trigger. Cross-links existing artifacts
  (3× Kill Rule, Context Intake gate, MER/LTV math, copy frameworks,
  voice-to-style mapping) so the discipline feels native rather than
  bolted-on.

### Changed

- **`ads-google` SKILL.md** — AI Max for Search section expanded with the
  `ai_max_setting.enable_ai_max` field (Google Ads API v21+), AI Brief audit
  (business name, value prop, audience, forbidden topics, disclaimers), text
  customization rules, Final URL Expansion (FUE) controls, brand exclusions,
  text disclaimers (rolling out May 2026+). New **DSA Migration Pre-Flight
  Checklist** section (11 items) for the September 2026 auto-migration of
  DSA / ACA / campaign-level broad-match into AI Max.
- **`ads-meta` SKILL.md** — Andromeda section expanded to **Andromeda + GEM +
  Lattice (2026)** covering all three stack components and why creative is
  now mechanical targeting. New **creative-as-targeting scoring rubric**
  (5 axes, 0-10 total). New **Entity-ID Clustering Predictor** section
  (promoted from Wave 3) with 5 predictor heuristics and a pre-launch
  `creative-cluster-risk.md` deliverable. New **MAPI v25 ASC/AAC
  Deprecation Detector** section. New **ASC defaults for Sales/Leads/App**
  section.
- **Orchestrator routing-table** in `ads/SKILL.md` — 3 new commands
  (`/ads amazon`, `/ads attribution`, `/ads tracking`), sub-skill count
  refreshed 19 → 22, Community Footer "When to show" extended with new
  commands, stale reference-file annotations fixed (google 74→80, meta
  46→50, linkedin 25→27, tiktok 25→28, microsoft 20→24 — now matches the
  catalog).
- **`scripts/url_utils.py`** — `sanitize_error()` canonicalized as the single
  source of truth for exception-message redaction. `analyze_landing.py`,
  `capture_screenshot.py`, and `fetch_page.py` all import and apply it at
  every broad-except site.
- **`scripts/generate_image.py`** — Replicate result URL is now revalidated
  against the SSRF blocklist before fetching, and `requests.get` runs with
  `allow_redirects=False` so a redirect to a private IP cannot bypass the
  gate.
- **`scripts/fetch_page.py`** — all `RequestException` / `SSLError` /
  `ConnectionError` interpolations now run through `sanitize_error`.
- **`uninstall.sh` / `uninstall.ps1`** — glob-based discovery
  (`${SKILL_BASE}/ads-*/`) instead of hardcoded sub-skill list. New
  sub-skills no longer require uninstaller updates.

### Security

- **v1.6.0 baseline (92/100) lifted to 94/100** in the Wave 2 cybersecurity
  re-audit. Zero new HIGH/CRITICAL findings.
- All 6 install-matrix injection attack inputs verified blocked by
  `validate_install_path()` / case-statement whitelist (semicolon command
  injection, shell metacharacters, parent-traversal `..`, leading dashes,
  UNC paths, unknown target keys).
- Glob-discovery in uninstaller cannot escape `${SKILL_BASE}` since
  `SKILL_BASE` is sourced only from the whitelisted target mapping; no
  `--skill-dir` override on the uninstall side.
- Defense-in-depth Replicate URL revalidation closes a hypothetical upstream-
  compromise vector even though Replicate is a trusted vendor.

### Notes

- **Wave 3 backlog**: `ads-walmart`, `ads-ctv` + `audit-ctv`,
  `ads-retail-media` orchestrator, `ads-pmax-feed`, `ads-mmm`,
  `ads-incrementality`, creative pipeline v2 (Veo 3.1, Runway Gen-4.5, Kling
  3.0 Omni, Seedance 2.0), 4 prioritized industry templates (DTC subscription,
  Marketplace seller, Auto dealer, EdTech), compliance attestation pack,
  routing-table two-tier refactor (triggered when sub-skill count exceeds ~25;
  we're at 22), pair `audit-amazon` / `audit-attribution` / `audit-server-side`
  agents so `/ads audit` can dispatch the Wave 2 sub-skills in parallel.
- **Carry-forward security backlog**: a 2-MED list and a 4-LOW list from the
  Wave 2 audit are captured in the plan file. Both will be addressed alongside
  the Wave 3 sub-skill agents and CTV creative pipeline.

## [1.6.0] - 2026-05-17

### Added

- `tested_date: 2026-05-17` and `tested_with: claude-code v2.x` frontmatter on all 20 SKILL.md files (orchestrator + 19 sub-skills), aligning with the emerging Agent Skills versioning convention
- `.github/CODEOWNERS` for automatic PR review routing to the maintainer
- `research/distribution-prep-v1.6.0.md` — submission packets for claudemarketplaces.com, awesome-claude-code, and anthropics/skills (track-only this wave; not yet submitted)
- IPv6 `::/128` (unspecified address) added to the SSRF blocklist in `scripts/url_utils.py` — closes a kernel-coercion edge case where some Linux kernels alias `::` to localhost
- `CONTRIBUTING.md` expanded from 41 to ~120 lines with three new sections: *Adding a New Sub-Skill* (mirror pattern + frontmatter spec + routing-table integration), *Adding a Reference File* (progressive-disclosure conventions), and *Testing Audit Checks* (pre-eval-harness manual workflow)

### Changed

- Trigger surface expanded across 11 sub-skill `description:` fields — additive only, no existing triggers removed:
  - `ads-google`: AI Max, AI Brief, broad match audit, Quality Score check, search terms audit, Smart Bidding, FUE, text customization, brand exclusions
  - `ads-meta`: Andromeda, GEM, Lattice, Entity-ID clustering, ASC, AAC, creative diversity, Sales / Leads / App optimization, Threads ads
  - `ads-tiktok`: USDS (post-Jan-2026 divestiture), creative diversity for retrieval
  - `ads-apple`: AdAttributionKit, view-through attribution
  - `ads-audit`: paid media audit, paid advertising audit, ad spend audit, advertising audit
  - `ads-competitor`: Meta Ad Library, Facebook Ad Library, Google Ads Transparency, competitor creative, competitor research
  - `ads-creative`: creative diversity score, ad variation audit (Andromeda Entity-ID retrieval scoring)
  - `ads-landing`: LP audit, landing page CRO, post-click CRO
  - `ads-linkedin`: ABM ads, Thought Leader Ads, predictive audiences, B2B paid (plus Oct 2025 terminology change note)
  - `ads-microsoft`: Bing search ads, Microsoft search ads, Google import audit
  - `ads-youtube`: skippable in-stream, YouTube Shorts ads, Demand Gen, VAC, CTV YouTube ads
- `ads/references/benchmarks.md` — citation dates clarified; WordStream / Triple Whale / SplitMetrics 2025 sources tagged with explicit "verified current as of 2026-05-17" header
- `skills/ads-plan/assets/mobile-app.md` — removed stale Privacy Sandbox (Android) references (Android Privacy Sandbox was retired Oct 17, 2025). Replaced with Google Play Install Referrer + GA4 + MMP guidance. AdAttributionKit added alongside SKAdNetwork in iOS attribution notes
- `SECURITY.md` — private disclosure channel sharpened: GitHub Security Advisory is now the only supported channel; removed the ambiguous "or contact the maintainer directly" fallback. Reproduction step requirements added
- `.gitignore` — added `research-prompt*.md` and `.research-*.md` patterns to prevent future research-prompt drafts from being committed accidentally

### Security

- v1.5.1 baseline confirmed at **91/100** by a fresh cybersecurity audit (May 2026 baseline pass). The new IPv6 `::/128` entry brings the score to **92/100** (+1)
- **Zero new attack surface** introduced by Wave 1: no new code paths, no new network egress, no new subprocess calls. The only script change is the single-line `::/128` addition to `_BLOCKED_NETS`
- Pre-Wave 2 hardening checklist captured for the cross-runtime `--target=<host>` install matrix: Playwright error sanitization, Replicate result URL revalidation, SECURITY.md egress documentation, and a `validate_install_target()` shell function with strict pattern rejection (`;&|$()<>`, leading `-`, `..` segments, UNC paths)

### Notes

- v1.7.0 will ship the cross-runtime install matrix (`--target=` for Codex CLI / Cursor / Windsurf / Gemini CLI / Goose), the `tests/` directory with golden fixtures, the `ads-google` AI Max rewrite, the `ads-meta` Andromeda + Entity-ID predictor, plus `ads-attribution`, `ads-server-side-tracking`, and `ads-amazon` sub-skills
- GitHub repo About-field text (347 chars, optimized) and 15 suggested repo topics are captured in `research/distribution-prep-v1.6.0.md` — apply on the GitHub side when the user is ready to go public

## [1.5.1] - 2026-04-14

### Security

- Added shared SSRF validation module (`scripts/url_utils.py`) used by all URL-handling scripts
- Blocked IPv4 private ranges (127/8, 10/8, 172.16/12, 192.168/16, 169.254/16, 0/8, 100.64/10) and IPv6 (::1, fc00::/7, fe80::/10, ::ffff:0:0/96)
- DNS resolution failures now reject the URL instead of silently passing through
- Added `_sanitize_error()` to strip API keys, tokens, and passwords from error messages
- Added reference image extension allowlist to prevent arbitrary file reads
- Added batch size limit (50 jobs max) and dimension bounds (8192px max)
- Validated Replicate API response URLs are HTTPS before fetching
- Truncated Stability API error responses to prevent info leakage

### Changed

- GitHub Actions pinned to full SHA hashes instead of mutable version tags
- Dependabot auto-merge restricted to patch updates only (was all versions)
- CI workflow scoped to `permissions: contents: read` (least privilege)
- `pip-audit` added to CI for dependency vulnerability scanning
- `install.sh` tries standard pip first, falls back to `--break-system-packages` with warning
- `install.sh` trap variable quoting fixed for safer cleanup
- `.gitignore` now excludes `*.pem`, `*.key`, `*.p12`, `*.pfx`, `credentials.json`, `service-account.json`

## [1.4.0] - 2026-04-01

### Added
- **banana-claude integration**: Replaced generate_image.py with banana-claude (v1.4.1) as the default image generation provider. Uses MCP tools (`gemini_generate_image`, `set_aspect_ratio`), 5-component prompt formula, 9 domain modes, and brand presets.
- **Voice-to-style mapping** (`voice-to-style.md`): Maps 6 brand voice axes to visual attributes for banana's [STYLE] prompt component. Used by creative-strategist and visual-designer agents.
- **Ad copy frameworks** (`copy-frameworks.md`): 6 proven frameworks (AIDA, PAS, BAB, 4P, FAB, Star-Story-Solution) with platform-specific templates, character counts, and e-commerce/SaaS examples.
- **E-commerce creative playbook** (`ecommerce-creative.md`): 5 campaign types (Product Launch, Sale/Promotion, Seasonal, Retargeting, Brand Awareness) with banana domain modes, aspect ratios, copy frameworks, and budget allocation.
- **Visual consistency anchoring**: visual-designer generates a "hero" image first and passes it as a style reference to all subsequent campaign assets.
- **3-variant A/B strategy**: visual-designer now generates 3 variants per brief (base, alternative angle, lighting/mood variation) instead of 2.
- **Copy zone validation**: format-adapter uses Claude vision to check if generated images have clear space in platform-specific copy zones.
- **Framework-driven copy**: copy-writer applies selected framework structure and generates 2 variants per platform (primary + A/B alternative).
- **Multi-screenshot brand DNA**: ads-dna captures 3 screenshots (homepage, product page, about page) for richer brand anchoring.
- **Brand preset auto-creation**: ads-generate creates a banana preset from brand-profile.json before generation.
- **Campaign cost tracking**: reads banana's `~/.banana/costs.json` and aggregates per-campaign creative spend.
- **Quality gate**: ads-generate scores each image 1-10 via Claude vision; auto-regenerates if score below 6.

### Changed
- **ads-generate**: banana MCP is primary; generate_image.py is deprecated fallback
- **ads-photoshoot**: Uses banana Product mode (Studio, Floating, Ingredient) and Editorial mode (In Use, Lifestyle) at 2K resolution
- **visual-designer agent**: 5-component banana formula replaces 7 preprocessing rules
- **creative-strategist agent**: Reads voice-to-style.md, copy-frameworks.md, and ecommerce-creative.md; generates 2 visual direction variants per concept (photography + illustration)
- **copy-writer agent**: Framework-based copy with hook word validation and action verb CTAs
- **format-adapter agent**: Added copy zone validation and cost tracking
- **requirements.txt**: google-genai moved to optional (banana handles image generation)
- **install.sh / install.ps1**: Removed Playwright chromium install; added banana-claude dependency check
- Reference file count: 21 to 23 (added voice-to-style.md, copy-frameworks.md)

### Deprecated
- `scripts/generate_image.py`: Kept as fallback for environments without banana-claude. Use banana MCP tools instead.

## [1.3.0] - 2026-04-01

### Added
- **marketplace.json** for plugin system discoverability and update mechanism (Issue #14)
- **Validation gates** in 6 skills; cherry-picked from PR #12 (Tessl):
  - `ads/SKILL.md`: Task tool orchestration clarity + subagent JSON score verification
  - `ads-audit`: Platform data availability check + subagent score field verification
  - `ads-budget`: 14-day minimum for kill/scale decisions + 20-click/$100 data sufficiency
  - `ads-creative`: Data existence check + assumption prevention gate
  - `ads-google`: 30-day data minimum + 74-check completeness verification
  - `ads-youtube`: Active campaign check + campaign type completeness gate
- **GAQL compatibility reference** (`gaql-notes.md`): known field incompatibilities, deduplication patterns, filter scope best practices, legacy BMM detection heuristic
- **Google Ads MCP integration** in ads-google: optional automated data collection via [google-ads-mcp](https://github.com/googleads/google-ads-mcp) with fallback to manual export
- **Shared negative keyword list support** (G14/G15): campaigns covered by shared lists no longer flagged as "missing negatives"
- **Keyword-level brand detection** (G05/G07/G-PM3): derives brand tokens from account name, classifies by keyword composition instead of campaign naming conventions
- **G-SYS1 diagnostic**: guidance for reporting API fetch failures instead of silently skipping checks
- **`dependencies` label** created for Dependabot PR automation

### Fixed
- **G03**: False positives from zero-impression keywords, paused ad groups, match type duplication, and stopword-only keywords diluting coherence scores (~18% false positive reduction)
- **G04**: False positives from multi-location campaign structures; now strips geographic identifiers before counting objectives
- **G12**: Inverted Search Partners logic; flag OFF as missed opportunity (was incorrectly flagging ON)
- **G16/G-WS1**: Wasted spend threshold raised to >$10 spend + 0 conversions (was flagging all non-converting terms including long-tail exploration)
- **G17/FL04**: Legacy BMM false positives; BROAD + Manual CPC is legacy BMM (not intentional broad). Only flags BROAD in Smart Bidding campaigns
- **G19**: Search term visibility calculated from ALL fetched terms before truncation (was computing from truncated subset)
- **G48/CT-FL5**: False flags on Smart Campaign system-managed conversions excluded from DDA and counting-type checks
- **G-CT1**: False duplicate detection on HIDDEN/REMOVED conversion actions; now only checks ENABLED actions
- **Conversion tracking**: Added duplicate detection accuracy rules (exclude HIDDEN/REMOVED, exclude Smart Campaign system conversions)

### Changed
- Dependabot: actions/checkout v4 → v6, actions/setup-python v5 → v6, Pillow `<12.0.0` → `<13.0.0`
- Version aligned to 1.3.0 (plugin.json was incorrectly at 2.0.0)
- Reference file count: 20 → 21 (added gaql-notes.md)

### Community
- Closed PRs #4, #5, #13 (out of scope: white-label rebrand, campaign system, FastAPI web app)
- Cherry-picked validation improvements from PR #12 (Tessl); 6 of 18 files
- Replied to Discussion #11 ("Does this really work?")
- Closed Issue #14 (marketplace.json shipped)
- GAQL accuracy fixes sourced from akarls-web fork (44 commits of audit engine improvements)
- MCP integration sourced from double-agency fork

## [1.2.0] - 2026-03-12

### Added
- **Apple Search Ads sub-skill** (`/ads apple`): 35 checks across campaign structure (BOFU/MOFU/Search Match), bid health (CPT vs install rate, CPA Goals), Creative Sets (Custom Product Pages), MMP attribution (AppsFlyer/Adjust/SKAdNetwork), budget pacing, TAP placement coverage (Today/Search/Product Pages), and goal CPA benchmarks by app category and country tier
- **Context Intake** step in orchestrator: Claude now asks for industry, monthly ad spend, primary goal, and active platforms before any audit; ensures benchmarks and recommendations match the user's actual situation instead of defaulting to generic industry averages
- **Google Ads MCP reference** in README: links to [google-ads-mcp](https://github.com/googleads/google-ads-mcp) for users who want live API-connected audits
- **FAQ section** in README: addresses top community questions (API login, benchmark accuracy, manual ad posting, budget context, platform support)
- **"How It Analyzes Your Ads"** section in README: clearly explains manual data input model and data export workflow

### Fixed
- `install.ps1`: PowerShell 5.1 crash on git clone: git progress writes to stderr which PS 5.1 treated as a terminating error under `$ErrorActionPreference = "Stop"`. Fixed by temporarily setting `Continue` around clone call and using `2>&1 | Out-Null`
- `uninstall.ps1`: Parse failure on non-UTF-8-BOM systems; Unicode `→` and `✓` characters in double-quoted strings caused `TerminatorExpectedAtEndOfString`. Replaced with ASCII equivalents
- `ads-google/SKILL.md`: Negative keyword guidance now enforces Exact Match `[kw]` and Phrase Match `"kw"` types by default; never Broad Match negatives. Negatives must be sourced from Search Terms Report data and grouped into themed Shared Lists. Includes over-blocking review step
- `ads/SKILL.md`: Removed unsupported `allowed-tools` frontmatter field per Anthropic skill spec
- `ads/SKILL.md`: Added `apple` to `argument-hint` subcommand list
- Install scripts: Updated sub-skill count from 12 → 13 to reflect new ads-apple addition

## [1.1.1] - 2026-02-11

### Fixed
- M-CR2 vs M37 frequency threshold ambiguity: clarified M-CR2 is ad set level (<3.0) and M37 is campaign level (<4.0)
- Ecommerce template PMax image count aligned to G31 audit check (15 → 20 images per asset group)
- Real estate template budget percentages widened to bracket 100% (was 90-105%, now 80-110%)
- Info products template TikTok allocation note: added minimum $50/day campaign budget caveat
- Duplicate step numbering in ads-tiktok (two step 7s) and ads-creative (two step 6s)

### Added
- `argument-hint` field on orchestrator skill for CLI subcommand hints

## [1.1.0] - 2026-02-11

### Fixed
- Audit check count corrected from 186 to 190 (actual total: Google 74 + Meta 46 + LinkedIn 25 + TikTok 25 + Microsoft 20)
- TikTok budget sufficiency threshold aligned to authoritative checklist (Pass ≥50x CPA, Warning 20-49x, Fail <20x)
- Benchmarks typo: Local Services CPC `$7.85-$15-$30` → `$7.85-$15.00`
- Call Campaigns context note: clarified creation vs serving deadlines (Feb 2026 / Feb 2027)
- Flexible Ads context note: corrected launch date from 2025 to 2024
- Scoring system weighting rationale: corrected "20-25%" to "25-30%" to match actual platform weights
- G59 mobile speed: LCP now measured on mobile viewport (375x812) instead of desktop
- G61 schema check: validates Product/FAQ/Service types per audit reference (not any schema)
- Removed unused beautifulsoup4 and lxml from requirements.txt

### Added
- `uninstall.ps1` for Windows parity (Unix already had `uninstall.sh`)
- `.gitattributes` to fix GitHub language detection (Markdown, not PowerShell)
- Research context notes in google-audit.md (ECPC deprecation, Call Campaigns sunset, Power Pack, AI Max)
- Research context notes in meta-audit.md (detailed targeting removal, Flexible Ads, Financial Products SAC)
- Research context notes in linkedin-audit.md (Connected TV, BrandLink, Live Event Ads, Accelerate campaigns)
- Weighting rationale section in scoring-system.md explaining grading band design
- Scoring system reference added to ads-tiktok and ads-creative process steps
- Missing `.gitignore` patterns for creative, landing, budget, and competitor reports

### Changed
- Removed non-spec `color` field from all 6 agent frontmatter files
- Agent frontmatter now uses only official Claude Code spec fields (name, description, model, maxTurns, tools)

## [1.0.0] - 2026-02-11

### Added
- Main orchestrator skill (`/ads`) with industry detection and quality gates
- 12 sub-skills: audit, google, meta, youtube, linkedin, tiktok, microsoft, creative, landing, budget, plan, competitor
- 6 parallel audit agents: audit-google, audit-meta, audit-creative, audit-tracking, audit-budget, audit-compliance
- 12 reference files with 2026 benchmarks, bidding decision trees, platform specs, compliance requirements
- 11 industry templates: saas, ecommerce, local-service, b2b-enterprise, info-products, mobile-app, real-estate, healthcare, finance, agency, generic
- 190 audit checks across all platforms (Google 74, Meta 46, LinkedIn 25, TikTok 25, Microsoft 20)
- Ads Health Score (0-100) with weighted severity scoring
- install.sh and uninstall.sh for Unix/macOS/Linux
- install.ps1 for Windows PowerShell
- Agent frontmatter uses model sonnet, maxTurns 20, with example blocks
- Sub-skills set user-invocable false to avoid menu clutter
- Reference files follow RAG pattern (loaded on-demand per analysis)
- Quality gates: Broad Match safety, 3x Kill Rule, budget sufficiency, learning phase protection
