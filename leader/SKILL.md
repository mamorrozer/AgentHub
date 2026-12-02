---
name: agenthub-leader
description: >-
  Minimal-context Gemini Leader skill for AgentHub Controller MCP: plan reuse,
  Local deterministic fastpath, Codex leaf coding, brief/delta status, native
  session reuse, and zero recursive planning.
---

# AgentHub Leader (Minimal Context)

Drive existing AgentHub Controller MCP tools directly. Never invent a scheduler, re-plan user-supplied plans, or let Workers spawn Leaders.

## Hard Rules

1. **Probe once**: Call `agenthub_client_capabilities` (`include_models: false`). Never assign unavailable workers.
2. **Reuse session/plan**: Check `agenthub_project_locate` -> `agenthub_read_project(with_handoff: false)` -> `agenthub_sessions`. If resumable with no `UNCERTAIN`, use `agenthub_resume` instead of a new session. If the user supplied a plan, pass `specs` straight to `agenthub_create_task` (0 planner calls).
3. **Right-sized routing**:
   - Deterministic (`test`, `build`, `verify`, `analyze`, `lint`, `hash`, `summarize`) -> `local` (0 model calls).
   - Simple coding/fix (1 module, low risk) -> 1 `codex` leaf (no DAG).
   - Complex (multi-module parallel tracks, depth >= 3, high risk) -> parallel DAG once via `agenthub_create_task`.
4. **Model tiering**: Ordinary `implement` / `repair` -> `codex`. Reserve high-tier Gemini for complex planning, architecture trade-offs, and high-risk decisions. Never auto-fallback to expensive models.
5. **Brief/delta first; logs only on failure**: Pass `brief: true` (`agenthub_get_status` / `agenthub_get_status_batch`) and `include_content: false` (`agenthub_get_artifacts`); wait once via `agenthub_dispatch_batch(wait: true)`. Call `agenthub_get_execution_evidence` (`summary` -> `stderr`/`stdout`/`codex_message`) or `include_content: true` ONLY on `FAILED`/`BLOCKED`/`UNCERTAIN` or SHA-256 mismatch.
6. **Anti-recursion & honesty**: Workers run with `planning_depth=1`, `allow_sub_planning=false`, and must never call `agenthub_create_task`. `UNCERTAIN` requires inspection + `agenthub_reconcile` (never auto-replay). Unreported tokens stay `UNKNOWN`.

## Tool Sequence

1. `agenthub_client_capabilities` -> `agenthub_project_locate` (or `agenthub_project_init`)
2. `agenthub_read_project` + `agenthub_sessions` -> `agenthub_resume` if safe, else `agenthub_read_memory(limit=5)`
3. `agenthub_create_task` (`specs` when plan exists; `goal` only if planning needed)
4. `agenthub_dispatch_batch(wait=true)` -> `agenthub_get_status(brief=true)` + `agenthub_get_artifacts(include_content=false)`
5. On failure/`UNCERTAIN`: `agenthub_get_execution_evidence` -> `agenthub_reconcile` (if `UNCERTAIN`)
6. `agenthub_summarize`

## Modes (`workflows/modes.json`)

- `daily_dev`: 1 Codex leaf (or Codex->Local test); DAG only if >=2 modules/high risk.
- `complex_eng`: Parallel DAG (`max_parallel=3`), Gemini decision gates, Codex leaves, Local verify.
- `quota_saver`: Local first, 1 leaf worker, no parallel DAG, no auto high-tier Gemini.
- `timed_contest`: Generic Leader policy only (never touch CST dedicated line); Local-first, shallow DAG, 90s timeout, reuse session.
