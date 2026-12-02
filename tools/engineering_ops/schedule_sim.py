"""B04 — offline DAG scheduling simulation (fixed seed, no model calls).

Purpose: answer "would a different dispatch order have finished sooner?" from
the dependency graph and *existing* duration records, without running anything.

What it deliberately does not do:

* it does not claim measured speed — output carries ``evidence_kind`` and any
  comparison is labelled ``PREDICTED``;
* it does not rank workers from too few samples: below ``min_samples`` the
  duration estimate is reported as ``INSUFFICIENT`` and no ranking is produced;
* it does not invent durations — every node needs a duration from history,
  a fixture, or an explicit default that is recorded in the output.

Replaying a real event log is a separate function (``replay``); predicted and
actual numbers are never merged into one field.
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass, field

SCHEMA = "agenthub.effops.schedule-sim/1"

FIFO = "fifo"
CRITICAL = "critical"


@dataclass
class Node:
    node_id: str
    duration: float
    deps: tuple = ()
    files: tuple = ()
    client: str = "default"

    def as_dict(self) -> dict:
        return {"node_id": self.node_id, "duration": self.duration, "deps": list(self.deps),
                "files": list(self.files), "client": self.client}


def _critical_lengths(nodes: dict[str, Node]) -> dict[str, float]:
    memo: dict[str, float] = {}

    def length(node_id: str) -> float:
        if node_id in memo:
            return memo[node_id]
        node = nodes[node_id]
        memo[node_id] = node.duration + max(
            [length(dep) for dep in node.deps if dep in nodes] or [0.0])
        return memo[node_id]

    for node_id in nodes:
        length(node_id)
    return memo


def simulate(nodes: list[Node], *, policy: str = CRITICAL, client_limit: int | None = None,
             aging_seconds: float = 0.0) -> dict:
    """Deterministic discrete-event simulation of a ready-queue scheduler."""
    node_map = {n.node_id: n for n in nodes}
    for node in nodes:
        for dep in node.deps:
            if dep not in node_map:
                raise ValueError("node %s depends on unknown %s" % (node.node_id, dep))
    weights = _critical_lengths(node_map) if policy == CRITICAL else {k: 0.0 for k in node_map}
    arrival = {node.node_id: index for index, node in enumerate(nodes)}
    pending = dict(node_map)
    done: dict[str, float] = {}
    running: dict[str, tuple[float, Node]] = {}
    order: list[str] = []
    schedule: list[dict] = []
    now = 0.0
    queued_at: dict[str, float] = {}
    active_clients: dict[str, int] = {}

    while pending or running:
        # dispatch ready nodes
        while True:
            ready = [n for n in pending.values() if all(d in done for d in n.deps)]
            ready = [n for n in ready
                     if client_limit is None or active_clients.get(n.client, 0) < client_limit]
            if not ready:
                break
            for node in ready:
                queued_at.setdefault(node.node_id, now)

            def key(n):
                age_bonus = (now - queued_at[n.node_id]) / aging_seconds if aging_seconds else 0.0
                weight = weights[n.node_id] if policy == CRITICAL else 0.0
                if policy == FIFO:
                    return (queued_at[n.node_id], arrival[n.node_id], n.node_id)
                return (-(weight + age_bonus), arrival[n.node_id], n.node_id)

            ready.sort(key=key)
            node = ready[0]
            # shared write target: one writer at a time
            conflict = next((r for r in running.values()
                             if set(r[1].files) & set(node.files) and node.files), None)
            if conflict:
                break
            pending.pop(node.node_id)
            running[node.node_id] = (now + node.duration, node)
            active_clients[node.client] = active_clients.get(node.client, 0) + 1
            order.append(node.node_id)
            schedule.append({"node": node.node_id, "start": round(now, 3),
                             "end": round(now + node.duration, 3), "client": node.client})

        if not running:
            raise ValueError("deadlock: no runnable node (check dependency cycle)")
        finish, node = min(running.values(), key=lambda item: (item[0], item[1].node_id))
        for node_id, (end, node) in list(running.items()):
            if end <= finish:
                running.pop(node_id)
                done[node_id] = end
                active_clients[node.client] = max(0, active_clients.get(node.client, 1) - 1)
        now = finish

    return {"schema": SCHEMA, "policy": policy, "order": order,
            "makespan": round(max(done.values()) if done else 0.0, 3),
            "schedule": schedule, "client_limit": client_limit,
            "evidence_kind": "PREDICTED_NOT_MEASURED"}


def replay(events: list[dict]) -> dict:
    """Recompute makespan from a real event log — this *is* measured data."""
    starts, ends = {}, {}
    for event in events:
        step = event.get("step_id") or event.get("task_id")
        at = event.get("at")
        if not step or at is None:
            continue
        stamp = float(at) if isinstance(at, (int, float)) else _parse_time(at)
        kind = event.get("event") or event.get("kind")
        status = (event.get("values") or {}).get("to") or (event.get("values") or {}).get("status")
        if kind == "LAUNCH_STARTED" or status == "RUNNING":
            starts.setdefault(step, stamp)
        if status in {"RESULT_READY", "FAILED", "CANCELLED", "CLEANED"}:
            ends[step] = stamp
    if not starts:
        return {"schema": SCHEMA + ".replay", "steps": 0, "makespan": None,
                "evidence_kind": "MEASURED", "note": "no start events in log"}
    origin = min(starts.values())
    norm_starts = {k: round(v - origin, 3) for k, v in starts.items()}
    norm_ends = {k: round(v - origin, 3) for k, v in ends.items() if k in starts}
    makespan = max(norm_ends.values()) if norm_ends else None
    return {"schema": SCHEMA + ".replay", "steps": len(starts),
            "starts": norm_starts, "ends": norm_ends, "makespan": makespan,
            "evidence_kind": "MEASURED"}


def _parse_time(value):
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def compare(nodes: list[Node], events: list[dict] | None = None, *, seed: int = 1234,
            client_limit: int | None = None) -> dict:
    fifo = simulate(nodes, policy=FIFO, client_limit=client_limit)
    critical = simulate(nodes, policy=CRITICAL, client_limit=client_limit)
    random.seed(seed)                 # fixed seed keeps tie-breaking reproducible
    body = {"schema": SCHEMA + ".comparison", "seed": seed,
            "fifo_makespan": fifo["makespan"], "critical_makespan": critical["makespan"],
            "delta_seconds": round(critical["makespan"] - fifo["makespan"], 3),
            "winner": FIFO if fifo["makespan"] <= critical["makespan"] else CRITICAL,
            "evidence_kind": "PREDICTED_NOT_MEASURED"}
    if events:
        body["actual"] = replay(events)
    return body


def estimate_durations(samples: dict[str, list[float]], *, min_samples: int = 2,
                       default: float | None = None) -> dict:
    """Median duration per node, or INSUFFICIENT rather than a made-up number."""
    estimate = {}
    for node_id, observed in samples.items():
        if len(observed) >= min_samples:
            ordered = sorted(observed)
            estimate[node_id] = {"seconds": ordered[len(ordered) // 2], "samples": len(observed)}
        elif default is not None and observed:
            estimate[node_id] = {"seconds": default, "samples": len(observed),
                                 "quality": "INSUFFICIENT"}
        else:
            estimate[node_id] = {"seconds": None, "samples": len(observed),
                                 "quality": "INSUFFICIENT"}
    ranking = None
    good = {k: v["seconds"] for k, v in estimate.items() if v["seconds"] is not None
            and v.get("quality") != "INSUFFICIENT"}
    if len(good) >= 2:
        ranking = sorted(good, key=good.get)
    return {"schema": SCHEMA + ".estimates", "estimates": estimate, "ranking": ranking,
            "min_samples": min_samples, "default_used": default}


# ---- fixtures ----------------------------------------------------------
def chain() -> list[Node]:
    return [Node("A", 4), Node("B", 6, deps=("A",)), Node("C", 5, deps=("B",))]


def diamond() -> list[Node]:
    return [Node("A", 3), Node("B", 5, deps=("A",)), Node("C", 4, deps=("A",)),
            Node("D", 2, deps=("B", "C"))]


def independent() -> list[Node]:
    return [Node("A", 5), Node("B", 5), Node("C", 5), Node("D", 5)]


def noncritical_head() -> list[Node]:
    """Two long non-critical tasks arrive first; the critical head arrives last."""
    return [Node("B", 6), Node("C", 6), Node("HEAD", 8), Node("TAIL", 8, deps=("HEAD",))]


def same_file_conflict() -> list[Node]:
    return [Node("A", 4, files=("src/kv.py",)), Node("B", 4, files=("src/kv.py",))]


def write_fixtures(out_dir) -> dict:
    from pathlib import Path
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    payload = {}
    for name, factory in (("chain", chain), ("diamond", diamond), ("independent", independent),
                          ("noncritical_head", noncritical_head),
                          ("same_file_conflict", same_file_conflict)):
        nodes = factory()
        bodies = [n.as_dict() for n in nodes]
        (out / ("%s.json" % name)).write_text(json.dumps(bodies, indent=2), encoding="utf-8")
        payload[name] = bodies
    return payload

