# Publishing Policy

Claude Ads (`paid-ads`) is published as an MIT-licensed public distribution at
`AgriciDaniel/claude-ads`. Public distribution never makes client data,
private credentials, internal review drafts, or unapproved third-party material
public. Repository visibility and any Pages or release-asset visibility must be
checked independently. Each new release, publication, or visibility change
requires explicit maintainer approval and the public-release gates below.

## Classification

### Public-safe

- Original code, schemas, tests, templates, and synthesized operating doctrine.
- Dated citations and links to public official sources.
- Sanitized fixtures that cannot identify a person, client, account, or local
  machine.
- High-level capability and maturity status that matches verification evidence.
- Short quotations within the source license and applicable quotation limits.

### Private

- Client and account exports, IDs, budgets, audiences, creatives, and reports.
- Unreleased internal roadmaps and private issue context.
- Evaluation transcripts or agent task/result packets that contain private
  inputs.
- Private research notes whose redistribution is not approved.

### Restricted: never package or publish

- Credentials, tokens, cookies, OAuth material, signing keys, and secrets.
- Raw captured prompts, leaked prompt corpora, or large third-party excerpts.
- Personal data not explicitly created as a sanitized fixture.
- Local absolute paths, machine state, browser profiles, or session artifacts.
- Third-party code or content without a compatible license and attribution.

## Clean-room rule

All prompts, checklists, control-plane schemas, and implementation modules in
this repository are original public-safe works. External patterns may inform
abstract architectural principles only through clean-room design. Third-party
code, prompts, or corpora must not be copied, closely paraphrased, or committed
without a compatible license and explicit attribution review.

## Public-release gate

Before changing visibility or publishing an artifact:

1. Obtain explicit maintainer approval for that specific repository or artifact.
2. Scan the complete Git history, working tree, generated archives, and release
   metadata for secrets, personal data, private references, and local paths.
3. Verify the source and claim ledgers are verified, schema-valid, and have
   redistribution fields that permit publication.
4. Verify all dependencies and incorporated contributions have compatible
   licenses and notices.
5. Build from a clean checkout; verify the manifest, checksums, and archive
   contents.
6. Run the full local and required remote CI matrix in a fresh context.
7. Confirm public documentation does not advertise disabled capabilities or
   expose private repository URLs in public installation paths.
