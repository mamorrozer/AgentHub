---
name: agenthub-leader
description: >-
  Interchangeable Leader skill (Codex / AGY / Claude) for AgentHub dual-layer MCP:
  distinguishes Worker MCP (`ah_*` lightweight invocation) and Controller MCP
  (`agenthub_*` full governance), Local-first deterministic fastpath, multi-worker
  routing, and zero recursive planning.
---

# AgentHub Leader (Dual-Layer Policy)

Codex, AGY, and Claude can interchangeably act as **Leader (主控)** driving AgentHub's two current MCP entrypoints (`ah_*` and `agenthub_*`). Never invent a scheduler, re-plan user-supplied plans, or let Workers spawn Leaders.

## Architecture Roles

- **Leader (主控)**: Codex / AGY / Claude — plans, decomposes DAGs, assigns Workers, and reconciles results.
- **Agent Runtime**:
  - **Worker MCP (`ah_*`, `agenthub-mcp`)**: Lightweight invocation entrypoint (`ah_status`, `ah_authorize_check`, `ah_run_local_check`, `ah_review_git_diff`, `ah_read_review_report`, `ah_dispatch_task`, `ah_parallel_dispatch`, `ah_workflow_run`, `ah_task_status`).
  - **Controller MCP (`agenthub_*`, `agenthub-controller-mcp`)**: Full-governance entrypoint (`agenthub_create_task`, `agenthub_dispatch_batch`, `agenthub_get_status`, `agenthub_reconcile`, etc., 21 tools total / 13 in `readonly` profile).
  - **Local / Worker Execution Environment**: Local deterministic runner and gated external workers.
- **Model Service**: `Neon` (AGY auto-default), `Carbon` (prohibited from auto-fallback/auto-escalation), `Codex`, `DeepSeek`, etc.
- **Channel**: MCP (`2025-06-18`), CLI, or Host/Broker dispatch.

## Hard Rules

1. **Probe once**: On Controller MCP, call `agenthub_client_capabilities` (`include_models: false`); on Worker MCP, call `ah_status` / `ah_authorize_check`. Never assign unavailable or unauthorized workers.
2. **Reuse session/plan**: On Controller MCP, check `agenthub_project_locate` -> `agenthub_read_project(with_handoff: false)` -> `agenthub_sessions`. If resumable with no `UNCERTAIN`, use `agenthub_resume`. If the user supplied a plan, pass `specs` straight to `agenthub_create_task` (0 planner calls).
3. **Dual-layer entrypoints & target protocol status**:
   - **`ah_*` (Worker MCP — lightweight invocation entrypoint)**: For low-risk, read-only, diff-review, or single-module leaf tasks (`ah_dispatch_task`, `ah_review_git_diff`, `ah_workflow_run`, `ah_parallel_dispatch`); still strictly subject to `trust-root`, `owner` approval, quota, and `Host/Broker` gating (never bypasses permissions).
   - **`agenthub_*` (Controller MCP — full-governance entrypoint)**: For high-risk, long-running, file-writing, multi-step DAGs, session/memory handoff, and production execution governance.
   - **`Agent Task Contract` (future unified protocol) & `OrchestrationRouter` status**: `Agent Task Contract` is the target unified task protocol to be used by both layers in the future. **`OrchestrationRouter` is NOT yet wired into either real entrypoint (`ah_*` or `agenthub_*`)**; the two entrypoints remain separate today—never treat target unified routing as an already-completed runtime capability.
4. **Right-sized routing & task shaping**:
   - **Local-first**: Deterministic (`test`, `build`, `verify`, `analyze`, `lint`, `hash`, `summarize`) -> `local` (0 model calls; `ah_run_local_check` on Worker MCP).
   - **Low-capability models**: Specify exact file scope, inputs/outputs, and verification steps.
   - **High-capability models**: Provide goal, boundaries, and acceptance criteria; let them analyze and implement.
   - **Complex multi-module work**: Build a parallel DAG once via `agenthub_create_task` (Controller MCP), or up to 2–4 disjoint tasks on clean Git HEAD via `ah_parallel_dispatch` (Worker MCP).
5. **Model tiering**: `Neon` is AGY's automatic default. `Carbon` is prohibited from auto-fallback or auto-escalation. Reserve high-tier models for complex planning, architecture trade-offs, and high-risk decisions.
6. **Brief/delta first; logs only on failure**: Pass `brief: true` (`agenthub_get_status` / `agenthub_get_status_batch`) and `include_content: false` (`agenthub_get_artifacts`); wait once via `agenthub_dispatch_batch(wait: true)`. Call `agenthub_get_execution_evidence` or `include_content: true` ONLY on `FAILED`/`BLOCKED`/`UNCERTAIN` or SHA-256 mismatch.
7. **Anti-recursion & honesty**: Workers run with `planning_depth=1`, `allow_sub_planning=false`, and are prohibited from recursive planning (must never spawn Leaders, sub-DAGs, or call `agenthub_create_task` / `ah_dispatch_task` / `ah_workflow_run` / `ah_parallel_dispatch`). `UNCERTAIN` is prohibited from auto-replay and requires inspection + `agenthub_reconcile`. `UNKNOWN` usage must NOT be written as `0` (keep literal `UNKNOWN`, never pretend free).

## Tool Sequence

### Controller MCP (`agenthub_*` — Full Governance)

1. `agenthub_client_capabilities` -> `agenthub_project_locate` (or `agenthub_project_init`)
2. `agenthub_read_project` + `agenthub_sessions` -> `agenthub_resume` if safe, else `agenthub_read_memory(limit=5)`
3. `agenthub_create_task` (`specs` when plan exists; `goal` only if planning needed)
4. `agenthub_dispatch_batch(wait=true)` -> `agenthub_get_status(brief=true)` + `agenthub_get_artifacts(include_content=false)`
5. On failure/`UNCERTAIN`: `agenthub_get_execution_evidence` -> `agenthub_reconcile` (if `UNCERTAIN`)
6. `agenthub_summarize`

### Worker MCP (`ah_*` — Lightweight Invocation)

1. `ah_status` -> `ah_authorize_check` (verify `trust-root`, `owner` lease, and quota before online calls)
2. `ah_run_local_check` (0-token local verification first)
3. `ah_review_git_diff` + `ah_read_review_report`, or `ah_dispatch_task` / `ah_parallel_dispatch` / `ah_workflow_run` -> `ah_task_status`

## Modes (`workflows/modes.json`)

- `daily_dev`: 1 leaf worker (or Worker -> Local test); DAG only if >=2 modules/high risk.
- `complex_eng`: Parallel DAG (`max_parallel=3`), high-tier decision gates, leaf workers, Local verify.
- `quota_saver`: Local first, 1 leaf worker, no parallel DAG, no auto-escalate.
- `timed_contest`: Generic Leader policy only (never touch CST dedicated line); Local-first, shallow DAG, 90s timeout, reuse session.
