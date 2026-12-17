<div align="center">
  <a href="https://mamorrozer.github.io/AgentHub/?lang=en"><img width="100%" src="website/assets/img/agenthub-cover-en.svg" alt="AgentHub · Many agents. One local workspace."></a>
  <br><strong><a href="https://mamorrozer.github.io/AgentHub/?lang=en">Click the cover to visit AgentHub ↗</a></strong> · <a href="https://mamorrozer.github.io/AgentHub/?lang=en#walkthrough">Try the interactive demo →</a>
  <p>Run checks locally, approve model tasks and review diffs, tests and artifacts in one Windows workbench.</p>
  <p>
    <a href="START_HERE.md">Getting started</a> ·
    <a href="AGENTHUB_CAPABILITIES.md">Capabilities</a> ·
    <a href="INSTALL_AND_USAGE_en.md">Installation guide</a> ·
    <a href="https://github.com/mamorrozer/AgentHub/releases">Releases and past downloads</a> ·
    <a href="../README.md">简体中文</a>
  </p>
  <p>
    <a href="https://github.com/mamorrozer/AgentHub/actions/workflows/release-check.yml"><img src="https://github.com/mamorrozer/AgentHub/actions/workflows/release-check.yml/badge.svg" alt="CI Status"></a>
    <a href="../LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>
    <img src="https://img.shields.io/badge/Python-3.12-3776AB.svg" alt="Python 3.12">
  </p>
</div>

## Target architecture

<div align="center">
  <a href="https://mamorrozer.github.io/AgentHub/?lang=en#architecture" title="Explore the two-layer architecture">
    <img src="assets/agenthub-architecture.png" alt="AgentHub target architecture and staged capability overview" width="960">
  </a><br>
  <sub><a href="https://mamorrozer.github.io/AgentHub/?lang=en#architecture">Click the diagram to explore the architecture ↗</a> · <a href="assets/agenthub-architecture.png">4K image</a> · <a href="AGENTHUB_CAPABILITIES.md">Verified capabilities</a></sub>
</div>

## Walk through a task

> Add a regression test for a truncated UART frame. Keep the firmware unchanged.

Start by replaying the failing input locally. Limit the proposed change to the test file. Before accepting the patch, compare the diff with the allowed scope and rerun both the failing case and a valid frame.

