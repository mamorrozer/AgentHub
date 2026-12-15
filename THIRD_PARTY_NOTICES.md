# Third-party notices and licensing status

Last updated: 2026-12-15 (AgentHub v0.6.1-preview candidate, build `v061-r15-785e6d8e`)

AgentHub's own source is released under the **MIT License**: see the root `LICENSE`
(`SPDX: MIT`, `Copyright (c) 2026 AgentHub Contributors`). The release guard reads the same
file and reports `LICENSE_OK` / `MIT declared`; an official build (`--edition official`)
refuses a tree that has no recognised `LICENSE`.

MIT covers AgentHub's first-party code only. Every bundled or vendored third-party component
keeps its own licence and notices, listed below; where the terms differ, the third-party terms
govern that component. **Declaring MIT does not mean that the ownership, provenance or
redistribution terms of every third-party component have been verified.** The per-component
review status is recorded here, and the remaining owner actions are listed at the end.

## Python packages (bundled as wheels, installed offline)

| Package | Pinned version | Declared upstream licence | Use |
| --- | --- | --- | --- |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause (`LICENSE.APACHE` + `LICENSE.BSD` in the wheel) | Ed25519 authority code under `engine/` |
| cffi | 2.1.1 | MIT-0 (`License-Expression` in the wheel metadata) | dependency of cryptography |
| pycparser | 3.12 | BSD-3-Clause (`License-Expression` in the wheel metadata) | dependency of cffi |

These three wheels are **bundled** under `wheels/` and installed offline by `install.cmd`
(`pip install --no-index --find-links wheels`). Each wheel carries its own licence text in
`.dist-info`, and the hashes pinned in the release guard are checked at build time.
`--with-deps` is an explicit opt-in to query PyPI and is not the shipped default.

The licence column above was re-read from each pinned wheel's `.dist-info/METADATA` on
2026-12-15; it is not inferred from a package index or from a later version.

## Browser runtime (vendored)

| Component | Bundled version | Declared upstream licence | Use |
| --- | --- | --- | --- |
| playwright-core | 1.64.0 | Apache-2.0 | Browser adapter and MCP |

`playwright-core` is vendored under `tools/browser/node_modules/playwright-core` (115 files,
each pinned by SHA-256 in `tools/browser/NODE_MODULES_SHA256.txt`). Its `LICENSE` and `NOTICE`
are retained both in that package directory and under `docs/licenses/`
(`docs/licenses/playwright-core-LICENSE`, `docs/licenses/playwright-core-NOTICE`). The NOTICE records
code derived from the Puppeteer project, also Apache-2.0.

The vendored tree also keeps the upstream third-party evidence that ships with the package, so
the notices travel with the code instead of being summarised away:

| File | Covers |
| --- | --- |
| `playwright-core/ThirdPartyNotices.txt` | bundled third-party components |
| `playwright-core/lib/serverRegistry.js.LICENSE` | generated server bundle |
| `playwright-core/lib/utilsBundle.js.LICENSE` | generated utility bundle |
| `playwright-core/lib/webp_codec.LICENSE` | WebP codec in the generated bundle |

The four files listed above, together with `playwright-core/LICENSE` and
`playwright-core/NOTICE`, are part of the pinned 1.64.0 tree recorded in
`tools/browser/NODE_MODULES_SHA256.txt`; the release guard refuses a tree where any of them is
missing or changed, and `scripts/release_guard.py` also refuses a `THIRD_PARTY_NOTICES.md` that
stops naming them.

Chromium itself is **not** bundled in this ZIP. `install-browser.cmd` downloads the
Playwright-pinned Chromium build (`chromium-1248`) into the user's Playwright cache; Chromium's
own licence and third-party notices are installed with that browser build. Node.js is not
bundled either; install Node.js 22 LTS separately.

## First-party copies kept under `upstream/` and vendor directories

`upstream/planner`, `upstream/memory`, `upstream/adaptive_execution`, `upstream/task27`,
`upstream/task28`, `client_integration/vendor/task27_src/` and `aa04_manual_collab/` are copies
of earlier AgentHub tasks (TASK27/28/40/41/42 and AC05) kept as optional adapters or
integration code. They are **not** third-party dependencies and carry the same MIT terms as the
rest of the repository. The AC05 copy's source and vendored per-file hashes are recorded in
`VENDORED_PROVENANCE.json`.

## Client integrations

- `antigravity/`, `personal/clients/` and `personal/workers/` are AgentHub's own integration
  code, not official distributions of Antigravity, Gemini, Codex, WorkBuddy, OpenCode or Doubao.
- No vendor binary is bundled. `agy`, `codex`, the Doubao desktop app and WorkBuddy must be
  installed and logged in by the user; `AGENTHUB_AGY_EXE` / `AGENTHUB_CODEX_EXE` can point at them.
- Product and company names are trademarks of their respective owners. No affiliation or
  endorsement is claimed.
- No credentials, cookies, tokens, account data, private signing keys or login state are included.

## Images and screenshots

Three first-party image files are tracked under `docs/assets/`:

| File | What it is | Status |
| --- | --- | --- |
| `agenthub-console-preview.svg` (1200×620) | Hand-drawn vector layout mockup | Not a capture of a running build; shows layout direction only, not accepted functionality |
| `agenthub-workbench.jpg` (1440×1020) | Console capture from the v0.4.2-preview period (2026-12-07) | Historical: the version badge inside the image still reads `v0.4.2-preview-candidate` |
| `agenthub-testing.jpg` (1440×960) | S07 testing-studio capture from the same period | Historical: shows synthetic/demo test runs, not current results |

The two JPGs are kept as layout reference only. They are not current v0.6.1 UI, not acceptance
evidence, and their demo project names or synthetic cases must not be read as current results.
All three assets are AgentHub's own; no third-party photograph, icon set or font is embedded.
On review of the tracked files, the captures show loopback addresses, demo project names and
synthetic task names; re-confirm before public release that no personal path, account name or
credential is visible, and re-caption or replace them if current-build captures are added.

## Before public release

1. The MIT declaration is in place; confirm the copyright-holder line
   (`Copyright (c) 2026 AgentHub Contributors`) with the owner before the first official build.
2. Re-check each pinned package's licence metadata for the exact bundled version.
3. Confirm the staging tree has no client binary, private path, credential or internal run
   evidence — `scripts/build_release.py` refuses such a tree automatically, and
   `scripts/release_guard.py --mode package` reproduces the same checks for review.
4. Treat an automated scan as a hygiene check only. It is **not** a rights or licence review,
   and it does not make the third-party ownership review complete.
5. Keep the `playwright-core` `LICENSE`, `NOTICE`, `ThirdPartyNotices.txt` and three
   `lib/*.js.LICENSE` sidecars in the tree; they are part of the pinned vendored evidence, not
   documentation that may be dropped when trimming the package.
