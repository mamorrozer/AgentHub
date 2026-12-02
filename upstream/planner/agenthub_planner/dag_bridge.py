# -*- coding: utf-8 -*-
"""Bridge between Planner JSON plans and existing AgentHub personal.core DAG execution."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .baseline import import_core
from .validator import repair_plan, validate_plan


def plan_to_agenthub_specs(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert planner tasks into exact personal.core.build_steps specs."""
    specs: list[dict[str, Any]] = []
    for task in plan.get("tasks") or []:
        prompt = task["prompt"]
        if (
            task.get("agent") == "antigravity"
            and task.get("role") in {"repair", "implement", "complex_coding"}
            and "覆盖预期产物" not in prompt
        ):
            prompt = prompt.rstrip() + " 请使用内置文件工具（write_to_file/replace_file_content，不要调用 MCP 工具）直接修改并覆盖预期产物文件，不要只输出文本说明。"
        spec: dict[str, Any] = {
            "step_id": task["step_id"],
            "title": task["title"],
            "agent": task["agent"],
            "role": task["role"],
            "task_type": task.get("task_type"),
            "model": task.get("model") or None,
            "routing_profile": task.get("routing_profile") or None,
            "prompt": prompt,
            "depends_on": list(task.get("depends_on") or []),
            "expected_artifacts": list(task["expected_artifacts"]),
        }
        specs.append(spec)
    return specs


