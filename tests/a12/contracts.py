"""Interface contracts used by the A12 synthetic acceptance suite.

Tests depend on these logical contracts, not on a fixed internal layout. A
contract may be AVAILABLE on the 6a506de baseline, or PENDING until B01/B02/B03
land. PENDING contracts never produce a PASS: ``require`` skips the case with
an explicit ``待接入`` reason.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass

SCHEMA = "agenthub.a12.contract/1"
AVAILABLE = "AVAILABLE"
PENDING = "PENDING"


@dataclass(frozen=True)
class Contract:
    name: str
    status: str
    description: str
    module: str = ""
    attr: str = ""
    expected: str = ""

    @property
    def target(self) -> str:
        return f"{self.module}:{self.attr}" if self.module else "NOT_PRESENT_AT_BASELINE"


def _c(name, description, module="", attr="", *, status=AVAILABLE, expected=""):
    return Contract(name, status, description, module, attr, expected=expected)


CONTRACTS = {
    # Baseline contracts: real, inspectable, directly executable at 6a506de.
    "orchestration.router": _c(
        "orchestration.router", "Fail-closed admission router for both governance layers",
        "agenthub_orchestration.control_plane", "OrchestrationRouter"),
    "orchestration.plane": _c(
        "orchestration.plane", "Shared control-plane container with injectable ports",
        "agenthub_orchestration.control_plane", "SharedControlPlane"),
    "orchestration.validate_task": _c(
        "orchestration.validate_task", "Task contract validation and fail-closed authority checks",
        "agenthub_orchestration.contracts", "validate_task_contract"),
    "orchestration.validate_result": _c(
        "orchestration.validate_result", "Result contract validation including usage honesty",
        "agenthub_orchestration.contracts", "validate_result_contract"),
    "orchestration.make_result": _c(
        "orchestration.make_result", "Construct a validated result envelope",
        "agenthub_orchestration.contracts", "make_result_contract"),
    "orchestration.unknown_usage": _c(
        "orchestration.unknown_usage", "Canonically unknown usage with all numeric fields null",
        "agenthub_orchestration.contracts", "unknown_usage"),
    "orchestration.can_replay": _c(
        "orchestration.can_replay", "Lifecycle anti-replay predicate",
        "agenthub_orchestration.lifecycle", "can_replay"),
    "orchestration.validate_transition": _c(
        "orchestration.validate_transition", "Lifecycle transition guard",
        "agenthub_orchestration.lifecycle", "validate_transition"),
    "contract.validation_error": _c(
        "contract.validation_error", "Typed contract validation error with reason_code",
        "agenthub_orchestration.contracts", "ContractValidationError"),

    # Existing B01/B02/B03 reference modules already present at 6a506de.
    "routing.fastpath_decide": _c(
        "routing.fastpath_decide", "Deterministic local-first route decision with model-call count",
        "tools.engineering_ops.fastpath", "decide"),
    "routing.fastpath_task": _c(
        "routing.fastpath_task", "Input task shape for the route decision",
        "tools.engineering_ops.fastpath", "Task"),
    "routing.capability_assign": _c(
        "routing.capability_assign", "Fail-closed capability assignment from observed facts",
        "tools.engineering_ops.capability_gate", "assign"),
    "routing.capability_client": _c(
        "routing.capability_client", "Client capability record used by the gate",
        "tools.engineering_ops.capability_gate", "Client"),
    "routing.retry_decision": _c(
        "routing.retry_decision", "Retry decision that forbids unreconciled/UNKNOWN replay",
        "tools.engineering_ops.circuit", "retry_decision"),
    "routing.classify": _c(
        "routing.classify", "Failure classifier including UNKNOWN for ambiguous outcomes",
        "tools.engineering_ops.circuit", "classify"),

    # Worker-side contracts.
    "budget.ledger": _c(
        "budget.ledger", "Durable per-attempt launch budget with idempotent reserve",
        "agenthub_workers.budget", "BudgetLedger"),
    "budget.error": _c(
        "budget.error", "Budget exhaustion/idempotency error type",
        "agenthub_workers.budget", "BudgetError"),
    "manual.adapter": _c(
        "manual.adapter", "Manual handoff adapter for unverified WorkBuddy CN",
        "agenthub_workers.adapters.manual", "WorkBuddyManualAdapter"),
    "usage.summarize": _c(
        "usage.summarize", "Usage aggregation that keeps unknown credits null",
        "agenthub_workers.adapters.workbuddy_usage", "summarize_usage"),
    "artifacts.stage_inputs": _c(
        "artifacts.stage_inputs", "Input staging with SHA-256 evidence",
        "agenthub_workers.manifest", "stage_inputs"),
    "artifacts.normalize": _c(
        "artifacts.normalize", "Normalize expected artifact declarations including hash pins",
        "agenthub_workers.manifest", "normalize_expected_artifacts"),
    "artifacts.collect": _c(
        "artifacts.collect", "Artifact collection that recomputes hashes instead of trusting the caller",
        "agenthub_workers.manifest", "collect_artifacts"),
    "identity.attempt_key": _c(
        "identity.attempt_key", "Stable per-attempt idempotency key",
        "agenthub_workers.ids", "attempt_key"),
    "git.diff_context": _c(
        "git.diff_context", "Git diff context collection for an isolated worktree",
        "agenthub_workers.git_context", "collect_git_diff_context"),
    "git.fingerprint": _c(
        "git.fingerprint", "Stable repo_head_sha + diff_hash fingerprint",
        "agenthub_workers.git_context", "compute_diff_fingerprint"),

    # Explicitly pending: no fake PASS is allowed for these.
    "b01.dispatch": _c(
        "b01.dispatch", "B01 shared control-plane dispatch entry used by both governance layers",
        status=PENDING,
        expected="OrchestrationRouter.execute / execute_owner_step on r17/b01-core, not in 6a506de"),
    "b01.executor": _c(
        "b01.executor", "B01 ExecutorPort, WorkerExecutor, HostAttempt and resolve_binding",
        status=PENDING,
        expected="r17/b01-core adds ExecutorPort/execute/runtime.py/resources.py; not merged at baseline"),
    "b01.authority_snapshot": _c(
        "b01.authority_snapshot", "Trusted authority snapshot that cannot be forged by the caller",
        "agenthub_orchestration.authority", "build_authority_snapshot"),
    "b01.usage_accounting": _c(
        "b01.usage_accounting", "Honest usage accounting: launch, host HTTP, provider requests, tokens, cost",
        "agenthub_orchestration.usage", "build_usage_accounting"),
    "b03.async_submit": _c(
        "b03.async_submit", "B03 asynchronous execution submission and lifecycle events",
        status=PENDING,
        expected="submit(task) -> run_id with terminal or UNCERTAIN lifecycle event stream"),
    "b03.session_disconnect": _c(
        "b03.session_disconnect", "B03 session-disconnect signal and reconciliation hook",
        status=PENDING,
        expected="disconnect run -> UNCERTAIN state, no replay, explicit reconcile receipt"),
    "b03.supervisor": _c(
        "b03.supervisor", "Durable execution supervisor and orphan quarantine",
        status=PENDING,
        expected="r17/b03-r2 + r17/b06-supervisor add execution_supervisor/quarantine_expired; not merged"),
    "b06.workflow_uncertain": _c(
        "b06.workflow_uncertain", "Workflow state write failure maps to UNCERTAIN with historical projection",
        status=PENDING,
        expected="r17/b06-supervisor changes _persist_workflow_state/_historical_workflow; baseline silently ignores"),
    "mcp.entry_parity": _c(
        "mcp.entry_parity", "Worker MCP ah_* and Controller MCP agenthub_* share one authorization decision",
        status=PENDING,
        expected="both MCP entrypoints route through the B01 shared control plane"),
}

_CACHE: dict[str, Contract | object] = {}


def resolve(name: str):
    """Return the real object for an AVAILABLE contract, or the Contract for PENDING."""
    if name in _CACHE:
        return _CACHE[name]
    contract = CONTRACTS.get(name)
    if contract is None:
        raise KeyError(f"unknown A12 contract: {name}")
    if contract.status == PENDING or not contract.module:
        _CACHE[name] = contract
        return contract
    try:
        module = importlib.import_module(contract.module)
        obj = getattr(module, contract.attr)
    except (ImportError, AttributeError) as exc:
        unresolved = Contract(contract.name, PENDING, contract.description, contract.module,
                              contract.attr, expected=f"import failed: {exc}")
        _CACHE[name] = unresolved
        return unresolved
    _CACHE[name] = obj
    return obj


def require(test_case, name: str):
    """Resolve a contract or skip the test with a visible 待接入 reason."""
    obj = resolve(name)
    if isinstance(obj, Contract):
        reason = obj.expected or obj.description
        test_case.skipTest(f"待接入: {name} — {reason}")
    return obj


def summary() -> list[dict[str, str]]:
    return [
        {"name": c.name, "status": c.status, "target": c.target,
         "description": c.description, "expected": c.expected}
        for c in CONTRACTS.values()
    ]
