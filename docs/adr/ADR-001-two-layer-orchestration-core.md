# ADR-001: Two-Layer Orchestration Core & Shared Control Plane (R17-A01)

- **Status**: Accepted (First Vertical Slice)
- **Branch**: `r17/a01-orchestration-core`
- **Scope**: Provider-agnostic Task/Result contracts, 8-op lifecycle guard, `worker-result/1` compatibility adapters, Shared Control Plane ports.

## 1. Context

AgentHub already has battle-tested subsystems:
- **Worker Execution (`agenthub_workers/`)**: 8-operation lifecycle (`doctor`, `prepare`, `start`, `poll`, `cancel`, `reconcile`, `collect_artifacts`, `cleanup`), 7 coordination IDs, `agenthub.worker-result/1` envelope, credential redaction (`redact_text`, `safe_data`), execution tiers (`TEST_ONLY`, `LOCAL_TRUSTED_OWNER`, `REAL_LOW_PRIVILEGE`), and `HostLaunchBrokerPort`.
- **Capability Registry (`agenthub_ext/registry.py`)**: `agenthub.capabilities/1` capability matrix.
- **Model Service Catalog (`agenthub_model_router/catalog.py`)**: `agenthub.model_router.catalog/1` with `auth`, `quota`, `price`, `execution.verified`, and `availability`.
- **Task Center (`agenthub_task_center/model.py`)**: read-only unified task projection (`agenthub.taskcenter.collection/1`) over the N02 ledger.

Rewriting these subsystems would create regressions and duplicate sources of truth. What was missing is a single, versioned, provider-agnostic contract layer uniting:
1. **Lightweight Invocation Layer (`LIGHTWEIGHT_INVOKE`)**: bounded direct dispatch (`ah_*` MCP / CLI fastpath).
2. **Full Governance Layer (`FULL_GOVERNANCE`)**: approval-epoch-gated, ledger-backed execution.
3. **Shared Control Plane**: uniform read/gate ports over Agent Registry, Model Service Catalog, Task Center, and Host Launch Broker.

## 2. Decision

Introduce `agenthub_orchestration/` as a thin, zero-dependency orchestration core:

1. **Versioned Contracts (`agenthub_orchestration/contracts.py`)**:
   - `agenthub.agent-task/1` (`version: "1.0.0"`)
   - `agenthub.agent-result/1` (`version: "1.0.0"`)
   - **Unknown-field policy**: `REJECT` on top-level and known nested blocks (`UNKNOWN_FIELD_REJECTED`). Forward-compatible metadata goes strictly under `ext` (recursively sanitized).
   - **Fail-closed invariants**:
     - `permission_state`, `identity_state`, `quota_state` (non-local), or `model_id` (non-local) unknown/unverified/denied on `prepare`/`start` -> `BLOCKED` (`PERMISSION_UNKNOWN` / `PERMISSION_DENIED` / `IDENTITY_UNKNOWN` / `QUOTA_UNKNOWN` / `MODEL_UNKNOWN`).
     - `FULL_GOVERNANCE` `prepare`/`start` requires non-empty `approval_epoch` (`APPROVAL_EPOCH_REQUIRED`).
     - **Carbon guard**: any `carbon` model/service requires `selection_mode == "EXPLICIT"`, `explicit_human_selection == True`, `is_fallback == False`, `is_escalation == False`; otherwise `CARBON_AUTO_ROUTE_FORBIDDEN`.
     - **Anti-recursion**: `caller.role == "WORKER"` cannot set `creates_leader_task=True` (`WORKER_RECURSION_FORBIDDEN`), cannot set `allow_sub_planning=True` (`SUB_PLANNING_FORBIDDEN`), and must declare `planning_depth >= 1`.
     - **Usage honesty**: `usage.state == "UNKNOWN"` requires `null` for `input_tokens`, `output_tokens`, `total_tokens`, and `cost_usd`; numeric `0` is rejected (`UNMEASURED_USAGE_ZERO_FORBIDDEN`). `MEASURED` requires `evidence_ref`.
     - **Verification honesty**: `test_only=True` cannot assert `execution_verified`, `auto_executable`, or `production_eligible`; claiming any requires `evidence_tier == "REAL_VERIFIED"` and non-empty `evidence` (`UNVERIFIED_CLAIM_FORBIDDEN`).
     - **Credential redaction**: reuses `agenthub_workers.contract.safe_data` and `redact_text` across `payload`, `reason_detail`, `budget`, `evidence`, `data`, and `ext`.

2. **Lifecycle State Machine (`agenthub_orchestration/lifecycle.py`)**:
   - Reuses the 12 worker statuses and 8 operations.
   - Explicitly blocks `start` from `UNCERTAIN` (`UNCERTAIN_REPLAY_FORBIDDEN`) and from any `NO_REPLAY_STATUSES` (`NO_SAFE_REPLAY`).
   - Explicitly blocks `cleanup` from `RUNNING` (`CLEANUP_REFUSED_NOT_TERMINAL`).

3. **Compatibility Adapters (`agenthub_orchestration/compat.py`)**:
   - Unidirectional `from_worker_result_v1` (never upgrades verification flags; defaults usage to `UNKNOWN`; maps `doctor` `SUPPORTED`/`SUPPORTED_TEST_ONLY` to `NEW` while preserving `data.worker_v1_status`; enforces `UNCERTAIN` no-replay).
   - Unidirectional `to_worker_result_v1` (delegates to `agenthub_workers.contract.make_envelope`, preserving all 20 `RESULT_FIELDS` and existing callers).
   - `task_contract_to_worker_task` (projects validated task contracts to `agenthub_workers.ids.validate_task` shape).

4. **Shared Control Plane (`agenthub_orchestration/control_plane.py`)**:
   - Runtime-checkable `Protocol` ports (`AgentRegistryPort`, `ModelCatalogPort`, `TaskCenterPort`, `LaunchBrokerPort`).
   - Read-only adapters (`ExtRegistryAdapter`, `ModelRouterCatalogAdapter`, `TaskCenterCollectionAdapter`) wrapping existing modules without modifying them.
   - `OrchestrationRouter.evaluate()` vertical slice performing offline fail-closed admission with zero real model/provider calls.

## 3. Non-Goals & NOT_RUN Boundaries

- Does not modify `quota_policy`, production execution switches, worker enabled flags, Host security gates, or parallel-task files (`docs/LEADER_CONNECT.md`, `leader/SKILL.md`, `agenthub_model_router/resource_binding.py`, `agenthub_workers/model_routing.py`, `client_integration/configs/workbuddy-cn.service.json`).
- Does not execute real provider calls (WorkBuddy CN, DeepSeek, Codex, ACP, Production Host remain `NOT_RUN` / unverified).