def save_plan_artifact(project_dir: str | Path, plan: dict[str, Any]) -> Path:
    root = Path(project_dir).resolve()
    (root / ".agenthub_personal").mkdir(parents=True, exist_ok=True)
    (root / "inputs").mkdir(parents=True, exist_ok=True)
    plan_path = root / ".agenthub_personal" / "planner_plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if plan.get("project_index_summary"):
        idx_path = root / "inputs" / "project_index.json"
        idx_path.write_text(
            json.dumps(plan["project_index_summary"], ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return plan_path


def _write_planner_contract(project: Path, plan: dict[str, Any]) -> None:
    analysis = plan.get("analysis") or {}
    lines = [
        "# 项目接口契约（由智能规划器生成）",
        "",
        "## 项目目标",
        "",
        plan.get("goal", ""),
        "",
        "## 约束条件",
        "",
    ]
    for c in analysis.get("constraints") or []:
        lines.append(f"- {c}")
    lines += ["", "## 验收标准", ""]
    for a in analysis.get("acceptance_criteria") or []:
        lines.append(f"- {a}")
    lines += [
        "",
        "## 共享索引",
        "",
        "- 工程结构与已有符号摘要见 `inputs/project_index.json`。",
        "- 模型产物必须写入各自声明的 `expected_artifacts` 路径。",
    ]
    (project / "inputs").mkdir(parents=True, exist_ok=True)
    (project / "inputs" / "contract.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def apply_plan_to_project(
    project_dir: str | Path,
    plan: dict[str, Any],
    *,
    incremental: bool = False,
) -> dict[str, Any]:
    """Write plan into AgentHub's single source of truth (.agenthub_personal/state.json)."""
    core = import_core()
    root = Path(project_dir).resolve()
    validation = validate_plan(plan, project_dir=root)
    if not validation["valid"]:
        plan, validation = repair_plan(plan, project_dir=root)
        if not validation["valid"]:
            raise ValueError("Invalid plan: " + "; ".join(validation["errors"]))

    state_file = core.state_path(root)
    if not state_file.is_file():
        core.project_init(root, plan["goal"])

    save_plan_artifact(root, plan)
    specs = plan_to_agenthub_specs(plan)
    policy = plan.get("execution_policy") or {}

    if not incremental:
        cfg_res = core.configure_steps(root, specs, goal=plan["goal"])
        _write_planner_contract(root, plan)
        state = core.load_state(root)
        state["config"]["parallel"] = int(policy.get("max_parallel") or 2)
        state["config"]["timeout_seconds"] = int(policy.get("default_timeout_seconds") or 180)
        budget_max = int(policy.get("total_launch_budget") or max(len(specs), 8))
        state["config"]["launch_budget"] = budget_max
        state["budget"]["max"] = budget_max
        core.save_state(root, state)
        core.append_event(root, {"kind": "PLANNER_PLAN_APPLIED", "plan_id": plan["plan_id"]})
        return {"status": "APPLIED", "incremental": False, **cfg_res}

    # Incremental apply: preserve COMPLETED steps verbatim in state["steps"]
    state = core.load_state(root)
    if any(s.get("status") == "RUNNING" for s in state.get("steps", [])):
        raise ValueError("Cannot apply incremental plan while steps are RUNNING")

    existing_by_id = {s["step_id"]: s for s in state.get("steps", [])}
    normalized_steps = core.build_steps(specs, plan["goal"], project=root)
    preserved_ids = set((plan.get("incremental_diff") or {}).get("preserved_steps") or [])

    merged_steps: list[dict[str, Any]] = []
    for step in normalized_steps:
        sid = step["step_id"]
        prev = existing_by_id.get(sid)
        if sid in preserved_ids and prev and prev.get("status") == "COMPLETED":
            merged_steps.append(prev)
        else:
            merged_steps.append(step)

    state["goal"] = plan["goal"]
    (root / "inputs" / "goal.md").write_text(plan["goal"] + "\n", encoding="utf-8")
    _write_planner_contract(root, plan)
    state["steps"] = merged_steps
    state["config"]["agents"] = sorted({s["agent"] for s in merged_steps})
    state["config"]["parallel"] = int(policy.get("max_parallel") or state["config"].get("parallel", 2))
    state["config"]["timeout_seconds"] = int(
        policy.get("default_timeout_seconds") or state["config"].get("timeout_seconds", 180)
    )
    used = int(state["budget"].get("used") or 0)
    remaining = sum(1 for s in merged_steps if s.get("status") != "COMPLETED")
    budget_max = max(int(policy.get("total_launch_budget") or 0), used + remaining)
    state["config"]["launch_budget"] = budget_max
    state["budget"]["max"] = budget_max
    state["budget"]["reserved"] = 0
    core.save_state(root, state)
    core.append_event(root, {
        "kind": "PLANNER_INCREMENTAL_APPLIED",
        "plan_id": plan["plan_id"],
        "preserved_steps": sorted(preserved_ids),
        "steps": [s["step_id"] for s in merged_steps],
    })
    return {
        "status": "APPLIED",
        "incremental": True,
        "preserved_steps": sorted(preserved_ids),
        "steps": [s["step_id"] for s in merged_steps],
    }


def approve_plan(
    project_dir: str | Path,
    *,
    updated_plan: dict[str, Any] | None = None,
    execute: bool = False,
    incremental: bool = False,
) -> dict[str, Any]:
    root = Path(project_dir).resolve()
    plan_file = root / ".agenthub_personal" / "planner_plan.json"
    if updated_plan is not None:
        plan = updated_plan
    elif plan_file.is_file():
        plan = json.loads(plan_file.read_text(encoding="utf-8-sig"))
    else:
        raise FileNotFoundError(f"No planner_plan.json found in {root}")

    plan, validation = repair_plan(plan, project_dir=root)
    if not validation["valid"]:
        raise ValueError("Plan validation failed: " + "; ".join(validation["errors"]))
    plan["approval_status"] = "APPROVED"
    plan["validation"] = validation
    apply_res = apply_plan_to_project(root, plan, incremental=incremental)
    if execute:
        exec_res = execute_plan(root, plan, incremental=incremental)
        return {"status": "APPROVED_AND_EXECUTED", "apply": apply_res, "execution": exec_res, "plan": plan}
    return {"status": "APPROVED", "apply": apply_res, "plan": plan}


def execute_plan(
    project_dir: str | Path,
    plan: dict[str, Any] | None = None,
    *,
    incremental: bool = False,
) -> dict[str, Any]:
    """Execute the generated DAG using AgentHub's single existing scheduler (personal.core.dispatch)."""
    core = import_core()
    root = Path(project_dir).resolve()
    if plan is not None:
        apply_plan_to_project(root, plan, incremental=incremental)
    outcome = core.dispatch(root)
    plan_file = root / ".agenthub_personal" / "planner_plan.json"
    if plan_file.is_file():
        doc = json.loads(plan_file.read_text(encoding="utf-8-sig"))
        doc["approval_status"] = "EXECUTED"
        doc["last_execution"] = outcome
        plan_file.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return outcome
