"""AgentHub R17 Two-Layer Orchestration Core.

Provides versioned, provider-agnostic Task & Result contracts, an explicit
8-operation lifecycle validator, unidirectional compatibility adapters for
``agenthub.worker-result/1``, and Shared Control Plane ports bridging
``LIGHTWEIGHT_INVOKE`` and ``FULL_GOVERNANCE``.
"""

from .compat import (
    WORKER_RESULT_V1_SCHEMA,
    from_worker_result_v1,
    task_contract_to_worker_task,
    to_worker_result_v1,
)
from .evidence import (
    ATTESTATION_SCHEMA,
    ExecutionEvidenceError,
    issue_execution_attestation,
    verify_execution_attestation,
    verification_from_attestation,
)
from .contracts import (
    CALLER_ROLES,
    CONTRACT_VERSION,
    ContractValidationError,
    MODEL_SELECTION_MODES,
    OPERATIONS,
    ORCHESTRATION_LAYERS,
    ORCHESTRATION_REASONS,
    REASON_CODES,
    RESULT_CONTRACT_SCHEMA,
    STATUSES,
    TASK_CONTRACT_SCHEMA,
    UNKNOWN_FIELD_POLICY,
    USAGE_STATES,
    VERIFICATION_STATES,
    make_result_contract,
    unknown_usage,
    unverified_claim,
    validate_result_contract,
    validate_task_contract,
)
from .control_plane import (
    AgentRegistryPort,
    ExecutorPort,
    ExtRegistryAdapter,
    LaunchBrokerPort,
    ModelCatalogPort,
    ModelRouterCatalogAdapter,
    OrchestrationRouter,
    SharedControlPlane,
    TaskCenterCollectionAdapter,
    TaskCenterPort,
)
from .runtime import HostAttempt, WorkerExecutor
from .resources import resolve_binding
from .lifecycle import (
    ALLOWED_TRANSITIONS,
    OPERATION_ALLOWED_TARGETS,
    can_replay,
    validate_transition,
)

__all__ = [
    "ALLOWED_TRANSITIONS",
    "AgentRegistryPort",
    "ExecutorPort",
    "HostAttempt",
    "WorkerExecutor",
    "resolve_binding",
    "CALLER_ROLES",
    "CONTRACT_VERSION",
    "ContractValidationError",
    "ATTESTATION_SCHEMA",
    "ExecutionEvidenceError",
    "issue_execution_attestation",
    "verify_execution_attestation",
    "verification_from_attestation",
    "ExtRegistryAdapter",
    "LaunchBrokerPort",
    "MODEL_SELECTION_MODES",
    "ModelCatalogPort",
    "ModelRouterCatalogAdapter",
    "OPERATIONS",
    "OPERATION_ALLOWED_TARGETS",
    "ORCHESTRATION_LAYERS",
    "ORCHESTRATION_REASONS",
    "OrchestrationRouter",
    "REASON_CODES",
    "RESULT_CONTRACT_SCHEMA",
    "STATUSES",
    "SharedControlPlane",
    "TASK_CONTRACT_SCHEMA",
    "TaskCenterCollectionAdapter",
    "TaskCenterPort",
    "UNKNOWN_FIELD_POLICY",
    "USAGE_STATES",
    "VERIFICATION_STATES",
    "WORKER_RESULT_V1_SCHEMA",
    "can_replay",
    "from_worker_result_v1",
    "make_result_contract",
    "task_contract_to_worker_task",
    "to_worker_result_v1",
    "unknown_usage",
    "unverified_claim",
    "validate_result_contract",
    "validate_task_contract",
    "validate_transition",
]
