# -*- coding: utf-8 -*-
"""The one entry point the mainline may call.

``plan_task`` is pure and offline: it reads policy, classifies the task,
computes the worker shape, checks launch limits and inspects the existing
quota/bucket state.  It reserves nothing and sends nothing.  Admission stays
with the existing ``QuotaGate`` / ``ControllerBudget``.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import buckets, context, labels, limits, meter, policy as policy_mod, roles, session

SCHEMA = "agenthub.cost_mode.plan/1"


def block_for_client(client, *, quota_snapshot=None, policy=None) -> dict:
    """Fail-closed checks for quota, billing source and bucket duplication."""
    canonical = buckets.bucket_for(client, policy)
    blocks = []
    guard = buckets.guard(client, snapshot=quota_snapshot, policy=policy)
    if guard["decision"] == "BLOCKED":
        blocks.append({"code": "COST_MODE_" + guard["code"], "detail": guard.get("detail")})
    if quota_snapshot:
        rows = [b for b in quota_snapshot.get("buckets") or []
                if buckets.bucket_for(b.get("client"), policy) == canonical
                and str(b.get("role") or "") == "execute"]
        if rows and rows[0].get("remaining") == 0:
            blocks.append({
                "code": "COST_MODE_QUOTA_EXHAUSTED",
                "detail": "bucket %s/execute has no remaining launches" % canonical,
            })
        elif rows and rows[0].get("remaining") is None and rows[0].get("limit") != -1:
            blocks.append({
                "code": "COST_MODE_QUOTA_UNKNOWN",
                "detail": "bucket %s/execute has an unreadable remainder" % canonical,
            })
    return {"schema": SCHEMA + ".blocks", "client": client, "bucket": canonical,
            "decision": "BLOCKED" if blocks else "ALLOW", "blocks": blocks,
            "note": "a block is final; N05 never retries a cheaper client"}


def plan_task(project, task, *, workflow=None, policy=None, now=None,
              launch_root=None, quota_snapshot=None, need=None) -> dict:
    project = Path(project).resolve()
    policy = policy or policy_mod.load(project, workflow=workflow)
    active = policy_mod.is_active(policy)
    task = dict(task or {})

    if not active:
        return {
            "schema": SCHEMA, "active": False, "decision": "BYPASS",
            "code": "COST_MODE_NOT_OPTED_IN",
            "detail": ("no project/workflow cost_mode opt-in; existing v0.2.0 "
                       "behaviour is unchanged"),
            "policy_sources": policy.get("_sources"),
            "task": task,
        }

    shape = roles.plan_shape(task, policy)
    role_decision = roles.select(shape["role"], policy,
                                 explicit=bool(task.get("explicit_codex")
                                               or str(task.get("explicit_client")
                                                      or "").lower().startswith("codex")))
    limit_check = limits.check(project, task_id=task.get("task_id"),
                               client=role_decision.get("client"), policy=policy,
                               launch_root=launch_root, now=now,
                               requested=max(1, int(shape.get("workers") or 1)))
    snapshot = quota_snapshot if quota_snapshot is not None else meter.quota_snapshot(project)
    client_check = (block_for_client(role_decision.get("client"),
                                     quota_snapshot=snapshot, policy=policy)
                    if role_decision.get("client") in ("deepseek", "codex", "doubao",
                                                       "workbuddy", "opencode")
                    else {"decision": "ALLOW", "blocks": []})

    reuse = session.choose(project, client=role_decision.get("client"),
                           task_id=task.get("task_id"), policy=policy)
    memory = context.memory_slice(project, need=need or task.get("goal"),
                                  max_chars=int((policy.get("context") or {}).get(
                                      "max_memory_chars") or 2400),
                                  scope=(policy.get("context") or {}).get("memory_scope"))

    blocks = list(client_check.get("blocks") or [])
    if role_decision["decision"] == "BLOCKED":
        blocks.insert(0, {"code": role_decision["code"],
                          "detail": role_decision["detail"]})
    if limit_check["decision"] == "BLOCKED":
        blocks.insert(0, {"code": limit_check["code"],
                          "detail": "; ".join(limit_check["reasons"])})

    decision = "BLOCKED" if blocks else (
        "EXTERNAL_ONLY" if role_decision["decision"] == "EXTERNAL_ONLY" else "ALLOW")
    return {
        "schema": SCHEMA,
        "active": True,
        "decision": decision,
        "role": role_decision,
        "shape": shape,
        "limits": limit_check,
        "bucket": client_check,
        "session": reuse,
        "memory": memory,
        "blocks": blocks,
        "labels": {"launch": limit_check["counts"]["basis"],
                   "token": labels.UNKNOWN, "bill": labels.NO_ACTUAL_BILL},
        "policy_sources": policy.get("_sources"),
        "note": ("one task, one worker by default; Codex only on an explicit choice; "
                 "the existing ledger still owns admission"),
    }


def review_gate(task, policy) -> dict:
    """Whether this change may skip the independent reviewer."""
    shape = roles.plan_shape(task, policy)
    if shape["review_skipped"]:
        return {"schema": SCHEMA + ".review", "required": False,
                "code": "SMALL_CHANGE_NO_INDEPENDENT_REVIEW",
                "detail": ("low-risk change within the configured file budget; "
                           "the independent reviewer is not launched"),
                "shape": shape}
    return {"schema": SCHEMA + ".review", "required": bool(shape["review_required"]),
            "code": ("REVIEW_REQUIRED_BY_SHAPE" if shape["review_required"]
                     else "REVIEW_NOT_REQUIRED"),
            "detail": ", ".join(shape["reasons"]), "shape": shape}


def handoff_packet(project, *, task_id=None, summary=None, files=None,
                   tests=None, open_issues=None, pointers=None) -> dict:
    """What the external coordinator (ChatGPT) is allowed to read.

    No source dump, no credentials, no full conversation.  Paths and hashes
    only, so an external session can pull a specific file when it needs it.
    """
    payload = {
        "schema": "agenthub.cost_mode.handoff/1",
        "task_id": task_id,
        "project": str(Path(project).resolve()),
        "summary": summary or "",
        "files": list(files or []),
        "tests": list(tests or []),
        "open_issues": list(open_issues or []),
        "pointers": list(pointers or []),
        "role": "coordinator",
        "transport": "EXTERNAL_READ_ONLY_NO_AUTO_API",
        "note": ("ChatGPT coordination is a handoff document, not an automatic API "
                 "call; the external session reads this packet on demand"),
    }
    return payload


def write_handoff(project, packet, name="N05_HANDOFF.json") -> str:
    path = Path(project).resolve() / name
    path.write_text(json.dumps(packet, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    return str(path)
