# -*- coding: utf-8 -*-
"""Capability / measured-speed / success-rate / budget / critical-path assignment.

Pure functions + a small JSON stats store. Only observed numbers are used;
nothing is invented (unobserved speed/success => neutral prior, flagged).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from personal import core

STATE_NAME = ".agenthub_personal"
MODEL_AGENTS = {"antigravity", "doubao", "opencode", "workbuddy"}
ROLE_CAPS = {
    "antigravity": {"requirements", "implement", "complex_coding", "architect", "review",
                    "repair", "tests", "test_authoring"},
    "doubao": {"tests", "test_authoring", "implement", "repair", "summarize"},
    "local": {"requirements", "verify", "review", "summarize", "analyze", "import_audit"},
    "opencode": {"implement", "tests", "repair"},
    "workbuddy": {"implement", "tests", "review"},
}
# Leader (Gemini Neon) keeps planning/decisions; leaf work is delegated.
LEADER_ONLY_ROLES = {"plan", "architect_decision"}
NEUTRAL_SUCCESS = 0.5
NEUTRAL_SECONDS = 120.0


def stats_path(project) -> Path:
    return Path(project).resolve() / STATE_NAME / "controller" / "agent_stats.json"


def load_stats(project) -> dict:
    try:
        return json.loads(stats_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def record_outcome(project, agent: str, role: str, status: str, seconds: float | None) -> dict:
    """Update per-(agent,role) counters from an observed terminal step."""
    doc = load_stats(project)
    slot = doc.setdefault(f"{agent}:{role}", {"ok": 0, "fail": 0, "seconds": 0.0, "timed": 0})
    if status == "COMPLETED":
        slot["ok"] += 1
    elif status in ("FAILED", "BLOCKED", "CANCELLED"):
        slot["fail"] += 1
    else:  # UNCERTAIN/UNKNOWN count as neither success nor failure
        return doc
    if isinstance(seconds, (int, float)) and seconds >= 0:
        slot["seconds"] += float(seconds)
        slot["timed"] += 1
    p = stats_path(project)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(str(tmp), str(p))
    return doc


def refresh_stats_from_state(project) -> dict:
    """Rebuild stats from state.json metrics (idempotent)."""
    state = core.load_state(Path(project))
    doc: dict = {}
    for s in state.get("steps") or []:
        if s.get("status") not in ("COMPLETED", "FAILED", "BLOCKED", "CANCELLED"):
            continue
        slot = doc.setdefault(f"{s.get('agent')}:{s.get('role')}",
                              {"ok": 0, "fail": 0, "seconds": 0.0, "timed": 0})
        slot["ok" if s["status"] == "COMPLETED" else "fail"] += 1
        d = (s.get("metrics") or {}).get("duration_seconds")
        if isinstance(d, (int, float)):
            slot["seconds"] += d
            slot["timed"] += 1
    p = stats_path(project)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return doc


def critical_path(steps: list[dict]) -> dict[str, int]:
    """Longest downstream chain length (in steps) for each step id."""
    by = {s["step_id"]: s for s in steps}
    children: dict[str, list[str]] = {sid: [] for sid in by}
    for s in steps:
        for d in s.get("depends_on") or []:
            if d in children:
                children[d].append(s["step_id"])
    memo: dict[str, int] = {}

    def depth(sid: str) -> int:
        if sid not in memo:
            memo[sid] = 1 + max((depth(c) for c in children[sid]), default=0)
        return memo[sid]

    return {sid: depth(sid) for sid in by}


def score_agent(agent: str, role: str, stats: dict, *, budget_left: int,
                health: dict[str, dict], critical: bool) -> dict[str, Any]:
    """Higher is better; ineligible agents get eligible=False with a reason."""
    h = health.get(agent) or {}
    if role in LEADER_ONLY_ROLES:
        return {"agent": agent, "eligible": False, "reason": "leader_only"}
    if not h.get("available", False):
        return {"agent": agent, "eligible": False,
                "reason": h.get("real_request_status") or h.get("status") or "UNAVAILABLE"}
    if role not in ROLE_CAPS.get(agent, set()):
        return {"agent": agent, "eligible": False, "reason": "capability_mismatch"}
    if agent in MODEL_AGENTS and budget_left <= 0:
        return {"agent": agent, "eligible": False, "reason": "BUDGET_EXHAUSTED"}
    slot = stats.get(f"{agent}:{role}") or {}
    n = slot.get("ok", 0) + slot.get("fail", 0)
    observed = n > 0
    success = (slot.get("ok", 0) + 1) / (n + 2) if observed else NEUTRAL_SUCCESS  # Laplace
    secs = (slot["seconds"] / slot["timed"]) if slot.get("timed") else NEUTRAL_SECONDS
    speed = 1.0 / (1.0 + secs / 60.0)
    cost = 1.0 if agent == "local" else (0.7 if agent == "doubao" else 0.4)
    # critical-path steps weigh success+speed; off-path steps weigh cost
    w = (0.5, 0.35, 0.15) if critical else (0.35, 0.2, 0.45)
    total = w[0] * success + w[1] * speed + w[2] * cost
    return {"agent": agent, "eligible": True, "score": round(total, 4),
            "success": round(success, 3), "avg_seconds": round(secs, 1),
            "observed_runs": n, "prior_only": not observed, "cost_weight": cost}


def choose_agent(step: dict, stats: dict, *, budget_left: int, health: dict,
                 critical: bool, candidates=None) -> dict:
    role = str(step.get("role") or "implement")
    cands = candidates or ["local", "doubao", "antigravity"]
    scored = [score_agent(a, role, stats, budget_left=budget_left, health=health, critical=critical)
              for a in cands]
    ok = sorted([s for s in scored if s["eligible"]], key=lambda s: -s["score"])
    return {"step_id": step.get("step_id"), "role": role, "critical": critical,
            "chosen": ok[0]["agent"] if ok else None, "ranking": scored}


def assign_plan(project, steps: list[dict], health: dict, *, budget_left: int,
                respect_explicit: bool = True) -> list[dict]:
    """Assign agents; explicit step agents are kept unless unavailable."""
    stats = load_stats(project)
    cp = critical_path(steps)
    longest = max(cp.values(), default=1)
    out = []
    for s in steps:
        crit = cp[s["step_id"]] >= max(2, longest - 1)
        explicit = str(s.get("agent") or "").strip()
        if respect_explicit and explicit and explicit != "auto":
            if (health.get(explicit) or {}).get("available"):
                out.append({"step_id": s["step_id"], "chosen": explicit, "critical": crit,
                            "reason": "explicit"})
                if explicit in MODEL_AGENTS:
                    budget_left -= 1
                continue
        d = choose_agent(s, stats, budget_left=budget_left, health=health, critical=crit)
        if d["chosen"] in MODEL_AGENTS:
            budget_left -= 1
        d["reason"] = "scored"
        out.append(d)
    return out
