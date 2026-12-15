# AgentHub Module Map & Deep Repository Layout Governance

> Scope: `r17/a07-r2-deep-layout` (based on `r17/integration` `6a506de`, continuing `e6b39ca`, product version `0.6.1-preview-candidate`), extended by `r17/d06-product-layout` (showcase site moved into `docs/website/`).
> Goal: Converge the GitHub repository root from **95 entries -> 26 entries** (72.6% reduction) so visitors immediately see `README.md` and the product showcase, while preserving 100% runtime stability, `VERSION.json` component contracts, `source_digest` integrity, release hygiene (`release_guard.py`), and AF05 data-root migration compatibility.

---

## 1. Converged Root Directory Structure (26 Tracked Entries)

### Directories (10)
| Directory | Purpose |
|---|---|
| `.github/` | GitHub Actions CI workflows (`offline.yml`, `release-check.yml`, `pages.yml`) |
| `adapters/` | External client & worker adapters (`adapters/antigravity/`, `adapters/client_integration/`) |
| `config/` | Policies, MCP templates (`config/templates/`), N03 panel template (`config/panel/`), report templates (`config/report_templates/`), L05 fixtures (`config/fixtures/l05/`), N04 assets (`config/n04/{payloads,workflows,task_tools}`), `config/config.example.json` |
| `docs/` | Active documentation, `docs/MODULE_MAP.md`, `docs/AGENTHUB_CAPABILITIES.md`, `docs/assets/`, `docs/leader/`, `docs/licenses/`, `docs/releases/`, `docs/archive/`, `docs/host_lifecycle_evidence/`, `docs/security_qualification/`, and the GitHub Pages showcase site `docs/website/` |
| `scripts/` | Build (`build_release.py`), guard (`release_guard.py`), manifest (`build_version_manifest.py`), acceptance (`accept_candidate.py`), and secondary Windows launchers (`scripts/bin/*.cmd`) |
| `src/` | All 34 core Python packages + `src/agenthub_roots.py` |
| `tests/` | Core offline & regression test suite (`unittest`, Playwright browser regression) |
| `tools/` | Operational bundles (`browser`, `l03`, `local_bridge`, `af05_migration`, `leader_connect`, `g02_benchmark`, `config_lint`, `engineering_ops`) |
| `ui/` | Unified 8-view console frontend + `ui/devops/` static UI |
| `wheels/` | Pinned offline Python wheels (`cryptography`, `cffi`, `pycparser`) |

