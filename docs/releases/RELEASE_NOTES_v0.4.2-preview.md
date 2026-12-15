# AgentHub v0.4.2-preview Release Notes

- **Version**: `0.4.2-preview` (`0.4.2-preview-candidate`)
- **Build ID**: `v042-20261207-FINAL`（AD02 + AD04 Final Hardening）
- **Channel**: `preview`
- **LICENSE_STATUS**: `UNRESOLVED_PENDING_OWNER_DECISION`
- **RELEASE_ELIGIBILITY**: `CANDIDATE_INTERNAL_ONLY` (no `LICENSE` file in tree; public distribution requires owner license selection)

## AD04 Final Hardening (2026-12-07)

Closes the four residuals from the independent review (`PASS_WITH_RESIDUALS`).

**F-02 · identity must be verifiable.** `source_digest` missing, empty, wrong type or
malformed is now fail-closed. `agenthub_runtime.version.digest_problem()` is the single
source of truth; `runtime_switch` (register + activate) and `runtime_doctor` both call it.
Clearing the field no longer disables integrity checking — `activate` refuses with
`SWITCH_REFUSED` / exit 2, and `doctor` reports `SOURCE_DIGEST_INVALID`.

**F-01 · probe artefacts leave the program root.** `probe-c` now compiles into
`<data_root>/probe/af04_cprobe` (falling back to `%TEMP%` when no data root resolves).
An explicit `--target` inside the program root is refused with `PROGRAM_ROOT_WRITE`
before any file is written.

**F-03 · synthetic fallback removed, not faked.** `ui/core.js` no longer cascades to the
non-existent `/data/synthetic-model.json`; the synthetic branch raises a clear error.
The error page no longer offers a "load synthetic sample" button. This matches what
`ui/views.js` already documented: the release package does not ship synthetic samples.

**F-04 · E2E API checks are real now.** `verify_install.py` obtains `l05_session` from
`/`, then requires HTTP 200 plus JSON schema and business fields on every endpoint.
401/403/404 all fail. The previous version treated 401 as "endpoint exists and is
protected", which was wrong — those endpoints are 404 `UNKNOWN_API`.

**Regression.** `tests/test_ad04_identity_and_probe.py` adds 19 cases.
Personal suite: 399 tests OK / 5 skipped.

## AD02 Digest Fix (2026-12-07)

Independent acceptance of the 2026-12-06 candidate was **NO-GO**: `install.cmd` wrote
`.af04_state/install_checkpoint.json` and `start.cmd` rewrote `config/panel_port.json`,
and both were counted as immutable source, so a stock install reported
`SOURCE_MODIFIED`, three N01 tests failed, and `runtime_switch activate` raised a
bare `ValueError`.

Fixed in this build:

