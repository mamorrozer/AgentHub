# Third-party notices and licensing status

Last updated: 2026-12-03 (AgentHub v0.3.0-dev)

The licence for AgentHub itself is **TBD**. Nothing here grants a right to redistribute
AgentHub or its bundled components until the owner selects a licence and this file is updated.

## Python packages (bundled as wheels, installed offline)

| Package | Pinned version | Declared upstream licence | Use |
| --- | --- | --- | --- |
| cryptography | 50.0.2 | Apache-2.0 / BSD-3-Clause | Ed25519 authority code under `engine/` |
| cffi | 2.1.1 | MIT-0 (per installed package metadata `License-Expression`) | dependency of cryptography |
| pycparser | 3.12 | BSD-3-Clause | dependency of cffi |

These three wheels are **bundled** under `wheels/` and installed offline by `install.cmd`
(`pip install --no-index --find-links wheels`). Each wheel carries its own licence text in
`.dist-info`; the SBOM records that evidence per component. `--with-deps` is an explicit
opt-in to query PyPI and is not the shipped default.

## Browser runtime (vendored)

| Component | Bundled version | Declared upstream licence | Use |
| --- | --- | --- | --- |
| playwright-core | 1.64.0 | Apache-2.0 | Browser adapter and MCP |

`playwright-core` is vendored under `tools/browser/node_modules/playwright-core`. Its
`LICENSE` and `NOTICE` are retained both in that package directory and under `licenses/`
(`licenses/playwright-core-LICENSE`, `licenses/playwright-core-NOTICE`). The NOTICE
records code derived from the Puppeteer project, also Apache-2.0.

Chromium itself is **not** bundled in this ZIP. `install-browser.cmd` downloads the
Playwright-pinned Chromium build (`chromium-1248`) into the user's Playwright cache;
Chromium's own licence and third-party notices are installed with that browser build.
Node.js is not bundled either; install Node.js 22 LTS separately.

## First-party code under `upstream/`

`upstream/planner`, `upstream/memory` and `upstream/adaptive_execution` are copies of earlier
AgentHub tasks (TASK40/41/42) kept as optional adapters. They are **not** third-party
dependencies and carry the same TBD licence as the rest of the repository.

## Client integrations

- `antigravity/`, `personal/clients/` and `personal/workers/` are AgentHub's own integration
  code, not official distributions of Antigravity, Gemini, Codex, WorkBuddy, OpenCode or Doubao.
- No vendor binary is bundled. `agy`, `codex`, the Doubao desktop app and WorkBuddy must be
  installed and logged in by the user; `AGENTHUB_AGY_EXE` / `AGENTHUB_CODEX_EXE` can point at them.
- Product and company names are trademarks of their respective owners. No affiliation or
  endorsement is claimed.
- No credentials, cookies, tokens, account data, private signing keys or login state are included.

## Assets

No screenshots are included in this candidate. Confirm provenance of any assets added before public release. The two projects under
`projects/` (`imp__ext_sample`, `V14词频统计`) are synthetic fixtures written for this repository;
they contain no personal data.

## Before public release

1. The owner selects the repository licence and adds a `LICENSE` file.
2. Re-check each pinned package's licence metadata for the exact version.
3. Confirm the staging tree has no client binary, private path, credential or internal run
   evidence — build it with `scripts/build_release.py` and inspect `MANIFEST.json` /
   `SHA256SUMS`; `scripts/release_guard.py` remains a hygiene check.
4. Treat an automated scan as a hygiene check only. It is **not** a rights or licence review.
