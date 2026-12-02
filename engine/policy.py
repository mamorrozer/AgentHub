"""Budget policy and honest cost accounting.

Never convert character counts into tokens and present them as real usage.
If the provider does not report token counts, ``usage_status`` is UNKNOWN.
"""

from __future__ import annotations

from adapters.base import redact

DEFAULT_BUDGET = {
    "max_launches": 1,
    "timeout_seconds": 300,
    "max_input_chars": 200000,
    "max_output_chars": 200000,
}

_TOKEN_KEYS = (
    "input_tokens", "output_tokens", "total_tokens",
    "prompt_tokens", "completion_tokens",
)


class BudgetError(ValueError):
    """Raised when a task requests a forbidden budget configuration."""


def normalize_budget(budget=None):
    """Validate and normalize budget. This build enforces max_launches == 1."""
    merged = dict(DEFAULT_BUDGET)
    for key, value in (budget or {}).items():
        if key in merged:
            merged[key] = value
    launches = merged["max_launches"]
    if launches is not None and launches != 1:
        raise BudgetError(
            "max_launches must be 1 (no internal retry / cross-model replay); got %r" % launches
        )
    merged["max_launches"] = 1
    if merged["timeout_seconds"] is not None and merged["timeout_seconds"] <= 0:
        raise BudgetError("timeout_seconds must be positive")
    return merged


def usage_status_from_provider_usage(provider_usage):
    """REPORTED only when the provider actually supplied token counts."""
    if not isinstance(provider_usage, dict):
        return "UNKNOWN"
    for key in _TOKEN_KEYS:
        value = provider_usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return "REPORTED"
    return "UNKNOWN"


def build_cost_record(
    task_id,
    route_level,
    adapter_id,
    model_id=None,
    session_id=None,
    max_launches=1,
    launch_count=0,
    timeout_seconds=None,
    start=None,
    end=None,
    exit_code=None,
    input_chars=0,
    output_chars=0,
    provider_usage=None,
    usage_status=None,
    retry_visibility=None,
    plan_sha256=None,
    prompt_sha256=None,
    dispatch_status="PLANNED",
):
    """Build the full per-run ledger record required by SPEC section 3."""
    if usage_status is None:
        usage_status = usage_status_from_provider_usage(provider_usage)
    if usage_status not in ("REPORTED", "ESTIMATED", "UNKNOWN"):
        raise ValueError("invalid usage_status: %r" % usage_status)
    if retry_visibility is None:
        retry_visibility = (
            "NOT_APPLICABLE" if route_level == "L0" else "PROVIDER_INTERNAL_UNKNOWN"
        )
    return {
        "task_id": task_id,
        "route_level": route_level,
        "adapter_id": adapter_id,
        "model_id": model_id,
        "session_id": session_id,
        "max_launches": 1,
        "launch_count": launch_count,
        "timeout_seconds": timeout_seconds,
        "start": start,
        "end": end,
        "exit_code": exit_code,
        "input_chars": input_chars,
        "output_chars": output_chars,
        "provider_usage": redact(provider_usage) if provider_usage else None,
        "usage_status": usage_status,
        "retry_visibility": retry_visibility,
        "plan_sha256": plan_sha256,
        "prompt_sha256": prompt_sha256,
        "dispatch_status": dispatch_status,
    }
