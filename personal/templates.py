"""五套可一键载入的项目工作流模板（AgentHub V1.3 个人版）。

这些模板只生成可编辑的任务 DAG（state.steps），不复制任何“示例产物”，
也不预填 PASSED/ACCEPTED。执行仍由 personal.core 的唯一调度器负责。
模板定义与 antigravity/templates/*/workflow.json 对应，便于和原生 CLI 工作流对照。
"""
from __future__ import annotations

import json
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent
TEMPLATE_ROOT = WORKSPACE / "antigravity" / "templates"


def _step(step_id, title, agent, role, task_type, artifacts, deps, prompt,
          model="", routing_profile=""):
    return {
        "step_id": step_id,
        "title": title,
        "agent": agent,
        "role": role,
        "task_type": task_type,
        "model": model,
        "routing_profile": routing_profile,
        "expected_artifacts": artifacts,
        "depends_on": deps,
        "prompt": prompt,
    }


TEMPLATES = {
    "01_embedded_software_testing": {
        "title": "嵌入式软件测试",
        "summary": "赛题/协议解析 → 用例设计 → 可执行测试脚本 → 本地执行 → 独立审查 → 交付",
        "source_dir": "antigravity/templates/01_embedded_software_testing",
        "stages": [
            _step("STEP-01", "赛题与协议需求解析", "local", "requirements", "requirements",
                  ["inputs/requirements.json"], [],
                  "读取 inputs/contract.md 与本项目 assets/ 下的赛题、协议规范和测试要求，"
                  "输出结构化需求与验收条件；不伪造测试结果。"),
            _step("STEP-02", "测试计划与用例设计", "doubao", "test_authoring", "test_authoring",
                  ["tests/test_plan.md"], ["STEP-01"],
                  "依据 inputs/requirements.json 和 assets/ 下的赛题/协议资料，编写测试计划与用例表；"
                  "覆盖正常、边界、异常和回归场景，并标注每条用例对应的需求编号。"),
            _step("STEP-03", "可执行 unittest 测试脚本", "antigravity", "implement",
                  "complex_implementation", ["tests/test_protocol.py"], ["STEP-01", "STEP-02"],
                  "把 tests/test_plan.md 落成可被 `python -m unittest discover -s tests` 执行的 "
                  "unittest 脚本；使用本地 fake/ETest5 只读资料，不连接真实赛事平台或硬件。",
                  model="gemini-4-neon-high", routing_profile="complex_coding"),
            _step("STEP-04", "本地确定性执行", "local", "verify", "deterministic",
                  ["results/test_results.json", "results/test_stdout.log",
                   "results/test_stderr.log"], ["STEP-03"],
                  "在项目目录真实执行 unittest，记录退出码、Ran 行与日志 SHA-256。"),
            _step("STEP-05", "独立代码与测试审查", "antigravity", "review", "code_review",
                  ["results/independent_review.md"], ["STEP-03", "STEP-04"],
                  "审查 tests/test_protocol.py 与真实测试结果，指出覆盖缺口、脆弱断言和协议偏差；"
                  "结论必须引用实际文件与退出码。",
                  model="claude-sonnet-5-5-medium", routing_profile="independent_review"),
            _step("STEP-06", "最终交付汇总", "local", "summarize", "deterministic",
                  ["results/FINAL_DELIVERY.md"], ["STEP-05"],
                  "汇总实际产物、测试结果、审查结论与未完成项；不把 UNKNOWN 写成成功。"),
        ],
    },
    "02_python_general_dev": {
        "title": "Python 与通用软件开发",
        "summary": "需求契约 → 原生 Antigravity 实现 → 豆包测试 → Local 执行 → 审查 → 交付",
        "source_dir": "antigravity/templates/02_python_general_dev",
        "stages": [
            _step("STEP-01", "需求与接口契约", "local", "requirements", "requirements",
                  ["inputs/requirements.json"], [],
                  "从 inputs/contract.md 提取需求、接口签名、边界条件和验收命令。"),
            _step("STEP-02", "功能实现", "antigravity", "implement", "simple_implementation",
                  ["src/app.py"], ["STEP-01"],
                  "按 inputs/requirements.json 实现 src/app.py，保持标准库优先、可导入、可测试。",
                  model="gemini-4-hydrogen-medium", routing_profile="fast_implementation"),
            _step("STEP-03", "测试用例编写", "doubao", "test_authoring", "test_authoring",
                  ["tests/test_app.py"], ["STEP-01"],
                  "为 src/app.py 编写 unittest 用例，覆盖正常、边界和异常路径。"),
            _step("STEP-04", "本地测试执行", "local", "verify", "deterministic",
                  ["results/test_results.json", "results/test_stdout.log",
                   "results/test_stderr.log"], ["STEP-02", "STEP-03"],
                  "真实执行 unittest，记录退出码与日志。"),
            _step("STEP-05", "独立审查", "antigravity", "review", "code_review",
                  ["results/independent_review.md"], ["STEP-02", "STEP-04"],
                  "检查实现与测试是否匹配需求，列出实际缺陷或通过证据。",
                  model="claude-sonnet-5-5-medium", routing_profile="independent_review"),
            _step("STEP-06", "最终交付", "local", "summarize", "deterministic",
                  ["results/FINAL_DELIVERY.md"], ["STEP-05"],
                  "生成最终交付说明，引用实际产物与测试结果。"),
        ],
    },
    "03_bug_repro_regression": {
        "title": "Bug 复现与回归测试",
        "summary": "复现契约 → 回归用例 → 修复实现 → Local 回归 → 审查 → 交付",
        "source_dir": "antigravity/templates/03_bug_repro_regression",
        "stages": [
            _step("STEP-01", "Bug 复现与影响面契约", "local", "requirements", "requirements",
                  ["inputs/requirements.json"], [],
                  "阅读 inputs/contract.md 与复现材料，写清触发条件、期望/实际行为、影响面和回归范围。"),
            _step("STEP-02", "回归测试用例", "doubao", "test_authoring", "test_authoring",
                  ["tests/test_regression.py"], ["STEP-01"],
                  "先写出能稳定复现缺陷的 unittest 回归用例；允许初始失败，但必须可重复执行。"),
            _step("STEP-03", "缺陷修复", "antigravity", "repair", "test_repair",
                  ["src/fix.py"], ["STEP-01", "STEP-02"],
                  "根据复现契约与回归用例修复缺陷，说明根因；不要通过删除/弱化测试来通过。",
                  model="gemini-4-hydrogen-high", routing_profile="testing_and_repair"),
            _step("STEP-04", "本地回归执行", "local", "verify", "deterministic",
                  ["results/test_results.json", "results/test_stdout.log",
                   "results/test_stderr.log"], ["STEP-03"],
                  "真实执行全部 unittest，记录修复前后对比证据。"),
            _step("STEP-05", "修复审查", "antigravity", "review", "code_review",
                  ["results/independent_review.md"], ["STEP-03", "STEP-04"],
                  "审查修复是否引入回归、是否覆盖原缺陷路径。",
                  model="claude-sonnet-5-5-medium", routing_profile="independent_review"),
            _step("STEP-06", "回归交付汇总", "local", "summarize", "deterministic",
                  ["results/FINAL_DELIVERY.md"], ["STEP-05"],
                  "汇总根因、修复、回归结果和剩余风险。"),
        ],
    },
    "04_code_review_repair": {
        "title": "代码审查与修复",
        "summary": "审查范围契约 → 独立审查 → 修复 → 测试补充 → Local 验证 → 交付",
        "source_dir": "antigravity/templates/04_code_review_repair",
        "stages": [
            _step("STEP-01", "审查范围与验收契约", "local", "requirements", "requirements",
                  ["inputs/requirements.json"], [],
                  "读取 inputs/contract.md，明确待审文件、风险等级和修复验收标准。"),
            _step("STEP-02", "独立代码审查", "antigravity", "review", "code_review",
                  ["results/code_review.md"], ["STEP-01"],
                  "按严重级别列出真实缺陷、证据和建议修复；不要泛泛而谈。",
                  model="claude-sonnet-5-5-medium", routing_profile="independent_review"),
            _step("STEP-03", "按审查意见修复", "antigravity", "repair", "test_repair",
                  ["src/target.py"], ["STEP-02"],
                  "只修复审查中已证实的问题，保留原行为契约。",
                  model="gemini-4-hydrogen-high", routing_profile="testing_and_repair"),
            _step("STEP-04", "补充回归测试", "doubao", "test_authoring", "test_authoring",
                  ["tests/test_target.py"], ["STEP-01"],
                  "为每个修复点补充 unittest 回归用例。"),
            _step("STEP-05", "本地验证", "local", "verify", "deterministic",
                  ["results/test_results.json", "results/test_stdout.log",
                   "results/test_stderr.log"], ["STEP-03", "STEP-04"],
                  "真实执行测试并记录退出码。"),
            _step("STEP-06", "修复交付汇总", "local", "summarize", "deterministic",
                  ["results/FINAL_DELIVERY.md"], ["STEP-05"],
                  "汇总审查发现、修复映射和验证结果。"),
        ],
    },
    "05_embedded_ai_projects": {
        "title": "嵌入式 AI 项目",
        "summary": "需求/模型约束 → 推理实现 → 测试生成 → Local 验证 → 审查 → 交付",
        "source_dir": "antigravity/templates/05_embedded_ai_projects",
        "stages": [
            _step("STEP-01", "需求、模型与资源约束", "local", "requirements", "requirements",
                  ["inputs/requirements.json"], [],
                  "从 inputs/contract.md 提取输入输出、模型文件、内存/算力约束和验收命令。"),
            _step("STEP-02", "推理与后处理实现", "antigravity", "complex_coding",
                  "complex_implementation", ["src/inference.py"], ["STEP-01"],
                  "实现 src/inference.py：模型加载、预处理、推理、后处理与错误处理；"
                  "本地无模型时使用明确的 fake 接口，不伪造精度指标。",
                  model="gemini-4-neon-high", routing_profile="complex_coding"),
            _step("STEP-03", "推理测试用例", "doubao", "test_authoring", "test_authoring",
                  ["tests/test_inference.py"], ["STEP-01"],
                  "编写 unittest，覆盖张量形状、边界输入、异常输入和后处理逻辑。"),
            _step("STEP-04", "本地确定性验证", "local", "verify", "deterministic",
                  ["results/test_results.json", "results/test_stdout.log",
                   "results/test_stderr.log"], ["STEP-02", "STEP-03"],
                  "真实执行 unittest，记录退出码和日志。"),
            _step("STEP-05", "实现与测试审查", "antigravity", "review", "code_review",
                  ["results/independent_review.md"], ["STEP-02", "STEP-04"],
                  "审查推理实现、资源约束与测试覆盖，区分已验证事实和未验证假设。",
                  model="claude-sonnet-5-5-medium", routing_profile="independent_review"),
            _step("STEP-06", "项目交付汇总", "local", "summarize", "deterministic",
                  ["results/FINAL_DELIVERY.md"], ["STEP-05"],
                  "汇总可复现命令、测试结果、审查结论和未验证项。"),
        ],
    },
}


