# Third-Party Notices

Claude Ads (`paid-ads`) is MIT-licensed. Product names, APIs, documentation,
public issues, pull requests, and referenced repositories remain the property
of their respective owners and are not relicensed by this repository.

## Design and research provenance

- Anthropic's public skill-creator material is Apache-2.0 at the skill level. It
  informed progressive disclosure, trigger evaluation, and deterministic helper
  guidance; Claude Ads prompts, schemas, and implementation are original.
- Community issues and pull requests referenced during maintenance are evaluated
  independently; external code or prose is not copied without license and
  contributor-attribution review.

## Runtime and development dependencies

Dependencies are installed from their upstream publishers and retain their own
licenses:

- Requests: Apache-2.0.
- urllib3: MIT.
- Playwright for Python: Apache-2.0.
- Cryptography: Apache-2.0 or BSD-3-Clause.
- Pillow: MIT-CMU.
- ReportLab and WeasyPrint code: BSD-3-Clause. ReportLab wheels also include
  DarkGarden under GPL-2.0-or-later with a document-embedding exception and
  Bitstream Vera font terms.
- Matplotlib: the Matplotlib 1.3+ license (`LicenseRef-Matplotlib-1.3`), plus
  bundled font/style/colormap notices including OFL-1.1, Apache-2.0, MIT, and
  BSD-style terms.
- Pyphen: GPL-2.0-or-later OR LGPL-2.1-or-later OR MPL-1.1 alternatives, with
  language-specific dictionary terms.
- PyYAML and pytest: MIT.

Exact pinned dependency versions and hashes are maintained in the repository
lockfiles (`plugins/paid-ads/requirements.lock` and `requirements-dev.lock`).
Inspect the upstream package metadata for full transitive license texts before
redistribution.

## Platform interfaces

Google, Meta, YouTube, LinkedIn, TikTok, Microsoft, Apple, Amazon, Reddit,
Pinterest, Snapchat, and X names and APIs are third-party products. Capability
references document interoperability and do not imply affiliation, endorsement,
or permission to bypass platform terms, access controls, policies, or review.
