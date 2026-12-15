<div align="center">
  <h1>AgentHub</h1>
  <p><strong>A personal AI workbench for local development projects</strong></p>
  <p>Bring projects in, prepare task drafts, approve execution yourself, and keep context and result evidence on your machine.</p>
  <p><code>Windows</code> · <code>Local-first</code> · <code>Cost-aware</code> · <code>Evidence-driven</code> · <code>Preview</code></p>
  <p>
    <a href="START_HERE.md">Getting started</a> ·
    <a href="docs/AGENTHUB_CAPABILITIES.md">Capabilities</a> ·
    <a href="docs/MODULE_MAP.md">Module Map</a> ·
    <a href="docs/INSTALL_AND_USAGE_en.md">Installation guide</a> ·
    <a href="https://github.com/mamorrozer/AgentHub/releases">Releases and past downloads</a> ·
    <a href="README.md">简体中文</a>
  </p>
  <img src="docs/assets/agenthub-console-preview.svg" alt="AgentHub console UI mockup" width="920">
  <p><sub>Console UI mockup showing the interface direction; it does not imply that every feature shown has passed acceptance.</sub></p>
</div>

> **v0.6.1-preview local preview** · [Parallel dispatch](docs/V060_PARALLEL.md) · [MIT license](LICENSE). Package identity comes from `VERSION.json` (`version` / `channel` / `build_id`); earlier records such as 0.6.0 stay in the [changelog](CHANGELOG.md). Real provider acceptance, public release and production certification are recorded separately, and this preview claims none of them as complete.

## From project to result

| 01 · Connect a project | 02 · Prepare a task | 03 · Approve locally | 04 · Read back evidence |
| --- | --- | --- | --- |
| Scan a repository, choose read-only access or a managed copy, and confirm that the project is ready. | Write the goal, validate and stage the draft, then review the queue and task context. | Review the approval summary in an interactive Windows terminal and type the confirmation yourself before starting execution separately. | Read status, results, logs and artifacts from the task ledger; run a synthetic loopback example in the testing workbench. |

## Capabilities and stages

The three directions are enforced product constraints, not slogans:

- **Local-first**: the data root is the single authority, and a missing one refuses to start instead of falling back to an old folder; the console listens on `127.0.0.1` only; approval is typed character by character in a local interactive terminal.
- **Cost-aware**: 0-token checks run first, dispatch defaults to `dry_run`, and the expensive pool only serves review and high-risk work; quota posture is advisory, and real blocking comes from circuit breakers.
- **Evidence-driven**: the task ledger is the sole registration authority, artifacts are verified by SHA-256, and conclusions are stated as `REAL` / `SYNTHETIC` / `NOT_RUN`.

Every capability sits in exactly one of four stages: **Verified** (local evidence exists), **Implemented, unverified** (code and gates exist, the real external path has not run), **Adapter stage** (adapter ready, dependency undeployed, fail-closed by default) and **Planned** (roadmap only).

| Capability | Stage |
| --- | --- |
| Local install, data root, version migration, backup and restore, diagnostics | Verified |
| Eight-view console, project intake, task drafts, ledger read-back | Verified |
| Local deterministic execution (requirements / tests / review templates) | Verified |
| 0-token MCP tools, Controller MCP, read-only quota observation | Verified |
| Worktree parallel dispatch, asynchronous workflow, cross-model review | Implemented, unverified |
| Real Worker / Advisor model execution | Adapter stage |
| Low-privilege host isolation (Production Host) | Adapter stage |
| Automatic dispatch, async callbacks, unattended cross-session runs | Planned |

The full matrix, a stage-coloured Mermaid diagram and the roadmap are in [Capabilities](docs/AGENTHUB_CAPABILITIES.md).

## Workbench at a glance

| Task Center | Testing workbench |
| --- | --- |
| ![AgentHub Task Center UI screenshot](docs/assets/agenthub-workbench.jpg) | ![AgentHub testing workbench UI screenshot showing synthetic loopback evidence](docs/assets/agenthub-testing.jpg) |
| Project tasks, execution status and result evidence. | Synthetic loopback evidence; this is not an online model or real Provider run. |

## Install the Preview

For local Preview acceptance, use the Windows ZIP together with its matching SHA-256 checksum file. Install **CPython 3.12 x64**, extract the ZIP to a separate writable folder, and open a Windows terminal in that folder. Set a separate data directory on first launch so runtime state stays outside the program folder.

