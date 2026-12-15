"""Cost-aware model routing and escalation helpers for AgentHub CLI and MCP.

Integrates ``agenthub_model_router.integration`` into ``provider_cli`` and
``agenthub_mcp`` while preserving Trust-Root Tier 0/1/2 + owner-lease as the
final non-bypassable security and daily-budget authority.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

LIGHTWEIGHT_ROLES = frozenset({
    "add_tests",
    "tests",
    "test_authoring",
    "docs",
    "document",
    "format",
    "formatting",
    "summarize",
    "report",
    "log_summary",
})
REVIEW_ROLES = frozenset({
    "review",
    "independent_review",
    "audit",
    "security_review",
})
PURE_FIX_ROLES = frozenset({
    "targeted_fix",
    "fix",
    "repair",
})

DEFAULT_TIER_MODELS: dict[str, dict[str, str]] = {
    "antigravity-cli": {
        "lightweight": "gemini-4-neon-medium",
        "balanced_coding": "gemini-4-hydrogen-medium",
        "review_or_high_risk": "claude-sonnet-5-5-medium",
    },
    "codex": {
        "lightweight": "codex-local",
        "balanced_coding": "gpt-6.1-sol",
        "review_or_high_risk": "gpt-6.1-sol",
    },
}

ESCALATION_LADDERS: dict[str, list[str]] = {
    "antigravity-cli": [
        "gemini-4-hydrogen-medium",
        "gemini-4-neon-medium",
        "claude-sonnet-5-5-medium",
        "gemini-4-hydrogen-high",
    ],
    "codex": [
        "codex-local",
        "gpt-6.1-sol",
    ],
}


def _is_carbon_model(model_name: str | None) -> bool:
    return "carbon" in str(model_name or "").strip().lower()


def canonical_provider_for_agent(agent: str | None) -> str | None:
    key = str(agent or "").strip().lower()
    if key in ("antigravity", "antigravity-cli"):
        return "antigravity-cli"
    if key in ("codex", "codex-cli"):
        return "codex"
    return None


def client_key_for_provider(provider: str) -> str:
    prov = str(provider or "").strip().lower()
    if prov == "antigravity-cli":
        return "antigravity"
    if prov == "codex":
        return "codex"
    raise ValueError(f"UNSUPPORTED_PROVIDER: {provider!r}")


def classify_cost_tier(role: str, risk: str = "low", needs_review: bool = False) -> str:
    role_norm = str(role or "coding").strip().lower()
    risk_norm = str(risk or "low").strip().lower()
    if role_norm in REVIEW_ROLES or risk_norm in ("high", "critical") or bool(needs_review):
        return "review_or_high_risk"
    if role_norm in LIGHTWEIGHT_ROLES:
        return "lightweight"
    return "balanced_coding"


def _router_task_type(role: str) -> str:
    role_norm = str(role or "coding").strip().lower()
    if role_norm in REVIEW_ROLES:
        return "review"
    if role_norm in LIGHTWEIGHT_ROLES:
        # Map lightweight authoring/summary tasks to "document" so preview.py
        # does not classify them as DETERMINISTIC_KINDS (which blocks LLMs).
        return "document"
    if role_norm in PURE_FIX_ROLES:
        return "fix"
    return "build"


KNOWN_QUOTA_STATUSES = frozenset({"ok", "partial"})
KNOWN_QUOTA_MODES = frozenset({"NORMAL", "THIN_HUB", "RECOVERY"})
UNKNOWN_QUOTA_MODE = "UNKNOWN"


def _quota_admission(quota: Any) -> dict[str, Any]:
    """Return the quota posture together with whether it is a measured reading.

    ``agy_quota`` renders a failed or unreadable fetch as ``status="UNKNOWN"``
    while legitimately absent pools still produce ``mode="NORMAL"``. Reading
    only the mode, or only ``advisor_circuit_open``, would therefore mistake
    missing data for a healthy pool. Execution admission requires a usable
    status *and* a usable posture; a partial reading whose Claude/advisor pool
    is absent is still unknown for advisor calls.
    """
    from . import agy_quota

    if not isinstance(quota, dict):
        return {
            "known": False,
            "status": None,
            "mode": UNKNOWN_QUOTA_MODE,
            "thin_hub_recommended": None,
            "advisor_circuit_open": None,
            "advisor_pool_known": False,
            "advisor_pct": None,
            "reason": "quota_unavailable",
        }
    posture = agy_quota.evaluate_quota_posture(quota)
    status = str(quota.get("status") or "").strip().lower() or None
    mode = str(posture.get("mode") or UNKNOWN_QUOTA_MODE).strip().upper()
    advisor_pct = agy_quota.pool_remaining_pct(quota, "claude_gpt")
    return {
        "known": status in KNOWN_QUOTA_STATUSES and mode in KNOWN_QUOTA_MODES,
        "status": status,
        "mode": mode,
        "thin_hub_recommended": posture.get("thin_hub_recommended"),
        "advisor_circuit_open": posture.get("advisor_circuit_open"),
        "advisor_pool_known": advisor_pct is not None,
        "advisor_pct": advisor_pct,
        "reason": quota.get("reason"),
    }


def resolve_provider_and_model(
    *,
    project: Path | str,
    provider: str | None,
    model: str | None,
    role: str = "coding",
    risk: str = "low",
    goal: str = "",
    files_touched: int = 1,
    needs_review: bool = False,
    force_override: bool = False,
    override_quota_gate: bool = False,
    live_quota: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from agenthub_model_router import integration as router_integration
    from . import agy_quota

    proj = Path(project).resolve()
    role_norm = str(role or "coding").strip().lower()
    risk_norm = str(risk or "low").strip().lower() or "low"
    raw_prov = str(provider or "").strip()
    raw_model = str(model or "").strip()
    is_auto_provider = not raw_prov or raw_prov.lower() == "auto"
    is_auto_model = not raw_model or raw_model.lower() == "auto"

    tier = classify_cost_tier(role_norm, risk_norm, needs_review=needs_review)
    base_provider = "antigravity-cli" if is_auto_provider else raw_prov
    if base_provider not in DEFAULT_TIER_MODELS:
        raise ValueError(f"UNSUPPORTED_PROVIDER: {provider!r}")
    base_client_key = client_key_for_provider(base_provider)
    base_model = DEFAULT_TIER_MODELS[base_provider][tier] if is_auto_model else raw_model

    step = {
        "step_id": f"route_{role_norm}",
        "role": role_norm,
        "task_type": _router_task_type(role_norm),
        "risk": risk_norm,
        "needs_review": bool(needs_review or role_norm in REVIEW_ROLES),
        "files_touched": max(1, int(files_touched or 1)),
        "agent": "auto" if is_auto_provider else base_client_key,
        "model": "" if is_auto_model else raw_model,
    }
    task_dict = router_integration.task_from_step(step, goal=goal)
    base_rec = {
        "agent": base_client_key,
        "model": base_model,
        "selection_source": "cost_tier_default" if (is_auto_provider or is_auto_model) else "explicit",
    }
    routed = router_integration.apply_routing_decision(base_rec, step, goal=goal, project=proj)
    mr = routed.get("model_router") or {}

    if routed.get("routing_blocked"):
        code = str(routed.get("router_code") or mr.get("code") or "MODEL_ROUTER_BLOCKED")
        reasons = list(mr.get("reasons") or [])
        detail = "; ".join(reasons) if reasons else f"Model router blocked task ({code})."
        return {
            "ok": False,
            "blocked": True,
            "execution_authorized": False,
            "reason_code": code,
            "reason_detail": detail,
            "cost_tier": tier,
            "model_router": {
                "decision": mr.get("decision"),
                "code": mr.get("code"),
                "active": bool(mr.get("active")),
                "applied": False,
                "cost_tier": tier,
                "task_kind": task_dict.get("kind"),
                "risk": task_dict.get("risk"),
                "selected_provider": None,
                "selected_model": None,
                "selection_source": "model_router_blocked",
                "reasons": reasons,
            },
        }

    if mr.get("applied"):
        mapped_provider = canonical_provider_for_agent(routed.get("agent"))
        selected_model = str(routed.get("model") or "").strip()
        if not mapped_provider or not selected_model:
            return {
                "ok": False,
                "blocked": True,
                "execution_authorized": False,
                "reason_code": "MODEL_ROUTER_EXECUTION_AGENT_UNSUPPORTED",
                "reason_detail": (
                    f"Router selected unsupported worker agent/model "
                    f"({routed.get('agent')!r}, {selected_model!r})."
                ),
                "cost_tier": tier,
                "model_router": {
                    "decision": mr.get("decision"),
                    "code": mr.get("code"),
                    "active": bool(mr.get("active")),
                    "applied": False,
                    "cost_tier": tier,
                    "task_kind": task_dict.get("kind"),
                    "risk": task_dict.get("risk"),
                    "selected_provider": None,
                    "selected_model": None,
                    "selection_source": "model_router_blocked",
                    "reasons": list(mr.get("reasons") or []),
                },
            }
        final_provider = mapped_provider
        if is_auto_model and _is_carbon_model(selected_model):
            final_model = DEFAULT_TIER_MODELS.get(mapped_provider, {}).get(tier, base_model)
        else:
            final_model = selected_model
    else:
        final_provider = base_provider
        final_model = base_model

    quota = live_quota if live_quota is not None else agy_quota.get_live_quota()
    admission = _quota_admission(quota)
    quota_mode = admission["mode"]
    thin_hub_recommended = bool(admission["thin_hub_recommended"])
    override_requested = bool(force_override or override_quota_gate)
    is_advisor_call = (tier == "review_or_high_risk") or ("claude" in final_model.lower())
    advisor_route = final_provider == "antigravity-cli" and is_advisor_call
    circuit_open = admission["advisor_circuit_open"] is True
    # An override can only relax a *measured* open circuit. It is a modifier on
    # known data, never a source of authorization on its own.
    override_applied = bool(
        override_requested
        and admission["known"]
        and admission["advisor_pool_known"]
        and circuit_open
    )
    advice = {
        "provider": final_provider,
        "model": final_model,
        "cost_tier": tier,
        "selection_source": routed.get("selection_source"),
        "advisor_route": advisor_route,
    }

    if advisor_route and not (admission["known"] and admission["advisor_pool_known"]):
        reason = admission["reason"] or "unmeasured"
        detail = (
            f"High-risk/advisor route to {final_provider}/{final_model} requires a "
            "measured Claude/advisor quota pool; "
            f"status={admission['status'] or 'unavailable'}, "
            f"posture={quota_mode}, "
            f"advisor_pool={'known' if admission['advisor_pool_known'] else 'unknown'} "
            f"(reason={reason}). Routing advice below is advisory only and is not "
            "execution authorization; override flags cannot authorize an unknown "
            "quota."
        )
        return {
            "ok": False,
            "blocked": True,
            "execution_authorized": False,
            "reason_code": "ADVISOR_QUOTA_UNKNOWN",
            "reason_detail": detail,
            "cost_tier": tier,
            "thin_hub_recommended": thin_hub_recommended,
            "quota_mode": quota_mode,
            "quota_known": False,
            "override_requested": override_requested,
            "override_applied": False,
            "routing_advice": dict(advice, advisory_only=True),
            "model_router": {
                "decision": mr.get("decision"),
                "code": "ADVISOR_QUOTA_UNKNOWN",
                "active": bool(mr.get("active")),
                "applied": False,
                "cost_tier": tier,
                "task_kind": task_dict.get("kind"),
                "risk": task_dict.get("risk"),
                "selected_provider": final_provider,
                "selected_model": final_model,
                "selection_source": "quota_unknown_fail_closed",
                "thin_hub_recommended": thin_hub_recommended,
                "quota_mode": quota_mode,
                "quota_known": False,
                "quota_override": False,
                "reasons": list(mr.get("reasons") or []) + [detail],
            },
        }

    if advisor_route and circuit_open and not override_applied:
        claude_pct = admission["advisor_pct"]
        detail = (
            f"Claude/advisor quota pool ({claude_pct}%) is below "
            f"{agy_quota.ADVISOR_CIRCUIT_THRESHOLD_PCT:.0f}% threshold; "
            "pass force_override=true to acknowledge a measured low pool."
        )
        return {
            "ok": False,
            "blocked": True,
            "execution_authorized": False,
            "reason_code": "ADVISOR_QUOTA_CIRCUIT_OPEN",
            "reason_detail": detail,
            "cost_tier": tier,
            "thin_hub_recommended": thin_hub_recommended,
            "quota_mode": quota_mode,
            "quota_known": admission["known"],
            "override_requested": override_requested,
            "override_applied": False,
            "routing_advice": dict(advice, advisory_only=True),
            "model_router": {
                "decision": mr.get("decision"),
                "code": "ADVISOR_QUOTA_CIRCUIT_OPEN",
                "active": bool(mr.get("active")),
                "applied": False,
                "cost_tier": tier,
                "task_kind": task_dict.get("kind"),
                "risk": task_dict.get("risk"),
                "selected_provider": final_provider,
                "selected_model": final_model,
                "selection_source": "quota_circuit_breaker",
                "thin_hub_recommended": thin_hub_recommended,
                "quota_mode": quota_mode,
                "quota_known": admission["known"],
                "reasons": list(mr.get("reasons") or []) + [detail],
            },
        }

    return {
        "ok": True,
        "blocked": False,
        "execution_authorized": True,
        "provider": final_provider,
        "client_key": client_key_for_provider(final_provider),
        "model": final_model,
        "cost_tier": tier,
        "thin_hub_recommended": thin_hub_recommended,
        "quota_mode": quota_mode,
        "quota_known": admission["known"],
        "override_requested": override_requested,
        "override_applied": override_applied,
        "routing_advice": dict(advice, advisory_only=False),
        "model_router": {
            "decision": mr.get("decision"),
            "code": mr.get("code"),
            "active": bool(mr.get("active")),
            "applied": bool(mr.get("applied")),
            "cost_tier": tier,
            "task_kind": task_dict.get("kind"),
            "risk": task_dict.get("risk"),
            "selected_provider": final_provider,
            "selected_model": final_model,
            "selection_source": routed.get("selection_source"),
            "thin_hub_recommended": thin_hub_recommended,
            "quota_mode": quota_mode,
            "quota_known": admission["known"],
            "quota_override": override_applied,
            "reasons": list(mr.get("reasons") or []),
        },
    }


def next_escalation_model(
    provider: str,
    current_model: str,
    *,
    allowed_models: set[str] | None = None,
) -> str | None:
    ladder = ESCALATION_LADDERS.get(str(provider or "").strip().lower(), [])
    if not ladder:
        return None
    cur = str(current_model or "").strip()
    if cur in ladder:
        start_idx = ladder.index(cur) + 1
        candidates = ladder[start_idx:]
    else:
        candidates = [m for m in ladder[1:] if m != cur]
    for cand in candidates:
        if _is_carbon_model(cand):
            continue
        if allowed_models is None or cand in allowed_models:
            return cand
    return None


__all__ = [
    "DEFAULT_TIER_MODELS",
    "ESCALATION_LADDERS",
    "LIGHTWEIGHT_ROLES",
    "PURE_FIX_ROLES",
    "REVIEW_ROLES",
    "classify_cost_tier",
    "client_key_for_provider",
    "next_escalation_model",
    "resolve_provider_and_model",
]
