# AgentHub

[简体中文](README.md) · [Windows downloads](https://github.com/mamorrozer/AgentHub/releases) · [Getting started](START_HERE.md)

**AgentHub is a local engineering workbench for individual developers.** Import a repository, collect project context, draft a task, approve execution in a local terminal, and trace the result back to logs and artifacts. AgentHub runs on Windows and opens in your browser.

![A demo project in Task Center on the Windows preview](docs/assets/agenthub-workbench.jpg)

[View the synthetic loopback run in the testing workbench](docs/assets/agenthub-testing.jpg)

## From a project to a checked result

| Step | Where it happens |
| --- | --- |
| Import | **Projects** scans a directory before you attach it read-only or make a managed copy. It reports whether the project is ready for tasks. |
| Plan | **Task Center** validates and stages drafts, sends them to the inbox, and displays the queue, execution state, artifacts and approval information. |
| Approve and run | The **local terminal** shows the approval summary and waits for confirmation. The offline Local path requires no model account. |
| Check evidence | The **task ledger** shows execution results. The **testing workbench** runs bundled loopback examples and produces verifiable reports. |
| Review changes | **DevOps** displays task assignments, patches, conflicts and merge preflight snapshots. |

## Install a preview

Download the Windows ZIP and its matching SHA-256 file. Install **CPython 3.12 x64**, extract the ZIP to a writable folder, and open a Windows terminal there. Select a separate data directory for your work.

```bat
install.cmd
wizard.cmd --client local --mode offline --data-root "%LOCALAPPDATA%\AgentHub\preview-data" --yes
doctor.cmd
start.cmd
```

Open the address printed by the launcher. Run `stop.cmd` when you finish. Browser MCP additionally needs Node.js 22 and a browser installed through `install-browser.cmd`. See the [installation guide](docs/INSTALL_AND_USAGE_en.md) and [MCP guide](docs/MCP_GUIDE.md).

### Run your first task

1. Import a project and check that it is ready.
2. Describe a goal in Task Center, validate the draft, and send it to the inbox.
3. Run `agenthub-admin.cmd task-scan` in your terminal. Use the task ID shown in the workbench with `task-approve`, `task-run`, and `task-result`.
4. Return to Task Center to review the output and its evidence. Try the bundled loopback example in the testing workbench.

## Architecture

```mermaid
flowchart LR
    UI["Local browser workbench"] --> GW["Loopback HTTP gateway"]
    MCP["MCP client"] --> Controller["Controller"]
    GW --> Catalog["Project catalog and context"]
    GW --> Ledger["Task inbox and ledger"]
    Controller --> Catalog
    Terminal["Interactive terminal approval"] --> Ledger
    Ledger --> Local["Authorized Local execution"]
    Local --> Evidence["Results, logs and artifacts"]
    GW --> Testing["Testing and reports"]
    Testing --> Evidence
```

## Defaults and limits

- Online workers start disabled and online budgets start at zero. Live providers, production workers and Windows VM isolation require separate verification.
- Local execution uses your Windows account's permissions. Import projects you trust and review the project, goal and actions at each approval.
- The maintainer has yet to select a project license. Third-party licenses and attribution are listed in the [third-party notices](THIRD_PARTY_NOTICES.md).
- Planned work includes live client and human-approval testing, upgrades between releases, and independently isolated execution. See [known limitations](docs/KNOWN_LIMITATIONS.md) and the [changelog](CHANGELOG.md).

See the [contribution guide](CONTRIBUTING.md) for development and verification.