### Root Files (16)
- **GitHub Landing & Governance**: `README.md`, `README.en.md`, `START_HERE.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `AGENTS.md`, `LICENSE`, `THIRD_PARTY_NOTICES.md`, `.gitignore`
- **Identity & Dependencies**: `VERSION.json`, `requirements.lock`
- **Python Authorities & Bootstrap**: `agenthub_data_root.py` (W06 single data-root authority anchored at install root), `sitecustomize.py` (automatic `sys.path` bootstrap for `src/` and `adapters/*/src`, preserving cross-version shadow detection)
- **Headline Windows Launchers**: `install.cmd`, `start.cmd`, `agenthub-mcp.cmd` (15 secondary launchers live in `scripts/bin/*.cmd`; `build_release.py` materializes thin root forwarding `.cmd` shims in release ZIPs for 100% installed-copy backward compatibility)

---

## 2. Core Component Registry (`src/agenthub_runtime/profile.py` & `VERSION.json`)

| Component ID | Module / Package | Path | Entry Point | Role |
|---|---|---|---|---|
| `controller` | `personal.controller.controller` | `src/personal/controller` | `src/personal/controller/mcp_server.py` | Controller / MCP 控制面 (21 `agenthub_*` tools) |
| `panel` | `personal.panel.server` | `src/personal/panel` | `src/personal/panel/server.py` | Panel HTTP console |
| `gateway` | `personal.mcp.gateway` | `src/personal/mcp` | `src/personal/mcp/gateway.py` | Local MCP gateway |
| `l01` | `l01` | `src/l01` | `src/l01/bootstrap.py` | L01 Worker contracts & authority |
| `l02` | `workspace.l02_bridge` | `src/workspace/l02_bridge` | `src/workspace/l02_bridge/gateway.py` | L02 Workspace / Computer Use bridge |
| `l03` | *(Node.js)* | `tools/l03` | `tools/l03/package.json` | L03 unified tool gateway (Browser + Local Bridge) |
| `l04` | `l04_collab` | `src/integration/l04_collab/l04_collab` | `src/integration/l04_collab/l04_collab/orchestrator.py` | L04 collaboration orchestrator |
| `l05` | `app.l05` | `src/app/l05` | `src/app/server/l05_server.py` | L05 8-view console HTTP server & UI bridge |
| `ux` | `agenthub_ux` | `src/agenthub_ux` | `src/agenthub_ux/panel_api.py` | P03 usage layer / launcher / onboarding UI |
| `engine` | `engine.agenthub` | `src/engine` | `src/engine/agenthub.py` | Synthesis execution engine & acceptance |
| `runtime` | `agenthub_runtime` | `src/agenthub_runtime` | `src/agenthub_runtime/doctor.py` | N01 version source of truth, `source_digest`, `doctor` |
| `n02` | `n02` | `src/n02` | `src/n02/cli.py` | N02.1 controlled task ledger, approval & epoch gate |
| `n03` | `agenthub_n03` | `src/agenthub_n03` | `src/agenthub_n03/cli.py` | N03 AI client MCP onboarding wizard |
| `n04` | `n04_workflows` | `src/n04_workflows` | `src/n04_workflows/cli.py` | N04 engineering collaboration workflows |
| `n04b` | `n041_bridge` | `src/n041_bridge` | `src/n041_bridge/adapter.py` | N04.1 task bridge adapter |
| `n05` | `agenthub_cost` | `src/agenthub_cost` | `src/agenthub_cost/cli.py` | N05 low-cost mode & metering |

Additional core packages under `src/`:
- `src/agenthub_orchestration/` (R17 two-layer orchestration core)
- `src/agenthub_workers/` (Worker MCP `agenthub_mcp.py`, 9 `ah_*` tools, quota, owner lease, routing)
- `src/agenthub_onboarding/`, `src/agenthub_install/`, `src/agenthub_host/`, `src/agenthub_model_router/`, `src/agenthub_projects/`, `src/agenthub_project_identity/`, `src/agenthub_task_center/`, `src/agenthub_context/`, `src/agenthub_integration/`, `src/agenthub_collab_ui/`, `src/agenthub_devops/`, `src/agenthub_ext/`, `src/agenthub_codex/`
- `src/modules/` (`s05_browser_workspace`, `s08_desktop_workspace`), `src/testing_studio/`, `src/token_saver/`, `src/upstream/`, `src/k01/`, `src/aa04_manual_collab/`, `src/agenthub_roots.py`

---

## 3. Compatibility & Safety Mechanisms

1. **Zero-Config Python Import Bootstrap (`sitecustomize.py` + `.venv` `.pth` + `tests/__init__.py`)**:
   - `sitecustomize.py` at repo root inserts `src/`, `src/integration/l04_collab/`, `adapters/client_integration/src/`, and `adapters/antigravity/src/` immediately *after* the root entry in `sys.path`, preserving N01 cross-version `PYTHONPATH` shadow detection.
   - `src/agenthub_install/venv_build.py` writes `agenthub_paths.pth` into `.venv/Lib/site-packages/` during `install.cmd`.
   - `agenthub_data_root.py` remains at repo root so `app_root()` stays anchored to the install root.
2. **Release ZIP Launcher Shims (`scripts/build_release.py`)**:
   - The 15 secondary `.cmd` scripts live in `scripts/bin/` in the Git repository.
   - `build_release.py` automatically materializes thin root forwarding `.cmd` shims (`@call "%~dp0scripts\bin\<name>.cmd" %*`) in every staged release ZIP so installed copies, `accept_candidate.py`, and existing user workflows remain 100% compatible.
3. **AF05 Data-Root Migration Compatibility**:
   - `src/n02/config.py` and `src/n02/controller.py` resolve both `src/` + `config/n04/` and legacy root layouts while keeping external data-root schemas (`engineering/{task_tools,payloads,workflows}`, `.ahmig/authorization_epoch.json`) unchanged.
4. **README, GitHub Pages & Architecture Assets**:
   - Visual showcase assets (`agenthub-console-preview.svg`, `agenthub-workbench.jpg`, `agenthub-testing.jpg`, `agenthub-architecture.png`) are centralized under `docs/assets/`.
   - The static showcase site lives in `docs/website/` (A09-R2 built it at the repo root as `website/`; D06 moved it, so no new top-level root entry is spent on the site).
   - Deployment stays branch-layout independent: `.github/workflows/pages.yml` assembles `_site` from `docs/website/`, copies images from `docs/assets/`, and publishes to the project subpath `https://mamorrozer.github.io/AgentHub/` only when the manual `confirm_publish=publish` input is given.
   - Version / build id have one authority (`VERSION.json`), capability stages have one authority (`docs/AGENTHUB_CAPABILITIES.md`); `docs/website/status.json` only distributes those numbers through `docs/website/scripts/showcase_sync.py --check`.
