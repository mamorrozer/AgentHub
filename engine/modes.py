"""Execution modes and verdict vocabulary for Dispatcher v0.2.3.

Two modes exist and they are NOT interchangeable:

  NATIVE_MCP_WORKER
      The model itself holds the AgentHub Worker MCP connector: it calls
      claim_task / report_progress / submit_result, and the Leader reconciles
      the Gateway submission afterwards.  Dispatcher only starts the process.

  CLI_ARTIFACT_WORKER
      The client has no native MCP.  Dispatcher starts the official CLI, takes
      the model output, saves the session id, collects execution evidence and
      validates a structured artifact.  It NEVER claims a task, NEVER submits a
      result, NEVER invents a Gateway submission_id.  The validated artifact is
      handed to the Leader; the Leader owns any business decision.

The verdict vocabulary below must never be collapsed.  In particular a CLI
artifact pass is an execution-step verdict, not a Gateway submission:

  CLI_MODEL_PASS       model produced parseable, non-error output (+ real session)
  CLI_ARTIFACT_PASS    structured artifact validated AND matched an independently
                       computed expectation
  CLI_ARTIFACT_FAIL    a real run happened but the artifact was invalid or did
                       not match the independent expectation
  NATIVE_MCP_PASS      native MCP path with current-round Leader MCP readback
                       (internally AUTO_DISPATCH_PASS)
  UNCERTAIN            a real process ran but the outcome cannot be closed
  BLOCKED              nothing was started; a gate refused
"""

from __future__ import annotations

EXECUTION_MODE_NATIVE = "NATIVE_MCP_WORKER"
EXECUTION_MODE_CLI_ARTIFACT = "CLI_ARTIFACT_WORKER"

EXECUTION_MODES = (EXECUTION_MODE_NATIVE, EXECUTION_MODE_CLI_ARTIFACT)

VERDICT_CLI_MODEL_PASS = "CLI_MODEL_PASS"
VERDICT_CLI_ARTIFACT_PASS = "CLI_ARTIFACT_PASS"
VERDICT_CLI_ARTIFACT_FAIL = "CLI_ARTIFACT_FAIL"
VERDICT_NATIVE_MCP_PASS = "NATIVE_MCP_PASS"
VERDICT_UNCERTAIN = "UNCERTAIN"
VERDICT_BLOCKED = "BLOCKED"

VERDICTS = (
    VERDICT_CLI_MODEL_PASS,
    VERDICT_CLI_ARTIFACT_PASS,
    VERDICT_CLI_ARTIFACT_FAIL,
    VERDICT_NATIVE_MCP_PASS,
    VERDICT_UNCERTAIN,
    VERDICT_BLOCKED,
)

# Statuses that assert a Gateway business outcome.  Only a native MCP path with
# current-round Leader evidence may ever produce them; the CLI artifact path is
# structurally forbidden from doing so.
BUSINESS_STATUSES = frozenset({
    "AUTO_DISPATCH_PASS",
    "MCP_SUBMITTED",
    "SUBMITTED",
    "BUSINESS_PASS",
})

MODE_CONTRACT = {
    EXECUTION_MODE_NATIVE: {
        "may_claim_task": True,
        "may_submit_result": True,
        "requires_mcp_connector": True,
        "requires_leader_readback": True,
        "produces_gateway_submission_id": True,
        "business_authority": "GATEWAY",
    },
    EXECUTION_MODE_CLI_ARTIFACT: {
        "may_claim_task": False,
        "may_submit_result": False,
        "requires_mcp_connector": False,
        "requires_leader_readback": False,
        "produces_gateway_submission_id": False,
        "business_authority": "LEADER_USES_ARTIFACT",
    },
}


class ExecutionModeError(ValueError):
    """Unknown execution mode or an operation forbidden by the mode contract."""


def assert_mode(mode):
    if mode not in EXECUTION_MODES:
        raise ExecutionModeError(
            "unknown execution mode %r; allowed: %s" % (mode, ", ".join(EXECUTION_MODES))
        )
    return mode


def resolve_execution_mode(task, default=EXECUTION_MODE_NATIVE):
    """Task-declared mode wins, else the configured default.

    The task file is operator input, not model output, so an explicit
    ``execution_mode`` is honoured; an unknown value is rejected rather than
    silently downgraded.
    """
    if isinstance(task, dict) and task.get("execution_mode"):
        return assert_mode(str(task["execution_mode"]))
    return assert_mode(str(default or EXECUTION_MODE_NATIVE))


def mode_contract(mode):
    return dict(MODE_CONTRACT[assert_mode(mode)])


def is_business_status(value):
    return str(value) in BUSINESS_STATUSES


def guard_verdict(mode, verdict):
    """Reject a CLI-mode attempt to emit a Gateway business status."""
    assert_mode(mode)
    if mode == EXECUTION_MODE_CLI_ARTIFACT and is_business_status(verdict):
        raise ExecutionModeError(
            "CLI_ARTIFACT_WORKER must not emit business status %r" % verdict
        )
    return verdict
