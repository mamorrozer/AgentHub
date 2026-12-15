"""Shared owner dispatch for legacy CLI/MCP and R17. L01 owns launch quota."""
from pathlib import Path

from agenthub_workers import trust_policy
from l01 import bridge


def execute_owner_step(request: dict, *, delivery_tree: Path | None = None) -> dict:
    """Internal entry point for a normalized one-launch owner request."""
    project = Path(request["project"])
    provider = request["client_id"]
    model = request["model"]
    operation_kind = request["operation_kind"]
    input_relpaths = [item["source_relpath"] for item in request["inputs"]]
    expected_artifacts = request["expected_artifacts"]
    try:
        admission = trust_policy.daily_admission(
            project=project, provider=provider, model=model, operation_kind=operation_kind,
            inputs=input_relpaths, expected_artifacts=expected_artifacts, attempt_id=request["attempt_id"],
        )
        with admission as debit:
            if delivery_tree is None:
                result = bridge.execute_step(request)
            else:
                result = bridge.execute_step(request, delivery_tree=delivery_tree)
    except trust_policy.DailyAdmissionDenied as exc:
        from l01 import registry
        task = dict(request, client_id=registry.spec(provider).client_id)
        result = bridge._public_result(task, status="BLOCKED", reason=str(exc).split(":")[0],
                                       detail=str(exc), requested_model=model, test_only=False)
        result["model_requests"] = 0
        return result
    res_status = str(result.get("status") or "")
    res_reason = str(result.get("reason_code") or "").strip().upper()
    usage = result.get("usage")
    has_positive_tokens = isinstance(usage, dict) and any(
        isinstance(usage.get(k), (int, float)) and usage.get(k) > 0
        for k in ("input_tokens", "output_tokens", "total_tokens")
    )
    from tools.engineering_ops.quota_state import ZERO_TOKEN_NON_BILLABLE_REASONS
    # A rejected artifact can follow a billable launch. Lost responses and
    # UNCERTAIN outcomes must retain the daily debit even without usage.
    launch_confirmed = result.get("launch_started") is True or result.get("launch") is not None
    non_billable = res_status in ("BLOCKED", "REJECTED", "FAILED") and (
        res_reason in ZERO_TOKEN_NON_BILLABLE_REASONS
        or (
            not launch_confirmed
            and (res_status in ("BLOCKED", "REJECTED") or res_reason == "START_FAILED")
        )
    )
    if non_billable and not has_positive_tokens and debit is not None:
        trust_policy.refund_daily_debit(debit)
    return result
