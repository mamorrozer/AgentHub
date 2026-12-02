"""Minimal deterministic DAG scheduler for the synthetic two-adapter test.

This is not the production Leader scheduler.  It exists to prove parallel
dispatch and fault isolation through the same adapter lifecycle operations.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed


class DagError(ValueError):
    pass


def _node_map(plan):
    nodes = plan.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise DagError("plan.nodes must be a non-empty list")
    result = {}
    for node in nodes:
        node_id = node.get("node_id")
        if not isinstance(node_id, str) or not node_id or node_id in result:
            raise DagError("node_id must be unique and non-empty")
        deps = node.get("depends_on") or []
        if not isinstance(deps, list):
            raise DagError("depends_on must be a list")
        result[node_id] = dict(node, depends_on=list(deps))
    for node in result.values():
        for dep in node["depends_on"]:
            if dep not in result:
                raise DagError("unknown dependency: %s" % dep)
            if dep == node["node_id"]:
                raise DagError("node depends on itself")
    return result


def _has_cycle(nodes):
    visiting, done = set(), set()

    def visit(node_id):
        if node_id in done:
            return False
        if node_id in visiting:
            return True
        visiting.add(node_id)
        for dep in nodes[node_id]["depends_on"]:
            if visit(dep):
                return True
        visiting.remove(node_id)
        done.add(node_id)
        return False

    return any(visit(node_id) for node_id in nodes)


def _result_status(envelope):
    return str(envelope.get("status") or "UNKNOWN").upper()


def _run_node(node, adapter, deadline):
    task = node["task"]
    started = time.monotonic()
    steps = []
    prepared = adapter.prepare(task)
    steps.append({"operation": "prepare", "status": prepared["status"],
                  "reason_code": prepared["reason_code"]})
    if _result_status(prepared) not in {"PREPARED"}:
        return {"node_id": node["node_id"], "status": prepared["status"],
                "reason_code": prepared["reason_code"], "steps": steps,
                "started_monotonic": started, "ended_monotonic": time.monotonic()}
    started_launch = adapter.start(task)
    steps.append({"operation": "start", "status": started_launch["status"],
                  "reason_code": started_launch["reason_code"]})
    result = started_launch
    while _result_status(result) in {"PREPARED", "RUNNING"} and time.monotonic() < deadline:
        time.sleep(0.05)
        result = adapter.poll(task)
        steps.append({"operation": "poll", "status": result["status"],
                      "reason_code": result["reason_code"]})
        if _result_status(result) in {"PREPARED"}:
            continue
    if _result_status(result) == "RESULT_READY":
        collected = adapter.collect_artifacts(task)
        steps.append({"operation": "collect_artifacts", "status": collected["status"],
                      "reason_code": collected["reason_code"]})
        if _result_status(collected) == "RESULT_READY":
            result = collected
    cleaned = adapter.cleanup(task)
    steps.append({"operation": "cleanup", "status": cleaned["status"],
                  "reason_code": cleaned["reason_code"]})
    return {
        "node_id": node["node_id"],
        "status": result["status"],
        "reason_code": result["reason_code"],
        "steps": steps,
        "task_id": task["task_id"],
        "run_id": task["run_id"],
        "attempt_id": task["attempt_id"],
        "session_id": result.get("session_id"),
        "data": result.get("data"),
        "cleanup": cleaned.get("status"),
        "started_monotonic": started,
        "ended_monotonic": time.monotonic(),
    }


def run_dag(plan, adapters, *, timeout_seconds=30, max_workers=4):
    nodes = _node_map(plan)
    if _has_cycle(nodes):
        raise DagError("plan contains a cycle")
    deadline = time.monotonic() + float(timeout_seconds)
    statuses = {}
    results = {}
    pending = set(nodes)
    running = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        while pending or running:
            progressed = False
            # Start all ready nodes in parallel.
            ready = []
            for node_id in list(pending):
                node = nodes[node_id]
                deps = node["depends_on"]
                if all(statuses.get(dep) == "RESULT_READY" for dep in deps):
                    ready.append(node_id)
                elif any(statuses.get(dep) in {
                    "FAILED", "REJECTED", "CANCELLED", "TIMEOUT", "UNCERTAIN",
                    "BLOCKED", "MANUAL_REQUIRED",
                } for dep in deps):
                    statuses[node_id] = "BLOCKED"
                    results[node_id] = {
                        "node_id": node_id, "status": "BLOCKED",
                        "reason_code": "DEPENDENCY_FAILED",
                        "depends_on": deps,
                        "simulated": True,
                    }
                    pending.remove(node_id)
                    progressed = True
            for node_id in ready:
                if node_id in running:
                    continue
                node = nodes[node_id]
                adapter = adapters[node["adapter"]]
                future = pool.submit(_run_node, node, adapter, deadline)
                running[future] = node_id
                pending.remove(node_id)
                progressed = True
            if not progressed and not running:
                for node_id in list(pending):
                    statuses[node_id] = "BLOCKED"
                    results[node_id] = {
                        "node_id": node_id, "status": "BLOCKED",
                        "reason_code": "DEADLOCK_OR_UNKNOWN_DEPENDENCY",
                    }
                    pending.remove(node_id)
                break
            if running:
                done = next(as_completed(running))
                node_id = running.pop(done)
                node_result = done.result()
                results[node_id] = node_result
                statuses[node_id] = node_result["status"]
            if time.monotonic() > deadline:
                for node_id in list(pending):
                    statuses[node_id] = "TIMEOUT"
                    results[node_id] = {"node_id": node_id, "status": "TIMEOUT",
                                       "reason_code": "DAG_DEADLINE"}
                    pending.remove(node_id)
    ordered = [results[node["node_id"]] for node in nodes.values() if node["node_id"] in results]
    return {
        "schema": "agenthub.synthetic-dag-result/1",
        "statuses": statuses,
        "nodes": ordered,
        "test_only": True,
    }


def overlap_seconds(first, second):
    """Return positive overlap between two node results."""
    a_start, a_end = first["started_monotonic"], first["ended_monotonic"]
    b_start, b_end = second["started_monotonic"], second["ended_monotonic"]
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))
