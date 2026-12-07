# AgentHub Install & Usage (English)

Scope: Windows 10/11 x64, single-user local install.
Goal: a fresh machine with no developer account can install, run the offline demo and open the panel.

## 1. Prerequisites

1. Install **Python 3.12** (the only verified series; 3.13 is unverified and refused) with “Add python.exe to PATH”; verify with `python -V`.
2. Use a **local writable folder** (e.g. `C:\Tools\AgentHub`). Chinese characters and spaces
   are supported; avoid network drives, read-only folders and live-synced OneDrive folders.
3. No administrator rights; the scripts never touch PATH, registry, services or ACLs.

## 2. Get the code

Download the ZIP from GitHub (Code → Download ZIP) or `git clone <repository-url> AgentHub`.
The folder must contain `install.cmd`, `start.cmd`, `personal\`, `docs\`.

## 3. Install

```bat
install.cmd                 :: offline-safe: private .venv, no network
install.cmd --with-deps     :: optional: pip install requirements.lock from PyPI (needs network)
```

To rebuild, run `stop.cmd`, move/delete `.venv`, then run `install.cmd` again; the installer
also quarantines an old venv automatically.

Under Python <3.12 the installer fails fast. `pyvenv.cfg` is sanitised so the folder can be
copied to another machine.

## 4. First-run config and doctor

```bat
wizard.cmd --client local --mode offline --data-root C:\AgentHubData
doctor.cmd
```

The wizard writes `config/data_root.json` (pointing to your external data root) and `first_run.receipt.json`, never storing credentials.
Stdout is pure JSON (the banner goes to stderr). Check:

- `status: PASS`;
- `shipped_doctor.optional_missing` may list `cryptography`, `engine_cli` — optional and not
  needed for the offline demo;
- `UNKNOWN` client values are intentional when no evidence exists.

## 5. Offline demo (about 3 minutes)

```bat
run_demo.cmd
```

Expect eight stages and exit code 0. No model account is used and no quota is consumed.
The demo may start the panel; run `stop.cmd` afterwards.

## 6. Start / use / stop

```bat
start.cmd
:: open http://127.0.0.1:8765
set AGENTHUB_PANEL_PORT=8781 && start.cmd
stop.cmd
```

First-run order: **Overview** (goal → preview plan → confirm in Chat & plan) → **Run**
(progress/exceptions/attempts) → **Resources & settings** (mode budgets/client status) →
**Advanced DAG** only if you need manual dependencies.

Import a project from the top-right action. “Copy into projects/” leaves the source untouched;
“Link in place” writes `.agenthub_personal/` into the source — back up first.

## 7. Clients

Use your own official accounts, subscriptions and licences. The repository ships no credentials,
cookies or login state. `UNKNOWN` never means “ready”; quota exhaustion is reported explicitly
(`QUOTA_BLOCKED`, etc.). No automatic quota purchase. Antigravity requires the official CLI
installed and logged in, or `AGENTHUB_AGY_EXE` pointing at the executable.

## 8. Update

1. `stop.cmd`; 2. back up your external data root (`AGENTHUB_DATA_DIR`); 3. replace program files (program root stays read-only); 4. run `install.cmd` (old venv is quarantined); 5. `wizard.cmd --data-root <data_root>`, then `doctor.cmd` and `start.cmd`.

## 9. Uninstall

```bat
uninstall.cmd
```

Type `REMOVE`, then `YES`. It removes only `.venv\` and `scripts\state\`. Your external data root, project data, and everything else stay. Delete the folder manually when you no longer need it.

## 10. Troubleshooting

| Symptom | Fix |
| --- | --- |
| `Python 3.12+ not found` | Install Python 3.12 with Add to PATH; reopen cmd |
| `python -m venv failed` | Move to a local writable folder and retry |
| `start.cmd` exit 3 | Port in use: set `AGENTHUB_PANEL_PORT`; do not kill another install's panel |
| Demo says panel failed to start | Port conflict only; offline demo content still runs |
| Resource page shows `UNKNOWN` | Expected when clients expose no quota/version |
| `agy` failures | Install/login the official CLI or set `AGENTHUB_AGY_EXE` |

## 11. Privacy and limits

Loopback only; project state stays in each project's `.agenthub_personal/`; uninstall keeps
project data. This is a personal single-machine tool, not a multi-tenant isolation platform.
Licence is TBD; do not redistribute without permission.
