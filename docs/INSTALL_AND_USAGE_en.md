# AgentHub Install & Usage (English)

Scope: Windows 10/11 x64, single-user local install.
Goal: a fresh machine with no developer account can install, run the offline demo and open the panel.

Package identity (version / build_id) always comes from the shipped `VERSION.json`; never copy a version string
out of this document. The source tree currently records `version = 0.6.0-preview-candidate`,
`build_id = v060-r14-parallel`, `python_tested = 3.12.10`; `start.cmd --version` or
`agenthub-admin.cmd status` shows the truth for your package.

## 0. Current status — read this first

**This build must not be described as “fresh install accepted”.** R15 recorded an **open blocker**: AF05 data-root
initialization is blocked on 0.6.1, so a brand-new data root is refused/interrupted during AF05 initialization.
The fix is owned by **A07** and is in progress; this document changes no product code and offers no workaround.

Consequently:

- Sections 1–6 below describe **design behaviour and command usage verified against the public CLI help and
  dry-run**; they are not evidence that a 0.6.1 fresh install passed acceptance;
- until A07 lands and a re-acceptance runs, do not hand this build to users who require a working fresh install;
- an already installed, working data root should be **left as is** — do not re-initialize it with this build;
- when AF05 refuses, **do not** edit or delete epoch files, do not wipe or rebuild the data root, and do not add
  flags to force past it. Keep the `wizard.cmd --dry-run` and `doctor.cmd --explain` output and hand it to A07.

## 1. Prerequisites

1. Install **official CPython 3.12.x** (python.org) with “Add python.exe to PATH”; `python -V` must print `3.12.x`.
   - 3.12 is the only **VERIFIED** series: the bundled wheels are `cp312` / `cp311-abi3` and every recorded
     install ran on 3.12.x.
   - 3.13 is **UNVERIFIED**: refused by default (`E_PYTHON_UNVERIFIED`). Only `--allow-unverified-python`
     overrides it, emitting `W_PYTHON_UNVERIFIED`; compatibility is not claimed.
   - Other versions are outside the support matrix (`E_PYTHON_UNSUPPORTED`). Sandbox/dev-workspace
     interpreters and client-bundled interpreters are classified as `WORKBUDDY_BUNDLED` /
     `DEVELOPER_WORKSPACE` / `AGENT_RUNTIME_BUNDLED` and refused.
   - If the interpreter is not on PATH, use `install.cmd --python "C:\Path\python.exe"` or set `AGENTHUB_PYTHON`.
