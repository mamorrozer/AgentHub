"""Shared owner dispatch for legacy CLI/MCP and R17. L01 owns launch quota."""
from pathlib import Path

from agenthub_workers import trust_policy
from l01 import bridge


def _positive_usage_reported(result: dict) -> bool:
    """Any positive token or cost observation blocks a daily refund."""
    usage = result.get("usage")
    if not isinstance(usage, dict):
        return False
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        value = usage.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return True
    for key in ("total_cost_usd", "cost_usd", "cost", "amount_usd"):
        value = usage.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return True
    provider_cost = usage.get("provider_reported_cost")
    if isinstance(provider_cost, dict):
        value = provider_cost.get("amount")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return True
    return False


def _daily_refund_decision(result: dict) -> tuple[bool, str]:
    """One rule for both budget layers.

    The L01 settlement is authoritative: it already distinguishes a positive
    start refusal / zero-token pre-inference rejection from an unknown launch.
    Falling back to status+launch flags is only for results that never acquired
    a reservation (pre-gate refusals).
    """
    if _positive_usage_reported(result):
        return False, "POSITIVE_USAGE_REPORTED"
    # An ambiguous launch is never a pre-gate refusal, even on a legacy receipt.
    outcome = str(result.get("start_outcome") or "").strip().upper()
    if outcome in {"UNKNOWN", "STARTED_UNVERIFIED"}:
        return False, outcome
    settlement = result.get("quota_settlement")
    if isinstance(settlement, dict):
        disposition = str(settlement.get("billing_disposition") or "").strip().upper()
        if "daily_refund_eligible" in settlement:
            return bool(settlement.get("daily_refund_eligible")), disposition or "SETTLEMENT"
        if disposition in {"NOT_STARTED", "NON_BILLABLE_ZERO_TOKEN"}:
            return True, disposition
        if disposition:
            return False, disposition
    if result.get("launch_started") is True or result.get("launch_verified") is True:
        # Legacy bridge result without a settlement object: only an explicit
        # pre-inference rejection may refund after a launch.
        from tools.engineering_ops.quota_state import ZERO_TOKEN_NON_BILLABLE_REASONS
        reason = str(result.get("reason_code") or "").strip().upper()
        status = str(result.get("status") or "").strip().upper()
        if status in {"BLOCKED", "FAILED", "REJECTED"} and reason in ZERO_TOKEN_NON_BILLABLE_REASONS:
            return True, "NON_BILLABLE_ZERO_TOKEN"
        return False, "LAUNCH_STARTED"
    if result.get("quota_reservation_id") is None and result.get("launch") is None:
        status = str(result.get("status") or "").strip().upper()
        if status in {"BLOCKED", "REJECTED", "FAILED", "MANUAL_REQUIRED"}:
            return True, "PRE_GATE_NOT_STARTED"
    return False, "UNKNOWN"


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
    refund, disposition = _daily_refund_decision(result)
    result["daily_billing_disposition"] = disposition
    if refund and debit is not None:
        try:
            receipt = trust_policy.refund_daily_debit(debit)
            result["daily_refund"] = {**receipt, "disposition": disposition}
        except Exception as exc:  # noqa: BLE001 - keep the result, record the gap
            result["daily_refund"] = {
                "ok": False, "disposition": disposition,
                "error": "%s: %s" % (type(exc).__name__, str(exc)[:240]),
            }
    else:
        result["daily_refund"] = {
            "ok": False, "refunded": False, "disposition": disposition,
            "reason": "not_eligible" if not refund else "no_debit",
        }
    return result
