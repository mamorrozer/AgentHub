"""Honest per-step and per-project execution telemetry.

Only observed values are stored.  When the client does not report tokens or
quota, the field stays ``"UNKNOWN"`` - preset cost tiers are never presented as
real billing.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

_MODEL_CALL_AGENTS = {"antigravity", "doubao", "opencode", "workbuddy"}
_QUOTA_CODES = {"QUOTA_EXHAUSTED", "QUOTA_BLOCKED", "RATE_LIMITED", "USAGE_LIMIT"}


def _duration_seconds(started_at: str | None, finished_at: str | None,
                      fallback: float | None = None) -> float | None:
    if started_at and finished_at:
        try:
            start = datetime.fromisoformat(started_at)
            end = datetime.fromisoformat(finished_at)
            return round(max(0.0, (end - start).total_seconds()), 3)
        except ValueError:
            pass
    if isinstance(fallback, (int, float)):
        return round(float(fallback), 3)
    return None


def step_metrics(step: dict[str, Any], result: dict[str, Any], *,
                 started_at: str | None, finished_at: str | None) -> dict[str, Any]:
    agent = str(step.get("agent") or "")
    is_model_call = agent in _MODEL_CALL_AGENTS
    verification = (result.get("antigravity_verification") or {}) if isinstance(result, dict) else {}
    usage = verification.get("usage") if isinstance(verification.get("usage"), dict) else None
    tokens: Any = "UNKNOWN"
    if usage:
        tokens = {
            key: usage.get(key) for key in
            ("input_tokens", "output_tokens", "total_tokens", "prompt_tokens", "completion_tokens")
            if isinstance(usage.get(key), (int, float))
        } or "UNKNOWN"
    reason = str(result.get("reason_code") or "")
    quota_status = "QUOTA_EXHAUSTED" if any(code in reason for code in _QUOTA_CODES) else "UNKNOWN"
    attempts = max(1, int(step.get("attempt") or 1))
    return {
        "schema": "agenthub.personal.step-telemetry/1",
        "agent": agent,
        "model_requested": verification.get("model_requested") or (
            result.get("model_requested") if isinstance(result, dict) else None) or "UNKNOWN",
        "model_observed": verification.get("model_observed") or "UNKNOWN",
        "model_requests": attempts if is_model_call else 0,
        "local_launches": 0 if is_model_call else attempts,
        "attempts": attempts,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": _duration_seconds(started_at, finished_at, result.get("duration_seconds") if isinstance(result, dict) else None),
        "tokens": tokens,
        "quota_status": quota_status,
        "price": "UNKNOWN",
        "paid_overage_enabled": False,
        "replay_performed": False,
        "note": "Token/额度不可得时为 UNKNOWN；不把预设成本等级当作真实计费",
    }


def project_snapshot(state: dict[str, Any]) -> dict[str, Any]:
    by_agent: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}
    model_requests = 0
    local_launches = 0
    total_duration = 0.0
    durations_known = 0
    token_totals: dict[str, float] = {}
    token_known_steps = 0
    token_unknown_steps = 0
    quota_flags: list[str] = []
    for step in state.get("steps", []):
        metrics = step.get("metrics") or {}
        if not metrics:
            continue
        agent = str(metrics.get("agent") or step.get("agent") or "unknown")
        slot = by_agent.setdefault(agent, {"model_requests": 0, "local_launches": 0,
                                           "duration_seconds": 0.0, "steps": 0,
                                           "tokens": {}})
        slot["model_requests"] += int(metrics.get("model_requests") or 0)
        slot["local_launches"] += int(metrics.get("local_launches") or 0)
        slot["steps"] += 1
        model_requests += int(metrics.get("model_requests") or 0)
        local_launches += int(metrics.get("local_launches") or 0)
        duration = metrics.get("duration_seconds")
        if isinstance(duration, (int, float)):
            slot["duration_seconds"] = round(slot["duration_seconds"] + duration, 3)
            total_duration += duration
            durations_known += 1
        tokens = metrics.get("tokens")
        if isinstance(tokens, dict) and tokens:
            token_known_steps += 1
            for key, value in tokens.items():
                if isinstance(value, (int, float)):
                    token_totals[key] = token_totals.get(key, 0) + value
                    slot["tokens"][key] = slot["tokens"].get(key, 0) + value
        else:
            token_unknown_steps += 1
        model = str(metrics.get("model_observed") or "UNKNOWN")
        model_slot = by_model.setdefault(model, {"requests": 0, "steps": 0, "tokens": {}})
        model_slot["requests"] += int(metrics.get("model_requests") or 0)
        model_slot["steps"] += 1
        if isinstance(tokens, dict):
            for key, value in tokens.items():
                if isinstance(value, (int, float)):
                    model_slot["tokens"][key] = model_slot["tokens"].get(key, 0) + value
        if metrics.get("quota_status") == "QUOTA_EXHAUSTED":
            quota_flags.append(step.get("step_id", ""))
    return {
        "schema": "agenthub.personal.project-telemetry/1",
        "model_requests": model_requests,
        "local_launches": local_launches,
        "total_duration_seconds": round(total_duration, 3) if durations_known else "UNKNOWN",
        "steps_with_timing": durations_known,
        "by_agent": by_agent,
        "by_model": by_model,
        "tokens": token_totals if token_known_steps else "UNKNOWN",
        "tokens_known_steps": token_known_steps,
        "tokens_unknown_steps": token_unknown_steps,
        "quota": "UNKNOWN",
        "quota_exhausted_steps": quota_flags,
        "price": "UNKNOWN",
        "paid_overage_enabled": False,
        "note": "仅统计可观察的耗时/调用次数；Token 和剩余额度未由客户端提供时保持 UNKNOWN",
    }
