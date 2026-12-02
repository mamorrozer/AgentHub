# -*- coding: utf-8 -*-
"""AI Planner reusing native agy.exe CLI and existing AgentHub Worker interfaces."""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .analyzer import analyze_requirements, match_workflow
from .baseline import (
    get_mainline_root,
    import_antigravity_broker_integration,
    import_broker_bridge,
    import_routing,
    load_clients_and_policy,
)
from .scanner import compact_index_for_prompt, scan_project
from .schema import LOCAL_ROLE_ARTIFACTS, PLAN_SCHEMA
from .validator import compute_topology, repair_plan, validate_plan

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _make_task_entry(
    *,
    step_id: str,
    title: str,
    agent: str,
    role: str,
    task_type: str,
    prompt: str,
    depends_on: list[str],
    inputs: list[str],
    expected_artifacts: list[str],
    acceptance_criteria: list[str],
    model: str = "",
    routing_profile: str = "",
    timeout_seconds: int = 180,
    parallel_group: str = "G0",
    is_review_gate: bool = False,
    goal: str = "",
    prefer_executable_agents: bool = False,
) -> dict[str, Any]:
    routing_mod = import_routing()
    rec = routing_mod.recommend(
        {
            "step_id": step_id,
            "title": title,
            "role": role,
            "task_type": task_type,
            "agent": agent or None,
            "model": model or None,
            "routing_profile": routing_profile or None,
        },
        goal,
    )
    chosen_agent = agent or rec["agent"]
    if prefer_executable_agents and chosen_agent == "doubao":
        chosen_agent = "antigravity"
        rec = routing_mod.recommend(
            {
                "step_id": step_id,
                "title": title,
                "role": "implement" if role == "test_authoring" else role,
                "task_type": "simple_implementation",
                "agent": "antigravity",
            },
            goal,
        )
    chosen_model = model or (rec["model"] if chosen_agent == "antigravity" and rec["model"] != "UNKNOWN" else "")
    chosen_profile = routing_profile or (rec.get("routing_profile") or "")
    cost_tier = "none" if chosen_agent == "local" else rec.get("cost_tier", "economy")
    return {
        "step_id": step_id,
        "title": title,
        "agent": chosen_agent,
        "role": role,
        "task_type": task_type,
        "model": chosen_model,
        "routing_profile": chosen_profile,
        "prompt": " ".join(prompt.split()),
        "depends_on": list(depends_on),
        "inputs": list(inputs),
        "expected_artifacts": list(expected_artifacts),
        "acceptance_criteria": list(acceptance_criteria),
        "budget": {"unit": "launches", "max_launches": 1, "cost_tier": cost_tier},
        "timeout_seconds": int(timeout_seconds),
        "parallel_group": parallel_group,
        "is_review_gate": bool(is_review_gate or role == "review"),
    }