def list_templates() -> dict:
    items = []
    for tid, tpl in TEMPLATES.items():
        source = WORKSPACE / tpl["source_dir"]
        assets_dir = source / "assets"
        asset_count = 0
        if assets_dir.is_dir():
            asset_count = sum(1 for p in assets_dir.iterdir()
                              if p.is_file() and p.name != "ASSETS.json")
        items.append({
            "template_id": tid,
            "title": tpl["title"],
            "summary": tpl["summary"],
            "step_count": len(tpl["stages"]),
            "stages": [{"step_id": s["step_id"], "title": s["title"],
                        "agent": s["agent"], "model": s["model"] or "UNKNOWN"} for s in tpl["stages"]],
            "source_dir": tpl["source_dir"],
            "source_exists": source.is_dir(),
            "assets_bound": asset_count > 0,
            "asset_count": asset_count,
            "workflow_json": str(source / "workflow.json") if (source / "workflow.json").is_file() else "",
            "skill_md": str(source / "SKILL.md") if (source / "SKILL.md").is_file() else "",
        })
    return {"schema": "agenthub.panel.templates/1", "templates": items,
            "note": "模板仅提供可编辑 DAG 起点，不预置任何通过结论或模型产物。"}


def get_template(template_id: str) -> dict:
    tid = str(template_id or "").strip()
    if tid not in TEMPLATES:
        raise KeyError("未知模板: %s" % tid)
    tpl = TEMPLATES[tid]
    return {"template_id": tid, "title": tpl["title"], "summary": tpl["summary"],
            "source_dir": tpl["source_dir"], "stages": [dict(s) for s in tpl["stages"]]}


