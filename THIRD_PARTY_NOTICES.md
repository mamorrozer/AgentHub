# Third-party notices and licensing status

Last updated: 2026-12-02 (V1.4.2 RC1.2 candidate)

The licence for AgentHub itself is **TBD**. Nothing here grants a right to redistribute
AgentHub or its bundled components until the owner selects a licence and this file is updated.

## Python packages (optional, installed by `install.cmd --with-deps`)

| Package | Pinned version | Declared upstream licence | Use |
| --- | --- | --- | --- |
| cryptography | 50.0.2 | Apache-2.0 / BSD-3-Clause | Ed25519 authority code under `engine/` |
| cffi | 2.1.1 | MIT-0 (per installed package metadata `License-Expression`) | dependency of cryptography |
| pycparser | 3.12 | BSD-3-Clause | dependency of cffi |

Packages are **not vendored**; they are installed from PyPI into the user's own `.venv`.
The authoritative licence text ships with each installed package. Verify the exact version
metadata before publishing a binary distribution.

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
   evidence — see `audit/DISTRIBUTION_FILE_REVIEW.csv` and `audit/LICENSE_TBD.md`.
4. Treat an automated scan as a hygiene check only. It is **not** a rights or licence review.