def _build_adaptive_heuristic_plan(
    *,
    project_dir: Path,
    goal: str,
    index: dict[str, Any],
    analysis: dict[str, Any],
    matched: dict[str, Any],
    prefer_executable_agents: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build a project-aware adaptive DAG tailored to the scanned codebase & goal."""
    signals = index.get("signals") or {}
    sources = [s["path"] for s in index.get("source_files") or []]
    tests = [t["path"] for t in index.get("test_files") or []]
    assets = list(index.get("assets") or [])
    tid = matched["template_id"]
    tasks: list[dict[str, Any]] = []
    added: list[str] = []
    removed: list[str] = []
    modified: list[str] = []

    if tid == "01_embedded_software_testing":
        removed.append("STEP-02(generic app impl skipped for embedded protocol)")
        added.extend(["STEP-02A(protocol frame & state-machine analysis)", "STEP-02B(fault-injection & boundary matrix)"])
        ref_files = assets[:4] + sources[:4]
        ref_str = ", ".join(ref_files) if ref_files else "docs/protocol_spec.md"
        tasks.append(_make_task_entry(
            step_id="STEP-01",
            title="协议需求与状态机契约提取",
            agent="local",
            role="requirements",
            task_type="requirements",
            prompt="读取 inputs/goal.md 与 inputs/project_index.json，提取协议测试需求与验收条件到 inputs/requirements.json。",
            depends_on=[],
            inputs=["inputs/goal.md", "inputs/project_index.json"],
            expected_artifacts=LOCAL_ROLE_ARTIFACTS["requirements"],
            acceptance_criteria=["inputs/requirements.json 存在且包含结构化需求"],
            parallel_group="L1",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-02A",
            title="协议帧格式与状态机测试用例设计",
            agent="doubao",
            role="test_authoring",
            task_type="test_authoring",
            prompt=f"基于 inputs/requirements.json 与协议源码/文档 [{ref_str}]，设计正常帧、CRC 校验、粘包/半包测试计划并写入 tests/test_plan.md。",
            depends_on=["STEP-01"],
            inputs=["inputs/requirements.json", *ref_files[:3]],
            expected_artifacts=["tests/test_plan.md"],
            acceptance_criteria=["tests/test_plan.md 覆盖正常帧、CRC 错误、粘包半包场景"],
            parallel_group="L2",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-02B",
            title="异常注入与缓冲区边界矩阵设计",
            agent="antigravity",
            role="implement",
            task_type="complex_implementation",
            model="gemini-4-neon-medium",
            routing_profile="complex_coding",
            prompt=f"分析 [{ref_str}] 的超时重传、溢出边界与异常状态转换，输出结构化故障注入矩阵到 tests/fault_matrix.json。",
            depends_on=["STEP-01"],
            inputs=["inputs/requirements.json", *ref_files[:3]],
            expected_artifacts=["tests/fault_matrix.json"],
            acceptance_criteria=["tests/fault_matrix.json 覆盖超时重传与缓冲区溢出边界"],
            parallel_group="L2",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-03",
            title="主机侧可执行协议测试脚本生成",
            agent="antigravity",
            role="implement",
            task_type="complex_implementation",
            model="gemini-4-neon-medium",
            routing_profile="complex_coding",
            prompt="依据 tests/test_plan.md 与 tests/fault_matrix.json，编写可由 python -m unittest discover -s tests 执行的主机侧协议测试脚本 tests/test_protocol.py（使用纯 Python/mock 帧解析验证，不连接真实硬件）。",
            depends_on=["STEP-02A", "STEP-02B"],
            inputs=["tests/test_plan.md", "tests/fault_matrix.json"],
            expected_artifacts=["tests/test_protocol.py"],
            acceptance_criteria=["tests/test_protocol.py 可被 unittest 发现并执行"],
            parallel_group="L3",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-04",
            title="本地确定性测试执行",
            agent="local",
            role="verify",
            task_type="deterministic",
            prompt="在项目根目录执行 python -m unittest discover -s tests -v，记录退出码与日志到 results/test_results.json。",
            depends_on=["STEP-03"],
            inputs=["tests/test_protocol.py"],
            expected_artifacts=LOCAL_ROLE_ARTIFACTS["verify"],
            acceptance_criteria=["results/test_results.json 真实记录 exit_code 与 Ran 行"],
            parallel_group="L4",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-05",
            title="跨模型族协议测试方案独立审查",
            agent="antigravity",
            role="review",
            task_type="code_review",
            model="claude-sonnet-5-5-medium",
            routing_profile="independent_review",
            prompt="独立审查 tests/test_plan.md、tests/fault_matrix.json、tests/test_protocol.py 与 results/test_results.json，检查协议覆盖缺口并将结论写入 results/independent_review.md。",
            depends_on=["STEP-04"],
            inputs=["tests/test_plan.md", "tests/test_protocol.py", "results/test_results.json"],
            expected_artifacts=["results/independent_review.md"],
            acceptance_criteria=["results/independent_review.md 引用实际文件与测试结果"],
            parallel_group="L5",
            is_review_gate=True,
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-06",
            title="协议测试方案交付汇总",
            agent="local",
            role="summarize",
            task_type="deterministic",
            prompt="汇总所有产物、测试结果与独立审查结论到 results/FINAL_DELIVERY.md。",
            depends_on=["STEP-05"],
            inputs=["results/independent_review.md", "results/test_results.json"],
            expected_artifacts=LOCAL_ROLE_ARTIFACTS["summarize"],
            acceptance_criteria=["results/FINAL_DELIVERY.md 存在且未伪造结论"],
            parallel_group="L6",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))

    elif tid in {"03_bug_repro_regression", "04_code_review_repair"} and not signals.get("is_empty_project"):
        target_src = sources[0] if sources else "src/app.py"
        target_test = tests[0] if tests else "tests/test_regression.py"
        modified.append(f"adapted to existing source [{target_src}] and test [{target_test}]")
        added.append("parallel static defect audit alongside regression test authoring")
        tasks.append(_make_task_entry(
            step_id="STEP-01",
            title="现状扫描与缺陷修复契约",
            agent="local",
            role="requirements",
            task_type="requirements",
            prompt="读取 inputs/goal.md 与 inputs/project_index.json，输出结构化需求与验收标准到 inputs/requirements.json。",
            depends_on=[],
            inputs=["inputs/goal.md", "inputs/project_index.json"],
            expected_artifacts=LOCAL_ROLE_ARTIFACTS["requirements"],
            acceptance_criteria=["inputs/requirements.json 存在"],
            parallel_group="L1",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-02A",
            title="补充边界/异常测试与缺陷复现",
            agent="doubao",
            role="test_authoring",
            task_type="test_authoring",
            prompt=f"阅读 {target_src} 与现有测试 {target_test}，编写覆盖边界、异常输入和缺陷复现的 unittest 用例并写入 {target_test}。",
            depends_on=["STEP-01"],
            inputs=["inputs/requirements.json", target_src],
            expected_artifacts=[target_test],
            acceptance_criteria=[f"{target_test} 包含边界与异常用例并可执行"],
            parallel_group="L2",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-02B",
            title="静态缺陷定位与根因分析",
            agent="antigravity",
            role="review",
            task_type="code_review",
            model="claude-sonnet-5-5-medium",
            routing_profile="independent_review",
            prompt=f"审查 {target_src} 中的逻辑缺陷、边界漏洞与异常处理问题，将结构化根因清单写入 results/defect_audit.json。",
            depends_on=["STEP-01"],
            inputs=["inputs/requirements.json", target_src],
            expected_artifacts=["results/defect_audit.json"],
            acceptance_criteria=["results/defect_audit.json 列出具体函数名、缺陷根因与修复建议"],
            parallel_group="L2",
            is_review_gate=True,
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-03",
            title="针对已定位缺陷实施最小修复",
            agent="antigravity",
            role="repair",
            task_type="test_repair",
            model="gemini-4-hydrogen-high",
            routing_profile="testing_and_repair",
            prompt=f"依据 results/defect_audit.json 与 {target_test} 修复 {target_src} 中的全部缺陷，必须修改并覆盖 {target_src}（同时写入 outputs/{target_src}），确保 python -m unittest discover -s tests 全部通过。",
            depends_on=["STEP-02A", "STEP-02B"],
            inputs=["results/defect_audit.json", target_test, target_src],
            expected_artifacts=[target_src],
            acceptance_criteria=[f"{target_src} 修复全部已定位缺陷并保持接口兼容"],
            parallel_group="L3",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-04",
            title="本地回归测试确定性执行",
            agent="local",
            role="verify",
            task_type="deterministic",
            prompt="执行 python -m unittest discover -s tests -v，记录退出码与日志到 results/test_results.json。",
            depends_on=["STEP-03"],
            inputs=[target_src, target_test],
            expected_artifacts=LOCAL_ROLE_ARTIFACTS["verify"],
            acceptance_criteria=["results/test_results.json 状态为 PASSED 且 exit_code=0"],
            parallel_group="L4",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-05",
            title="修复质量与回归覆盖独立审查",
            agent="antigravity",
            role="review",
            task_type="code_review",
            model="claude-sonnet-5-5-medium",
            routing_profile="independent_review",
            prompt=f"独立审查 {target_src}、{target_test} 与 results/test_results.json，确认无回归遗漏，输出 results/independent_review.md。",
            depends_on=["STEP-04"],
            inputs=[target_src, target_test, "results/test_results.json"],
            expected_artifacts=["results/independent_review.md"],
            acceptance_criteria=["results/independent_review.md 给出明确的审查结论与证据"],
            parallel_group="L5",
            is_review_gate=True,
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-06",
            title="最终交付汇总",
            agent="local",
            role="summarize",
            task_type="deterministic",
            prompt="汇总产物哈希、回归测试结果与独立审查结论到 results/FINAL_DELIVERY.md。",
            depends_on=["STEP-05"],
            inputs=["results/independent_review.md", "results/test_results.json"],
            expected_artifacts=LOCAL_ROLE_ARTIFACTS["summarize"],
            acceptance_criteria=["results/FINAL_DELIVERY.md 存在"],
            parallel_group="L6",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))

    else:
        # New project / general Python dev (or embedded AI)
        added.extend(["STEP-02(architecture & interface spec)", "parallel core & storage/CLI module implementation"])
        tasks.append(_make_task_entry(
            step_id="STEP-01",
            title="需求分析与项目契约生成",
            agent="local",
            role="requirements",
            task_type="requirements",
            prompt="从 inputs/goal.md 提取目标、约束与验收条件到 inputs/requirements.json。",
            depends_on=[],
            inputs=["inputs/goal.md"],
            expected_artifacts=LOCAL_ROLE_ARTIFACTS["requirements"],
            acceptance_criteria=["inputs/requirements.json 存在"],
            parallel_group="L1",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-02",
            title="模块架构与接口契约设计",
            agent="antigravity",
            role="architect",
            task_type="complex_implementation",
            model="gemini-4-neon-medium",
            routing_profile="complex_coding",
            prompt="基于 inputs/requirements.json 设计模块划分、数据结构与 CLI/API 接口契约，输出 docs/architecture.md。",
            depends_on=["STEP-01"],
            inputs=["inputs/requirements.json"],
            expected_artifacts=["docs/architecture.md"],
            acceptance_criteria=["docs/architecture.md 明确模块职责、数据格式与错误码"],
            parallel_group="L2",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-03A",
            title="核心业务逻辑与持久化模块实现",
            agent="antigravity",
            role="implement",
            task_type="simple_implementation",
            model="gemini-4-hydrogen-medium",
            routing_profile="fast_implementation",
            prompt="按 docs/architecture.md 使用 Python 标准库实现核心数据模型与持久化逻辑到 src/core.py。",
            depends_on=["STEP-02"],
            inputs=["docs/architecture.md"],
            expected_artifacts=["src/core.py"],
            acceptance_criteria=["src/core.py 可导入且包含完整核心逻辑"],
            parallel_group="L3",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-03B",
            title="CLI 入口与交互命令实现",
            agent="antigravity",
            role="implement",
            task_type="simple_implementation",
            model="gemini-4-hydrogen-medium",
            routing_profile="fast_implementation",
            prompt="按 docs/architecture.md 实现 CLI 命令解析与输出格式化到 src/cli.py。",
            depends_on=["STEP-02"],
            inputs=["docs/architecture.md"],
            expected_artifacts=["src/cli.py"],
            acceptance_criteria=["src/cli.py 支持完整命令行参数与退出码"],
            parallel_group="L3",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-03C",
            title="单元测试用例编写",
            agent="doubao",
            role="test_authoring",
            task_type="test_authoring",
            prompt="依据 docs/architecture.md 为 src/core.py 与 src/cli.py 编写 stdlib unittest 用例到 tests/test_app.py。",
            depends_on=["STEP-02"],
            inputs=["docs/architecture.md"],
            expected_artifacts=["tests/test_app.py"],
            acceptance_criteria=["tests/test_app.py 覆盖正常流程、边界与异常输入"],
            parallel_group="L3",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-04",
            title="本地单元测试执行",
            agent="local",
            role="verify",
            task_type="deterministic",
            prompt="执行 python -m unittest discover -s tests -v，输出 results/test_results.json 与日志。",
            depends_on=["STEP-03A", "STEP-03B", "STEP-03C"],
            inputs=["src/core.py", "src/cli.py", "tests/test_app.py"],
            expected_artifacts=LOCAL_ROLE_ARTIFACTS["verify"],
            acceptance_criteria=["results/test_results.json 记录 exit_code=0"],
            parallel_group="L4",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-05",
            title="跨模型族代码与测试独立审查",
            agent="antigravity",
            role="review",
            task_type="code_review",
            model="claude-sonnet-5-5-medium",
            routing_profile="independent_review",
            prompt="审查 src/core.py、src/cli.py、tests/test_app.py 与 results/test_results.json，输出 results/independent_review.md。",
            depends_on=["STEP-04"],
            inputs=["src/core.py", "src/cli.py", "tests/test_app.py", "results/test_results.json"],
            expected_artifacts=["results/independent_review.md"],
            acceptance_criteria=["results/independent_review.md 包含真实证据与审查结论"],
            parallel_group="L5",
            is_review_gate=True,
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))
        tasks.append(_make_task_entry(
            step_id="STEP-06",
            title="项目交付汇总",
            agent="local",
            role="summarize",
            task_type="deterministic",
            prompt="汇总交付文档到 results/FINAL_DELIVERY.md。",
            depends_on=["STEP-05"],
            inputs=["results/independent_review.md", "results/test_results.json"],
            expected_artifacts=LOCAL_ROLE_ARTIFACTS["summarize"],
            acceptance_criteria=["results/FINAL_DELIVERY.md 存在"],
            parallel_group="L6",
            goal=goal,
            prefer_executable_agents=prefer_executable_agents,
        ))

    adaptations = {
        "added_steps": added,
        "removed_steps": removed,
        "modified_steps": modified,
    }
    return tasks, adaptations


def _extract_json_from_text(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    for m in _JSON_BLOCK_RE.finditer(text):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    return None


def _run_agy_planner(
    *,
    project_dir: Path,
    plan_id: str,
    goal: str,
    compact_index: dict[str, Any],
    analysis: dict[str, Any],
    matched: dict[str, Any],
    planner_model: str,
    prefer_executable_agents: bool,
    timeout_seconds: int = 180,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Invoke native agy.exe via AntigravityCliWorkerAdapter + Task27HostBrokerBridge."""
    telemetry: dict[str, Any] = {
        "backend": "antigravity-cli",
        "requested_model": planner_model,
        "reported_model": "unknown",
        "status": "NOT_RUN",
        "session_id": None,
        "duration_seconds": 0.0,
    }
    try:
        bi = import_antigravity_broker_integration()
        routing_mod = import_routing()
        clients, policy = load_clients_and_policy()
        bridge_mod = import_broker_bridge()
    except Exception as exc:
        telemetry["status"] = "IMPORT_ERROR"
        telemetry["error"] = f"{type(exc).__name__}: {exc}"
        return None, telemetry

    client_id = "antigravity-cli"
    entry = clients["clients"][client_id]
    entry["enabled"] = True
    entry["real_mode"] = True
    entry["real_preflight_approved"] = True

    state_root = project_dir / ".agenthub_personal" / "planner_runs" / plan_id
    state_root.mkdir(parents=True, exist_ok=True)
    context_file = state_root / "planner_context.json"
    sanitized_index = dict(compact_index)
    sanitized_index["project_dir"] = "."
    context_payload = {
        "goal": goal,
        "project_index": sanitized_index,
        "requirement_analysis": analysis,
        "matched_workflow": {
            "template_id": matched["template_id"],
            "title": matched["title"],
            "summary": matched["summary"],
            "baseline_stages": matched["baseline_stages"],
        },
        "routing_rules": {
            "allowed_agents": ["local", "antigravity"] if prefer_executable_agents else ["local", "antigravity", "doubao"],
            "local_role_artifacts": LOCAL_ROLE_ARTIFACTS,
            "model_policy": {
                "ordinary": "gemini-4-hydrogen-medium",
                "testing_repair": "gemini-4-hydrogen-high",
                "complex": "gemini-4-neon-medium",
                "review": "claude-sonnet-5-5-medium",
                "forbidden": ["codex", "gpt-*", "opus (without opt-in)"],
            },
            "routing_matrix": routing_mod.TASK_KINDS,
        },
        "output_contract": {
            "path": "outputs/plan.json",
            "required_keys": ["adaptations", "execution_policy", "tasks"],
            "task_keys": [
                "step_id", "title", "agent", "role", "task_type", "model",
                "routing_profile", "prompt", "depends_on", "inputs",
                "expected_artifacts", "acceptance_criteria", "budget",
                "timeout_seconds", "parallel_group", "is_review_gate",
            ],
        },
    }
    context_file.write_text(json.dumps(context_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    broker = bridge_mod.Task27HostBrokerBridge(
        root=state_root / "broker",
        state_root=state_root / "broker_state",
    )
    try:
        adapter = bi.create_antigravity_adapter(client_id, clients, policy, broker, state_root)
    except Exception as exc:
        telemetry["status"] = "ADAPTER_ERROR"
        telemetry["error"] = f"{type(exc).__name__}: {exc}"
        return None, telemetry

    allowed_agents_str = "local/antigravity" if prefer_executable_agents else "local/antigravity/doubao"
    prompt = (
        f"You are the AgentHub AI Project Planner. Read inputs/planner_context.json in your current working directory. "
        f"IMPORTANT: All project context is already inside inputs/planner_context.json; do NOT read, list, or access any path outside your current working directory. "
        f"Adapt workflow {matched['template_id']} to the project files and goal (do NOT copy a fixed 6-step template). "
        f"Identify parallelizable tasks, strong dependencies, and review gates. "
        f"Allowed agents: {allowed_agents_str}. Note: local agent ONLY supports roles requirements/verify/review/summarize with exact LOCAL_ROLE_ARTIFACTS; all other steps use antigravity or doubao. "
        f"Keep each task prompt single-line under 600 chars referencing relative project paths. "
        f"Write valid JSON to outputs/plan.json with keys: adaptations (added_steps, removed_steps, modified_steps), "
        f"execution_policy (max_parallel 1..4, total_launch_budget, default_timeout_seconds, paid_overage_enabled=false), "
        f"and tasks (list of step dicts)."
    )
    task = {
        "task_id": f"PLANNER-{plan_id}",
        "leader_task_id": f"PLANNER-{plan_id}",
        "plan_id": plan_id,
        "step_id": "STEP-PLAN",
        "run_id": f"RUN-PLAN-{plan_id}",
        "attempt_id": f"ATT-PLAN-{plan_id}",
        "client_id": client_id,
        "role": "architect",
        "routing_profile": "complex_coding" if "neon" in planner_model else "testing_and_repair",
        "model": planner_model,
        "mode": "accept-edits",
        "prompt": prompt,
        "inputs": [str(context_file)],
        "expected_artifacts": [{"path": "plan.json", "required": True}],
        "real_mode": True,
        "budget": {"unit": "launches", "max_launches": 1},
        "timeout_seconds": int(timeout_seconds),
    }

    run_res = bi.run_antigravity_task(
        adapter,
        task,
        poll_attempts=max(20, int(timeout_seconds * 2)),
        poll_interval=0.5,
    )
    telemetry["status"] = run_res.get("final_status")
    telemetry["duration_seconds"] = run_res.get("duration_seconds", 0.0)
    telemetry["operations"] = run_res.get("operations", [])
    last_poll = run_res.get("last_poll") or {}
    report = (last_poll.get("data") or {}).get("client_report") or {}
    telemetry["reported_model"] = report.get("reported_model") or "unknown"
    telemetry["session_id"] = last_poll.get("session_id")

    from agenthub_workers.ids import run_dir_name  # type: ignore

    run_root = state_root / "runs" / run_dir_name(task)
    plan_out = run_root / "outputs" / "plan.json"
    if not plan_out.is_file():
        alt = run_root / "work" / "outputs" / "plan.json"
        if alt.is_file():
            plan_out = alt
    if plan_out.is_file():
        try:
            parsed = json.loads(plan_out.read_text(encoding="utf-8-sig"))
            if isinstance(parsed, dict) and isinstance(parsed.get("tasks"), list) and parsed["tasks"]:
                telemetry["plan_artifact"] = str(plan_out)
                return parsed, telemetry
        except ValueError as exc:
            telemetry["parse_error"] = str(exc)

    # Fallback: try extracting JSON from assistant_text in client_report
    assistant_text = str(report.get("assistant_text") or "")
    extracted = _extract_json_from_text(assistant_text)
    if extracted and isinstance(extracted.get("tasks"), list) and extracted["tasks"]:
        telemetry["extracted_from_text"] = True
        return extracted, telemetry

    return None, telemetry


def generate_plan(
    project_dir: str | Path,
    goal: str,
    *,
    mode: str = "review_first",
    planner_mode: str = "auto",
    budget_cap: int | None = None,
    max_parallel: int | None = None,
    allow_opus: bool = False,
    prefer_executable_agents: bool = False,
    timeout_seconds: int = 180,
) -> dict[str, Any]:
    """Scan project, analyze goal, run AI/adaptive planner, validate & repair DAG."""
    root = Path(project_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    plan_id = f"PL-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"

    index = scan_project(root)
    compact = compact_index_for_prompt(index)
    analysis = analyze_requirements(goal, index)
    matched = match_workflow(goal, index, analysis)
    planner_model = analysis["recommended_planner_model"]

    ai_payload: dict[str, Any] | None = None
    telemetry: dict[str, Any] = {
        "backend": "local_adaptive_heuristic",
        "requested_model": planner_model,
        "reported_model": "N/A",
        "status": "SKIPPED",
    }

    if planner_mode in {"auto", "ai"}:
        ai_payload, telemetry = _run_agy_planner(
            project_dir=root,
            plan_id=plan_id,
            goal=goal,
            compact_index=compact,
            analysis=analysis,
            matched=matched,
            planner_model=planner_model,
            prefer_executable_agents=prefer_executable_agents,
            timeout_seconds=timeout_seconds,
        )
        if ai_payload is None and planner_mode == "ai":
            telemetry["fallback_used"] = "local_adaptive_heuristic"

    if ai_payload is not None:
        raw_tasks = ai_payload.get("tasks") or []
        if prefer_executable_agents:
            for t in raw_tasks:
                if isinstance(t, dict) and t.get("agent") == "doubao":
                    t["agent"] = "antigravity"
                    t["model"] = t.get("model") or "gemini-4-hydrogen-medium"
                    t["routing_profile"] = t.get("routing_profile") or "fast_implementation"
        adaptations = ai_payload.get("adaptations") or {
            "added_steps": [],
            "removed_steps": [],
            "modified_steps": ["AI-planned DAG adapted from matched workflow"],
        }
        ai_policy = ai_payload.get("execution_policy") or {}
    else:
        raw_tasks, adaptations = _build_adaptive_heuristic_plan(
            project_dir=root,
            goal=goal,
            index=index,
            analysis=analysis,
            matched=matched,
            prefer_executable_agents=prefer_executable_agents,
        )
        ai_policy = {}

    eff_parallel = max_parallel or int(ai_policy.get("max_parallel") or 2)
    eff_parallel = max(1, min(4, eff_parallel))
    eff_budget = int(ai_policy.get("total_launch_budget") or max(len(raw_tasks) + 2, 8))
    if budget_cap is not None:
        eff_budget = min(eff_budget, int(budget_cap))

    raw_plan: dict[str, Any] = {
        "schema": PLAN_SCHEMA,
        "plan_id": plan_id,
        "created_at": _utc_now(),
        "mode": mode if mode in {"review_first", "auto_execute"} else "review_first",
        "approval_status": "AUTO_APPROVED" if mode == "auto_execute" else "PENDING_APPROVAL",
        "project_dir": str(root),
        "goal": str(goal).strip(),
        "matched_workflow": {
            "template_id": matched["template_id"],
            "title": matched["title"],
            "match_score": matched["match_score"],
            "match_reasons": matched["match_reasons"],
            "all_scores": matched["all_scores"],
            "adaptations": {
                "added_steps": list(adaptations.get("added_steps") or []),
                "removed_steps": list(adaptations.get("removed_steps") or []),
                "modified_steps": list(adaptations.get("modified_steps") or []),
            },
        },
        "analysis": analysis,
        "project_index_summary": compact,
        "planner_telemetry": telemetry,
        "execution_policy": {
            "max_parallel": eff_parallel,
            "total_launch_budget": eff_budget,
            "default_timeout_seconds": int(ai_policy.get("default_timeout_seconds") or timeout_seconds),
            "paid_overage_enabled": False,
        },
        "topology": compute_topology(raw_tasks),
        "tasks": raw_tasks,
    }

    repaired_plan, validation = repair_plan(
        raw_plan,
        project_dir=root,
        budget_cap=budget_cap,
        allow_opus=allow_opus,
    )
    repaired_plan["validation"] = validation
    return repaired_plan
