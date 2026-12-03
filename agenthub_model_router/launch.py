# -*- coding: utf-8 -*-
"""Task launch limits, derived from records that already exist.

N05 owns this logic; the router calls ``agenthub_cost.limits.check`` when the
package is present and falls back to a small read-only derivation otherwise.
It never writes a counter and never invents a "remaining" number.

The result always carries ``prior_attempt`` so the gate can refuse an automatic
retry even when the numeric limit would still allow one more launch.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "agenthub.model_router.launch/1"


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return default


def _task_match(candidate, task_id) -> bool:
    if not task_id:
        return True
    left = str(candidate or "")
    return left == task_id or left.endswith("." + task_id) or task_id.endswith("." + left)


def _policy_view(policy) -> dict:
    limits = (policy or {}).get("limits") or {}
    return {
        "limits": {
            "per_task_launches": int(limits.get("max_launches_per_task") or 2),
            "per_client_launches_per_task": int(
                limits.get("max_launches_per_service_per_task") or 1),
            "per_project_launches_per_hour": int(
                limits.get("max_project_launches_per_hour") or 20),
            "hard_cap_per_request": int(
                limits.get("hard_cap_per_request") or 4),
            "unit": "launch",
        },
        "buckets": {"aliases": {"codex-deep": "codex"}},
    }


def _prior(project: Path, task_id) -> dict:
    state = _read_json(project / ".agenthub_personal" / "state.json", {}) or {}
    steps = []
    for step in state.get("steps") or []:
        if not isinstance(step, dict):
            continue
        sid = step.get("step_id") or step.get("task_id")
        if not _task_match(sid, task_id):
            continue
        attempts = int(step.get("attempt") or 0)
        if attempts == 0 and str(step.get("status") or "") in ("COMPLETED", "FAILED"):
            attempts = 1
        steps.append({"step_id": sid, "attempts": attempts,
                      "status": step.get("status"),
                      "finished_at": step.get("finished_at")})
    failed = [item for item in steps
              if str(item.get("status") or "").upper() in
              ("FAILED", "CANCELLED", "UNCERTAIN", "UNKNOWN")]
    return {"attempts": sum(item["attempts"] for item in steps),
            "statuses": [item.get("status") for item in steps],
            "failed": bool(failed),
            "status": (failed[0].get("status") if failed else
                       (steps[-1].get("status") if steps else None))}


def _fallback(project: Path, task_id, client, policy) -> dict:
    limits = _policy_view(policy)["limits"]
    prior = _prior(project, task_id)
    events = []
    path = project / ".agenthub_personal" / "events.jsonl"
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if str(event.get("kind") or "") != "L04_QUOTA_RESERVED":
                continue
            if not _task_match(event.get("step_id"), task_id):
                continue
            events.append(event)
    observed = {"task": prior["attempts"], "client": len(events),
                "project_last_hour": len(events)}
    reasons = []
    if task_id and prior["attempts"] + 1 > limits["per_task_launches"]:
        reasons.append("task already used %d of %d launches"
                       % (prior["attempts"], limits["per_task_launches"]))
    if client and len(events) + 1 > limits["per_client_launches_per_task"]:
        reasons.append("client %s already used %d of %d launches for this task"
                       % (client, len(events),
                          limits["per_client_launches_per_task"]))
    return {
        "schema": SCHEMA + ".check",
        "decision": "BLOCKED" if reasons else "ALLOW",
        "code": "MODEL_ROUTER_COST_MODE_TASK_LAUNCH_LIMIT" if reasons
                else "MODEL_ROUTER_LIMIT_OK",
        "reasons": reasons,
        "observed": observed,
        "limits": limits,
        "basis": "FALLBACK_READONLY_RECOMPUTE",
        "prior_attempt": prior["attempts"] > 0,
        "prior_status": prior.get("status"),
        "authority": "advisory preflight; admission stays with QuotaGate/ControllerBudget",
    }


def check(project, *, task_id=None, client=None, policy=None, now=None,
          requested=1, launch_root=None) -> dict:
    project = Path(project).resolve() if project else Path(".")
    view = _policy_view(policy)
    prior = _prior(project, task_id)
    try:
        from agenthub_cost import limits as n05_limits
        result = n05_limits.check(project, task_id=task_id, client=client,
                                  policy=view, launch_root=launch_root,
                                  now=now or datetime.now(timezone.utc),
                                  requested=requested)
        result = dict(result)
        result["basis"] = "N05_LIMITS_RECOMPUTE"
        result["schema"] = SCHEMA + ".check"
        result["prior_attempt"] = prior["attempts"] > 0
        result["prior_status"] = prior.get("status")
        return result
    except Exception as exc:  # noqa: BLE001 - fallback must stay fail-closed
        result = _fallback(project, task_id, client, policy)
        result["fallback_reason"] = "%s: %s" % (type(exc).__name__, exc)
        return result


def collect(project, *, task_id=None, policy=None) -> dict:
    project = Path(project).resolve()
    prior = _prior(project, task_id)
    try:
        from agenthub_cost import limits as n05_limits
        counts = n05_limits.collect(project, policy=_policy_view(policy))
        return {"schema": SCHEMA + ".collect", "basis": "N05_LIMITS_RECOMPUTE",
                "prior": prior, "counts": counts}
    except Exception as exc:  # noqa: BLE001
        return {"schema": SCHEMA + ".collect", "basis": "FALLBACK_READONLY_RECOMPUTE",
                "prior": prior, "error": "%s: %s" % (type(exc).__name__, exc)}
