# Releasing Paid Ads (Claude Ads)

Maintainer runbook for the v3.0.0 release, written so each later release can
follow the same order. Run the steps in order and do not skip a gate. Every
step is marked:

- **[local]**: reads or changes only your machine.
- **[MUTATES GITHUB]**: changes a remote repository, tag, release, issue, or
  setting. Pause and confirm before each one.
- **[MUTATES WEBSITE]**: changes the public website.

Remotes used below: `origin` is the public release repository
`AgriciDaniel/claude-ads`; `canonical` is the former community mirror
`AI-Marketing-Hub/claude-ads`, which is archived (read-only) as of 2026-12-02.
Release tags and the `v2` branch go to `origin`. Every `canonical` step below
(B5, D6, and the `AI-Marketing-Hub` commands in H) is skipped while the mirror
stays archived; unarchiving it is an owner decision.
`PY` is the Python of a development virtual environment set up as in
[CONTRIBUTING.md](../CONTRIBUTING.md) (for example `.venv/bin/python`).

The release is dated 2026-12-02. If it ships on a different day, do step E
before step C.

## A. Final local verification [local]

From the v3 worktree (`feat/v3.0.0-upgrade`):

```bash
timeout -k 10 3600 "$PY" -m pytest -q -p no:cacheprovider
"$PY" tools/release.py audit
"$PY" tools/release.py gate
claude plugin validate --strict --profile directory plugins/paid-ads
claude plugin validate --strict --profile directory mods/claude-ads-cockpit
pip-audit -r plugins/paid-ads/requirements.lock --no-deps --disable-pip
smoke="$(mktemp -d)"
"$PY" tools/release.py package --allow-dirty --output-dir "$smoke/dist"
"$PY" tools/release.py verify --output-dir "$smoke/dist"
(cd "$smoke/dist" && sha256sum -c SHA256SUMS)
```

Pass criteria: pytest has no failures, `audit` prints `release audit passed`,
`gate` exits 0, both validators print `Validation passed`, and `verify` prints
`release artifacts verified`. `--allow-dirty` is only for this smoke run; the
real package in step D comes from a clean checkout.

If your global Git config signs commits, the `tests/release` fixtures that
create throwaway repositories fail. Disable signing for that one run instead of
changing global config:

```bash
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=commit.gpgsign GIT_CONFIG_VALUE_0=false \
  timeout -k 10 1800 "$PY" -m pytest -q -p no:cacheprovider tests/release
```

## B. Publish the frozen v2.1.1 line (before merging v3)

The v3 marketplace keeps a legacy `claude-ads` entry whose source is the tag
`v2.1.1` on `origin`. That tag must exist before v3 reaches `main`, or v2 users
lose their plugin source on the next marketplace refresh.

1. **[local]** Create the `v2` branch from the last v2 commit and apply the
   reviewed 2.1.1 notice patch (one `git format-patch` commit, kept outside this
   repository):

   ```bash
   git fetch origin
   git switch -c v2 fc3908e
   git am /path/to/v2.1.1-notice.patch
   git commit --amend --reset-author --no-edit
   git log -1 --format='%an <%ae> %s'
   ```

   The patch carries a placeholder author; `--reset-author` replaces it with
   yours. Confirm the log line shows your name before continuing.
