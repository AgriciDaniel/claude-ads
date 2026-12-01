# Paid Ads (`paid-ads` v3.0.0)

Portable paid-media audit and operations plugin for Google, Meta, YouTube, LinkedIn, TikTok, Microsoft, Apple, Amazon, Reddit, Pinterest, Snapchat, and X.

## Capabilities

- Forgiving UI-CSV, Google Ads GAQL, and API export ingestion
- Deterministic waste diagnostics, attribution checks, and MER math
- Tier-1 scored health checks for Google Ads and Meta Ads
- Versioned JSON reports and capability-gated account change workflows

## Installation

Install directly in Claude Code:

```text
/plugin install paid-ads --marketplace agricidaniel/claude-ads
```

If you already added this marketplace, run `claude plugin marketplace update ai-marketing-hub-claude-ads` first; a stale cached copy otherwise reports the marketplace as already added and then `Plugin paid-ads not found`.

Plugin commands are namespaced: `/paid-ads:ads ...` (for example `/paid-ads:ads audit google`). Standalone installs use `/ads ...`. Upgrading from the v2 `claude-ads` plugin? Follow [Upgrading from v2](https://github.com/AgriciDaniel/claude-ads#upgrading-from-v2).

To add the optional local Python runtime for deterministic CLI scoring and PDF reporting, run:

```bash
bash install.sh --deps-only
```

For `claude.ai`, upload the single-root `paid-ads-3.0.0-claude-ai-skill.zip` archive from the release assets (`ads/SKILL.md` at the root with nested `ads/references/*` and `ads/skills/ads-*/SKILL.md`, portable Markdown skills and references only, with no Python files). `claude.ai` registers the root `ads` skill only; the nested skills are reached through it, not triggered separately. In `claude.ai` chat, use `<=25`-row inline arithmetic with explicit totals, or upload `diagnose_portable.py` into Code Execution. That script is not in the Skill ZIP: take it from the full release archive `paid-ads-3.0.0.zip` at `plugins/paid-ads/scripts/diagnose_portable.py`. Local `--no-deps` or checkout users can run `scripts/diagnose_portable.py` directly. It mirrors the package's core checks, fails closed on mixed currencies, abstains on keyword exports, and a parity test enforces the outputs it shares with `claude-ads-core`.
