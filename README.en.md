<div align="center">
  <h1>AgentHub</h1>
  <p><strong>One Leader. Many Agents. Shared Governance.</strong></p>
  <p>One leader, multiple execution resources, one shared governance plane — keeping project context, local approval, and result evidence on your machine.</p>
  <p>
    <a href="https://github.com/mamorrozer/AgentHub/actions/workflows/release-check.yml"><img src="https://github.com/mamorrozer/AgentHub/actions/workflows/release-check.yml/badge.svg" alt="CI Status"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>
    <img src="https://img.shields.io/badge/Python-3.12-3776AB.svg" alt="Python 3.12">
    <img src="https://img.shields.io/badge/Local--first-1f6feb.svg" alt="Local-first">
    <img src="https://img.shields.io/badge/Cost--aware-2ea043.svg" alt="Cost-aware">
    <img src="https://img.shields.io/badge/Evidence--driven-8957e5.svg" alt="Evidence-driven">
  </p>
  <p>
    <a href="START_HERE.md">Getting started</a> ·
    <a href="docs/AGENTHUB_CAPABILITIES.md">Capabilities</a> ·
    <a href="docs/INSTALL_AND_USAGE_en.md">Installation guide</a> ·
    <a href="https://mamorrozer.github.io/AgentHub/?lang=en">Online showcase</a> ·
    <a href="https://github.com/mamorrozer/AgentHub/releases">Releases and past downloads</a> ·
    <a href="README.md">简体中文</a>
  </p>
  <a href="docs/assets/agenthub-architecture.png" title="Click to view full 4K image (3840×2160)">
    <img src="docs/assets/agenthub-architecture.png" alt="AgentHub target architecture and staged capability overview" width="960">
  </a>
  <p><sub><strong>Note:</strong> This diagram shows the target architecture and staged capability overview (click to view the 4K original). It does not indicate that R17 has completed all real acceptance checks; unverified features remain governed by their recorded stage in <a href="docs/AGENTHUB_CAPABILITIES.md">Capabilities</a>.</sub></p>
</div>

<!-- SHOWCASE:STATUS:BEGIN -->
**Showcase status** (auto-synced from `docs/website/status.json`, do not edit by hand)

- In development: `0.6.1-preview-candidate` (preview, build `v061-r17-a07-r2`)
- Last published: `0.4.2-preview+ad04` (2026-12-07) — 0.5.0 and later are local candidates, not releases
- Console views 8 · Worker MCP tools 9 · Controller MCP tools 21 · data-root migration cases 21/21 · test functions 930 in 89 files (source count, not a full run)
- Online showcase: <https://mamorrozer.github.io/AgentHub/>
<!-- SHOWCASE:STATUS:END -->

> Parallel dispatch: [V060_PARALLEL](docs/V060_PARALLEL.md) · [MIT license](LICENSE). Package identity comes from [VERSION.json](VERSION.json) (`version` / `channel` / `build_id`); earlier records stay in the [changelog](CHANGELOG.md). Real provider acceptance, public release, and production certification are recorded separately, and this preview claims none of them as complete. **Online showcase: <https://mamorrozer.github.io/AgentHub/?lang=en>**

## From project to result

| 01 · Connect a project | 02 · Prepare a task | 03 · Approve locally | 04 · Read back evidence |
| --- | --- | --- | --- |
| Scan a repository, choose read-only access or a managed copy. | Write the goal, validate and stage the task draft. | Review the summary in a Windows terminal and type confirmation yourself. | Read status, results, and artifacts from the task ledger. |

## Two-layer architecture (Target architecture)

```mermaid
flowchart TB
    L["Leader · Codex / AGY / Claude / Other"]
    C["Agent Task Contract · Unified task contract"]
    subgraph P["Two-layer execution · Target architecture"]
        direction LR
        F["Lightweight Dispatch<br/>Low risk · Fast dispatch · Structured return"]
        G["Governed Execution<br/>Writes · Parallel · Long tasks · High risk"]
    end
    S["Shared Control Plane<br/>Discovery · Permissions · Budget · Scheduling · Ledger<br/>Workspaces · Verification · Audit · Recovery"]
    T["Transport Adapters · CLI / MCP / ACP / HTTP-SSE"]
    W["Local · WB CN / INTL · Doubao · AGY · Codex · Claude"]
    E["Evidence · Git commit / Tests / Usage / Artifacts"]
    L --> C
    C --> F & G
    F & G --> S
    S --> T --> W --> E
    E --> L
    classDef leader fill:#312e81,stroke:#818cf8,color:#fff
    classDef fast fill:#064e3b,stroke:#34d399,color:#fff
    classDef governed fill:#78350f,stroke:#fbbf24,color:#fff
    classDef core fill:#172554,stroke:#60a5fa,color:#fff
    classDef neutral fill:#334155,stroke:#94a3b8,color:#fff
    class L,C leader
    class F fast
    class G governed
    class S core
    class T,W,E neutral
```

