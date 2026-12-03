# -*- coding: utf-8 -*-
"""Map a task to one execution role and one worker count.

The default is deliberately boring: one task, one worker, one model call.  A
larger shape is only produced when a declared, checkable condition is true.
Codex is *never* selected implicitly; the user (or an explicit workflow field)
has to ask for it.
"""
from __future__ import annotations

from . import policy as policy_mod

DETERMINISTIC_KINDS = {"test", "tests", "test_run", "tests_run", "benchmark_run",
                       "format", "formatting", "hash", "lint", "status", "read",
                       "list", "copy", "grep", "verify_run"}
FIX_KINDS = {"fix", "debug", "repair"}
INTEGRATION_KINDS = {"integration", "batch", "merge"}
UI_KINDS = {"ui", "frontend", "polish"}
COORDINATION_KINDS = {"coordinate", "requirements", "analysis", "review_external",
                      "handoff"}
HIGH_RISK = {"high", "critical"}


def _int(value, default=1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def classify_role(task: dict, *, explicit_codex=False, explicit_client=None) -> dict:
    """Return the role name plus the rule that produced it."""
    task = task or {}
    kind = str(task.get("kind") or "build").strip().lower()
    client = str(explicit_client or "").strip().lower()
    explicit = bool(explicit_codex) or client in ("codex", "codex-deep")

    if kind in DETERMINISTIC_KINDS or task.get("deterministic_ops"):
        return {"role": "local_ops", "reason_code": "ROLE_LOCAL_DETERMINISTIC",
                "reasons": ["deterministic operation; no model call"]}
    if client in ("workbuddy-intl", "workbuddy-ai") or kind in ("free", "free_tier",
                                                                "zero_credit"):
        return {"role": "free_worker", "reason_code": "ROLE_FREE_TIER_USER_SELECTED",
                "reasons": ["the user explicitly selected the international WorkBuddy "
                            "free tier; it stays blocked until quota is verified"]}
    if explicit:
        role = "ui_polish" if kind in UI_KINDS else "hard_problem"
        return {"role": role, "reason_code": "ROLE_CODEX_USER_SELECTED",
                "reasons": ["user explicitly selected Codex for this task"]}
    if kind in COORDINATION_KINDS or task.get("external_coordination"):
        return {"role": "coordinator", "reason_code": "ROLE_EXTERNAL_COORDINATION",
                "reasons": ["outside coordination/analysis; no automatic API assumed"]}
    if kind in FIX_KINDS:
        return {"role": "fix", "reason_code": "ROLE_FIX_DEEPSEEK",
                "reasons": ["defect repair is routine DeepSeek work"]}
    if kind in INTEGRATION_KINDS:
        return {"role": "integration", "reason_code": "ROLE_INTEGRATION_DEEPSEEK",
                "reasons": ["integration/batch work is routine DeepSeek work"]}
    return {"role": "developer", "reason_code": "ROLE_DEVELOPER_DEEPSEEK",
            "reasons": ["routine development defaults to DeepSeek"]}


def complexity(task: dict, policy: dict) -> dict:
    task = task or {}
    force = (policy.get("planning") or {}).get("force_plan") or {}
    modules = _int(task.get("modules"), 1)
    tracks = _int(task.get("independent_tracks"), modules or 1)
    depth = _int(task.get("dependency_depth"), 1)
    risk = str(task.get("risk") or "low").lower()
    needs_review = bool(task.get("needs_review"))
    shared = bool(task.get("shared_write_target"))
    reasons = []
    if tracks >= _int(force.get("independent_tracks_gte"), 2) and modules >= 1:
        if tracks >= 2:
            reasons.append("independent_tracks>=2")
    if modules >= _int(force.get("modules_gte"), 2):
        reasons.append("modules>=2")
    if depth >= _int(force.get("dependency_depth_gte"), 3):
        reasons.append("dependency_depth>=3")
    if risk in set(force.get("risk") or HIGH_RISK):
        reasons.append("risk=%s" % risk)
    if needs_review and force.get("needs_review", True):
        reasons.append("needs_review")
    if shared and force.get("shared_write_target", True):
        reasons.append("shared_write_target")
    return {"complex": bool(reasons), "reasons": reasons,
            "modules": modules, "tracks": tracks, "depth": depth, "risk": risk}


def plan_shape(task: dict, policy: dict) -> dict:
    """How many workers/calls, and whether planning/review can be skipped."""
    task = task or {}
    role_info = classify_role(task,
                             explicit_codex=bool(task.get("explicit_codex")),
                             explicit_client=task.get("explicit_client"))
    role_name = role_info["role"]
    complexity_info = complexity(task, policy)
    files = _int(task.get("files_touched"), 1)
    planning = policy.get("planning") or {}
    skip_plan = planning.get("skip_plan") or {}
    skip_review = planning.get("skip_review") or {}

    local = role_name == "local_ops"
    external = role_name == "coordinator"
    workers = 0 if (local or external) else 1
    model_calls = 0 if (local or external) else 1
    skipped_plan = False
    skipped_review = False
    reasons = list(role_info["reasons"])

    if not local and not complexity_info["complex"]:
        if (skip_plan.get("enabled", True)
                and files <= _int(skip_plan.get("files_touched_lte"), 3)
                and complexity_info["tracks"] <= _int(
                    skip_plan.get("independent_tracks_lte"), 1)
                and complexity_info["modules"] <= _int(skip_plan.get("modules_lte"), 1)
                and complexity_info["risk"] in set(skip_plan.get("risk") or ["low", "medium"])
                and not task.get("needs_review")):
            skipped_plan = True
            reasons.append("small change: no Leader/plan step")
        if (skip_review.get("enabled", True)
                and files <= _int(skip_review.get("files_touched_lte"), 3)
                and complexity_info["risk"] in set(skip_review.get("risk") or ["low"])
                and not task.get("needs_review")):
            skipped_review = True
            reasons.append("small change: no independent review")

    if complexity_info["complex"]:
        reasons.extend(complexity_info["reasons"])
        workers = max(workers, 1)
        model_calls = max(model_calls, 1)
        if complexity_info["tracks"] >= 2:
            workers = max(workers, complexity_info["tracks"])
            model_calls = max(model_calls, complexity_info["tracks"])
        skipped_plan = False
        skipped_review = False if task.get("needs_review") else skipped_review

    if external:
        # Coordination is a document handoff, never a worker launch.
        workers = 0
        model_calls = 0

    review_required = bool(task.get("needs_review")) or (
        complexity_info["risk"] in HIGH_RISK)
    if skipped_review:
        review_required = False

    return {
        "role": role_name,
        "role_reason": role_info["reason_code"],
        "client": (policy.get("roles") or {}).get(role_name, {}).get("client"),
        "workers": workers,
        "model_calls": model_calls,
        "local_only": local,
        "complex": complexity_info["complex"],
        "complexity_reasons": complexity_info["reasons"],
        "plan_skipped": skipped_plan,
        "review_required": review_required,
        "review_skipped": skipped_review and not review_required,
        "reasons": reasons,
        "escalation_suggested": ("codex" if complexity_info["complex"]
                                 and not task.get("explicit_codex") else None),
        "escalation_requires_user_choice": bool(
            complexity_info["complex"] and not task.get("explicit_codex")),
    }


def select(role_name: str, policy: dict, *, explicit: bool = False) -> dict:
    """Resolve a role to an executable decision or a typed block."""
    block = policy_mod.role(policy, role_name)
    client = str(block.get("client") or "").lower()
    base = {
        "schema": "agenthub.cost_mode.role/1",
        "role": role_name,
        "client": client,
        "model": block.get("model"),
        "reasoning_effort": block.get("reasoning_effort"),
        "capabilities": list(block.get("capabilities") or ["text"]),
        "zero_model": bool(block.get("zero_model")),
        "explicit": bool(explicit),
    }
    if client == "codex" and not (explicit or block.get("requires_user_selection") is False):
        return {**base, "decision": "BLOCKED",
                "code": "COST_MODE_CODEX_REQUIRES_USER_SELECTION",
                "detail": "Codex is reserved for a user-selected hard problem or UI polish"}
    if client == "chatgpt":
        return {**base, "decision": "EXTERNAL_ONLY",
                "code": "COST_MODE_CHATGPT_NO_AUTO_API",
                "detail": ("No automatic ChatGPT API is assumed; produce a handoff "
                           "packet (RESULT.json + report) for an external session"),
                "zero_model": True}
    if client == "local":
        return {**base, "decision": "ALLOW", "code": "COST_MODE_LOCAL_ZERO_MODEL",
                "detail": "deterministic local operation; no model request",
                "zero_model": True}
    if block.get("requires_user_selection") and not explicit:
        return {**base, "decision": "BLOCKED",
                "code": "COST_MODE_USER_SELECTION_REQUIRED",
                "detail": "this role is only entered on an explicit user choice"}
    return {**base, "decision": "ALLOW", "code": "COST_MODE_ALLOW",
            "detail": "role policy allows this client"}


def allowed_clients_for(policy: dict, role_names) -> list:
    """Clients a routing candidate set may use for the given roles."""
    out = []
    for name in role_names or []:
        block = (policy.get("roles") or {}).get(name) or {}
        client = str(block.get("client") or "").lower()
        if client and client not in out:
            out.append(client)
    return out
