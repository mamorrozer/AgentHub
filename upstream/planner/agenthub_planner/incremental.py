# -*- coding: utf-8 -*-
"""Incremental replanning: preserve unaffected COMPLETED steps, adjust impacted suffix."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .ai_planner import _make_task_entry, generate_plan
from .scanner import compact_index_for_prompt, scan_project
from .schema import INCREMENTAL_DIFF_SCHEMA, LOCAL_ROLE_ARTIFACTS, PLAN_SCHEMA
from .validator import compute_topology, repair_plan


def _load_existing_plan(project: Path) -> dict[str, Any]:
    plan_file = project / ".agenthub_personal" / "planner_plan.json"
    if plan_file.is_file():
        try:
            return json.loads(plan_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            pass
    return {}


def _load_state(project: Path) -> dict[str, Any]:
    state_file = project / ".agenthub_personal" / "state.json"
    if state_file.is_file():
        try:
            return json.loads(state_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            pass
    return {}


def _task_from_state_step(step: dict[str, Any], prev_task: dict[str, Any] | None = None) -> dict[str, Any]:
    prev = prev_task or {}
    return {
        "step_id": step["step_id"],
        "title": step.get("title") or prev.get("title") or step["step_id"],
        "agent": step.get("agent") or prev.get("agent") or "local",
        "role": step.get("role") or prev.get("role") or "implement",
        "task_type": step.get("task_type") or prev.get("task_type") or "simple_implementation",
        "model": step.get("model") or prev.get("model") or "",
        "routing_profile": step.get("routing_profile") or prev.get("routing_profile") or "",
        "prompt": step.get("custom_prompt") or prev.get("prompt") or step.get("title") or step["step_id"],
        "depends_on": list(step.get("depends_on") or prev.get("depends_on") or []),
        "inputs": list(prev.get("inputs") or ["inputs/contract.md"]),
        "expected_artifacts": list(step.get("expected_artifacts") or prev.get("expected_artifacts") or ["results/out.json"]),
        "acceptance_criteria": list(prev.get("acceptance_criteria") or [f"{step['step_id']} 产物存在"]),
        "budget": dict(prev.get("budget") or {"unit": "launches", "max_launches": 1, "cost_tier": "economy"}),
        "timeout_seconds": int(prev.get("timeout_seconds") or 180),
        "parallel_group": prev.get("parallel_group") or "G0",
        "is_review_gate": bool(prev.get("is_review_gate") or step.get("role") == "review"),
        "preserved_status": step.get("status"),
    }


def replan_incremental(
    project_dir: str | Path,
    *,
    change_type: str = "goal_change",
    change_description: str,
    failed_step_id: str | None = None,
    affected_files: list[str] | None = None,
    mode: str = "review_first",
    planner_mode: str = "auto",
    budget_cap: int | None = None,
    prefer_executable_agents: bool = False,
) -> dict[str, Any]:
    """Adjust only impacted and downstream steps while preserving completed upstream steps."""
    root = Path(project_dir).resolve()
    state = _load_state(root)
    if not state.get("steps"):
        return generate_plan(
            root,
            change_description,
            mode=mode,
            planner_mode=planner_mode,
            budget_cap=budget_cap,
            prefer_executable_agents=prefer_executable_agents,
        )

    prev_plan = _load_existing_plan(root)
    prev_tasks_by_id = {t["step_id"]: t for t in prev_plan.get("tasks", []) if isinstance(t, dict) and t.get("step_id")}
    steps = state["steps"]
    affected_set = set(affected_files or [])

    # 1. Identify directly impacted steps
    direct_impacted: set[str] = set()
    for s in steps:
        sid = s["step_id"]
        status = s.get("status", "PENDING")
        role = str(s.get("role") or "")
        arts = set(s.get("expected_artifacts") or [])
        if failed_step_id and sid == failed_step_id:
            direct_impacted.add(sid)
        elif status in {"FAILED", "BLOCKED", "UNCERTAIN", "CANCELLED", "BLOCKED_BY_DEP", "PENDING", "RUNNING"}:
            direct_impacted.add(sid)
        elif affected_set and (arts & affected_set):
            direct_impacted.add(sid)
        elif change_type == "goal_change" and role in {"verify", "review", "summarize"}:
            # Verification, review, and final summary must re-run after a goal change
            direct_impacted.add(sid)

    # 2. Propagate downstream transitive dependencies
    impacted = set(direct_impacted)
    changed = True
    while changed:
        changed = False
        for s in steps:
            if s["step_id"] not in impacted:
                if any(dep in impacted for dep in (s.get("depends_on") or [])):
                    impacted.add(s["step_id"])
                    changed = True

    preserved_steps = [
        _task_from_state_step(s, prev_tasks_by_id.get(s["step_id"]))
        for s in steps
        if s["step_id"] not in impacted and s.get("status") == "COMPLETED"
    ]
    preserved_ids = [t["step_id"] for t in preserved_steps]
    anchor_deps = [preserved_ids[-1]] if preserved_ids else []

    # 3. Build replacement suffix for impacted steps
    new_suffix: list[dict[str, Any]] = []
    modified_ids: list[str] = []
    added_ids: list[str] = []
    removed_ids = [s["step_id"] for s in steps if s["step_id"] in impacted]

    target_files = sorted(affected_set) if affected_set else [
        a for s in steps if s["step_id"] in impacted for a in (s.get("expected_artifacts") or [])
        if str(a).startswith("src/") or str(a).startswith("tests/")
    ][:3]
    target_src = next((f for f in target_files if f.startswith("src/")), "src/app.py")
    target_test = next((f for f in target_files if f.startswith("tests/")), "tests/test_regression.py")

    if change_type == "defect_repair" or failed_step_id:
        repair_id = failed_step_id if (failed_step_id and failed_step_id not in preserved_ids) else "STEP-INC-REPAIR"
        new_suffix.append(_make_task_entry(
            step_id=repair_id,
            title="缺陷增量修复",
            agent="antigravity",
            role="repair",
            task_type="test_repair",
            model="gemini-4-hydrogen-high",
            routing_profile="testing_and_repair",
            prompt=f"增量修复要求：{change_description}。修改 {target_src} 并保留已完成步骤的契约与已有功能。",
            depends_on=anchor_deps,
            inputs=["inputs/contract.md", target_src],
            expected_artifacts=[target_src],
            acceptance_criteria=[f"{target_src} 修复 {change_description}"],
            parallel_group="INC-1",
            goal=change_description,
            prefer_executable_agents=prefer_executable_agents,
        ))
        modified_ids.append(repair_id)
        verify_dep = [repair_id]
    else:
        # goal_change: add incremental implementation + incremental test in parallel
        impl_id = "STEP-INC-IMPL"
        test_id = "STEP-INC-TEST"
        new_suffix.append(_make_task_entry(
            step_id=impl_id,
            title="增量功能变更实现",
            agent="antigravity",
            role="implement",
            task_type="simple_implementation",
            model="gemini-4-hydrogen-medium",
            routing_profile="fast_implementation",
            prompt=f"根据目标变更实施增量修改：{change_description}。更新 {target_src}，保持已有接口兼容。",
            depends_on=anchor_deps,
            inputs=["inputs/contract.md", target_src],
            expected_artifacts=[target_src],
            acceptance_criteria=[f"{target_src} 满足增量变更：{change_description}"],
            parallel_group="INC-1",
            goal=change_description,
            prefer_executable_agents=prefer_executable_agents,
        ))
        new_suffix.append(_make_task_entry(
            step_id=test_id,
            title="增量回归测试用例补充",
            agent="doubao",
            role="test_authoring",
            task_type="test_authoring",
            prompt=f"针对目标变更补充回归测试：{change_description}。更新 {target_test}。",
            depends_on=anchor_deps,
            inputs=["inputs/contract.md", target_src],
            expected_artifacts=[target_test],
            acceptance_criteria=[f"{target_test} 新增对应回归测试"],
            parallel_group="INC-1",
            goal=change_description,
            prefer_executable_agents=prefer_executable_agents,
        ))
        added_ids.extend([impl_id, test_id])
        verify_dep = [impl_id, test_id]

    new_suffix.append(_make_task_entry(
        step_id="STEP-INC-VERIFY",
        title="增量本地确定性验证",
        agent="local",
        role="verify",
        task_type="deterministic",
        prompt="执行 python -m unittest discover -s tests -v，记录退出码与日志到 results/test_results.json。",
        depends_on=verify_dep,
        inputs=[target_src, target_test],
        expected_artifacts=LOCAL_ROLE_ARTIFACTS["verify"],
        acceptance_criteria=["results/test_results.json 状态为 PASSED"],
        parallel_group="INC-2",
        goal=change_description,
        prefer_executable_agents=prefer_executable_agents,
    ))
    new_suffix.append(_make_task_entry(
        step_id="STEP-INC-REVIEW",
        title="增量变更独立审查",
        agent="antigravity",
        role="review",
        task_type="code_review",
        model="claude-sonnet-5-5-medium",
        routing_profile="independent_review",
        prompt=f"独立审查增量变更 ({change_description})、{target_src}、{target_test} 与 results/test_results.json，输出 results/independent_review.md。",
        depends_on=["STEP-INC-VERIFY"],
        inputs=[target_src, target_test, "results/test_results.json"],
        expected_artifacts=["results/independent_review.md"],
        acceptance_criteria=["results/independent_review.md 记录真实审查结论"],
        parallel_group="INC-3",
        is_review_gate=True,
        goal=change_description,
        prefer_executable_agents=prefer_executable_agents,
    ))
    new_suffix.append(_make_task_entry(
        step_id="STEP-INC-SUMMARIZE",
        title="增量交付汇总",
        agent="local",
        role="summarize",
        task_type="deterministic",
        prompt="汇总增量变更产物、测试结果与审查结论到 results/FINAL_DELIVERY.md。",
        depends_on=["STEP-INC-REVIEW"],
        inputs=["results/independent_review.md", "results/test_results.json"],
        expected_artifacts=LOCAL_ROLE_ARTIFACTS["summarize"],
        acceptance_criteria=["results/FINAL_DELIVERY.md 存在"],
        parallel_group="INC-4",
        goal=change_description,
        prefer_executable_agents=prefer_executable_agents,
    ))
    added_ids.extend(["STEP-INC-VERIFY", "STEP-INC-REVIEW", "STEP-INC-SUMMARIZE"])

    combined_tasks = preserved_steps + new_suffix
    plan_id = f"PL-INC-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    index = scan_project(root)
    new_goal = f"{state.get('goal', '').strip()} | 增量变更: {change_description}".strip(" |")
    used_budget = int((state.get("budget") or {}).get("used") or 0)
    needed_budget = used_budget + len(new_suffix) + 1
    if budget_cap is not None:
        needed_budget = min(needed_budget, int(budget_cap))

    raw_plan: dict[str, Any] = {
        "schema": PLAN_SCHEMA,
        "plan_id": plan_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode if mode in {"review_first", "auto_execute"} else "review_first",
        "approval_status": "AUTO_APPROVED" if mode == "auto_execute" else "PENDING_APPROVAL",
        "project_dir": str(root),
        "goal": new_goal,
        "matched_workflow": prev_plan.get("matched_workflow") or {
            "template_id": "incremental",
            "title": "增量重规划",
            "match_score": 1.0,
            "match_reasons": [f"基于 {change_type} 的增量调整"],
            "adaptations": {"added_steps": added_ids, "removed_steps": removed_ids, "modified_steps": modified_ids},
        },
        "analysis": prev_plan.get("analysis") or {"goal_summary": new_goal, "complexity": "moderate"},
        "project_index_summary": compact_index_for_prompt(index),
        "planner_telemetry": {
            "backend": "incremental_planner",
            "requested_model": "gemini-4-hydrogen-high",
            "reported_model": "N/A",
            "status": "RESULT_READY",
        },
        "execution_policy": {
            "max_parallel": int((state.get("config") or {}).get("parallel") or 2),
            "total_launch_budget": max(len(combined_tasks), needed_budget),
            "default_timeout_seconds": int((state.get("config") or {}).get("timeout_seconds") or 180),
            "paid_overage_enabled": False,
        },
        "topology": compute_topology(combined_tasks),
        "tasks": combined_tasks,
        "incremental_diff": {
            "schema": INCREMENTAL_DIFF_SCHEMA,
            "change_type": change_type,
            "change_description": change_description,
            "failed_step_id": failed_step_id,
            "preserved_steps": preserved_ids,
            "invalidated_steps": sorted(impacted),
            "added_steps": added_ids,
            "modified_steps": modified_ids,
            "removed_steps": [r for r in removed_ids if r not in modified_ids],
        },
    }

    repaired_plan, validation = repair_plan(raw_plan, project_dir=root, budget_cap=budget_cap)
    repaired_plan["validation"] = validation
    return repaired_plan
