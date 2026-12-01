# Regulatory Compliance Requirements

**Verified:** 2026-12-01
**Refresh tier:** cliff (30d) | api_policy (90d)
**Refresh:** event-driven; re-check within 30 days of an applicable effective date. The EU AI Act Article 50(2) marking grace period ends on **2 December 2026**; cliff ledger entries next due 2026-12-31
**Scope:** issue spotting and evidence collection, not legal advice

Do not apply a global checklist before establishing jurisdiction, role, data
flow, audience, product, and creative provenance. Laws and regulator guidance
change; a stale state-count table is not a compliance system.

## Intake

Capture:

- Advertiser, controller/business, processor/service-provider, agency, platform,
  and AI provider/deployer roles.
- Audience and operational geographies, including excluded locations.
- Product category, claims, endorsements, political content, and age exposure.
- Data collected, inferred, uploaded, disclosed, sold/shared, retained, and deleted.
- Consent, opt-out, preference-signal, access/deletion, and vendor-contract flows.
- AI-generated or manipulated text, image, audio, and video provenance.
- Applicable counsel decisions, regulator correspondence, and platform approvals.

Missing jurisdiction or data-flow evidence produces `needs_input`, not a pass.

## Current primary sources

| Area | Source | Retained fact |
| --- | --- | --- |
| EU AI Act | `eu-ai-act-article-50-official`: [European Commission transparency code](https://digital-strategy.ec.europa.eu/en/policies/code-practice-ai-generated-content), `eu-ai-act-article-50-faq-official`: [Commission Article 50 FAQ](https://digital-strategy.ec.europa.eu/en/faqs/transparency-obligations-under-article-50-ai-act), `eu-digital-omnibus-ai-regulation-2026-1744-official`: [Regulation (EU) 2026/1744](https://eur-lex.europa.eu/eli/reg/2026/1744/oj/eng), and [Regulation (EU) 2024/1689](https://eur-lex.europa.eu/eli/reg/2024/1689/oj) | Article 50 transparency obligations apply from 2 August 2026; scope differs for providers and deployers; the limited grace period under Regulation (EU) 2026/1744 for Article 50(2) marking/detection on pre-August 2026 generative systems ended **2 December 2026**; the same regulation's added Article 5 prohibitions (AI used to generate non-consensual intimate imagery or child sexual abuse material) apply from **2 December 2026**, and Annex III high-risk obligations move to **2 December 2027** (`cliff`, `CLM-0106`) |
| Digital Services Act | `eu-dsa-official`: [European Commission DSA overview](https://digital-strategy.ec.europa.eu/en/policies/digital-services-act) | Ads must be identifiable and include information about who placed them and why they are shown; platform duties differ by service type (`CLM-0107`) |
| California privacy | `cppa-regulations-official`: [CPPA laws and regulations](https://cppa.ca.gov/regulations/) | Adopted and proposed packages are distinct; consult the effective text rather than commentary (`CLM-0108`) |
| Health information | `hhs-tracking-guidance-official`: [HHS tracking guidance](https://www.hhs.gov/hipaa/for-professionals/privacy/guidance/hipaa-online-tracking/index.html) | HIPAA-regulated entities must assess tracking technologies when collected or disclosed information includes PHI; the page records a court-vacated portion of earlier guidance (`CLM-0109`) |
| US endorsements | `ftc-endorsement-guides-official`: [FTC Endorsement Guides FAQ](https://www.ftc.gov/business-guidance/resources/ftcs-endorsement-guides-what-people-are-asking) | Material connections and non-typical result claims require context-appropriate, clear disclosure/substantiation analysis (`CLM-0110`) |

The cited Article 50 transparency date is in effect. The limited grace period
under Regulation (EU) 2026/1744 (Digital Omnibus on AI, of 8 July 2026, Official
Journal 24 July 2026) for providers of generative systems placed on the market
before 2 August 2026 to comply with Article 50(2) marking ends on **2 December
2026**; from that date Article 50(2) applies to those systems as well
(`CLM-0106`). The same regulation adds Article 5 prohibitions, which apply from
2 December 2026, on AI systems used to generate non-consensual intimate imagery
or child sexual abuse material, and moves Annex III high-risk obligations to
2 December 2027. These two dates were cross-checked against secondary legal
summaries because EUR-Lex could not be fetched on 2026-12-01; confirm the
operative text before relying on them. Do not convert Article 50 into a claim that every AI-assisted
advertisement requires the same label. Check the actor, output type, use,
exceptions, final Commission guidance, and platform implementation.

## Platform-enforced regulatory hooks (verified 2026-12-01)

- **Google Ads `contains_eu_political_advertising`:** API enforcement active
  since 2026-04-01 and streamlined in API `v26` (`CLM-0226`). Verify political
  declaration state on all EU-targeted campaigns before edits or launches.
- **Google Consent Mode v2 (EEA 4-parameter CMP):** Verify active CMP signaling
  for `ad_storage`, `analytics_storage`, `ad_user_data`, and
  `ad_personalization` for EEA traffic, and review Conversion Value Rules so
  value adjustments do not violate regional consent or sensitive-audience rules.
- **Microsoft consent signals:** The Conversions API documents an optional
  event-level `adStorageConsent` field (`G` or `D`; events default to granted)
  (`CLM-0011`). Verify CMP consent reaches that field for CAPI events. The
  ledger no longer cites a UET Consent Mode `ad_storage` requirement for EEA,
  UK, and Switzerland because the cited UET guide does not document it; verify
  it against Microsoft's current help page before scoring.
- **LinkedIn `politicalIntent` (from 2026-12-15):** EU-targeted LinkedIn
  campaigns created without a political intent declaration are rejected with
  `400` (`CLM-0217`). Verify the declaration on every EU-targeted campaign.

## Data and privacy review

Map each event and audience field from collection to destination. For each step,
record purpose, legal basis or permission relied upon, consent state, sensitive
status, recipient, retention, deletion, security, and user-control mechanism.

Verify the actual applicable law and effective regulation for each jurisdiction.
Do not use a remembered count of US state privacy laws or a generic "GDPR/CCPA
compliant" label as evidence. Test preference signals and opt-outs end to end,
including downstream suppression and proof visible to the operator.

## Sensitive and regulated contexts

Escalate to counsel or the accountable compliance owner when the flow can include
health, financial, precise location, biometric, neural, child/teen, political,
employment, housing, credit, immigration, or other legally sensitive data.

For HIPAA-regulated entities and business associates, inspect HHS's current
tracking guidance and the court-order note on that page. Do not claim that every
visit to a public health-information page is PHI, and do not assume a privacy
notice alone authorizes disclosure.

## Claims, endorsements, and AI media

- Keep substantiation for express and implied objective claims.
- Disclose material connections in a way ordinary viewers can notice and understand.
- Compare testimonial results with generally expected results; a vague disclaimer
  does not repair an otherwise misleading impression.
- Preserve AI provenance and platform labels; assess Article 50 and local rules
  against the exact output and role.
- Review political and public-interest content under current election, platform,
  and jurisdiction rules before launch.

## Finding and escalation contract

Each finding states jurisdiction, actor, data/creative flow, current primary
source, observed evidence, applicability rationale, result, confidence, exposure,
owner, remediation, and re-check date. Keep legal exposure separate from account
health scoring.

Block a mutation when required consent/authorization, counsel decision,
certification, disclosure, data minimization, or jurisdiction evidence is absent.
Use `unknown` for unresolved applicability. Claude Ads may identify and document
the issue; the accountable owner or qualified counsel makes the legal decision.