1. `agenthub_runtime/version.py` excludes the runtime writers by exact path
   (`.af04_state`, `.af04_backup`, `.ahmig`, `config/panel_port.json`,
   `config/collab_entry.json`, `config/migration.json`, both `TEST_RESULTS.json`,
   `tools/local_bridge/config/{demo,projects}.json`, and a `git worktree`'s `.git`).
   The whole `config/` directory is **not** excluded: `authority_policy.json`,
   `quota_policy.json`, `worker_policy.json` and `clients.n03.json` stay protected.
2. `runtime_switch` refuses drift with a structured
   `agenthub.runtime.switch-error/1` document and exit code 2 instead of a traceback,
   and never activates after a failed integrity check.
3. `personal/controller/mcp_server.py` forces UTF-8 on stdout/stderr. On a Chinese
   Windows host the default cp936 encoding turned `ensure_ascii=False` Chinese into
   GBK bytes and broke the MCP stdio channel (pre-existing defect, reproduced on the
   untouched development tree).
4. `release_guard.py` gained `DENY_REASONS`; a build now refuses to run when any
   `DENY_PATHS` entry lacks a category and reason, and `MANIFEST.json` carries
   `excluded_detail` plus the digest exclusion snapshot.
5. `clean_k07` seeds `projects.json` from `projects.example.json` so a clean
   checkout can be packaged.

Verified on the installed copy of this ZIP: `source_digest` equals the recorded
value after install, first start, second start, doctor, `runtime_switch` and
`run_tests`; `runtime_doctor` reports `OK`; `run_tests.cmd` exits 0.

## Key Closure Fixes (from v0.4.1 / v0.4.2-pre-closure)

1. **Program-Root Read-Only Contract (P0-3 / AH-003)**:
   - S06 (`agenthub_context`), S07 (`testing_studio`), S09 (`agenthub_devops`), and S05 (`s05_browser_workspace`) now resolve all mutable state strictly under `<data_root>` (`context/`, `testing_studio/`, `devops/`, `s05/`) and never write into the program root.
2. **Clean First-Run Onboarding (P0-1 / AH-001)**:
   - `scripts/v040_bootstrap.py` registers `v030-demo` via S03 (`ensure_demo_project`) with active `read_only` grant, U07 identity, K07 policy, and N02 allowlist so `/api/v040/model` and `/projects` immediately show the demo project without orphans or duplicates.
3. **Real Unified Console & Navigation (P0-2 / AH-002, AH-015)**:
   - Removed synthetic `未接入 T01` placeholders and fake scan/draft previews in `ui/index.html`, `ui/app.js`, `ui/core.js`, `ui/views.js`.
   - Wired real S03 import, S02 draft compose/validate/write, S06 live context overview, and direct navigation links to `/projects`, `/task_center.html`, `/testing.html`, `/devops.html`, `/collab.html`, and `/integration.html`.
4. **Safe Projection, Grant Enforcement & Approved Writeback (P1-1, P1-7, P1-8 / AH-005, AH-011, AH-012, AH-014)**:
   - `GET /api/v040/model` is strictly read-only (zero disk writes) with 10s probe caching.
   - `project_bridge._sync_view` excludes secrets (`.env`, `*.pem`, `*.key`, `credentials*.json`), VCS (`.git`), deps (`node_modules`), venvs, `.agenthub_personal`, and symlinks/junctions, with incremental `.view_manifest.json` caching and real S03 `goal`/`synthetic` metadata.
   - Enforced S03 `grants.check_access` across `project_bridge`, `agenthub_task_center.drafts`, `src/n02/cli.py`, and `agenthub_ux.panel_api`.
   - Added `agenthub_integration.writeback` (`plan_writeback`, `apply_writeback`, `rollback_writeback`) with S03 write-grant checks, local console guard, conflict detection, and byte-for-byte backup/rollback.
5. **S06 Context, S02 Drafts & S07 Interactive Testing (P1-2, P1-3, P1-6 / AH-006, AH-007, AH-010)**:
   - S06 resolves project IDs to real project directories and indexes project docs/metadata (`sources > 0`).
   - S02 draft composition excludes deps/secrets before limits, includes `inputs/`, `files/`, `docs/`, root `.md/.txt`, and generates `docs/agenthub_project_brief.md` inside `_n02_views` when needed.
   - S07 `POST /api/l05/testing/*` and `GET /api/l05/testing/coverage` are mounted with L05 session/CSRF protection.
6. **Test Isolation & Regression Gate (P1-4, P1-5 / AH-008, AH-009)**:
   - `run_tests.cmd` isolates all test runs in a unique temporary test root (`AGENTHUB_DATA_ROOT_MODE=test`) and runs `tests/`, `antigravity/tests/run_tests.py`, and `tools/af05_migration/tests`.
   - Added `tests/test_closure_*.py` covering onboarding, read-only program root, safe projection, grants, writeback, context, testing, devops, performance, and security hardening.
7. **Security Hardening (AH-017)**:
   - Unified `Path.resolve().is_relative_to()` checks in `l05_server.py`, server-derived OS approver on `grant-revoke`, and `"unknown"` state mapping in `agenthub_task_center/model.py`.

## Known Limitations & Non-Goals

- **License**: `LICENSE` is not yet selected (`UNRESOLVED_PENDING_OWNER_DECISION`). Public distribution requires owner license selection (`LICENSE` + `NOTICE` if Apache-2.0).
- **Online Workers / Codex**: Disabled by default (`enabled=false`, budget `0`, fail-closed `RUNTIME_NOT_INSTALLED`). 5 external-codex-dependent tests are skipped when `AGENTHUB_CODEX_EXE` is not configured.
- **Local Execution**: Runs under the current user's OS permissions (not an OS sandbox).
- **S08 Desktop**: `SIMULATED_GUEST` only; real Windows VM and real online browser sessions are not verified in this candidate.
