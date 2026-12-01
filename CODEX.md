# Paid Ads (Claude Ads) Codex Instructions

Read and follow `AGENTS.md`; it is the canonical portable repository contract.
Use `plugins/paid-ads/skills/ads/SKILL.md` as the product entrypoint, load
detailed skills and references only after routing, and use
`plugins/paid-ads/skills/ads/agents/openai.yaml` for Codex-facing skill
interface metadata.

Live advertising-account writes remain separately capability-gated and require
the full mutation contract even when repository mutation is authorized.
