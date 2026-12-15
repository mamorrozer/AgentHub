# -*- coding: utf-8 -*-
"""Route-first planning: no Leader step unless the task really needs a DAG.

Classification is explicit and testable:

``local``
    A deterministic operation (format/read/hash/lint/status, or an existing
    test command).  Zero model calls, no Leader, no reviewer.

``single_worker``
    One objective that needs judgement but no parallelism.  Exactly one model
    call; no Leader.  A zero-model Local check may follow.

``parallel_dag``
    Several independent tracks, or an explicit review requirement, or high
    risk.  Leader + parallel modules + Local verification + an independent
    reviewer + a deterministic summary.

``reuse_plan``
    The caller supplied the steps, or a compiled plan with the same
    ``(goal, constraints, inputs)`` fingerprint already exists.  Zero planning
    calls.  A terminal reuse returns the recorded result instead of relaunching.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from l04_collab import paths, routing, state
from l04_collab.budget import billing_class

SCHEMA = "l04.plan/1"

DETERMINISTIC_KINDS = {"format", "formatting", "read", "list", "hash", "lint",
                       "status", "copy", "grep", "test_run", "tests_run",
                       "verify_run", "benchmark_run"}
NON_LOCAL_KINDS = {"fix", "build", "write", "edit", "create", "delete",
                   "refactor", "patch", "implement", "migrate", "review",
                   "test", "tests", "debug", "design", "analyze", "audit",
                   "optimize", "verify"}
HIGH_RISK = {"high", "critical"}

LOCAL = "local"


def _callgraph():
    from l04_collab.vendor.k09_efficiency import bridge  # noqa: WPS433
    return bridge.ops("callgraph")


def fingerprint(workflow: dict) -> str:
    op = _callgraph()
    return op.fingerprint(workflow.get("goal") or "",
                          workflow.get("constraints") or [],
                          workflow.get("inputs") or workflow.get("task", {}).get("inputs") or [])


def workflow_hash(workflow: dict) -> str:
    payload = json.dumps(workflow, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _cost_shape(workflow: dict, project=None):
    """N05 low-cost shape, only when the project/workflow opted in.

    Returning ``None`` is the compatibility contract: a workflow without
    ``cost_mode`` (or a project without ``.agenthub_personal/cost_mode.json``)
    keeps the v0.2.0 classification exactly as it was.
    """
    try:
        from agenthub_cost import policy as cost_policy
        from agenthub_cost import roles as cost_roles
    except Exception:  # noqa: BLE001 - absent package means "not installed"
        return None
    try:
        policy = cost_policy.load(project, workflow=workflow)
    except Exception:  # noqa: BLE001 - an invalid policy must not break planning
        return None
    if not cost_policy.is_active(policy):
        return None
    task = dict(workflow.get("task") or {})
    # An explicit review requirement always wins over the low-cost default.
    if (workflow.get("review") or {}).get("required"):
        task["needs_review"] = True
    shape = cost_roles.plan_shape(task, policy)
    if shape["local_only"]:
        return {"route": "local", "reason_code": "ROUTE_COST_MODE_LOCAL",
                "reasons": shape["reasons"], "model_calls": 0,
                "review_required": False, "cost_mode": True,
                "plan_skipped": True, "role": shape["role"]}
    route = "parallel_dag" if shape["complex"] else "single_worker"
    return {"route": route,
            "reason_code": "ROUTE_COST_MODE_" + str(shape["role"]).upper(),
            "reasons": shape["reasons"], "model_calls": int(shape["model_calls"]),
            "review_required": bool(shape["review_required"]),
            "cost_mode": True, "plan_skipped": bool(shape["plan_skipped"]),
            "role": shape["role"]}


def classify(workflow: dict, project=None) -> dict:
    task = dict(workflow.get("task") or {})
    kind = str(task.get("kind") or "build").lower()
    modules = int(task.get("modules") or 1)
    tracks = int(task.get("independent_tracks") or modules or 1)
    depth = int(task.get("dependency_depth") or 1)
    risk = str(task.get("risk") or "low").lower()
    needs_review = bool(task.get("needs_review") or (workflow.get("review") or {}).get("required"))
    if workflow.get("steps"):
        return {"route": "reuse_plan", "reason_code": "ROUTE_REUSE_PLAN",
                "reasons": ["caller supplied the plan"], "model_calls": 0}
    cost = _cost_shape(workflow, project)
    if cost is not None:
        return cost
    if kind in DETERMINISTIC_KINDS and not task.get("force_model"):
        return {"route": "local", "reason_code": "ROUTE_LOCAL",
                "reasons": ["deterministic operation; no model call"],
                "model_calls": 0}
    complex_reasons = []
    if modules >= 2 and tracks >= 2:
        complex_reasons.append("%d modules across %d independent tracks" % (modules, tracks))
    if depth >= 3:
        complex_reasons.append("dependency depth %d" % depth)
    if needs_review:
        complex_reasons.append("explicit review requirement")
    if risk in HIGH_RISK:
        complex_reasons.append("risk=%s" % risk)
    if complex_reasons:
        return {"route": "parallel_dag", "reason_code": "ROUTE_PARALLEL_DAG",
                "reasons": complex_reasons,
                "model_calls": 1 + max(1, tracks) + 1}
    return {"route": "single_worker", "reason_code": "ROUTE_SINGLE_WORKER",
            "reasons": ["single objective; one worker is enough"], "model_calls": 1}


def _specs(workflow: dict) -> dict:
    return {str(s.get("client")).lower(): s for s in workflow.get("clients") or []}


def _client_for(workflow, verdict):
    selected = verdict.get("selected") or {}
    return str(selected.get("client") or "").lower(), (verdict.get("selected") or {}).get("model")


def _step(step_id, title, role, client, *, depends_on=(), execution_mode=None,
          expected_artifacts=(), actions=None, command=None, checks=None,
          model=None, timeout=120, parallel_group="", review_config=None):
    is_local = str(client).lower() == LOCAL
    expected = [str(p) for p in expected_artifacts]
    owns = list(expected) or ["results/logs/%s.out" % step_id,
                              "results/logs/%s.err" % step_id]
    if is_local:
        owns += ["results/logs/%s.out" % step_id, "results/logs/%s.err" % step_id]
    return {
        "step_id": step_id,
        "title": title,
        "role": role,
        "agent": str(client).lower(),
        "model": model or None,
        "depends_on": list(depends_on),
        "expected_artifacts": expected,
        "owns": owns,
        "execution_mode": execution_mode or ("LOCAL_DETERMINISTIC" if is_local
                                             else "CLI_ARTIFACT_WORKER"),
        "actions": list(actions or []),
        "command": list(command or []),
        "checks": list(checks or []),
        "timeout": timeout,
        "parallel_group": parallel_group,
        "review_config": review_config or {},
        "seq": 0,
    }


def _state_step(plan_step: dict, workflow: dict) -> dict:
    return {
        "step_id": plan_step["step_id"],
        "title": plan_step["title"],
        "agent": plan_step["agent"],
        "role": plan_step["role"],
        "model": plan_step.get("model") or "",
        "depends_on": list(plan_step["depends_on"]),
        "expected_artifacts": list(plan_step["expected_artifacts"]),
        "artifacts": [],
        "status": "PENDING",
        "attempt": 0,
        "run_id": "",
        "reason_code": "",
        "error": "",
        "started_at": "",
        "finished_at": "",
        "execution_mode": plan_step["execution_mode"],
        "l04_ledger": "",
        "l04_plan_step": plan_step["step_id"],
    }


def _verify_command(workflow) -> list:
    verify = workflow.get("verify") or {}
    command = verify.get("command")
    if command:
        return [str(part) for part in command]
    return []


def _compile(workflow: dict, verdict_routes: dict) -> dict:
    route = verdict_routes["route"]
    mode = str(workflow.get("mode") or "balanced").lower()
    specs = _specs(workflow)
    steps = []
    verify = workflow.get("verify") or {}
    review_cfg = workflow.get("review") or {}
    # N05: the cost-mode shape owns the review decision when it opted in;
    # otherwise the v0.2.0 rule (parallel DAG requires a reviewer) is unchanged.
    review_required = bool(verdict_routes.get(
        "review_required", review_cfg.get("required", route == "parallel_dag")))

    if route == "local":
        local_cfg = workflow.get("local") or {}
        steps.append(_step(
            "L04-LOCAL", "确定性本地执行", "deterministic", LOCAL,
            expected_artifacts=local_cfg.get("expected_artifacts") or [],
            command=local_cfg.get("command") or _verify_command(workflow),
            checks=local_cfg.get("checks") or [],
            timeout=int(local_cfg.get("timeout") or 120)))
    elif route == "single_worker":
        impl = verdict_routes["implement"]
        client, model = _client_for(workflow, impl)
        track = (workflow.get("tracks") or [{}])[0]
        steps.append(_step(
            "L04-W1", track.get("title") or "单 Worker 实现", "implement", client,
            expected_artifacts=track.get("artifacts") or [],
            actions=track.get("actions") or [],
            model=model, parallel_group="single"))
        if verify.get("command") or verify.get("checks"):
            steps.append(_step(
                "L04-CHK", "本地验证", "verify", LOCAL,
                depends_on=["L04-W1"],
                expected_artifacts=verify.get("log_artifacts") or [],
                command=verify.get("command") or [],
                checks=verify.get("checks") or [],
                timeout=int(verify.get("timeout") or 120)))
    else:
        lead = verdict_routes["lead"]
        lead_client, lead_model = _client_for(workflow, lead)
        steps.append(_step(
            "L04-LEAD", "Leader 拆分与接口契约", "lead", lead_client,
            expected_artifacts=["inputs/interface_contract.md", "results/plan_summary.json"],
            actions=workflow.get("lead_actions") or [],
            model=lead_model, parallel_group="lead"))
        tracks = workflow.get("tracks") or []
        for index, track in enumerate(tracks, start=1):
            verdict = verdict_routes["tracks"][track["track_id"]]
            client, model = _client_for(workflow, verdict)
            steps.append(_step(
                "L04-T%d" % index, track.get("title") or ("并行任务 %d" % index),
                track.get("role") or "implement", client,
                depends_on=["L04-LEAD"],
                expected_artifacts=track.get("artifacts") or [],
                actions=track.get("actions") or [],
                model=model, parallel_group="tracks",
                timeout=int(track.get("timeout") or 180)))
        track_steps = ["L04-T%d" % i for i in range(1, len(tracks) + 1)]
        steps.append(_step(
            "L04-VERIFY", "真实运行本地测试", "verify", LOCAL,
            depends_on=track_steps,
            expected_artifacts=verify.get("log_artifacts") or [],
            command=verify.get("command") or [],
            checks=verify.get("checks") or [],
            timeout=int(verify.get("timeout") or 180)))
        if review_required:
            review = verdict_routes["review"]
            client, model = _client_for(workflow, review)
            evidence_action = {"op": "review_evidence",
                               "path": "results/review.json",
                               "evidence_path": "results/review_evidence.json",
                               "conclusion": str(review_cfg.get("expect") or "ACCEPTED"),
                               "targets": review_cfg.get("targets") or []}
            evidence_action.update(review_cfg.get("action_overrides") or {})
            review_actions = [evidence_action] + [dict(a) for a in
                                                 review_cfg.get("post_actions") or []]
            steps.append(_step(
                "L04-REVIEW", "独立 Reviewer 审查实际产物", "review", client,
                depends_on=["L04-VERIFY"],
                expected_artifacts=["results/review.json", "results/review_evidence.json"],
                actions=review_actions,
                model=model, parallel_group="review",
                review_config=dict(review_cfg)))
        depends = ["L04-REVIEW"] if review_required else ["L04-VERIFY"]
        steps.append(_step(
            "L04-SUM", "汇总交付", "summarize", LOCAL,
            depends_on=depends,
            expected_artifacts=["results/FINAL_DELIVERY.md"],
            actions=[{"op": "compose_summary"}]))

    for seq, step in enumerate(steps, start=1):
        step["seq"] = seq
    model_calls = sum(1 for s in steps
                      if s["execution_mode"] != "LOCAL_DETERMINISTIC")
    return {
        "schema": SCHEMA,
        "plan_id": "L04-" + fingerprint(workflow)[:12],
        "workflow": workflow.get("name") or "workflow",
        "goal": workflow.get("goal") or "",
        "fingerprint": fingerprint(workflow),
        "workflow_sha": workflow_hash(workflow),
        "route": route,
        "mode": mode,
        "model_calls": model_calls,
        "steps": steps,
        "review": {"required": review_required,
                   "expect": str(review_cfg.get("expect") or "ACCEPTED"),
                   "targets": review_cfg.get("targets") or []},
        "route_reasons": verdict_routes["reasons"],
        "vendors": {name: routing.vendor_of(spec) for name, spec in specs.items()},
        "reused_from": None,
        "created_at": state.now(),
    }


def _alias_variants(name: str) -> set:
    variants = {str(name).lower()}
    try:
        from agenthub_cost import buckets as cost_buckets
        for alias, target in cost_buckets.DEFAULT_ALIASES.items():
            if target == str(name).lower():
                variants.add(alias)
    except Exception:  # noqa: BLE001
        pass
    return variants


def _cost_candidates(workflow, project, role_hint="implement", existing=None):
    """Candidates the cost-mode role policy allows, or ``None`` when inactive."""
    try:
        from agenthub_cost import policy as cost_policy
        from agenthub_cost import roles as cost_roles
    except Exception:  # noqa: BLE001
        return None
    try:
        policy = cost_policy.load(project, workflow=workflow)
    except Exception:  # noqa: BLE001
        return None
    if not cost_policy.is_active(policy):
        return None
    task = dict(workflow.get("task") or {})
    role_name = cost_roles.classify_role(
        task, explicit_codex=bool(task.get("explicit_codex")),
        explicit_client=task.get("explicit_client"))["role"]
    allowed = cost_roles.allowed_clients_for(policy, [role_name])
    expanded = set()
    for name in allowed:
        expanded |= _alias_variants(name)
    if existing:
        expanded &= {str(item).lower() for item in existing}
    return sorted(expanded)


def _route_all(workflow: dict, project: Path, route: str) -> dict:
    """Route every role through K09 *after* authorization; returns verdicts."""
    out = {"route": route, "reasons": []}
    specs = _specs(workflow)
    if route == "local":
        return out
    task_cfg = workflow.get("task") or {}
    if route == "parallel_dag":
        lead = routing.route(project, workflow, role="lead", mode=workflow.get("mode"),
                             task_id="L04-LEAD", task_kind=task_cfg.get("kind"))
        if lead["decision"] != "ALLOW":
            raise PlanBlocked("lead routing blocked: %s" % lead.get("block_reason"))
        out["lead"] = lead

    if route == "single_worker":
        impl = routing.route(project, workflow, role="implement",
                             mode=workflow.get("mode"), task_id="L04-W1",
                             task_kind=task_cfg.get("kind"),
                             candidates=_cost_candidates(workflow, project))
        if impl["decision"] != "ALLOW":
            raise PlanBlocked("implement routing blocked: %s" % impl.get("block_reason"))
        out["implement"] = impl
        return out

    tracks = {}
    vendors = set()
    for track in workflow.get("tracks") or []:
        verdict = routing.route(project, workflow, role=track.get("role") or "implement",
                                mode=workflow.get("mode"),
                                candidates=_cost_candidates(
                                    workflow, project, existing=track.get("candidates")),
                                task_id="L04-" + track["track_id"],
                                task_kind=task_cfg.get("kind"))
        if verdict["decision"] != "ALLOW":
            raise PlanBlocked("track %s routing blocked: %s"
                              % (track["track_id"], verdict.get("block_reason")))
        tracks[track["track_id"]] = verdict
        selected = verdict.get("selected") or {}
        spec = specs.get(str(selected.get("client")).lower()) or {}
        vendors.add(routing.vendor_of(spec))
    out["tracks"] = tracks

    review_cfg = workflow.get("review") or {}
    if review_cfg.get("required", True):
        review = routing.route(project, workflow, role="review",
                               mode=workflow.get("mode"),
                               candidates=review_cfg.get("reviewer_candidates"),
                               task_id="L04-REVIEW", task_kind="review",
                               implementer_vendors=vendors, allow_local=False)
        if review["decision"] != "ALLOW":
            raise PlanBlocked(
                "no independent reviewer: %s (implementer vendors: %s)"
                % (review.get("block_reason"), sorted(vendors)))
        out["review"] = review
    return out


class PlanBlocked(RuntimeError):
    pass


def compile_plan(project, workflow: dict) -> dict:
    project = Path(project).resolve()
    route = classify(workflow, project)
    if route["route"] == "reuse_plan":
        plan = _from_user_steps(project, workflow)
    else:
        verdicts = _route_all(workflow, project, route["route"])
        plan = _compile(workflow, {**route, **verdicts})
    plan["route_reasons"] = route["reasons"]
    path = plan_path(project, plan["fingerprint"])
    state.write_json_atomic(path, plan)
    return plan


def _from_user_steps(project, workflow) -> dict:
    steps = []
    for seq, raw in enumerate(workflow["steps"], start=1):
        step = _step(
            raw["step_id"], raw.get("title") or raw["step_id"],
            raw.get("role") or "implement", raw.get("agent") or LOCAL,
            depends_on=raw.get("depends_on") or [],
            expected_artifacts=raw.get("expected_artifacts") or [],
            actions=raw.get("actions") or [],
            command=raw.get("command") or [],
            checks=raw.get("checks") or [],
            model=raw.get("model"),
            timeout=int(raw.get("timeout") or 120))
        step["seq"] = seq
        steps.append(step)
    return {
        "schema": SCHEMA,
        "plan_id": "L04-" + fingerprint(workflow)[:12],
        "workflow": workflow.get("name") or "workflow",
        "goal": workflow.get("goal") or "",
        "fingerprint": fingerprint(workflow),
        "workflow_sha": workflow_hash(workflow),
        "route": "reuse_plan",
        "mode": str(workflow.get("mode") or "balanced"),
        "model_calls": sum(1 for s in steps if s["execution_mode"] != "LOCAL_DETERMINISTIC"),
        "steps": steps,
        "review": {"required": bool((workflow.get("review") or {}).get("required")),
                   "expect": str((workflow.get("review") or {}).get("expect") or "ACCEPTED"),
                   "targets": (workflow.get("review") or {}).get("targets") or []},
        "route_reasons": ["caller supplied the plan"],
        "vendors": {name: routing.vendor_of(spec) for name, spec in _specs(workflow).items()},
        "reused_from": None,
        "created_at": state.now(),
    }


def plan_path(project, fp: str) -> Path:
    return state.l04_dir(project) / "plans" / ("%s.json" % fp)


def load_plan(project, plan_id: str = None, fingerprint_value: str = None) -> dict:
    project = Path(project).resolve()
    l04 = state.l04_dir(project)
    if fingerprint_value:
        path = plan_path(project, fingerprint_value)
        if path.is_file():
            return state.read_json(path, {})
    if plan_id:
        for path in sorted((l04 / "plans").glob("*.json")):
            doc = state.read_json(path, {})
            if doc.get("plan_id") == plan_id:
                return doc
    doc = state.read_state(project)
    found = (doc.get("config") or {}).get("l04_plan")
    if found:
        return found
    raise FileNotFoundError("compiled plan not found for %s" % project)


def reuse_candidate(project, workflow: dict) -> dict:
    """Return the reusable plan, or an explicit reason there is none."""
    if not (workflow.get("reuse_plan") or {}).get("enabled", False):
        return {"reusable": False, "code": "REUSE_DISABLED"}
    fp = fingerprint(workflow)
    path = plan_path(project, fp)
    if not path.is_file():
        return {"reusable": False, "code": "NO_MATCHING_PLAN"}
    plan = state.read_json(path, {})
    if plan.get("workflow_sha") != workflow_hash(workflow):
        return {"reusable": False, "code": "WORKFLOW_CHANGED",
                "plan_fingerprint": fp}
    return {"reusable": True, "code": "PLAN_MATCH", "plan": plan,
            "fingerprint": fp}


def install(project, plan: dict, *, replace=False, launch_budget=None) -> dict:
    from personal import core  # noqa: WPS433
    project = Path(project).resolve()
    state_path = core.state_path(project)
    if not state_path.is_file():
        core.project_init(project, plan.get("goal") or plan.get("workflow") or "")
    doc = core.load_state(project)
    existing = [s for s in doc.get("steps") or []
                if s.get("status") not in ("COMPLETED", "CANCELLED", "REJECTED")]
    same_shape = [s.get("step_id") for s in doc.get("steps") or []] == [
        s["step_id"] for s in plan["steps"]]
    if existing and not replace and not same_shape:
        raise PlanBlocked("project has active steps; pass replace=True to replan")
    doc["goal"] = plan.get("goal") or doc.get("goal") or ""
    doc["config"]["l04_plan"] = {
        "plan_id": plan["plan_id"], "fingerprint": plan["fingerprint"],
        "workflow_sha": plan["workflow_sha"], "route": plan["route"],
        "mode": plan.get("mode"), "model_calls": plan["model_calls"],
        "path": str(plan_path(project, plan["fingerprint"])),
    }
    doc["config"]["agents"] = sorted({s["agent"] for s in plan["steps"]})
    doc["config"]["parallel"] = int((workflow_parallel(plan)))
    budget_max = int(launch_budget if launch_budget is not None else
                     (doc.get("budget") or {}).get("max") or 8)
    if not same_shape or replace:
        doc["steps"] = [_state_step(s, {}) for s in plan["steps"]]
        doc["budget"] = {"reserved": 0, "used": int((doc.get("budget") or {}).get("used") or 0),
                         "max": budget_max}
        doc["review"] = {"status": ("PENDING" if (plan.get("review") or {}).get("required")
                                    else "NOT_REQUIRED"),
                         "local_conclusion": "",
                         "independent_conclusion": "", "evidence": ""}
    else:
        doc["budget"]["max"] = budget_max
    core.save_state(project, doc)
    core.append_event(project, {"kind": "L04_PLAN_INSTALLED",
                                "plan_id": plan["plan_id"], "route": plan["route"],
                                "steps": [s["step_id"] for s in plan["steps"]],
                                "replace": bool(replace)})
    return {"ok": True, "plan_id": plan["plan_id"], "route": plan["route"],
            "steps": len(plan["steps"]), "model_calls": plan["model_calls"]}


def mutate_plan_step(project, plan: dict, step_id: str, *, actions=None,
                     command=None, checks=None) -> dict:
    """Patch one compiled step (used by explicit repair) and persist it."""
    project = Path(project).resolve()
    changed = False
    for step in plan.get("steps") or []:
        if step["step_id"] != step_id:
            continue
        if actions is not None:
            step["actions"] = list(actions)
            changed = True
        if command is not None:
            step["command"] = [str(c) for c in command]
            changed = True
        if checks is not None:
            step["checks"] = list(checks)
            changed = True
    if not changed:
        raise PlanBlocked("plan step %r not found or nothing to change" % step_id)
    plan["patched_at"] = state.now()
    state.write_json_atomic(plan_path(project, plan["fingerprint"]), plan)
    snapshot = state.l04_dir(project) / "plans" / "current.json"
    doc = state.read_json(snapshot, {})
    if doc.get("plan"):
        doc["plan"] = plan
        state.write_json_atomic(snapshot, doc)
    return plan


def workflow_parallel(plan: dict) -> int:
    groups = {}
    for step in plan["steps"]:
        if step.get("parallel_group"):
            groups[step["parallel_group"]] = groups.get(step["parallel_group"], 0) + 1
    return max(2, max(groups.values()) if groups else 1)