[**Explore the four steps →**](https://mamorrozer.github.io/AgentHub/?lang=en#walkthrough) · Interactive example with simulated data.

### Inside the workbench

| Task Center · scope and progress | Test workbench · synthetic loopback |
| --- | --- |
| [![Task Center](assets/agenthub-workbench.jpg)](https://mamorrozer.github.io/AgentHub/?lang=en#walkthrough) | [![Test workbench](assets/agenthub-testing.jpg)](https://mamorrozer.github.io/AgentHub/?lang=en#walkthrough) |

Click either screenshot to [try the demo ↗](https://mamorrozer.github.io/AgentHub/?lang=en#walkthrough) · Full size [Task Center](assets/agenthub-workbench.jpg) / [Test workbench](assets/agenthub-testing.jpg)

## From project to result

| 01 · Connect a project | 02 · Prepare a task | 03 · Approve locally | 04 · Read back evidence |
| --- | --- | --- | --- |
| Scan a repository, choose read-only access or a managed copy. | Write the goal, validate and stage the task draft. | Review the summary in a Windows terminal and type confirmation yourself. | Read status, results, and artifacts from the task ledger. |

<!-- SHOWCASE:STATUS:BEGIN -->
**Source preview** `0.6.1-preview-candidate` · `v061-r22-rc3`<br>
**Latest GitHub pre-release** [v0.6.1-rc.3](https://github.com/mamorrozer/AgentHub/releases/tag/v0.6.1-rc.3) · 2026-12-17
<!-- SHOWCASE:STATUS:END -->

## Quick start and installation

For the [public Windows download](https://github.com/mamorrozer/AgentHub/releases), choose the versioned ZIP and checksum, then follow START_HERE.md inside the archive. See the [verification history](TEST_EVIDENCE.md) for candidate limitations.

For RC3, use the standalone MCP check on the [release page](https://github.com/mamorrozer/AgentHub/releases/tag/v0.6.1-rc.3). The bundled helper still expects the old layout.

For a **matching candidate ZIP**, use CPython 3.12 x64 and Command Prompt. Historical releases differ. In a source checkout, secondary launchers live in `scripts/bin/`.

For source checkouts, point your Worker MCP client to `scripts/bin/agenthub-mcp.cmd`. Windows packages retain the root launcher.

```bat
install.cmd
wizard.cmd --client local --mode offline --yes --data-root "%LOCALAPPDATA%\AgentHub\preview-data"
doctor.cmd
start.cmd
```

1. Import a project in **Projects**, then write and validate a task draft in **Task Center**.
2. In an interactive Windows terminal, run `agenthub-admin.cmd task-scan` and `agenthub-admin.cmd task-approve <task-id>` for verbatim human approval.
3. Run `agenthub-admin.cmd task-run <task-id>` separately, inspect results with `task-result <task-id>`, and run `stop.cmd` when finished.

See [Getting started](START_HERE.md) and the [installation and usage guide](INSTALL_AND_USAGE_en.md) for public flags, existing data root migration, and Browser MCP setup. See the [client integration guide](AGENT_INTEGRATION_GUIDE.md) and [MCP tools guide](MCP_GUIDE.md) for MCP client setup.

<details>
<summary>Two-layer architecture (Target architecture)</summary>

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

</details>

## Core capabilities and current stage

Three design directions act as verifiable product constraints: **Local-first** (single authoritative data root, `127.0.0.1`-only console, character-by-character local TTY approval), **Cost-aware** (0-token checks first, `dry_run` by default, hard circuit breakers), and **Evidence-driven** (task ledger as sole authority, SHA-256 artifact checks, `REAL` / `SYNTHETIC` / `NOT_RUN` reporting).

| Capability | User value | Source status |
| --- | --- | --- |
| Leader-agnostic | Codex, AGY, Claude interchangeable | Integration baseline implemented; swap scenarios pending verification |
| Lightweight invocation | Fast dispatch via CLI, MCP, ACP, HTTP | Partially implemented; unified entry pending verification |
| Full governance | Permissions, budget, leases, workspace boundaries | Baseline implemented; production isolation pending verification |
| Local-first | Tests, builds, and checks make zero model calls | Verified locally |
| Low-cost resource pool | CN / INTL WB and Doubao collaboration | Integration and acceptance in progress |
| Smart routing | Match capability, quota, and cost | Implemented; policy and real calls under refinement |
| Live quota | Observe provider quota and circuit posture | Verified for AGY; other channels pending verification |
| Parallel collaboration | Isolated worktrees, sharding, candidate merge | Code implemented; real multi-model loop pending verification |
| Async execution | Persistent tasks, status polling, collection | Saved replies can be recovered in tested cases. Unknown launches retain their budget. |
| Task memory | History, sessions, and context reuse | Baseline implemented |
| Independent verification | Git diff, tests, hashes, and review | Verification evidence exists |
| Failure recovery | Cancel, reconcile, avoid unsafe task replay | Partially implemented; unified lifecycle pending verification |
| Autonomous delivery | Single goal to multi-agent engineering delivery | Final acceptance target |

See [Capabilities](AGENTHUB_CAPABILITIES.md) for the full four-stage matrix, the Worker and Controller MCP tool lists, the three execution roles (`Local` / `Worker` / `Advisor`), resource policy, and the roadmap.

## Boundaries, license, and docs

- **Default offline and cost boundaries**: online workers are disabled by default with zero online budget; quota posture (`THIN_HUB` / `RECOVERY`) is advisory only, while `ADVISOR_QUOTA_CIRCUIT_OPEN` and `REWORK_CIRCUIT_BREAKER` perform real blocking.
- **Local privilege boundary**: Local execution runs as the current Windows user; a local TTY approval is not an OS sandbox, and Windows VM / real-browser isolation still require separate acceptance.
- **License and docs**: licensed under the [MIT license](../LICENSE) (third-party attributions in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)). See the [contribution guide](https://github.com/mamorrozer/AgentHub/blob/main/.github/CONTRIBUTING.md), [known limitations](KNOWN_LIMITATIONS.md), and [changelog](CHANGELOG.md).
