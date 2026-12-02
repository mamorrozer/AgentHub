"""A02 — duplicate planning and recursive-call detection.

AgentHub's real call chain is visible in the artefacts it already writes: plan
documents, dispatch reservations and worker events.  This module rebuilds that
chain and answers four questions without asking any model:

1. a plan already covers this goal — was it re-planned anyway?
2. a plan exists but the goal/constraints/input fingerprint changed — is a stale
   plan being reused?
3. a leaf worker started a leader (recursion)?
4. the same goal was created twice, or the full history was re-read repeatedly?

Goals are compared by a normalised fingerprint so whitespace/casing differences
do not create false "different task" verdicts, while a changed input does
invalidate a cached plan.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

SCHEMA = "agenthub.effops.callgraph/1"

LEADER_ROLES = {"leader", "planner", "controller"}
LEAF_ROLES = {"worker", "leaf", "executor"}


def _norm(value) -> str:
    if isinstance(value, str):
        return " ".join(value.split()).strip().lower()
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def fingerprint(goal: str, constraints: Any = None, inputs: Any = None) -> str:
    payload = json.dumps({"goal": _norm(goal or ""), "constraints": _norm(constraints or []),
                          "inputs": _norm(inputs or [])}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def observations_from_plan(plan: dict, *, source: str = "") -> list[dict]:
    plan_id = plan.get("plan_id") or plan.get("id") or "PLAN"
    steps = plan.get("steps") or []
    fp = plan.get("fingerprint") or fingerprint(
        plan.get("goal") or "", plan.get("constraints"), plan.get("inputs") or plan.get("files"))
    nodes = [{"id": plan_id, "kind": "plan", "role": "leader", "fingerprint": fp,
              "goal": plan.get("goal"), "source": source}]
    edges = []
    for step in steps:
        node_id = "%s:%s" % (plan_id, step.get("id") or step.get("step_id"))
        nodes.append({"id": node_id, "kind": "step", "role": "leaf",
                      "agent": step.get("agent"), "plan_id": plan_id,
                      "depends_on": step.get("depends_on") or step.get("deps") or [],
                      "source": source})
        edges.append({"from": plan_id, "to": node_id, "kind": "contains"})
        for dep in step.get("depends_on") or step.get("deps") or []:
            edges.append({"from": "%s:%s" % (plan_id, dep), "to": node_id, "kind": "depends"})
    return [{"type": "plan", "plan_id": plan_id, "fingerprint": fp,
             "goal": plan.get("goal"), "nodes": nodes, "edges": edges, "source": source}]


def observations_from_events(events: Iterable[dict], *, plan_id: str | None = None) -> list[dict]:
    """Map worker events to graph events (dispatch start/finish per step)."""
    out = []
    for event in events:
        kind = event.get("event")
        values = event.get("values") or {}
        if kind == "LAUNCH_STARTED":
            out.append({"type": "dispatch", "plan_id": event.get("plan_id") or plan_id,
                        "step_id": event.get("step_id") or event.get("task_id"),
                        "run_id": event.get("run_id"), "client": values.get("client_id"),
                        "role": "leaf"})
        elif kind == "STATE_TRANSITION" and values.get("to") in {"RESULT_READY", "FAILED", "CANCELLED"}:
            out.append({"type": "finish", "plan_id": event.get("plan_id") or plan_id,
                        "step_id": event.get("step_id") or event.get("task_id"),
                        "status": values.get("to"), "role": "leaf"})
    return out


def analyse(observations: Iterable[dict], *, replan_threshold: int = 2,
            history_read_threshold: int = 2) -> dict:
    """Detect wasteful planning patterns.  Never raises on malformed input."""
    plans: dict[str, dict] = {}
    by_fingerprint: dict[str, list[str]] = {}
    findings: list[dict] = []
    nodes: list[dict] = []
    edges: list[dict] = []
    creates: dict[str, list[str]] = {}
    history_reads: dict[str, int] = {}
    leaders_spawned_by_leaf: list[dict] = []

    for observation in observations or []:
        if not isinstance(observation, dict):
            continue
        kind = observation.get("type")
        if kind == "plan":
            plan_id = observation.get("plan_id") or observation.get("id")
            fp = observation.get("fingerprint") or fingerprint(observation.get("goal") or "")
            plans[plan_id] = {"fingerprint": fp, "goal": observation.get("goal"),
                              "source": observation.get("source")}
            by_fingerprint.setdefault(fp, []).append(plan_id)
            nodes.extend(observation.get("nodes") or [])
            edges.extend(observation.get("edges") or [])
        elif kind == "create_plan":
            fp = observation.get("fingerprint") or fingerprint(
                observation.get("goal") or "", observation.get("constraints"), observation.get("inputs"))
            creates.setdefault(fp, []).append(observation.get("request_id") or "create-%d" % len(creates))
            existing = by_fingerprint.get(fp) or []
            if existing:
                findings.append({
                    "code": "REPLAN_WITH_EXISTING_PLAN",
                    "severity": "HIGH",
                    "detail": "goal fingerprint %s already covered by %s" % (fp, ", ".join(existing)),
                    "suggestion": "reuse the existing plan; do not call the planner again",
                    "evidence": {"fingerprint": fp, "plans": existing},
                })
            if len(creates[fp]) >= replan_threshold:
                findings.append({
                    "code": "DUPLICATE_CREATE_SAME_GOAL",
                    "severity": "MEDIUM",
                    "detail": "%d create requests share fingerprint %s" % (len(creates[fp]), fp),
                    "suggestion": "collapse to one create and dedupe by fingerprint",
                    "evidence": {"fingerprint": fp, "creates": creates[fp]},
                })
        elif kind == "reuse_plan":
            fp = observation.get("fingerprint")
            plan_id = observation.get("plan_id")
            plan = plans.get(plan_id) or {}
            if fp and plan.get("fingerprint") and plan["fingerprint"] != fp:
                findings.append({
                    "code": "STALE_PLAN_REUSED",
                    "severity": "HIGH",
                    "detail": "plan %s fingerprint %s != current %s" % (plan_id, plan["fingerprint"], fp),
                    "suggestion": "invalidate the cached plan and re-validate the new goal",
                    "evidence": {"plan_id": plan_id, "expected": fp, "found": plan["fingerprint"]},
                })
        elif kind == "dispatch":
            nodes.append({"id": observation.get("step_id") or observation.get("run_id"),
                          "kind": "step", "role": observation.get("role") or "leaf",
                          "plan_id": observation.get("plan_id"), "client": observation.get("client")})
            if observation.get("plan_id"):
                edges.append({"from": observation["plan_id"], "to": observation.get("step_id"),
                              "kind": "dispatch"})
        elif kind == "history_read":
            scope = observation.get("scope") or "full"
            session = observation.get("session_id") or "unknown"
            key = "%s:%s" % (session, scope)
            history_reads[key] = history_reads.get(key, 0) + 1
            if scope == "full" and history_reads[key] >= history_read_threshold:
                findings.append({
                    "code": "FULL_HISTORY_REREAD",
                    "severity": "MEDIUM",
                    "detail": "session %s read the full history %d times" % (session, history_reads[key]),
                    "suggestion": "use the compressed handoff / incremental slice instead",
                    "evidence": {"session_id": session, "reads": history_reads[key]},
                })
        elif kind == "spawn":
            parent_role = observation.get("parent_role") or "worker"
            child_role = observation.get("child_role") or "leader"
            if parent_role in LEAF_ROLES and child_role in LEADER_ROLES:
                findings.append({
                    "code": "LEAF_STARTS_LEADER",
                    "severity": "HIGH",
                    "detail": "leaf %s spawned leader %s" % (observation.get("parent"), observation.get("child")),
                    "suggestion": "flatten the chain: leaf executes, leader only plans once",
                    "evidence": observation,
                })
                leaders_spawned_by_leaf.append(observation)

    return {
        "schema": SCHEMA,
        "findings": findings,
        "counts": {
            "plans": len(plans),
            "unique_fingerprints": len(by_fingerprint),
            "creates": sum(len(v) for v in creates.values()),
            "waste_flags": len(findings),
            "leaf_spawned_leaders": len(leaders_spawned_by_leaf),
        },
        "call_graph": {"nodes": nodes, "edges": edges},
        "suggestions": sorted({f["suggestion"] for f in findings}),
    }


def fingerprint_of(goal: str, constraints=None, inputs=None) -> str:
    return fingerprint(goal, constraints, inputs)


def load_plans(paths: Iterable[str | Path]) -> list[dict]:
    observations = []
    for path in paths:
        body = _load_json(Path(path))
        if isinstance(body, dict):
            observations.extend(observations_from_plan(body, source=str(path)))
    return observations
