# -*- coding: utf-8 -*-
"""The one interface the existing mainline may call.

``decide_task`` is pure and offline.  ``apply_routing_decision`` is the hook the
routing patch calls from ``personal/routing.py::recommend``; it only overrides a
recommendation when the project has explicitly opted in, the step did not name
its own model/agent, and the selected resource is execution-ready.

Fail-closed rules:
* no opt-in -> ``BYPASS`` and the original recommendation is untouched;
* a blocked decision -> ``routing_blocked: true`` so the caller can refuse
  before a process is created (no fallback to Local, no cheaper retry);
* an explicit step choice -> never overridden.

The decision record is written under ``.agenthub_personal/model_router/previews``
only when the caller asks for it; it is an audit artefact, not a quota ledger.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import policy as policy_mod, preview as preview_mod

SCHEMA = "agenthub.model_router.integration/1"

ROLE_TO_KIND = {
    "implement": "build",
    "simple_implementation": "build",
    "complex_coding": "architecture",
    "architect": "architecture",
    "review": "review",
    "independent_review": "review",
    "repair": "fix",
    "fix": "fix",
    "tests": "test_run",
    "test_authoring": "test_run",
    "verify": "test_run",
    "validate": "test_run",
    "summarize": "document",
    "report": "document",
    "statistics": "test_run",
    "local": "test_run",
    "integration": "integration",
    "batch": "integration",
    "polish": "ui",
    "docs": "document",
}


class ModelRouterBlocked(RuntimeError):
    """Raised by a caller that wants a hard stop instead of a flag."""

    def __init__(self, decision: dict):
        super().__init__("%s: %s" % (decision.get("code"), "; ".join(
            decision.get("reasons") or [])))
        self.decision = decision


def config_path(project) -> Path:
    return Path(project).resolve() / ".agenthub_personal" / "model_router.json"


def is_enabled(project) -> bool:
    if not project:
        return False
    try:
        return policy_mod.is_enabled(policy_mod.load(project))
    except Exception:  # noqa: BLE001 - an unreadable opt-in is closed
        return False


def task_from_step(step: dict, goal: str = "") -> dict:
    step = step or {}
    role = str(step.get("role") or "").strip().lower()
    kind = str(step.get("task_type") or "").strip().lower() or ROLE_TO_KIND.get(role)
    agent = str(step.get("agent") or "").strip().lower()
    explicit_agent = agent not in ("", "auto")
    return {
        "task_id": step.get("task_id") or step.get("step_id") or "STEP",
        "kind": kind or "build",
        "role": role,
        "modules": step.get("modules") or 1,
        "independent_tracks": step.get("independent_tracks")
        or step.get("modules") or 1,
        "dependency_depth": step.get("dependency_depth") or 1,
        "risk": step.get("risk") or "low",
        "needs_review": bool(step.get("needs_review")
                             or role in ("review", "independent_review")),
        "files_touched": step.get("files_touched") or 1,
        "tokens_estimate": step.get("tokens_estimate"),
        "explicit_model": step.get("model") or "",
        "explicit_codex": explicit_agent and agent.startswith("codex"),
        "explicit_channel": (agent if explicit_agent and agent != "auto" else ""),
        "goal": goal,
    }


def decide_task(project, task, **kwargs):
    return preview_mod.decide(project, task, **kwargs)


def apply_routing_decision(result: dict, step: dict, goal: str = "",
                           project=None, *, write_audit=False) -> dict:
    result = dict(result or {})
    if not project:
        result["model_router"] = {
            "schema": SCHEMA, "decision": "BYPASS",
            "code": "MODEL_ROUTER_PROJECT_REQUIRED",
            "detail": "no project path; the router is not consulted",
        }
        return result
    policy = policy_mod.load(project)
    if not policy_mod.is_enabled(policy):
        result["model_router"] = {
            "schema": SCHEMA, "decision": "BYPASS",
            "code": "MODEL_ROUTER_NOT_OPTED_IN",
            "detail": ("no project opt-in; original routing behaviour is "
                       "unchanged"), "active": False,
        }
        return result

    task = task_from_step(step, goal)
    decision = preview_mod.decide(project, task, policy=policy)
    explicit_step = bool(task.get("explicit_model")) or bool(
        task.get("explicit_channel"))
    compact = _compact(decision)
    compact["applied"] = False
    compact["explicit_step_choice"] = explicit_step

    if explicit_step and bool((policy.get("integration") or {}).get(
            "respect_step_explicit_model", True)):
        result["model_router"] = compact
        if write_audit:
            compact["audit_path"] = write_preview(project, decision)
        return result

    selected = decision.get("selected") or {}
    if decision.get("decision") in ("ALLOW_AUTO", "ALLOW_EXPLICIT") and selected:
        agent = str(selected.get("execution_agent") or "")
        allowed = [str(item).lower() for item in
                   ((policy.get("integration") or {}).get("allowed_auto_agents")
                    or [])]
        if agent and (not allowed or agent.lower() in allowed):
            if selected.get("resource_class") == "FREE" and \
                    str(selected.get("channel_id")) == "local":
                result["agent"] = "local"
                result["model"] = None
            else:
                result["agent"] = agent
                result["model"] = selected.get("model_id")
            result["routing_profile"] = None
            result["selection_source"] = "model_router"
            result["reason"] = ("model_router: %s selected %s (%s)"
                                % (decision.get("code"),
                                   selected.get("service_id"),
                                   selected.get("resource_class")))
            compact["applied"] = True
        else:
            compact["applied"] = False
            compact["code"] = "MODEL_ROUTER_EXECUTION_AGENT_UNSUPPORTED"
            compact["detail"] = ("selected service is not executable through the "
                                 "current routing interface")
        result["model_router"] = compact
        if write_audit:
            compact["audit_path"] = write_preview(project, decision)
        return result

    if decision.get("decision") in ("BLOCKED", "PINNED_UNAVAILABLE",
                                    "AMBIGUOUS_CHANNEL", "INSUFFICIENT_BUDGET",
                                    "NO_ELIGIBLE_CANDIDATE", "NEEDS_CONFIRMATION"):
        result["routing_blocked"] = True
        result["router_code"] = decision.get("code")
        compact["applied"] = False
        result["model_router"] = compact
        if write_audit:
            compact["audit_path"] = write_preview(project, decision)
        return result

    result["model_router"] = compact
    if write_audit:
        compact["audit_path"] = write_preview(project, decision)
    return result


def _compact(decision: dict) -> dict:
    selected = decision.get("selected") or {}
    return {
        "schema": SCHEMA,
        "decision": decision.get("decision"),
        "code": decision.get("code"),
        "active": True,
        "selected": ({
            "service_id": selected.get("service_id"),
            "channel_id": selected.get("channel_id"),
            "model_id": selected.get("model_id"),
            "resource_class": selected.get("resource_class"),
            "execution_agent": selected.get("execution_agent"),
            "selection_mode": selected.get("selection_mode"),
        } if selected else None),
        "reasons": list(decision.get("reasons") or []),
        "rejected": [{"service_id": item["service_id"], "codes": item["codes"],
                      "role": item["role"]}
                     for item in decision.get("candidates") or []
                     if item["role"] != "SELECTED"],
        "budget": {"remaining_known": (decision.get("budget") or {}).get(
            "remaining_known"), "remaining": (decision.get("budget") or {}).get(
            "remaining"), "currency": (decision.get("budget") or {}).get("currency")},
        "no_auto_retry": True,
    }


def write_preview(project, decision: dict) -> str:
    folder = Path(project).resolve() / ".agenthub_personal" / "model_router" / "previews"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    task_id = str((decision.get("task") or {}).get("task_id") or "task")
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in task_id)[:40]
    path = folder / ("%s-%s.json" % (stamp, safe))
    path.write_text(json.dumps(decision, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    _prune(folder, keep=50)
    return str(path)


def _prune(folder: Path, keep=50) -> None:
    try:
        files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return
    for path in files[:-keep]:
        try:
            path.unlink()
        except OSError:
            pass


def health(project) -> dict:
    policy = policy_mod.load(project) if project else policy_mod.load()
    return {
        "schema": SCHEMA + ".health",
        "active": policy_mod.is_enabled(policy),
        "config": str(config_path(project)) if project else None,
        "policy": policy_mod.describe(policy),
        "offline": True,
    }
