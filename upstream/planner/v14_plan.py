# -*- coding: utf-8 -*-
"""Bridge exposing TASK40 agenthub_planner to AgentHub V1.4 personal.v14.planner.

V1.4 起这里**先调用真实 AI Planner**（``generate_plan(..., planner_mode="ai")``，
经原生 agy.exe 出计划），只有 AI 不可用/超时/返回非法计划时才回落到启发式规划器，
并在返回值里把 ``source`` 明确标成 ``HEURISTIC_FALLBACK`` 与原因。

桥接层不丢规划契约：预算、单步超时、输入、验收条件、依赖、产物路径全部原样带到
V1.4 task spec；计划先过 TASK40 自己的 ``validate_plan`` / ``repair_plan``，
再交给 ``personal.v14.planner`` 的统一校验，两层都不过就不下发。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

_PLANNER_ROOT = Path(__file__).resolve().parent
if str(_PLANNER_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLANNER_ROOT))

from agenthub_planner.ai_planner import _build_adaptive_heuristic_plan, generate_plan  # noqa: E402
from agenthub_planner.analyzer import analyze_requirements, match_workflow  # noqa: E402
from agenthub_planner.scanner import scan_project  # noqa: E402
from agenthub_planner.validator import repair_plan, validate_plan  # noqa: E402

_VALID_V14_ROLES = {
    "requirements", "implement", "tests", "verify", "review", "summarize",
    "repair", "asset_verify", "complex_coding", "test_authoring",
    "analyze", "import_audit",
}


def _normalize_role(role: str) -> str:
    r = str(role or "implement").strip()
    if r in _VALID_V14_ROLES:
        return r
    mapping = {
        "planning": "requirements",
        "plan": "requirements",
        "test": "tests",
        "testing": "tests",
        "audit": "analyze",
        "docs": "summarize",
        "architect": "requirements",
    }
    return mapping.get(r, "implement")


def _safe_rel(value: str) -> str:
    clean = str(value or "").replace("\\", "/").lstrip("/")
    parts = [p for p in clean.split("/") if p and p != ".."]
    return "/".join(parts) or "results/output.txt"


def _task_to_step(t: dict[str, Any], mode: str, goal: str) -> dict[str, Any]:
    role = _normalize_role(t.get("role", "implement"))
    agent = str(t.get("agent") or "local").strip()
    model = str(t.get("model") or "").strip()
    if mode == "fast":
        if agent == "antigravity":
            agent = "doubao"
            model = ""
        if model and ("neon" in model or "claude" in model or "opus" in model):
            model = ""
    elif mode == "balanced" and "opus" in model:
        model = "gemini-4-neon-high"

    artifacts = [_safe_rel(a) for a in (t.get("expected_artifacts") or []) if str(a).strip()]
    if not artifacts:
        artifacts = ["results/%s_output.json" % str(t.get("step_id") or "step").lower()]

    step: dict[str, Any] = {
        "step_id": str(t.get("step_id")),
        "title": str(t.get("title") or t.get("step_id")),
        "role": role,
        "agent": agent,
        "task_type": str(t.get("task_type") or "simple_implementation"),
        "expected_artifacts": artifacts,
        "depends_on": list(t.get("depends_on") or []),
        "prompt": str(t.get("prompt") or goal),
        # 规划契约：这些字段必须原样进入 state，调度层才知道预算/超时/验收。
        "inputs": [str(i) for i in (t.get("inputs") or []) if str(i).strip()],
        "acceptance_criteria": [str(a) for a in (t.get("acceptance_criteria") or []) if str(a).strip()],
        "budget": dict(t.get("budget") or {}),
    }
    timeout = t.get("timeout_seconds")
    if isinstance(timeout, (int, float)) and int(timeout) > 0:
        step["timeout_seconds"] = int(timeout)
    if model:
        step["model"] = model
    if t.get("routing_profile"):
        step["routing_profile"] = t["routing_profile"]
    return step


def _heuristic_steps(goal: str, project: Path, mode: str, constraints: list[str]) -> dict[str, Any]:
    index = scan_project(project)
    analysis = analyze_requirements(goal, project_index=index)
    if constraints:
        analysis["constraints"] = list(dict.fromkeys(constraints + list(analysis.get("constraints") or [])))
    matched = match_workflow(goal, project_index=index, analysis=analysis)
    raw_tasks, delta = _build_adaptive_heuristic_plan(
        project_dir=project,
        goal=goal,
        index=index,
        analysis=analysis,
        matched=matched,
        prefer_executable_agents=(mode != "fast"),
    )
    steps = [_task_to_step(t, mode, goal) for t in raw_tasks]
    notes = [
        "HEURISTIC_FALLBACK：未使用 AI Planner，按扫描结果 + 工作流模板启发式生成",
        "启发式匹配模板：%s（score=%s）" % ((matched or {}).get("template_id"), (matched or {}).get("score")),
    ]
    return {"steps": steps, "notes": notes, "analysis": analysis, "matched": matched}


def plan(goal: str, context: dict[str, Any]) -> dict[str, Any]:
    proj_raw = str(context.get("project") or "").strip()
    mode = str(context.get("mode") or "balanced").strip().lower()
    constraints = list(context.get("constraints") or [])
    required = [str(a).replace("\\", "/") for a in (context.get("required_artifacts") or []) if str(a).strip()]

    if not proj_raw or not Path(proj_raw).is_dir():
        return {"steps": [], "source": "LOCAL_PLANNER",
                "notes": ["没有可扫描的工程目录，交由 V1.4 本地确定性规划器"]}

    proj_dir = Path(proj_raw).resolve()
    limits = context.get("limits") or {}
    budget_cap = limits.get("budget")
    max_parallel = limits.get("max_parallel")
    timeout = int(limits.get("timeout_seconds") or 150)
    planner_timeout = max(90, min(240, timeout * 2))

    plan_doc: dict[str, Any] | None = None
    telemetry: dict[str, Any] = {}
    fallback_reason = ""
    ai_enabled = os.environ.get("AGENTHUB_PLANNER_AI", "on").strip().lower() not in {"off", "0", "false", "heuristic"}
    try:
        if not ai_enabled:
            raise RuntimeError("AI planner disabled by AGENTHUB_PLANNER_AI=off")
        plan_doc = generate_plan(
            proj_dir,
            goal,
            mode="review_first",
            planner_mode="ai",  # 真实 AI Planner；失败才回落到启发式
            budget_cap=int(budget_cap) if budget_cap else None,
            max_parallel=int(max_parallel) if max_parallel else None,
            prefer_executable_agents=(mode != "fast"),
            timeout_seconds=planner_timeout,
        )
        telemetry = dict(plan_doc.get("telemetry") or plan_doc.get("planner_telemetry") or {})
    except Exception as exc:  # noqa: BLE001 - 上游异常一律回退
        fallback_reason = "%s: %s" % (type(exc).__name__, exc)

    ai_ok = bool(plan_doc and plan_doc.get("tasks") and telemetry.get("backend") == "antigravity-cli"
                 and str(telemetry.get("status")) == "RESULT_READY")
    if ai_ok:
        raw_tasks = list(plan_doc["tasks"])
        for t in raw_tasks:
            if isinstance(t, dict) and t.get("agent") == "doubao" and mode != "fast":
                t["agent"] = "antigravity"
                t["model"] = t.get("model") or "gemini-4-hydrogen-medium"
                t["routing_profile"] = t.get("routing_profile") or "fast_implementation"
        policy = plan_doc.get("execution_policy") or {}
        steps = [_task_to_step(t, mode, goal) for t in raw_tasks]
        source = "AI_PLANNER"
        notes = [
            "AI_PLANNER：真实 agy 规划会话，requested=%s reported=%s，%.1fs" % (
                telemetry.get("requested_model"), telemetry.get("reported_model"),
                float(telemetry.get("duration_seconds") or 0)),
            "AI 计划策略：max_parallel=%s total_launch_budget=%s" % (
                policy.get("max_parallel"), policy.get("total_launch_budget")),
        ]
        analysis = plan_doc.get("analysis") or {}
        matched = plan_doc.get("matched_workflow") or {}
    else:
        result = _heuristic_steps(goal, proj_dir, mode, constraints)
        steps = result["steps"]
        source = "HEURISTIC_FALLBACK"
        fallback_reason = fallback_reason or str(
            (plan_doc or {}).get("telemetry", {}).get("error")
            or telemetry.get("status") or "AI planner returned no usable tasks")
        notes = list(result["notes"]) + ["回退原因：%s" % fallback_reason[:200]]
        analysis = result["analysis"]
        matched = result["matched"]
        policy = {}

    # 目标里点名了产物路径时，保证至少有一个步骤对它负责（不推翻 AI 计划的其他步骤）。
    if required:
        covered = {a for s in steps for a in (s.get("expected_artifacts") or [])}
        missing = [r for r in required if r not in covered]
        if missing:
            target = next((s for s in steps if s.get("role") in {"implement", "complex_coding"}), None)
            if target is not None:
                target["expected_artifacts"] = missing + list(target["expected_artifacts"])
                notes.append("按目标指定产物补充契约：%s" % ", ".join(missing))

    # 统一校验：TASK40 自己的校验 + 修复，不合法就整体回退启发式。
    validation = {"valid": False, "reason": "not_run"}
    try:
        probe_plan = {"tasks": [dict(s, expected_artifacts=list(s.get("expected_artifacts") or []),
                                    prompt=s.get("prompt") or goal,
                                    depends_on=list(s.get("depends_on") or []),
                                    agent=s.get("agent"), role=s.get("role"))
                               for s in steps],
                      "project_dir": str(proj_dir), "goal": goal,
                      "execution_policy": policy}
        validation = validate_plan(probe_plan, project_dir=proj_dir)
        if not validation.get("valid"):
            probe_plan, validation = repair_plan(probe_plan, project_dir=proj_dir)
            if validation.get("valid"):
                by_id = {s["step_id"]: s for s in steps}
                for t in probe_plan.get("tasks") or []:
                    if t.get("step_id") in by_id:
                        by_id[t["step_id"]]["expected_artifacts"] = list(t.get("expected_artifacts") or [])
    except Exception as exc:  # noqa: BLE001
        validation = {"valid": False, "reason": "%s: %s" % (type(exc).__name__, exc)}
    if not validation.get("valid") and source == "AI_PLANNER":
        result = _heuristic_steps(goal, proj_dir, mode, constraints)
        steps = result["steps"]
        source = "HEURISTIC_FALLBACK"
        notes = list(result["notes"]) + [
            "AI 计划未通过统一校验（%s），已回退启发式" % "; ".join((validation.get("errors") or [])[:3])]
        analysis = result["analysis"]
        matched = result["matched"]

    return {
        "steps": steps,
        "source": source,
        "notes": notes,
        "telemetry": telemetry,
        "validation": validation,
        "analysis": analysis,
        "matched": matched,
        "policy": policy,
    }
