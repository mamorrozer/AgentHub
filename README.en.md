<div align="center">
  <h1>AgentHub</h1>
  <p><strong>A personal AI workbench for local development projects</strong></p>
  <p>Bring projects in, prepare task drafts, approve execution yourself, and keep context and result evidence on your machine.</p>
  <p><code>Windows</code> · <code>Local-first</code> · <code>Preview</code></p>
  <p>
    <a href="START_HERE.md">Getting started</a> ·
    <a href="docs/INSTALL_AND_USAGE_en.md">Installation guide</a> ·
    <a href="https://github.com/mamorrozer/AgentHub/releases">Releases and past downloads</a> ·
    <a href="README.md">简体中文</a>
  </p>
  <img src="docs/assets/agenthub-console-preview.svg" alt="AgentHub console UI mockup" width="920">
  <p><sub>Console UI mockup showing the interface direction; it does not imply that every feature shown has passed acceptance.</sub></p>
</div>

> **Preview notice:** The v0.4.2 Preview candidate is for local acceptance only and has not been published as a GitHub Release. The complete real TTY approval → task execution → result readback flow is still awaiting manual acceptance. The project license is pending a maintainer decision; do not treat this candidate as an official or redistributable release.

## From project to result

| 01 · Connect a project | 02 · Prepare a task | 03 · Approve locally | 04 · Read back evidence |
| --- | --- | --- | --- |
| Scan a repository, choose read-only access or a managed copy, and confirm that the project is ready. | Write the goal, validate and stage the draft, then review the queue and task context. | Review the approval summary in an interactive Windows terminal and type the confirmation yourself before starting execution separately. | Read status, results, logs and artifacts from the task ledger; run a synthetic loopback example in the testing workbench. |

## Workbench at a glance

| Task Center | Testing workbench |
| --- | --- |
| ![AgentHub Task Center UI screenshot](docs/assets/agenthub-workbench.jpg) | ![AgentHub testing workbench UI screenshot showing synthetic loopback evidence](docs/assets/agenthub-testing.jpg) |
| Project tasks, execution status and result evidence. | Synthetic loopback evidence; this is not an online model or real Provider run. |

## Install the Preview

For local Preview acceptance, use the Windows ZIP together with its matching SHA-256 checksum file. Install **CPython 3.12 x64**, extract the ZIP to a separate writable folder, and open a Windows terminal in that folder. Set a separate data directory on first launch so runtime state stays outside the program folder.

```bat
install.cmd
wizard.cmd --client local --mode offline --data-root "%LOCALAPPDATA%\AgentHub\preview-data" --yes
doctor.cmd
start.cmd
```

Open the console at the local address printed by the launcher. Run `stop.cmd` when finished. Browser MCP also requires Node.js 22 and a browser, which you can install with `install-browser.cmd`. See the [installation and usage guide](docs/INSTALL_AND_USAGE_en.md) and [MCP integration guide](docs/MCP_GUIDE.md).

The first-run wizard automatically initializes only a **new, empty data root**. If the selected directory already contains data but is missing the AF05 authorization epoch, setup stops with `DATA_ROOT_MIGRATION_REQUIRED` and preserves the data. Follow the Windows [existing data root migration steps](docs/INSTALL_AND_USAGE_en.md#existing-data-root-migration): inspect the data, run preflight, and approve the snapshot plan before applying it. Do not create epoch files by hand.

### Create and run your first task

1. Import the project from **Projects** and confirm its status is **Ready**.
2. In **Task Center**, write the goal, validate it, and save the task to the draft inbox.
3. In a real, interactive Windows terminal, run `agenthub-admin.cmd task-scan`, then `agenthub-admin.cmd task-approve <task-id>`. Check the project, goal, permissions, expiry and approval digest shown there, then type the exact confirmation phrase yourself. A web request, piped input or test mode cannot substitute for human approval.
4. After approval, run `agenthub-admin.cmd task-run <task-id>` separately. Read the result back with `task-result`, then check the ledger and history in Task Center.
5. Review the artifacts and report. The synthetic loopback example in the testing workbench is a separate test and does not represent a real Provider run.

## How the components work together

```mermaid
flowchart LR
    UI["Local browser workbench"] --> GW["Loopback HTTP gateway"]
    MCP["MCP client"] --> Controller["Controller"]
    GW --> Catalog["Project catalog and context"]
    GW --> Ledger["Task drafts and ledger"]
    Controller --> Catalog
    Terminal["Local terminal and interactive approval"] --> Ledger
    Ledger --> Local["Authorized Local execution"]
    Local --> Evidence["Results, logs and artifacts"]
    GW --> Testing["Testing and reports"]
    Testing --> Evidence
```

## Permissions and current boundaries

- Online workers are disabled by default and the online budget is zero. Real providers and production workers are outside the local Preview's default acceptance scope.
- Local execution uses the current Windows user's permissions. Only import projects you trust, and review the project, goal and actions at every approval.
- A local TTY approval authorizes one explicit task. It is not an operating-system sandbox and cannot isolate arbitrary code that can run with the same Windows account privileges. Windows VM and real-browser isolation still need separate acceptance; this Preview makes no qualification claim for them.
- The project license is pending a maintainer decision. See the [third-party notices](THIRD_PARTY_NOTICES.md) for third-party license and attribution details.

See the [known limitations](docs/KNOWN_LIMITATIONS.md) and [changelog](CHANGELOG.md) for current boundaries and version history. Development setup and verification commands are in the [contribution guide](CONTRIBUTING.md).