2. **[local]** Run the v2 test suite on that tree and confirm the version is
   2.1.1 in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`,
   `CITATION.cff`, and `CHANGELOG.md`.
3. **[local]** Create the annotated tag:

   ```bash
   git tag -a v2.1.1 -m "Claude Ads 2.1.1 (final v2 release, v3 migration notice)"
   ```

4. **[MUTATES GITHUB]** Push the branch and the tag to `origin` only:

   ```bash
   git push origin v2
   git push origin v2.1.1
   ```

   **[local]** If the v2.1.1 patch changed after 2026-12-02, regenerate the v2.1.1 file
   digests in `plugins/paid-ads/scripts/manage_install.py` from the pushed tag and rerun
   `pytest tests -k "install or uninstall or manage"` before committing v3. Unmatched
   digests would make the v3 installer treat unmodified 2.1.1 files as edited.

5. **[MUTATES GITHUB, skipped while the mirror is archived]** The mirror `canonical` already has a stale `v2` branch at
   `e38b530` (2.0.2). Pick one:
   - Update it to the same commit as `origin/v2` (recommended; the mirror then
     agrees with the public line). Read the full stale SHA first, then push with
     a lease so you only overwrite what you expect:

     ```bash
     git ls-remote canonical refs/heads/v2
     git push --force-with-lease=refs/heads/v2:<full-e38b530-sha> canonical v2:v2
     ```

   - Or delete it: `git push canonical --delete v2`.
6. **[MUTATES GITHUB]** Required: protect `v2*` tags on `origin` from deletion
   and moves with a tag ruleset. The legacy marketplace entry trusts the
   `v2.1.1` tag, so a moved tag would silently change what v2 users install:

   ```bash
   gh api -X POST repos/AgriciDaniel/claude-ads/rulesets --input - <<'JSON'
   {"name": "protect-v2-tags", "target": "tag", "enforcement": "active",
    "conditions": {"ref_name": {"include": ["refs/tags/v2*"], "exclude": []}},
    "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "update"}]}
   JSON
   ```

   Add the matching rule for `v3*` tags right after step D.
7. **[local]** Confirm the tag is live before going on. This fails until
   `v2.1.1` is on `origin`:

   ```bash
   "$PY" tools/release.py gate --legacy-tag-remote origin
   ```

## C. Commit v3, open the PR, and merge

1. **[local]** Switch back and stage everything, including new files:

   ```bash
   git switch feat/v3.0.0-upgrade
   git status --short
   git add -A
   git status --short | grep '^??'
   ```

   The last command must print nothing. Before committing, confirm that no
   private notes, handoff files, exports, or local paths are staged
   (`git diff --cached --stat`, and `"$PY" tools/release.py audit` again), and
   that `CHANGELOG.md` has every 3.0.0 entry you want to ship.
2. **[local]** Commit with a focused message, for example
   `release: Paid Ads 3.0.0 (claude-ads renamed to paid-ads)`.
3. **[MUTATES GITHUB]** Push the branch and open the PR against `main`:

   ```bash
   git push -u origin feat/v3.0.0-upgrade
   gh pr create --repo AgriciDaniel/claude-ads --base main \
     --head feat/v3.0.0-upgrade --title "Paid Ads 3.0.0" --body-file <notes.md>
   ```

4. **[local]** Wait for required CI. A full run takes about 35 to 45 minutes:

   ```bash
   gh pr checks --repo AgriciDaniel/claude-ads --watch
   ```

   Do not merge on skipped or blocked required checks, and rerun
   `"$PY" tools/release.py gate --legacy-tag-remote origin` right before
   merging.
5. **[MUTATES GITHUB]** Merge with a merge commit so the release tag can sit on
   that commit:

   ```bash
   gh pr merge --repo AgriciDaniel/claude-ads --merge
   ```

   `main` requires one approving review, and GitHub does not let an author
   approve their own PR. A solo maintainer merges with `--admin`, which skips
   only that review rule. First confirm every check is green (dismiss any
   CodeQL alert you accept, with a written reason) and that the PR head is the
   commit you reviewed:

   ```bash
   gh pr view <pr-number> --repo AgriciDaniel/claude-ads --json headRefOid
   gh pr merge <pr-number> --repo AgriciDaniel/claude-ads --admin --merge \
     --match-head-commit <reviewed-sha>
   ```

   Start step D right after the merge: until `v3.0.0` and its Release exist,
   `--ref=v3.0.0` installs and the README's checksum steps return 404.

## D. Tag v3.0.0 and publish the GitHub Release

1. **[local]** Find the merge commit and confirm it is the PR's merge:

   ```bash
   git fetch origin
   gh pr view --repo AgriciDaniel/claude-ads <pr-number> --json mergeCommit
   MERGE="$(git rev-parse origin/main)"
   ```

   The two SHAs must match.
2. **[local]** Tag it: `git tag -a v3.0.0 -m "Paid Ads 3.0.0" "$MERGE"`
3. **[MUTATES GITHUB]** `git push origin v3.0.0`
4. **[local]** Package from a clean checkout of the tag. `tools/release.py
   package` refuses a dirty tree and verifies its own output against `HEAD`:

   ```bash
   work="$(mktemp -d)"
   git clone --branch v3.0.0 https://github.com/AgriciDaniel/claude-ads.git "$work/src"
   cd "$work/src"
   "$PY" tools/release.py package --output-dir "$work/dist"
   "$PY" tools/release.py verify --output-dir "$work/dist" --expected-commit "$MERGE"
   (cd "$work/dist" && sha256sum -c SHA256SUMS)
   ```

   The five release assets are:
   - `paid-ads-3.0.0.zip`
   - `paid-ads-3.0.0-claude-ai-skill.zip`
   - `release-manifest.json`
   - `sbom.cdx.json`
   - `SHA256SUMS`
5. **[MUTATES GITHUB]** Create the release with exactly those five files:

   ```bash
   cd "$work/dist"
   gh release create v3.0.0 --repo AgriciDaniel/claude-ads --verify-tag \
     --title "Paid Ads 3.0.0" --notes-file <release-notes.md> \
     paid-ads-3.0.0.zip paid-ads-3.0.0-claude-ai-skill.zip \
     release-manifest.json sbom.cdx.json SHA256SUMS
   ```

6. **[MUTATES GITHUB, skipped while the mirror is archived]** Bring the mirror `canonical` up to the release. Its
   `main` carries mirror-only sync commits (for example `740824d`), so it does
   not fast-forward to `origin/main`. Pick one and read the current SHA first:
   - Merge `origin/main` into the mirror's `main` in a mirror clone and push
     normally (keeps the mirror history; recommended).
   - Or replace it with a lease:
     `git push --force-with-lease=refs/heads/main:<full-mirror-sha> canonical origin/main:main`.

   Also push the tag there: `git push canonical v3.0.0`.
7. Optional: the Cockpit companion archive. **[local]**
   `"$PY" tools/package_cockpit.py --output-dir "$work/cockpit" package`, then
   `"$PY" tools/package_cockpit.py --output-dir "$work/cockpit" verify`.
   Uploading its `.zip`, `.manifest.json`, and `.sha256` files to the same
   release is **[MUTATES GITHUB]** and not required.

## E. Re-date if the release is not on 2026-12-02 [local]

Do this before step C (and before step B for the v2 dates) so the dates ship in
the tagged commits. Change every one of these to the real release date:

- `CHANGELOG.md`: the `## [3.0.0] - 2026-12-02` heading.
- `CITATION.cff`: `date-released`.
- Website `lib/content/changelog.ts`: the 3.0.0 `date` and its `anchor`
  (`300---<date>`, which must match the GitHub CHANGELOG heading anchor).
- Website `lib/content/site.ts`: the release-date comment above `version`.
- Website `lib/agents/ard.ts`: the `"3.0.0"` release timestamp.
- v2.1.1 patch: its `CHANGELOG.md` entry date and `CITATION.cff`
  `date-released`.

Re-run step A after re-dating.

## F. Deploy the website (only after the Release exists)

The site links to `releases/tag/v3.0.0` and `blob/main/plugins/paid-ads/...`,
which return 404 until steps C and D are done. Deploy after them.

1. **[local]** Confirm which branch or source the website host deploys. The
   website working branch `agent-discovery-2026-09-24` has no merge base with
   the website repository's `origin/main`, so merging it is not a normal PR;
   decide whether the host deploys that branch, a rebuilt `main`, or the local
   tree through `scripts/railway-deploy.mjs` (Railway CLI) before deploying.
2. **[local]** In the website repository:

   ```bash
   pnpm validate:content
   timeout -k 10 300 setsid pnpm build
   pnpm validate:release
   ```

3. **[MUTATES WEBSITE]** Deploy to staging, check `/installs`, `/changelog`,
   `/llms.txt`, and `/webmcp/tools-data.json`, then promote to production
   (`pnpm railway:deploy` runs staging then production).

## G. Post-release checks [local]

Use a throwaway config directory so your own Claude Code setup is untouched:

```bash
export CLAUDE_CONFIG_DIR="$(mktemp -d)"
claude plugin install paid-ads --marketplace agricidaniel/claude-ads
claude plugin list
unset CLAUDE_CONFIG_DIR
```

Expect `paid-ads` at 3.0.0, then run `/paid-ads:ads status` in a session that
uses that config directory.

Legacy line: in a config directory that has the v2 plugin installed (2.1.0),
run:

```bash
claude plugin marketplace update ai-marketing-hub-claude-ads
claude plugin update claude-ads@ai-marketing-hub-claude-ads
```

It must report version 2.1.1.

`claude.ai`: upload `paid-ads-3.0.0-claude-ai-skill.zip` in Skills, ask "Audit
this Google Ads CSV export" with a small fixture CSV, and confirm the `ads`
skill triggers, stays within the 25-row inline math rule, and does not point to
files that are not in the ZIP.

## H. GitHub triage [MUTATES GITHUB]

Each command below posts a comment or changes an item's state. Adjust the
wording before running.

`AgriciDaniel/claude-ads`:

```bash
gh pr close 99 --repo AgriciDaniel/claude-ads --comment "Superseded by v3.0.0. Thank you."
gh pr close 47 --repo AgriciDaniel/claude-ads --comment "Superseded by v3.0.0. Thank you."
gh pr comment 60 --repo AgriciDaniel/claude-ads --body "<status after v3.0.0>"   # or close it
gh pr close 100 --repo AgriciDaniel/claude-ads --comment "Absorbed into v3.0.0. Thank you."   # only if absorbed
gh issue close 98 --repo AgriciDaniel/claude-ads --comment "Shipped in v3.0.0: https://github.com/AgriciDaniel/claude-ads/releases/tag/v3.0.0"
```

`AI-Marketing-Hub/claude-ads` (skipped while the mirror is archived; archived repos reject comments):

```bash
gh pr close 21 --repo AI-Marketing-Hub/claude-ads --comment "Superseded by v3.0.0."
gh pr close 16 --repo AI-Marketing-Hub/claude-ads --comment "Implemented in v3.0.0 and credited in CONTRIBUTING.md. Thank you."
```

## I. Rollback plan

- **Never move or delete a published tag.** If `v2.1.1` or `v3.0.0` is wrong,
  fix forward with `v2.1.2` or `v3.0.1`. A new v2 tag also needs the matching
  `LEGACY_MARKETPLACE_ENTRY_SOURCE` change in `tools/release.py` and the
  marketplace entry, shipped in a v3 patch release.
- **v3 merged but a blocker appears before tagging:** open a PR that reverts the
  merge (`git revert -m 1 <merge-sha>`), wait for CI, merge. v2 users are
  unaffected because their legacy entry points at the `v2.1.1` tag; anyone who
  already installed `paid-ads` sees it disappear on the next refresh, so say so
  in the issue tracker.
- **Wrong release asset:** packaging is deterministic. Rebuild from a clean
  checkout of the same tag; the checksums must match the published
  `SHA256SUMS`. If they do, replace the asset with `gh release upload --clobber`
  **[MUTATES GITHUB]**. If they do not, the tag commit is the problem: ship a
  patch release instead.
- **Website problem:** redeploy the previous Railway deployment
  **[MUTATES WEBSITE]**; the content changes are static, so nothing else needs
  undoing.
- **Users who must stay on v2** follow the pin steps in the README section
  "Upgrading from v2".

## J. Monthly maintenance

- Cliff-tier ledger claims must be re-verified every 30 days. The next due date
  is **2026-12-31**. The weekly Freshness Canary workflow opens an issue when a
  claim is overdue; refresh the claim and source ledgers through
  `/paid-ads:ads research refresh` and the normal PR process.
- Remove the legacy `claude-ads` marketplace entry and the
  `LEGACY_MARKETPLACE_ENTRY_*` allowlist in `tools/release.py` together, in one
  PR, **before 2027-03-01**. From that date `tools/release.py audit` fails until
  both are gone.
