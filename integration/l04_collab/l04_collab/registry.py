# -*- coding: utf-8 -*-
"""Workflow validation: no silent typos become a routing decision."""
from __future__ import annotations

from l04_collab import routing

BILLING = ("none", "virtual", "online", "billable", "paid", "subscription",
           "fake", "simulated", "fixture")
ROLES = tuple(routing.ROLE_CAPABILITIES.keys())


class WorkflowInvalid(ValueError):
    pass


def validate(workflow: dict) -> dict:
    if not isinstance(workflow, dict):
        raise WorkflowInvalid("workflow must be an object")
    if not workflow.get("goal"):
        raise WorkflowInvalid("workflow.goal is required")
    clients = workflow.get("clients") or []
    if not clients:
        raise WorkflowInvalid("workflow.clients is required")
    names = set()
    normalized = []
    for spec in clients:
        name = str(spec.get("client") or "").strip().lower()
        if not name:
            raise WorkflowInvalid("client entry without a name")
        if name in names:
            raise WorkflowInvalid("duplicate client %r" % name)
        names.add(name)
        billing = str(spec.get("billing") or "").strip().lower()
        if billing not in BILLING:
            raise WorkflowInvalid("client %r has unknown billing %r" % (name, billing))
        roles = [str(r).lower() for r in (spec.get("roles") or [])]
        unknown = [r for r in roles if r not in ROLES]
        if unknown:
            raise WorkflowInvalid("client %r declares unknown roles %s" % (name, unknown))
        caps = spec.get("capabilities")
        if not isinstance(caps, list) or not caps:
            raise WorkflowInvalid("client %r must declare capabilities" % name)
        normalized.append(dict(spec, client=name, billing=billing, roles=roles))
    execution = str(workflow.get("execution") or "lab").lower()
    if execution not in ("lab", "production", "fixture"):
        raise WorkflowInvalid("execution must be lab, production or fixture")
    if execution == "production":
        for spec in normalized:
            if str(spec["billing"]) in ("virtual", "fake", "simulated", "fixture"):
                raise WorkflowInvalid(
                    "non-real client %r cannot appear in a production workflow" % spec["client"])
    if execution in ("lab", "production"):
        for spec in normalized:
            if str(spec["billing"]) == "fixture":
                raise WorkflowInvalid(
                    "fixture client %r requires execution=fixture" % spec["client"])
    if execution == "fixture" and workflow.get("fixture") is not True:
        raise WorkflowInvalid("execution=fixture requires workflow.fixture=true")
    mode = str(workflow.get("mode") or "balanced").lower()
    if mode not in routing.MODES:
        raise WorkflowInvalid("mode must be one of %s" % (routing.MODES,))
    tracks = workflow.get("tracks") or []
    ids = set()
    for track in tracks:
        tid = str(track.get("track_id") or "")
        if not tid:
            raise WorkflowInvalid("track without track_id")
        if tid in ids:
            raise WorkflowInvalid("duplicate track_id %r" % tid)
        ids.add(tid)
    return {"workflow": dict(workflow, execution=execution, mode=mode,
                             clients=normalized),
            "clients": {s["client"]: s for s in normalized},
            "execution": execution, "mode": mode}
