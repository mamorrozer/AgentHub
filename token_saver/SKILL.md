---
name: token-saver
description: >-
  Run tasks through the reusable, low-token Token-Saver v1.1.1 dynamic workflow
  using Antigravity run_workflow. Enforces strict criterion-to-check evidence,
  high-risk security review, full-file snapshot auditing, and honest token tracking.
---

# Token-Saver Workflow Skill (v1.1.1)

Use this skill when the user wants a cross-project, low-token orchestration workflow via Antigravity's `run_workflow` tool, or explicitly invokes `token-saver`.

- Do **not** activate for trivial 1-step questions that need no orchestration.
- Prefer `deterministic_only=true` with `deterministic_commands` and explicit `criteria_checks` for non-high-risk script/test tasks (0 subagent calls; note main-session tokens still apply).
- High-risk tasks always enforce security review even on `deterministic` routes.
- Do **not** route the native Token-Saver executor to `codex`, `swarm`, `inherit`, or `claude`.
- When the user selects `execution_backend="agenthub"` or `"hybrid"` and policy enables Codex, normal implementation and repair leaves go through the AgentHub Controller as Codex Workers; tests and builds go to Local. Do not launch Codex directly from Token-Saver.

## Files

- Core workflow script: [token-saver.py](./token-saver.py)
- External AgentHub backend: [agenthub_backend.py](./agenthub_backend.py)
- Policy and limits config: [config.json](./config.json)
- Full documentation: [README.md](./README.md)
- Mock unit & negative tests: [test_token_saver.py](./tests/test_token_saver.py)
- AgentHub backend tests: [test_agenthub_backend.py](./tests/test_agenthub_backend.py)

## Invocation Steps

1. Collect `task`, optional `workdir`, `mode` (`"balanced"` default), `execution_backend` (`"antigravity_native"` default, `"agenthub"`, or `"hybrid"`), `acceptance_criteria`, `verify_commands`/`deterministic_commands`, and explicit `criteria_checks` mapping.
2. Call `run_workflow(ScriptPath="<AgentHub 发行根>/token_saver/token-saver.py", Cwd=..., Description=..., Args={...})`.
3. Inspect the JSON report in `Output:`:
   - `PASS`: every criterion backed by mapped command checks, explicit read-only evidence, or Reviewer approval with zero unresolved `security_findings`.
   - `NEEDS_VERIFICATION` / `NEEDS_INPUT` / `BLOCKED` / `BLOCKED_POLICY` / `STOPPED_*`: report exact status, `criteria_evidence`, `token_usage` (`ZERO_AGENT_CALLS` / `PARTIAL` / `AVAILABLE` / `UNKNOWN`), `execution_backend`, `handoff_metrics`, and `snapshot_audit_coverage`.