Both modes share permissions, budgets, and audit; lightweight dispatch does not bypass gates. Agent Runtime, Model Service, and Channel are managed separately; native sub-agents can coexist, but actions outside AgentHub are not automatically governed or metered.

## Core capabilities and current stage

Three design directions act as verifiable product constraints: **Local-first** (single authoritative data root, `127.0.0.1`-only console, character-by-character local TTY approval), **Cost-aware** (0-token checks first, `dry_run` by default, hard circuit breakers), and **Evidence-driven** (task ledger as sole authority, SHA-256 artifact checks, `REAL` / `SYNTHETIC` / `NOT_RUN` reporting).

| Capability | User value | Current stage (updated after R17 acceptance) |
| --- | --- | --- |
| Leader-agnostic | Codex, AGY, Claude interchangeable | Integration baseline implemented; swap scenarios pending verification |
| Lightweight invocation | Fast dispatch via CLI, MCP, ACP, HTTP | Partially implemented; unified entry pending verification |
| Full governance | Permissions, budget, leases, workspace boundaries | Baseline implemented; production isolation pending verification |
| Local-first | Tests, builds, and checks make zero model calls | Verified locally |
| Low-cost resource pool | CN / INTL WB and Doubao collaboration | Integration and acceptance in progress |
| Smart routing | Match capability, quota, and cost | Implemented; policy and real calls under refinement |
| Live quota | Observe provider quota and circuit posture | Verified for AGY; other channels pending verification |
| Parallel collaboration | Isolated worktrees, sharding, candidate merge | Code implemented; real multi-model loop pending verification |
| Async execution | Persistent tasks, status polling, collection | Partially implemented; cross-session recovery pending verification |
| Task memory | History, sessions, and context reuse | Baseline implemented |
| Independent verification | Git diff, tests, hashes, and review | Verification evidence exists |
| Failure recovery | Cancel, reconcile, avoid unsafe task replay | Partially implemented; unified lifecycle pending verification |
| Autonomous delivery | Single goal to multi-agent engineering delivery | Final acceptance target |

See [Capabilities](docs/AGENTHUB_CAPABILITIES.md) for the full four-stage matrix, the Worker and Controller MCP tool lists, the three execution roles (`Local` / `Worker` / `Advisor`), resource policy, and the roadmap.

## Workbench at a glance

| Console UI mockup | Task Center | Testing workbench |
| --- | --- | --- |
| ![AgentHub console UI mockup](docs/assets/agenthub-console-preview.svg) | ![AgentHub Task Center UI screenshot](docs/assets/agenthub-workbench.jpg) | ![AgentHub testing workbench UI screenshot showing synthetic loopback evidence](docs/assets/agenthub-testing.jpg) |
| Interface direction mockup; does not imply all features passed acceptance. | Workspace for project tasks, execution status, and result evidence. | Synthetic loopback evidence; not an online model or real Provider run. |

## Quick start and installation

Install **CPython 3.12 x64**, download the Windows ZIP with its matching SHA-256 checksum file, extract to a writable folder, and run in a Windows terminal:

```bat
install.cmd
wizard.cmd --client local --mode offline --yes --data-root "%LOCALAPPDATA%\AgentHub\preview-data"
doctor.cmd
start.cmd
```

1. Import a project in **Projects**, then write and validate a task draft in **Task Center**.
2. In an interactive Windows terminal, run `agenthub-admin.cmd task-scan` and `agenthub-admin.cmd task-approve <task-id>` for verbatim human approval.
3. Run `agenthub-admin.cmd task-run <task-id>` separately, inspect results with `task-result <task-id>`, and run `stop.cmd` when finished.

See [Getting started](START_HERE.md) and the [installation and usage guide](docs/INSTALL_AND_USAGE_en.md) for public flags, existing data root migration, and Browser MCP setup. See the [client integration guide](docs/AGENT_INTEGRATION_GUIDE.md) and [MCP tools guide](docs/MCP_GUIDE.md) for MCP client setup.

## Boundaries, license, and docs

- **Default offline and cost boundaries**: online workers are disabled by default with zero online budget; quota posture (`THIN_HUB` / `RECOVERY`) is advisory only, while `ADVISOR_QUOTA_CIRCUIT_OPEN` and `REWORK_CIRCUIT_BREAKER` perform real blocking.
- **Local privilege boundary**: Local execution runs as the current Windows user; a local TTY approval is not an OS sandbox, and Windows VM / real-browser isolation still require separate acceptance.
- **License and docs**: licensed under the [MIT license](LICENSE) (third-party attributions in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)). See the [contribution guide](CONTRIBUTING.md), [known limitations](docs/KNOWN_LIMITATIONS.md), and [changelog](CHANGELOG.md).