2. Prepare two **local** directories: a program root (e.g. `C:\Tools\AgentHub`) and a data root
   (e.g. `%LOCALAPPDATA%\AgentHub\data`). They must be separate.
   - Chinese characters and spaces work; avoid network drives, read-only folders and live-synced OneDrive folders.
   - The data root must be an absolute path, must not be a drive root (`D:\`), and must not be inside the program root.
3. No administrator rights; the scripts never touch PATH, registry, services or ACLs.

## 2. Get the code

Download the ZIP from GitHub (Code → Download ZIP) or `git clone <repository-url> AgentHub`.
The folder must contain `install.cmd`, `start.cmd`, `agenthub-mcp.cmd`, `personal\`, `docs\`.

## 3. Install

```bat
install.cmd                 :: offline, bounded, resumable; builds .venv from bundled wheels
install.cmd --check         :: read-only preflight: interpreter, paths, port, deps
install.cmd --resume        :: reuse the venv and re-verify locked deps offline
install.cmd --fresh         :: ignore the checkpoint and rebuild .venv
install.cmd --timeout 300   :: per-step timeout in seconds (pip gets at least 600)
install.cmd --with-deps     :: also resolve pins from a package index (network required)
install.cmd --python "C:\Path\python.exe"
install.cmd --allow-unverified-python   :: try 3.13 (UNVERIFIED, no compatibility claim)
install.cmd --help
```

It checks the interpreter against the support matrix, creates a private `.venv`, sanitises `pyvenv.cfg`
so the folder can be copied, and installs the pinned `cryptography` / `cffi` / `pycparser` from `wheels\`.

To rebuild: `stop.cmd`, then `install.cmd --fresh`. The old venv is not deleted — it is renamed to
`.venv.previous-<timestamp>` so a working environment is never destroyed silently.

## 4. Program root, data root, first run

### 4.1 Two roots

| Root | Holds | Writes at runtime |
| --- | --- | --- |
| Program root (`AGENTHUB_ROOT`) | code, `wheels\`, `docs\`, `.venv` | only `.venv` plus a few records under `config\` (`data_root.json`, `panel_port.json`); upgrades replace it, so keep no data here |
| Data root (`AGENTHUB_DATA_DIR`) | projects, ledgers, run state, logs, audits, parallel run reports | everything else |

The data root has exactly one declaration, in this order:

1. `AGENTHUB_DATA_DIR` (absolute path);
2. `<program root>\config\data_root.json` (written by `wizard.cmd`).

If both exist they must name the same directory. There is **no silent fallback**; each problem is a refusal
with a stable code:

| Code | Meaning |
| --- | --- |
| `DATA_ROOT_UNSET` | neither the variable nor `config\data_root.json` exists |
| `DATA_ROOT_NOT_DIR` | the declared path is not a directory |
| `DATA_ROOT_INSIDE_APP` | the data root sits inside the program root (an upgrade would destroy user data) |
| `DATA_ROOT_TOO_BROAD` | the data root is a drive root |
| `DATA_ROOT_VERSION_CONFLICT` | the root belongs to another version/build (`AGENTHUB_DATA_ROOT_ALLOW_DRIFT=1` tolerates build drift on `dev`/`preview` only) |
| `DATA_ROOT_CONFIG_INVALID` | `config\data_root.json` is unparsable or has the wrong schema |

Do not point the data root at another installation directory (one that carries its own `VERSION.json`);
that is an identity conflict.

### 4.2 First run

```bat
wizard.cmd --client local --mode offline --data-root "%LOCALAPPDATA%\AgentHub\data" --yes
doctor.cmd
```

- `--mode offline` is the default: local executor only, no online model request.
- The wizard prints install path, interpreter, data-root class, port and client reasons first, and only then
  writes `config.json`, `config\data_root.json` and `config\panel_port.json`. It never stores credentials.
- A brand-new empty data root gets AF05 data and authorization epochs, then read-back verification. A root
  that already has data but no authorization epoch returns `DATA_ROOT_MIGRATION_REQUIRED`; nothing is
  migrated or cleared automatically (see the measured behaviour in 4.2.2).
- `wizard.cmd --port 8781` records the port; `--dry-run` only shows the card; `--allow-data-root-change`
  lets you pick a **new empty** root (old data is never migrated).
- The card reports the port owner (`FREE` / `ADJACENT_INSTANCE` / `FOREIGN_APP` …) plus an alternative port, but the
  wizard does **not** abort on a port conflict; the actual gate runs in `start.cmd` (section 6).

#### 4.2.1 The two `wizard` entry points are not interchangeable

| Entry | Real implementation | Flags | Purpose |
| --- | --- | --- | --- |
| **root `wizard.cmd`** (used throughout this document) | `-m agenthub_onboarding … wizard`, AF04 first-run layer | `--client` `--mode` `--workspace` `--data-root` `--port` `--yes` `--dry-run` `--force` `--allow-data-root-change` `--python` `--json` | current first-run setup: shows the card, records data root and port, writes `config.json` |
| `scripts\wizard.cmd` | `-m agenthub_install.cli wizard` (v0.4.x legacy installer wizard) | only `--root` `--client` `--mode` `--workspace` `--data-root` `--force-data-root` `--keep-data-root` `--force` | historical flow; writes the same `config.json` but has **no** `--yes` / `--port` / `--allow-data-root-change` / `--dry-run` |

Verified: passing `--yes`, `--port` or `--allow-data-root-change` to `scripts\wizard.cmd` is rejected by argparse
(`unrecognized arguments`, exit code 2). Every `--yes` / `--port` / `--force` / `--allow-data-root-change` in this
document belongs to the **root** `wizard.cmd`.

Root `wizard.cmd --help` (measured): `--yes` = accept the displayed defaults non-interactively; `--port` = record the
console port; `--dry-run` = show the card and what would be written, write nothing; `--allow-data-root-change` = allow a
**new empty** data root, old data is never migrated.

#### 4.2.2 What `--force --yes` actually does

`--force --yes` is not a “safer retry” — it writes configuration immediately:

- Measured (`--client local --mode offline --data-root <target> --yes --force`): it writes `config.json` and
  `config\data_root.json` and records the port, then returns the data-root receipt
  (`schema = agenthub.data-root-selection/1`).
- It performs **no migration** and never clears the data root: on a non-empty root that only held a plain user file,
  the command exited 1 with `[STOP] DATA_ROOT_MIGRATION_REQUIRED  Existing data was preserved.` and the file was intact.
- Side effect to plan for: even when it then stops with `DATA_ROOT_MIGRATION_REQUIRED`, `config.json` and
  `config\data_root.json` are already written and point at that data root. Continue through 4.4
  (inspect → preflight → apply → verify), or delete those two files (or point at a brand-new empty root);
  **do not** retry with `--force`.
- For a preview use `--dry-run` (measured: prints the “将写入” card, then `[DRY-RUN] 未写入任何文件。`, exit 0).
- `--yes` only accepts defaults; it bypasses no data-safety check. `--allow-data-root-change` is meaningful only
  when the target root is empty.

`doctor.cmd` stdout is pure JSON (the banner goes to stderr):

- `status: PASS`;
- `cryptography` / `cffi` / `pycparser` come from the offline wheels — if one is reported missing, rerun
  `install.cmd --resume` and read the log; `engine_cli` and uninstalled clients appear as optional gaps;
- `UNKNOWN` client values are intentional when no evidence exists.

Deeper looks: `doctor.cmd --explain` (code, owner and exact fix per failure), `doctor.cmd --copy`
(redacted bundle), `doctor.cmd --json`. Save output with `doctor.cmd > doctor.json`.

### 4.3 Runtime doctor: `runtime_doctor.cmd`

`doctor.cmd` covers install and first run; `runtime_doctor.cmd` covers **version facts and runtime bindings**
(`VERSION.json` identity, source digest, interpreter, component resolution, binding configs, runtime selector).
Correct usage:

```bat
:: 1) make the data root visible — the script never guesses a directory
set "AGENTHUB_DATA_DIR=%LOCALAPPDATA%\AgentHub\data"

