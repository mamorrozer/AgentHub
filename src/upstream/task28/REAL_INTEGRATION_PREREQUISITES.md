# Real integration prerequisites and command templates

Status: **TEST_ONLY — none of these commands was executed in TASK 28**.

The templates below are the exact argument shapes produced by the adapter
builders. They are planning artifacts, not a claim of real client success.

## Common boundary

All real launches must go through the Host Launch Broker. The adapter creates
`request.json` with the input manifest, prompt SHA-256, expected artifact
manifest, timeout and budget, then submits a single-use launch request. A real
start is accepted only if the broker returns a verified launch fact.

`RUN_WORK = <state_root>/runs/<attempt>/work` and
`RUN_OUTPUTS = <state_root>/runs/<attempt>/outputs`. The client may write only
those directories. AgentHub itself must not read a client's token, cookie, API
key, private key or account configuration.

## 1. OpenCode

### Prerequisites

- Official `opencode` executable at an absolute path, with its version and
  SHA-256 pin recorded.
- Free/paid quota is explicitly confirmed. RC1 recorded `BLOCKED_QUOTA` for an
  earlier real review; do not retry a quota failure.
- Approved model, e.g. `<MODEL>` (RC1 used a free Mimo profile; verify current
  availability before use).
- An isolated `ah_synthetic_worker` / `ah_worker` agent definition that denies
  shell, network and writes outside the run work/output directories.
- Host Launch Broker grant bound to task/plan/step/run/attempt, prompt hash,
  input hash and exact argv.
- `--pure` is retained so plugins are not loaded. Do not add `always_allow`.

### Exact command template

```text
<OPENCODE_EXE> --pure --print-logs --log-level WARN run
  --dir <RUN_WORK>
  --agent <AGENT_NAME>
  [--session <SESSION_ID>]
  --format json
  --model <MODEL>
  --title "AgentHub worker <TASK_ID>"
  -- <PROMPT_TEXT>
```

For a fresh attempt omit `--session`. `--session` may only be used when the
Host broker proves a prior session is being resumed and the budget separately
authorizes it; the default is one fresh launch.

### Authorization scope

- Read/write `<RUN_WORK>` and `<RUN_OUTPUTS>` only.
- No shell tool, MCP tool, GUI action, browser, network fetch or event-platform
  operation.
- The client may use its own existing login through normal OS permissions; the
  adapter does not open or copy those files.
- The broker, not the adapter, owns OS identity, cwd, environment and process
  creation.

### Budget

- `unit=launches`, `max_launches=1` per attempt.
- Timeout: 75 seconds (RC1 defaults); no automatic retry.
- On timeout/unknown, the launch remains consumed and `replay_allowed=false`.
- Model usage tokens may be `UNKNOWN`; never fabricate them.

### Expected artifacts

```text
outputs/artifact.json        declared result (schema + task_id + run_id)
stdout.log                   raw JSONL events
stderr.log                   raw client diagnostics
request.json                 input manifest + exact argv hash
state.json, events.jsonl     durable attempt state
artifacts.json               independently computed hashes/schema result
launch fact / receipt        Host broker evidence, when a real broker exists
```

`artifact.json` is required even if the client prints a “success” text. Missing
or hash-mismatched artifacts produce `REJECTED`, not `RESULT_READY`.

## 2. Doubao CLI

### Prerequisites

- Official `doubao` executable at an absolute path, version and SHA-256 pin
  recorded.
- Approved model/effort. RC1’s supported canary used `seed-lite-7b` / `low` and
  a 75-second timeout; preserve the same narrow scope unless separately
  approved.
- Quota and account authorization confirmed by the user; AgentHub does not read
  the CLI config or credential files.
- One fresh launch per attempt; no automatic retry on quota or HTTP errors.
- Host Launch Broker grant with exact argv, cwd, prompt and input hashes.

### Exact command template

```text
<DOUBAO_EXE> -C <RUN_WORK>
  [--resume <SESSION_ID>]
  -p <PROMPT_TEXT>
  --model seed-lite-7b
  --effort low
  --permission-mode ask_always
  --output-format json
```

A resume is a separate authorized launch and is not implicit. The default
synthetic/offline path never carries a real session or account.

### Authorization scope

- Read/write `<RUN_WORK>` and `<RUN_OUTPUTS>` only.
- No GUI automation, MCP call, browser action or event-platform operation.
- `ask_always` is retained; do not silently switch to an allow-all mode.
- Do not use Codex as fallback.

### Budget

- `unit=launches`, `max_launches=1` per attempt.
- 75-second timeout; usage/cost may be `UNKNOWN`; no paid escalation.
- A timeout or disconnect retains the consumed launch and blocks replay.

### Expected artifacts

Same set as OpenCode: `outputs/artifact.json`, `stdout.log`, `stderr.log`,
`request.json`, `state.json`, `events.jsonl`, `artifacts.json`, plus the broker
launch fact when live.

## 3. WorkBuddy

### 3.1 ACP route — BLOCKED

Status: `ACP_INITIALIZE_UNPROVEN`. The synthetic ACP fixture only proves
newline-delimited JSON-RPC framing and request correlation. It is not a real
WorkBuddy handshake. Historical config files, CLI help and `wb-shim:8790` are
not evidence.

Required before any exact command can be published:

1. Official WorkBuddy ACP launch command and supported protocol version.
2. Real `initialize` response with `serverInfo`, `protocolVersion` and
   capabilities, captured from the approved binary.
3. `session/new`, `session/prompt`, `session/cancel` and terminal semantics.
4. Verified MCP tool inventory and scope.
5. Host broker grant bound to the ACP session and exact argv.

Until all five exist: **no command template, no automatic start, no synthetic
handshake promoted to real success**.

### 3.2 Manual handoff — MANUAL_REQUIRED

There is no command. The adapter creates `handoff/REQUEST.json`; a human
operator must place files under `outputs/` and write `handoff/RECEIPT.json`:

```json
{
  "schema": "agenthub.manual-receipt/1",
  "operator": "<human name>",
  "action": "reviewed",
  "note": "<what was checked>"
}
```

A receipt alone is not success; declared files are still hashed and schema
checked. The result remains manual evidence, not a WorkBuddy API success.

### 3.3 Documented WorkBuddy API

RC1 records an Open API with health/message/history behavior but no authoritative
session/result terminal event, no session ID and no cancel endpoint. That route
is therefore `MANUAL_REQUIRED` for worker artifacts and `auto_dispatch=NO`.

### Budget and authorization

- Automatic ACP launches: **0**.
- Manual handoff: at most one human handoff per attempt.
- No OAuth request, credential read, GUI action, MCP call or account change in
  this task.
- A real WorkBuddy API integration would require separately approved OAuth
  scopes and a terminal-result contract.

## 4. Codex

Status: **DISABLED**. No automatic dispatch candidate, no adapter start route,
no fallback, no quota use. A separate approved task is required before adding
any Codex path.

## 5. Other clients

No other client has a documented and approved non-interactive interface in the
RC1/TASK 10 records. No CLI, ACP switch or endpoint was invented. New clients
must remain `BLOCKED` or `MANUAL_REQUIRED` until an official interface is
verified.

## 6. Real launch evidence still missing

A real integration run must additionally produce:

- broker launch fact and grant consumption evidence;
- real executable hash and version;
- real stdout/stderr and exit code;
- real session ID;
- model/usage record or explicit `UNKNOWN`;
- independently computed artifact hashes;
- a receipt binding the launch, session and artifact hashes.

The synthetic DAG in `logs/dag_demo.json` is not that evidence.