```bat
install.cmd
wizard.cmd --client local --mode offline --yes --data-root "%LOCALAPPDATA%\AgentHub\preview-data"
doctor.cmd
start.cmd
```

Public `wizard.cmd` flags: `--yes` (non-interactive, accept the values shown in the terminal), `--port <port>` (record the console port), `--dry-run` (show what would be written, write nothing), `--allow-data-root-change` (switch to a new empty data root without migrating old data) and `--force` (only when `config.json` already exists and must be rewritten). `scripts\wizard.cmd` is a separate internal compatibility entry (`agenthub_install.cli` with `--force-data-root` / `--keep-data-root`); do not mix its flags with the root command. Open the console at the local address printed by the launcher. Run `stop.cmd` when finished. Browser MCP also requires Node.js 22 and a browser, which you can install with `install-browser.cmd`. See the [installation and usage guide](docs/INSTALL_AND_USAGE_en.md).

The first-run wizard automatically initializes only a **new, empty data root**. If the selected directory already contains data but is missing the AF05 authorization epoch, setup stops with `DATA_ROOT_MIGRATION_REQUIRED` and preserves the data. Follow the Windows [existing data root migration steps](docs/INSTALL_AND_USAGE_en.md#existing-data-root-migration): inspect the data, run preflight, and approve the snapshot plan before applying it. Do not create epoch files by hand.

### Create and run your first task

1. Import the project from **Projects** and confirm its status is **Ready**.
2. In **Task Center**, write the goal, validate it, and save the task to the draft inbox.
3. In a real, interactive Windows terminal, run `agenthub-admin.cmd task-scan`, then `agenthub-admin.cmd task-approve <task-id>`. Check the project, goal, permissions, expiry and approval digest shown there, then type the exact confirmation phrase yourself. A web request, piped input or test mode cannot substitute for human approval.
4. After approval, run `agenthub-admin.cmd task-run <task-id>` separately. Read the result back with `agenthub-admin.cmd task-result <task-id>`, then check the ledger and history in Task Center.
5. Review the artifacts and report. The synthetic loopback example in the testing workbench is a separate test and does not represent a real Provider run.

## MCP tools (9)

Two different MCP services run side by side on this machine; do not mix them up:

- **Worker MCP**: `agenthub-mcp.cmd` in the program root (`src/agenthub_workers/agenthub_mcp.py`) exposing the nine `ah_*` tools below over stdio: 0-token local checks, cross-model review, and dispatch to Worker / Advisor. Client configuration is in the [client integration guide](docs/AGENT_INTEGRATION_GUIDE.md).
- **Controller MCP**: `src/personal/controller/mcp_server.py`, exposing 21 `agenthub_*` tools (project registration, task drafts, status and artifact read-back); generate its client config with `agenthub_n03 mcp generate`. See the [MCP tools guide](docs/MCP_GUIDE.md).
- **Browser MCP** (L03): Node.js-side browser tools configured by `install-browser.cmd`; it does no model dispatch.

The nine Worker MCP tools still pass the same trust-root, owner-lease and daily-budget gates and never bypass local approval:

| Tool | Purpose | Model calls |
| --- | --- | --- |
| `ah_status` | Read-only check of Host Trust, provider pinning, active leases and project readiness, plus the `live_quota` posture | 0 |
| `ah_authorize_check` | Read-only check that a project / provider / model satisfies every gate and budget; grants nothing and writes nothing | 0 |
| `ah_run_local_check` | Run an allowlisted local build or test command, returning exit code and a slim failure/error summary | 0 |
| `ah_review_git_diff` | Auto-discover the git diff and its dependencies, verify the lease, run an independent cross-model review and write a report; `dry_run` returns context only | 0 (`dry_run`/blocked) or 1 |
| `ah_read_review_report` | Read-only access to a project review report with traversal protection, truncation and severity filtering | 0 |
| `ah_dispatch_task` | Dispatch a bounded coding, test-authoring or targeted-fix task to a worker, optionally with a `dry_run` precheck | 0 (`dry_run`) or 1 |
| `ah_parallel_dispatch` | Run 2–4 tasks with disjoint outputs on a clean HEAD, integrate them, run the regression, and create a local candidate branch only on success; `dry_run` by default | 0 (default) or 1 per task |
| `ah_workflow_run` | Asynchronous multi-stage workflow (implement → local verify → independent review → optional rework) returning a `run_id` immediately | 1 or more |
| `ah_task_status` | Read-only polling of workflow progress and the final report path | 0 |

Start with `ah_status` / `ah_authorize_check` to confirm the gates and `ah_run_local_check` for a 0-cost baseline before calling any model-backed tool. See [parallel dispatch](docs/V060_PARALLEL.md) for input/output rules and failure handling.

## The three execution roles

| Role | Responsibility | Real acceptance boundary |
| --- | --- | --- |
| **Local** | Runs deterministic, template-bounded steps (requirements, tests, review) as the current Windows user after approval, without calling a model. | Deterministic local tasks and real artifact hashes have been exercised; arbitrary code generation is outside the verified scope and capability checks reject unsupported steps. |
| **Worker** | External CLI models (Antigravity `agy.exe` / Codex CLI) do coding, test authoring and targeted fixes, dispatched through MCP tools under trust-root, owner lease and budget gates. | Disabled by default with a zero online budget. Catalog entries still carry `execution.verified=false` and `auto_executable=false`; AgentHub-side end-to-end real model execution is **NOT_RUN**. |
| **Advisor** | The higher-cost model tier (Claude pool) used for review and high-risk work, covering independent review and rework decisions. | Called only when role/risk routes to `review_or_high_risk` (or a Claude model is named explicitly); on the `antigravity-cli` channel a Claude pool below 30% returns `ADVISOR_QUOTA_CIRCUIT_OPEN` and needs an explicit `force_override`. Real Advisor calls are equally unverified. |

Quota collection itself is a real, read-only observation: `agy.exe usage --json` percentages surface through `live_quota` in `ah_status`. The posture derived from it is advisory only — see the boundaries below.

## How the components work together

```mermaid
flowchart LR
    UI["Local browser workbench"] --> GW["Loopback HTTP gateway"]
    MCP["MCP client"] --> Tools["agenthub-mcp · 9 ah_* tools"]
    MCP --> Controller["Controller"]
    GW --> Catalog["Project catalog and context"]
    GW --> Ledger["Task drafts and ledger"]
    Controller --> Catalog
    Terminal["Local terminal and interactive approval"] --> Ledger
    Ledger --> Local["Authorized Local execution"]
    Tools --> Local
    Tools -. optional .-> Worker["Worker: external CLI models"]
    Worker -. review/rework .-> Advisor["Advisor: high-cost review model"]
    Local --> Evidence["Results, logs and artifacts"]
    Tools --> Evidence
    GW --> Testing["Testing and reports"]
    Testing --> Evidence
```

## Permissions and current boundaries

- Online workers are disabled by default and the online budget is zero. Real model execution by Worker and Advisor is outside the local Preview's default acceptance scope.
- **Quota posture is advisory only**: when the Gemini pool falls below 30% / 20%, AgentHub only reports `quota_mode` = `THIN_HUB` / `RECOVERY` with `thin_hub_recommended=true`; it does not downgrade models, trim context or pause dispatch automatically. The mechanisms that actually block are `ADVISOR_QUOTA_CIRCUIT_OPEN` (on the `antigravity-cli` channel, Claude pool < 30%) and `REWORK_CIRCUIT_BREAKER` (workflow rework capped at 3 rounds, then handed back to a human).
- Local execution uses the current Windows user's permissions. Only import projects you trust, and review the project, goal and actions at every approval.
- A local TTY approval authorizes one explicit task. It is not an operating-system sandbox and cannot isolate arbitrary code that can run with the same Windows account privileges. Windows VM and real-browser isolation still need separate acceptance.
- The project uses the [MIT license](LICENSE). [Third-party notices](THIRD_PARTY_NOTICES.md) cover third-party licenses and attribution; where that file still describes this project's own license historically, `LICENSE` is authoritative.

See the [known limitations](docs/KNOWN_LIMITATIONS.md) and [changelog](CHANGELOG.md) for current boundaries and version history. Development setup and verification commands are in the [contribution guide](CONTRIBUTING.md). Per-capability boundaries, stage assignment and future work are in [Capabilities](docs/AGENTHUB_CAPABILITIES.md). Historical entries are kept as written; this preview rewrites none of them and claims neither a public release nor completed production certification.