:: 2) text mode (default)
runtime_doctor.cmd

:: 3) machine-readable, also written to a file
runtime_doctor.cmd --json --output "%TEMP%\agenthub-runtime-doctor.json"

:: 4) strict: WARN also fails
runtime_doctor.cmd --strict

:: 5) skip some scans
runtime_doctor.cmd --json --no-bindings --no-selector
```

- Without a declared data root it refuses outright:

  ```text
  [REFUSED] AGENTHUB_DATA_DIR is not configured. Run wizard.cmd --data-root <absolute path>.
  ```

  Exit code `9`. This is by design, not a fault.
- Exit codes: `0` pass (WARNs allowed); `2` a `FAIL` exists (or a WARN under `--strict`); `9` no data root.
- It is equivalent to `.venv\Scripts\python.exe -m agenthub_runtime doctor`; `agenthub-admin.cmd runtime-doctor`
  reaches the same check.
- Typical WARNs are “source digest does not match the build record” and “Python differs from the build Python”.
  On the `preview` channel that does not mean the package is broken; on `release` a digest mismatch is a `FAIL`.

### 4.4 Existing data root migration

Only when you intend to keep this data root. Run `stop.cmd` first and confirm `DATA_ROOT` matches
`config\data_root.json` or `AGENTHUB_DATA_DIR` exactly. `TARGET_BUILD` must be the `build_id` from the shipped
`VERSION.json` (`start.cmd --version`), never a copied example value.

```bat
:: Run in cmd from the AgentHub program root
set "DATA_ROOT=%LOCALAPPDATA%\AgentHub\data"
set "TARGET_BUILD=<build_id from VERSION.json>"
set "AGENTHUB_DATA_DIR=%DATA_ROOT%"
set "PYTHONPATH=%CD%\tools\af05_migration"
.venv\Scripts\python.exe -m ahmig.cli inspect --data-root "%DATA_ROOT%" --app-root "%CD%" --json --out "%TEMP%\agenthub-af05-inspect.json"
.venv\Scripts\python.exe -m ahmig.cli preflight --data-root "%DATA_ROOT%" --app-root "%CD%" --assume-stopped --json --out "%TEMP%\agenthub-af05-preflight.json"
```

Review `ok`, target version, refusals, required space and snapshot directory. Stop if preflight fails or the
snapshot location/space is unsuitable. Only then:

```bat
.venv\Scripts\python.exe -m ahmig.cli apply --data-root "%DATA_ROOT%" --app-root "%CD%" --assume-stopped --on-failure stop --target-build "%TARGET_BUILD%" --json --out "%TEMP%\agenthub-af05-apply.json"
.venv\Scripts\python.exe -m ahmig.cli verify --data-root "%DATA_ROOT%" --app-root "%CD%" --json --out "%TEMP%\agenthub-af05-verify.json"
wizard.cmd --client local --mode offline --data-root "%DATA_ROOT%" --force --yes
```

`apply` creates and verifies the snapshot described by preflight. Confirm `verify.json` reports `ok: true`
before rerunning the wizard. If any step refuses or errors, keep the data, snapshot and epoch files intact.

The last command above is the **root** `wizard.cmd` with `--force --yes`, and it writes `config.json` and
`config\data_root.json` immediately once the data-root checks pass. Run it only after `verify.json` reports
`ok: true`. If the data root has not been migrated it stops with `DATA_ROOT_MIGRATION_REQUIRED` (exit 1) and leaves the
data untouched, but the configuration already points at that root — go back to inspect/preflight, never retry with
`--force`, and never substitute `scripts\wizard.cmd`.

## 5. Offline demo (about 3 minutes)

```bat
run_demo.cmd
```

Expect eight stages, then the panel URL, exit code 0. It uses a fixture project, needs no Doubao/Codex/Antigravity
account and spends no model quota. The demo may occupy the default port; run `stop.cmd` afterwards.

## 6. Start, panel, ports

```bat
start.cmd                      :: default 8765, then prints the status card
start.cmd --port 8781          :: this run only
start.cmd --no-browser
start.cmd --status             :: version / build / data root / running instance
start.cmd --check              :: read-only preflight (interpreter, data root, port owner)
start.cmd --diagnose           :: redacted diagnostic bundle
stop.cmd                       :: stop only this program root's instance
stop.cmd --status              :: inspect without killing
```

The panel listens on `127.0.0.1` only. Port precedence: `AGENTHUB_PANEL_PORT` >
`<program root>\config\panel_port.json` > `8765`.

Before starting, `start.cmd` classifies the port owner (`netstat` plus process command line — it never guesses
and never kills):

| Result | Meaning | Behaviour |
| --- | --- | --- |
| `FREE` | nothing listening | start |
| `SELF_ROOT` and healthy | this program root's panel | exit 6, treated as “already running” |
| `SELF_ROOT` but unhealthy | leftover or still starting | exit 7, run `stop.cmd` then `start.cmd` |
| `ADJACENT_INSTANCE` | another AgentHub installation | exit 5, `E_PORT_ADJACENT_INSTANCE` plus an alternative port |
| `FOREIGN_APP` | an unrelated program | exit 5, `E_PORT_FOREIGN_APP`; nothing is terminated |

First-run order: **Overview** (goal → preview plan → confirm in Chat & plan) → **Run** → **Resources & settings** →
**Advanced DAG** only for manual dependencies.

### 6.1 Port conflicts between versions

Different versions have **separate program roots and separate data roots**, but all want `8765` by default.

1. **Never kill another install's process.** No AgentHub script kills across installations. `stop.cmd` stops a
   listener only when its command line names this root's `app\server\l05_server.py` on this port and the pid record
   matches; an adjacent installation or foreign app returns 6 (`E_FOREIGN_LISTENER`) and is left alone.
2. **Make the other version yield:** run its own `stop.cmd` inside that installation directory.
3. **Move this version instead** (recommended, touches nothing else):

   ```bat
   start.cmd --port 8781                      :: this run
   wizard.cmd --port 8781                     :: persist to config\panel_port.json
   set AGENTHUB_PANEL_PORT=8781 && start.cmd  :: temporary, highest priority
   ```

4. **Inspect first:** `start.cmd --check` prints the port owner, pid and the next free port going upward.

### 6.2 Human approval and task execution

Approval must happen in a real interactive Windows terminal:

```bat
agenthub-admin.cmd task-scan
agenthub-admin.cmd task-approve <task-id>
agenthub-admin.cmd task-run <task-id>
agenthub-admin.cmd task-result <task-id>
```

`task-approve` displays the task, project, goal, permissions, content digest, expiry and confirmation phrase;
the operator types the phrase personally. HTTP requests, redirected or piped input, and test mode do not replace
it (web `POST /api/v040/*` always returns 410). Expired drafts or changed task content require a fresh scan and
approval. Approved Local workflows use supported fixed local templates; they do not enable online models,
production workers or system-level isolation. The TTY check prevents accidents; it is not a security boundary
against arbitrary code running under the same account.

## 7. Connect an AI client (MCP)

This build ships **two different MCP entry points**. Keep them apart:

| Entry | Server name (`SERVER_INFO`) | Tool surface | Purpose |
| --- | --- | --- | --- |
| `agenthub-mcp.cmd` | `agenthub-mcp` | **9** `ah_*` tools | current worker/orchestration surface: status, authorization check, local check, review, dispatch, parallel dispatch, workflow, task status |
| `personal\controller\mcp_server.py` | `agenthub-controller-mcp` | **21** `agenthub_*` tools (**13** with `AGENTHUB_MCP_PROFILE=readonly`) | legacy controller surface: projects, tasks, sessions, artifacts, handoff — different parameters and authorization model |

So “9 tools” is the size of the **worker MCP** only, not the total number of MCP tools in the product. Both can be
attached to the same client; the names, semantics and authorization requirements are independent, and
`MCP_GUIDE.md` covers the first set only.

Worker MCP setup:

```bat
set "AGENTHUB_DATA_DIR=%LOCALAPPDATA%\AgentHub\data"
agenthub-mcp.cmd
```

Point the client's `command` at `agenthub-mcp.cmd` and pass the same `AGENTHUB_DATA_DIR`. A working data root must
exist first; otherwise `ah_status` returns `host_trust.ok=false, code=DATA_ROOT_MISSING`.

- Offline and zero budget by default. Real model execution requires one-time owner setup of Host Trust, pinning
  and a trust root or lease (`provider-setup.cmd quickstart` / `trust-root add`); otherwise calls are `BLOCKED`
  and return an `owner_action_command`.
- Outside a trust root, path escapes, unlisted models, exhausted daily budget and remote pushes fall back to
  Tier 2, which requires real TTY approval.
- **“0-Token” means the AgentHub local path issues no model request** (`model_requests: 0`). It does not mean the
  calling AI client's turn costs nothing.
- Use your own official accounts, subscriptions and licences. The repository ships no credentials, cookies or
  login state. `UNKNOWN` never means “ready”; quota exhaustion is reported explicitly (`QUOTA_BLOCKED`, etc.).
  No automatic quota purchase.

Antigravity requires the official CLI installed and logged in, or `AGENTHUB_AGY_EXE` pointing at the executable.

## 8. Update

1. `stop.cmd`; 2. back up the data root (`%AGENTHUB_DATA_DIR%`); 3. replace program files (keep the data root out
of the program folder); 4. run `install.cmd` (the old venv is quarantined as `.venv.previous-<timestamp>`);
5. `wizard.cmd --data-root <same data root>`, then `doctor.cmd` and `start.cmd`.

When carrying an older data root across versions, follow 4.4 (inspect → preflight → apply → verify) first.

## 9. Uninstall

```bat
uninstall.cmd
```

Type `REMOVE`, then `YES`. It removes only `.venv\` and `scripts\state\`. The data root, project data and demo
output stay; delete the folder manually when you no longer need it.

## 10. Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `E_PYTHON_MISSING` | no python on PATH | install CPython 3.12.x with Add to PATH, reopen cmd, or pass `--python` |
| `E_PYTHON_UNVERIFIED` | interpreter is 3.13 | use 3.12.x; `--allow-unverified-python` only for an explicit experiment |
| `E_PYTHON_UNSUPPORTED` | other version or sandbox-bundled interpreter | use the python.org 3.12.x, not someone else's `.venv` |
| `E_VENV_FAILED` / `E_VENV_PERMISSION` | managed folder, network drive, permissions | move to a local writable folder and `install.cmd --resume` |
| `E_DEPS_WHEEL_INCOMPATIBLE` | wheels do not match the interpreter (3.12 only) | reinstall with official 3.12.x |
| `start.cmd` exit 3 | status facts unavailable, or the data-root bootstrap step failed (`E_BOOTSTRAP`) | see `start.cmd --status`; on bootstrap failure run `doctor.cmd --explain` |
| `start.cmd` exit 4 | the console process did not come up (port/deps/stale listener) | follow the printed hints: change port, `stop.cmd`, or `install.cmd --resume`; log at `<data root>\l05_ctl\l05.log` |
| `start.cmd` exit 5 | port held by an adjacent install or foreign app | stop it in its own install, or run this one `--port 8781`; never kill it |
| `start.cmd` exit 6 | this root's panel already runs | open that port; to restart use `stop.cmd` then `start.cmd` |
| `start.cmd` exit 7 | stale listener failed the health check | `stop.cmd` then `start.cmd`; otherwise `diagnose.cmd` |
| `[STOP] E_DATA_ROOT_UNSET` | no data root declared | `wizard.cmd --data-root <absolute path>` |
| `[STOP] DATA_ROOT_MIGRATION_REQUIRED` (exit 1) | the data root holds data but no AF05 authorization epoch; `config.json` and `config\data_root.json` are already written before the stop | complete 4.4 (inspect → preflight → apply → verify) and rerun the wizard; do not retry with `--force`, do not clear the data root |
| AF05 data-root initialization refused (R15 blocker, open) | known 0.6.1 blocker in AF05 initialization; fix owned by A07 | do not work around it or edit epochs; keep `wizard.cmd --dry-run` and `doctor.cmd --explain` output for the report and wait for the fix |
| `runtime_doctor.cmd` exit 9 | no data root declared | set `AGENTHUB_DATA_DIR` or run `wizard.cmd` |
| Resource page shows `UNKNOWN` | clients expose no version/quota | expected; check `doctor.cmd` required items |
| `agy` failures | official CLI missing or not logged in | install/login, or set `AGENTHUB_AGY_EXE` |

## 11. Privacy and limits

Loopback only. The program root is read-only apart from `.venv` and a few `config\` records. Project state and
artifacts live in the data root and each project's own `.agent*` directories; uninstall keeps them. Offline by
default, approval cannot be bypassed, trust roots are owner-signed, quota is never purchased automatically, and
nothing is pushed remotely. This is a personal single-machine tool, not a multi-tenant isolation platform.
Licensing follows the repository `LICENSE`; do not redistribute without permission.