# -*- coding: utf-8 -*-
"""Plan JSON schema, DAG cycle, path safety, budget, policy checks, and auto-repair."""
from __future__ import annotations

from collections import deque
from copy import deepcopy
from pathlib import Path
from typing import Any

from .baseline import import_routing
from .schema import (
    ALLOWED_AGENTS,
    ALLOWED_APPROVAL_STATUSES,
    ALLOWED_MODES,
    FORBIDDEN_MODEL_PREFIXES,
    LOCAL_ROLE_ARTIFACTS,
    OPUS_MARKER,
    PLAN_SCHEMA,
)


def is_safe_rel_path(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    if "\\" in value or ":" in value or value.startswith("/"):
        return False
    parts = Path(value).parts
    if not parts or any(part in {"..", "", "."} for part in parts):
        return False
    return True


def _normalize_rel_path(value: Any, fallback: str) -> str:
    if not isinstance(value, str) or not value.strip():
        return fallback
    cleaned = value.strip().replace("\\", "/").lstrip("/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    parts = [p for p in cleaned.split("/") if p and p not in {".", ".."}]
    if not parts or ":" in cleaned:
        return fallback
    candidate = "/".join(parts)
    return candidate if is_safe_rel_path(candidate) else fallback


def _is_forbidden_model(model: str, *, allow_opus: bool = False) -> tuple[bool, str]:
    lower = str(model or "").strip().lower()
    if not lower or lower == "unknown":
        return False, ""
    for prefix in FORBIDDEN_MODEL_PREFIXES:
        if lower.startswith(prefix) or prefix in lower:
            return True, f"forbidden model family ({prefix}): {model}"
    if not allow_opus and OPUS_MARKER in lower:
        return True, f"Opus model requires explicit opt-in: {model}"
    return False, ""


def detect_cycle(tasks: list[dict[str, Any]]) -> list[str]:
    """Return exact cycle path if a dependency cycle exists, else empty list."""
    by_id = {str(t.get("step_id")): t for t in tasks if t.get("step_id")}
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    parent: dict[str, str] = {}

    def dfs(node: str) -> list[str]:
        state[node] = 1
        for dep in by_id.get(node, {}).get("depends_on") or []:
            if dep not in by_id:
                continue
            if state.get(dep, 0) == 1:
                cycle = [dep, node]
                cur = node
                while cur != dep and cur in parent:
                    cur = parent[cur]
                    cycle.append(cur)
                return list(reversed(cycle))
            if state.get(dep, 0) == 0:
                parent[dep] = node
                found = dfs(dep)
                if found:
                    return found
        state[node] = 2
        return []

    for sid in by_id:
        if state.get(sid, 0) == 0:
            found = dfs(sid)
            if found:
                return found
    return []


def compute_topology(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute topological layers, parallel groups, strong deps, review gates, critical path."""
    by_id = {str(t["step_id"]): t for t in tasks if t.get("step_id")}
    if not by_id or detect_cycle(tasks):
        return {
            "layers": [],
            "parallel_groups": [],
            "strong_dependencies": [],
            "review_steps": [],
            "critical_path": [],
        }

    indeg: dict[str, int] = {sid: 0 for sid in by_id}
    dependents: dict[str, list[str]] = {sid: [] for sid in by_id}
    strong_deps: list[dict[str, str]] = []
    for sid, task in by_id.items():
        for dep in task.get("depends_on") or []:
            if dep in by_id:
                indeg[sid] += 1
                dependents[dep].append(sid)
                strong_deps.append({"from": dep, "to": sid})

    layers: list[list[str]] = []
    q = deque(sorted(sid for sid, d in indeg.items() if d == 0))
    while q:
        layer = list(q)
        q.clear()
        layers.append(layer)
        next_ready: list[str] = []
        for sid in layer:
            for child in dependents[sid]:
                indeg[child] -= 1
                if indeg[child] == 0:
                    next_ready.append(child)
        for sid in sorted(next_ready):
            q.append(sid)

    # Longest path for critical_path
    dist: dict[str, int] = {sid: 1 for sid in by_id}
    prev: dict[str, str | None] = {sid: None for sid in by_id}
    for layer in layers:
        for sid in layer:
            for child in dependents[sid]:
                if dist[sid] + 1 > dist[child]:
                    dist[child] = dist[sid] + 1
                    prev[child] = sid
    end_node = max(by_id.keys(), key=lambda s: (dist[s], s))
    critical: list[str] = []
    cur: str | None = end_node
    while cur is not None:
        critical.append(cur)
        cur = prev[cur]
    critical.reverse()

    parallel_groups = [layer for layer in layers if len(layer) >= 2]
    review_steps = [
        t["step_id"]
        for t in tasks
        if t.get("is_review_gate") or str(t.get("role") or "").lower() == "review"
    ]
    return {
        "layers": layers,
        "parallel_groups": parallel_groups,
        "strong_dependencies": strong_deps,
        "review_steps": review_steps,
        "critical_path": critical,
    }


def _ancestors_map(tasks: list[dict[str, Any]]) -> dict[str, set[str]]:
    by_id = {t["step_id"]: t for t in tasks if t.get("step_id")}
    memo: dict[str, set[str]] = {}

    def get_anc(sid: str, seen: set[str]) -> set[str]:
        if sid in memo:
            return memo[sid]
        res: set[str] = set()
        for dep in by_id.get(sid, {}).get("depends_on") or []:
            if dep in by_id and dep not in seen:
                res.add(dep)
                res.update(get_anc(dep, seen | {dep}))
        memo[sid] = res
        return res

    for sid in by_id:
        get_anc(sid, {sid})
    return memo


def validate_plan(
    plan: dict[str, Any],
    *,
    project_dir: str | Path | None = None,
    budget_cap: int | None = None,
    allow_opus: bool = False,
) -> dict[str, Any]:
    """Validate plan JSON schema, DAG acyclicity, paths, collisions, budget, and policy."""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(plan, dict):
        return {"valid": False, "errors": ["plan must be a JSON object"], "warnings": [], "topology": {}}

    if plan.get("schema") != PLAN_SCHEMA:
        errors.append(f"invalid schema: expected {PLAN_SCHEMA}, got {plan.get('schema')!r}")
    for field in ("plan_id", "created_at", "project_dir", "goal"):
        if not isinstance(plan.get(field), str) or not str(plan.get(field)).strip():
            errors.append(f"missing or empty top-level field: {field}")
    if plan.get("mode") not in ALLOWED_MODES:
        errors.append(f"invalid mode: {plan.get('mode')!r}")
    if plan.get("approval_status") not in ALLOWED_APPROVAL_STATUSES:
        errors.append(f"invalid approval_status: {plan.get('approval_status')!r}")

    policy = plan.get("execution_policy")
    if not isinstance(policy, dict):
        errors.append("execution_policy must be an object")
        policy = {}
    else:
        mp = policy.get("max_parallel")
        if not isinstance(mp, int) or not (1 <= mp <= 4):
            errors.append(f"execution_policy.max_parallel must be int in 1..4, got {mp!r}")
        tb = policy.get("total_launch_budget")
        if not isinstance(tb, int) or tb < 1:
            errors.append(f"execution_policy.total_launch_budget must be int >= 1, got {tb!r}")
        elif budget_cap is not None and tb > budget_cap:
            errors.append(f"total_launch_budget ({tb}) exceeds budget_cap ({budget_cap})")
        dt = policy.get("default_timeout_seconds")
        if not isinstance(dt, int) or dt < 5:
            errors.append(f"execution_policy.default_timeout_seconds must be int >= 5, got {dt!r}")
        if policy.get("paid_overage_enabled") is not False:
            errors.append("execution_policy.paid_overage_enabled must be False")

    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        errors.append("tasks must be a non-empty list")
        return {"valid": False, "errors": errors, "warnings": warnings, "topology": {}}

    seen_ids: set[str] = set()
    total_task_launches = 0
    proj_root = Path(project_dir).resolve() if project_dir else None

    for idx, task in enumerate(tasks):
        if not isinstance(task, dict):
            errors.append(f"tasks[{idx}] must be an object")
            continue
        sid = str(task.get("step_id") or "").strip()
        if not sid:
            errors.append(f"tasks[{idx}] missing step_id")
            continue
        if sid in seen_ids:
            errors.append(f"duplicate step_id: {sid}")
        seen_ids.add(sid)

        for req_str in ("title", "role", "task_type", "prompt"):
            if not isinstance(task.get(req_str), str) or not task[req_str].strip():
                errors.append(f"{sid}: missing or empty {req_str}")
        if isinstance(task.get("prompt"), str) and ("\n" in task["prompt"] or "\r" in task["prompt"]):
            warnings.append(f"{sid}: prompt contains newlines (will be collapsed for agy CLI)")

        agent = task.get("agent")
        if agent not in ALLOWED_AGENTS:
            errors.append(f"{sid}: invalid agent {agent!r}")

        model = str(task.get("model") or "")
        bad_model, reason = _is_forbidden_model(model, allow_opus=allow_opus)
        if bad_model:
            errors.append(f"{sid}: {reason}")

        deps = task.get("depends_on")
        if not isinstance(deps, list) or any(not isinstance(d, str) for d in deps):
            errors.append(f"{sid}: depends_on must be a list of strings")

        inputs = task.get("inputs")
        if not isinstance(inputs, list):
            errors.append(f"{sid}: inputs must be a list")
        else:
            for inp in inputs:
                if not is_safe_rel_path(inp):
                    errors.append(f"{sid}: unsafe input path {inp!r}")

        arts = task.get("expected_artifacts")
        if not isinstance(arts, list) or not arts:
            errors.append(f"{sid}: expected_artifacts must be a non-empty list")
        else:
            for art in arts:
                if not is_safe_rel_path(art):
                    errors.append(f"{sid}: unsafe expected_artifact path {art!r}")
                elif proj_root is not None:
                    try:
                        (proj_root / art).resolve().relative_to(proj_root)
                    except (OSError, ValueError):
                        errors.append(f"{sid}: artifact path escapes project_dir: {art!r}")

        if agent == "local":
            role = str(task.get("role") or "").strip()
            allowed_local = LOCAL_ROLE_ARTIFACTS.get(role)
            if allowed_local is None:
                errors.append(f"{sid}: local agent does not support role {role!r}")
            elif isinstance(arts, list) and set(arts) != set(allowed_local):
                errors.append(
                    f"{sid}: local role {role!r} must declare artifacts {allowed_local}, got {arts}"
                )

        acc = task.get("acceptance_criteria")
        if not isinstance(acc, list) or not acc:
            errors.append(f"{sid}: acceptance_criteria must be a non-empty list")

        bgt = task.get("budget")
        if not isinstance(bgt, dict) or not isinstance(bgt.get("max_launches"), int) or bgt["max_launches"] < 1:
            errors.append(f"{sid}: budget.max_launches must be int >= 1")
        else:
            total_task_launches += bgt["max_launches"]

        to = task.get("timeout_seconds")
        if not isinstance(to, int) or to < 5:
            errors.append(f"{sid}: timeout_seconds must be int >= 5")

    if isinstance(policy, dict) and isinstance(policy.get("total_launch_budget"), int):
        if total_task_launches > policy["total_launch_budget"]:
            errors.append(
                f"sum of task max_launches ({total_task_launches}) exceeds total_launch_budget ({policy['total_launch_budget']})"
            )

    # Dependency & cycle checks
    for task in tasks:
        if not isinstance(task, dict) or not task.get("step_id"):
            continue
        sid = task["step_id"]
        for dep in task.get("depends_on") or []:
            if dep == sid:
                errors.append(f"{sid}: self dependency")
            elif dep not in seen_ids:
                errors.append(f"{sid}: unknown dependency {dep!r}")

    cycle = detect_cycle(tasks)
    if cycle:
        errors.append(f"dependency cycle detected: {' -> '.join(cycle)}")
        topology = {"layers": [], "parallel_groups": [], "strong_dependencies": [], "review_steps": [], "critical_path": []}
    else:
        topology = compute_topology(tasks)
        # Parallel artifact collision check (concurrent tasks writing same artifact)
        ancestors = _ancestors_map(tasks)
        valid_tasks = [t for t in tasks if isinstance(t, dict) and t.get("step_id")]
        for i in range(len(valid_tasks)):
            for j in range(i + 1, len(valid_tasks)):
                a, b = valid_tasks[i], valid_tasks[j]
                sa, sb = a["step_id"], b["step_id"]
                if sb in ancestors.get(sa, set()) or sa in ancestors.get(sb, set()):
                    continue
                overlap = set(a.get("expected_artifacts") or []) & set(b.get("expected_artifacts") or [])
                if overlap:
                    errors.append(
                        f"parallel artifact write collision between {sa} and {sb}: {sorted(overlap)}"
                    )

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "topology": topology,
    }


def repair_plan(
    plan: dict[str, Any],
    *,
    project_dir: str | Path | None = None,
    budget_cap: int | None = None,
    allow_opus: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Deterministically repair invalid fields, paths, cycles, collisions, models, and budgets."""
    fixed = deepcopy(plan) if isinstance(plan, dict) else {}
    repairs: list[str] = []
    routing_mod = import_routing()

    if fixed.get("schema") != PLAN_SCHEMA:
        fixed["schema"] = PLAN_SCHEMA
        repairs.append("set schema to " + PLAN_SCHEMA)
    if fixed.get("mode") not in ALLOWED_MODES:
        fixed["mode"] = "review_first"
        repairs.append("defaulted mode to review_first")
    if fixed.get("approval_status") not in ALLOWED_APPROVAL_STATUSES:
        fixed["approval_status"] = "AUTO_APPROVED" if fixed["mode"] == "auto_execute" else "PENDING_APPROVAL"
        repairs.append("normalized approval_status")
    if project_dir and not fixed.get("project_dir"):
        fixed["project_dir"] = str(Path(project_dir).resolve())

    policy = fixed.get("execution_policy")
    if not isinstance(policy, dict):
        policy = {}
        fixed["execution_policy"] = policy
    if not isinstance(policy.get("max_parallel"), int) or not (1 <= policy["max_parallel"] <= 4):
        policy["max_parallel"] = max(1, min(4, int(policy.get("max_parallel") or 2)))
        repairs.append("clamped max_parallel to 1..4")
    if not isinstance(policy.get("default_timeout_seconds"), int) or policy["default_timeout_seconds"] < 5:
        policy["default_timeout_seconds"] = 180
        repairs.append("set default_timeout_seconds=180")
    if policy.get("paid_overage_enabled") is not False:
        policy["paid_overage_enabled"] = False
        repairs.append("enforced paid_overage_enabled=False")

    tasks = fixed.get("tasks")
    if not isinstance(tasks, list):
        tasks = []
        fixed["tasks"] = tasks

    seen_ids: set[str] = set()
    cleaned_tasks: list[dict[str, Any]] = []
    for idx, raw_task in enumerate(tasks):
        if not isinstance(raw_task, dict):
            continue
        t = dict(raw_task)
        sid = str(t.get("step_id") or f"STEP-{idx + 1:02d}").strip()
        if sid in seen_ids:
            sid = f"{sid}-{idx + 1}"
            repairs.append(f"renamed duplicate step_id to {sid}")
        seen_ids.add(sid)
        t["step_id"] = sid
        t["title"] = str(t.get("title") or sid).strip()
        t["role"] = str(t.get("role") or "implement").strip()
        t["task_type"] = str(t.get("task_type") or "simple_implementation").strip()
        t["prompt"] = " ".join(str(t.get("prompt") or t["title"]).split())

        agent = str(t.get("agent") or "antigravity").strip()
        if agent not in ALLOWED_AGENTS:
            agent = "antigravity"
            repairs.append(f"{sid}: replaced invalid agent with antigravity")
        t["agent"] = agent

        # Align local roles & artifacts
        if agent == "local":
            if t["role"] not in LOCAL_ROLE_ARTIFACTS:
                t["agent"] = "antigravity"
                agent = "antigravity"
                repairs.append(f"{sid}: switched unsupported local role {t['role']} to antigravity")
            else:
                expected_local = list(LOCAL_ROLE_ARTIFACTS[t["role"]])
                if list(t.get("expected_artifacts") or []) != expected_local:
                    t["expected_artifacts"] = expected_local
                    repairs.append(f"{sid}: aligned local artifacts to {expected_local}")

        # Policy check on model
        model = str(t.get("model") or "").strip()
        bad_model, _ = _is_forbidden_model(model, allow_opus=allow_opus)
        if bad_model or (agent == "antigravity" and not model):
            rec = routing_mod.recommend(
                {"step_id": sid, "title": t["title"], "role": t["role"], "task_type": t["task_type"]},
                str(fixed.get("goal") or ""),
            )
            t["model"] = rec["model"] if rec["model"] != "UNKNOWN" else "gemini-4-hydrogen-medium"
            t["routing_profile"] = rec.get("routing_profile") or t.get("routing_profile") or "fast_implementation"
            repairs.append(f"{sid}: routed model to {t['model']}")
        else:
            t["model"] = model
            t.setdefault("routing_profile", "")

        # Safe paths
        raw_inputs = t.get("inputs") if isinstance(t.get("inputs"), list) else []
        t["inputs"] = [_normalize_rel_path(p, "inputs/contract.md") for p in raw_inputs]
        raw_arts = t.get("expected_artifacts") if isinstance(t.get("expected_artifacts"), list) else []
        safe_arts = [_normalize_rel_path(p, f"results/{sid.lower()}.json") for p in raw_arts]
        if not safe_arts:
            safe_arts = [f"results/{sid.lower()}.json"]
        if safe_arts != raw_arts:
            repairs.append(f"{sid}: normalized expected_artifacts to safe relative POSIX paths")
        t["expected_artifacts"] = list(dict.fromkeys(safe_arts))

        if not isinstance(t.get("acceptance_criteria"), list) or not t["acceptance_criteria"]:
            t["acceptance_criteria"] = [f"{sid} 产物真实存在且非空"]
        if not isinstance(t.get("budget"), dict):
            t["budget"] = {"unit": "launches", "max_launches": 1, "cost_tier": "economy"}
        else:
            t["budget"].setdefault("unit", "launches")
            t["budget"]["max_launches"] = max(1, int(t["budget"].get("max_launches") or 1))
            t["budget"].setdefault("cost_tier", "economy")
        if not isinstance(t.get("timeout_seconds"), int) or t["timeout_seconds"] < 5:
            t["timeout_seconds"] = policy["default_timeout_seconds"]
        t["depends_on"] = [str(d) for d in (t.get("depends_on") or []) if isinstance(d, str)]
        t.setdefault("parallel_group", "G0")
        t["is_review_gate"] = bool(t.get("is_review_gate") or t["role"] == "review")
        cleaned_tasks.append(t)

    fixed["tasks"] = cleaned_tasks
    known = {t["step_id"] for t in cleaned_tasks}
    for t in cleaned_tasks:
        orig_deps = list(t["depends_on"])
        t["depends_on"] = [d for d in dict.fromkeys(orig_deps) if d in known and d != t["step_id"]]
        if t["depends_on"] != orig_deps:
            repairs.append(f"{t['step_id']}: removed self/unknown dependencies")

    # Break cycles if any remain
    while True:
        cycle = detect_cycle(cleaned_tasks)
        if not cycle:
            break
        # Break edge cycle[-2] -> cycle[-1] (or cycle[0] -> cycle[1])
        target_id = cycle[-1]
        dep_id = cycle[-2]
        for t in cleaned_tasks:
            if t["step_id"] == target_id and dep_id in t["depends_on"]:
                t["depends_on"].remove(dep_id)
                repairs.append(f"broke dependency cycle by removing {dep_id} -> {target_id}")
                break

    # Resolve parallel artifact collisions by adding dependency
    ancestors = _ancestors_map(cleaned_tasks)
    for i in range(len(cleaned_tasks)):
        for j in range(i + 1, len(cleaned_tasks)):
            a, b = cleaned_tasks[i], cleaned_tasks[j]
            sa, sb = a["step_id"], b["step_id"]
            if sb in ancestors.get(sa, set()) or sa in ancestors.get(sb, set()):
                continue
            overlap = set(a["expected_artifacts"]) & set(b["expected_artifacts"])
            if overlap:
                if sa not in b["depends_on"]:
                    b["depends_on"].append(sa)
                    repairs.append(f"serialized {sb} after {sa} due to shared artifact {sorted(overlap)}")
                    ancestors = _ancestors_map(cleaned_tasks)

    total_launches = sum(t["budget"]["max_launches"] for t in cleaned_tasks)
    desired_budget = max(total_launches, int(policy.get("total_launch_budget") or total_launches))
    if budget_cap is not None:
        desired_budget = min(desired_budget, int(budget_cap))
    policy["total_launch_budget"] = max(1, desired_budget)

    fixed["topology"] = compute_topology(cleaned_tasks)
    validation = validate_plan(
        fixed, project_dir=project_dir, budget_cap=budget_cap, allow_opus=allow_opus
    )
    validation["repairs_applied"] = repairs
    return fixed, validation
