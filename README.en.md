# AgentHub v0.2.0-preview

AgentHub v0.2.0-preview is a personal, local-first preview candidate. It integrates L01–L05 workers, collaboration, Workspace, Browser/LocalBridge, and an eight-page console behind one Controller, one authorization layer, and one quota ledger. It is not a stable release or a multi-tenant service.

See [START_HERE.md](START_HERE.md) for the shortest path and [REPORT_v0.2.0-preview.md](REPORT_v0.2.0-preview.md) for the checks and boundaries of this round.

## Requirements

| Component | Version / installation | Purpose |
| --- | --- | --- |
| Windows | Windows 10/11 | Local console and Local execution |
| CPython | Official 3.12 (tested 3.12.10): `winget install --id Python.Python.3.12 -e`, or the python.org installer with Add Python to PATH | Core, MCP, and the eight-page service |
| Node.js | 22 LTS, e.g. `winget install OpenJS.NodeJS.LTS` | Browser / LocalBridge MCP |
| Playwright | Bundled `playwright-core` 1.64.0; no npm install needed | Browser automation client |
| Chromium | `install-browser.cmd` one-click install | Actual browser windows |

`install.cmd` only detects official Python 3.12; it does not install Python or modify PATH. Node.js must also be installed separately. The Playwright client is bundled; `install-browser.cmd` downloads Chromium into the current user's cache. Node.js and Chromium are only needed for Browser MCP; the console and Local tasks work without them.

## Install and start

```bat
install.cmd
install-browser.cmd
doctor.cmd
start.cmd
```

Open `http://127.0.0.1:8765`. Stop with `stop.cmd`. The default installation is offline. `doctor.cmd` reports optional Python packages and browser readiness.

## Eight pages

Home / AI / Tasks / Workspace / Cost / Files / History / Settings.

- **Home**: one-sentence goal, plan generation, Local trial, current project, recent artifacts.
- **AI**: installation, authentication, budget, and online verification are shown separately; unverified clients are not presented as callable online.
- **Tasks**: running, failed, queued, and completed groups; pause/resume/stop only act on a real live process.
- **Workspace**: synthetic Workspace connect, screenshot, pause/resume, and stop. A real Windows VM has not been accepted.
- **Cost**: LIVE, estimated, and UNKNOWN remain distinct; a budget request can only create a pending record.
- **Files**: revoke/restore project read authorization. Revoke updates the core authorization layer and the K07 PolicyStore.
- **History**: session resume, handoff document, event timeline.
- **Settings**: runtime, modes, read-only routing matrix, and L01–L04 service state.

## Secure defaults

- Online workers are disabled by default; Codex, Doubao, and WorkBuddy are `enabled=false` in `config/worker_policy.json`.
- Online budgets are zero by default; only Local `execute/plan/review` are unlimited.
- File-read authorization starts empty; first run creates synthetic samples but does not grant K07 read access automatically.
- The Panel grant / approve / reject HTTP endpoints return `410`. Approval only works through the real console of `agenthub-admin.cmd`.
- Local runs with the current user's permissions and is **not an OS sandbox**. Use trusted projects only.

## Current limitations

- Online workers and a real Windows VM have not been accepted; they appear as experimental or unconfigured and do not block local use.
- L02/L03 use a synthetic Guest and synthetic site; they are not production browser or real-VM evidence.
- The Browser enables DNS/loopback protection by default; local ports outside the allowlist are rejected.
- `doctor.cmd` may report optional `cryptography` packages as missing; use `install.cmd --with-deps` only if engine signing is needed.
- No project license has been selected. Confirm ownership and redistribution terms before a public release.

See [limitations](docs/KNOWN_LIMITATIONS.md) and [third-party notices](THIRD_PARTY_NOTICES.md).

Chinese: [README.md](README.md)