def template_contract(template_id: str, goal: str) -> str:
    tpl = get_template(template_id)
    lines = ["# 项目接口契约", "", "## 项目目标", "", goal.strip() or "（未填写）", "",
             "## 工作流模板", "", "%s · %s" % (tpl["title"], tpl["summary"]), "",
             "## 共享约束", "",
             "- 所有步骤只读取本文件与本步骤输入，不复制完整项目历史。",
             "- 模型产物必须写入 expected_artifacts 指定路径，缺文件即失败。",
             "- 测试必须由 Local 真实执行并以退出码为准，模型不得自报 PASSED。",
             "- 模型价格、Token 与额度未知时保持 UNKNOWN；失败不自动重放。", "",
             "## 任务 DAG", ""]
    for s in tpl["stages"]:
        lines.append("- `%s` %s · %s%s" % (
            s["step_id"], s["title"], s["agent"],
            (" · " + s["model"]) if s["model"] else ""))
    return "\n".join(lines) + "\n"


def write_assets_manifest(template_id: str) -> dict:
    """Record the real source assets referenced by the template, without copying binaries."""
    tpl = get_template(template_id)
    src = WORKSPACE / tpl["source_dir"]
    manifest_path = src / "assets" / "ASSETS.json"
    if manifest_path.is_file():
        try:
            return json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except ValueError:
            pass
    return {"template_id": template_id, "assets": [],
            "note": "该模板未绑定外部资产；请在项目 assets/ 中放入自己的赛题/协议/测试资料。"}
