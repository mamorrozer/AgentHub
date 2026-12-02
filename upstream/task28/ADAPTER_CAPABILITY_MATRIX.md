# Adapter capability matrix

Status: **TEST_ONLY / NOT PRODUCTION**.

| Priority | Client | Auto dispatch | Real client | Blocker |
|---:|---|---|---|---|
| 1 | `opencode-cli` | YES (conditional) | NOT_RUN / NOT_VERIFIED | REAL_PREFLIGHT_NOT_RUN |
| 2 | `doubao-cli` | YES (conditional) | NOT_RUN / NOT_VERIFIED | REAL_PREFLIGHT_NOT_RUN |
| 3 | `workbuddy-acp` | NO | NOT_RUN / ACP_INITIALIZE_UNPROVEN | ACP_INITIALIZE_UNPROVEN |
| 4 | `workbuddy-manual` | NO | NOT_RUN / MANUAL_ONLY | NO_VERIFIED_TERMINAL_SESSION_CONTRACT |
| 99 | `codex` | NO | DISABLED | CODEX_DISABLED |

## Operation support

| Client | doctor | prepare | start | poll | cancel | reconcile | collect_artifacts | cleanup |
|---|---|---|---|---|---|---|---|---|
| `opencode-cli` | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY |
| `doubao-cli` | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY | SUPPORTED_TEST_ONLY |
| `workbuddy-acp` | BLOCKED | BLOCKED | BLOCKED | BLOCKED | BLOCKED | BLOCKED | BLOCKED | LOCAL_ONLY |
| `workbuddy-manual` | MANUAL_REQUIRED | MANUAL_REQUIRED | MANUAL_REQUIRED | MANUAL_REQUIRED | MANUAL_REQUIRED | LIMITED_TO_HANDOFF | LIMITED_TO_HANDOFF | LOCAL_ONLY |
| `codex` | DISABLED | DISABLED | DISABLED | DISABLED | DISABLED | DISABLED | DISABLED | DISABLED |

`SUPPORTED_TEST_ONLY` means the lifecycle was exercised only against a
controlled synthetic STDIO client through the synthetic Host broker. It
does not mean a real OpenCode or Doubao model request succeeded.

## Guardrails

- Codex is disabled and has no automatic dispatch route.
- WorkBuddy ACP remains `BLOCKED` until a real initialize response is
  captured; the synthetic ACP handshake proves framing only.
- Adapters cannot spawn a process; `agenthub_workers` has no process or
  network imports. The Host broker owns every launch.
- No token, cookie, API key, private key or account file was read.
