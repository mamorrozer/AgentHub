# -*- coding: utf-8 -*-
"""Natural-language requirement analyzer and 5-workflow matcher."""
from __future__ import annotations

import re
from typing import Any

from .baseline import import_templates
from .schema import REQUIREMENT_ANALYSIS_SCHEMA

_CONSTRAINT_HINTS = (
    "不得", "不能", "禁止", "必须", "仅", "只", "不连接", "标准库", "超时", "预算",
    "must", "never", "only", "without", "constraint", "timeout", "budget", "stdlib",
)
_ACCEPTANCE_HINTS = (
    "覆盖", "通过", "退出码", "验证", "审查", "交付", "报告", "支持", "测试",
    "pass", "exit code", "verify", "review", "coverage", "support",
)


def _split_clauses(goal: str) -> list[str]:
    parts = re.split(r"[。；;\n]+|(?:\s*,\s*|\s*，\s*)", goal.strip())
    return [p.strip(" -*•\t") for p in parts if p.strip(" -*•\t")]


def analyze_requirements(goal: str, project_index: dict[str, Any]) -> dict[str, Any]:
    """Extract objectives, constraints, acceptance criteria, missing info, and complexity."""
    goal_text = str(goal or "").strip()
    lower = goal_text.lower()
    signals = project_index.get("signals") or {}
    clauses = _split_clauses(goal_text)

    objectives = [c for c in clauses if not any(h in c.lower() for h in _CONSTRAINT_HINTS)][:8]
    if not objectives and goal_text:
        objectives = [goal_text]

    constraints = [c for c in clauses if any(h in c.lower() for h in _CONSTRAINT_HINTS)][:6]
    constraints.extend([
        "严禁伪造测试结果或由生成者自评通过，必须由 local 执行确定性验证",
        "不启用付费超额，不默认选用 Opus 或 Codex/OpenAI 模型",
    ])

    acceptance_criteria = [
        c for c in clauses if any(h in c.lower() for h in _ACCEPTANCE_HINTS)
    ][:6]
    if not acceptance_criteria:
        acceptance_criteria = ["所有声明的预期产物真实生成且通过本地验证与独立审查"]

    missing_info: list[str] = []
    if signals.get("is_empty_project") and not signals.get("has_readme"):
        missing_info.append("当前工程目录为空且缺少 README/接口文档，需在首步补充接口契约")
    if not signals.get("has_tests") and not signals.get("is_empty_project"):
        missing_info.append("工程中尚未发现现成测试目录或测试文件，需确定测试入口与框架")
    if ("协议" in goal_text or "protocol" in lower or signals.get("has_embedded_code")) and not signals.get("has_protocol_docs") and not signals.get("assets"):
        missing_info.append("嵌入式/协议目标未检测到明确的协议规范文档，需先确认帧格式与错误码定义")
    if len(goal_text) < 15:
        missing_info.append("自然语言目标较简短，建议确认具体的交付模块名与验收命令")

    complex_markers = (
        "嵌入式", "协议", "uart", "spi", "can", "modbus", "crc", "状态机", "量化", "npu",
        "并发", "多模块", "架构", "从零", "embedded", "protocol", "quantiz", "architecture",
    )
    is_complex = (
        any(m in lower for m in complex_markers)
        or bool(signals.get("has_embedded_code"))
        or bool(signals.get("has_ai_model_code"))
        or len(project_index.get("source_files") or []) >= 4
        or bool(signals.get("is_empty_project"))
    )
    complexity = "complex" if is_complex else ("moderate" if len(clauses) >= 3 else "simple")
    recommended_planner_model = "gemini-4-neon-medium" if complexity == "complex" else "gemini-4-hydrogen-high"

    return {
        "schema": REQUIREMENT_ANALYSIS_SCHEMA,
        "goal_summary": goal_text,
        "objectives": objectives,
        "constraints": list(dict.fromkeys(constraints)),
        "acceptance_criteria": list(dict.fromkeys(acceptance_criteria)),
        "missing_info": missing_info,
        "complexity": complexity,
        "domain_signals": {
            "is_empty_project": bool(signals.get("is_empty_project")),
            "languages": signals.get("languages", []),
            "has_tests": bool(signals.get("has_tests")),
            "has_embedded_code": bool(signals.get("has_embedded_code")),
            "has_protocol_docs": bool(signals.get("has_protocol_docs")),
            "has_ai_model_code": bool(signals.get("has_ai_model_code")),
        },
        "recommended_planner_model": recommended_planner_model,
    }


def match_workflow(
    goal: str,
    project_index: dict[str, Any],
    analysis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score and match the 5 existing AgentHub workflows against goal + project signals."""
    templates_mod = import_templates()
    tpls = templates_mod.TEMPLATES
    text = str(goal or "").lower()
    signals = project_index.get("signals") or {}
    langs = set(signals.get("languages") or [])

    scores: dict[str, float] = {tid: 0.1 for tid in tpls}
    reasons: dict[str, list[str]] = {tid: [] for tid in tpls}

    # 01: embedded software testing
    if signals.get("has_embedded_code") or signals.get("has_protocol_docs") or "c_cpp" in langs:
        scores["01_embedded_software_testing"] += 0.45
        reasons["01_embedded_software_testing"].append("检测到 C/C++ 或嵌入式/协议工程特征")
    if any(k in text for k in ("嵌入式", "协议", "uart", "spi", "i2c", "can", "crc", "帧", "mcu", "embedded", "protocol", "测试方案")):
        scores["01_embedded_software_testing"] += 0.45
        reasons["01_embedded_software_testing"].append("目标包含嵌入式通信协议或主机侧测试方案关键词")

    # 05: embedded AI
    if signals.get("has_ai_model_code") or any(k in text for k in ("量化", "推理", "模型部署", "k230", "onnx", "tflite", "npu", "tensor", "embedded ai")):
        scores["05_embedded_ai_projects"] += 0.85
        reasons["05_embedded_ai_projects"].append("检测到嵌入式 AI / 量化 / 推理关键词或资产")

    # 03: bug repro & regression
    if any(k in text for k in ("bug", "缺陷", "修复", "回归", "复现", "fix", "regression", "crash", "报错", "补充测试")):
        scores["03_bug_repro_regression"] += 0.5
        reasons["03_bug_repro_regression"].append("目标明确要求缺陷定位、修复或回归测试")
    if not signals.get("is_empty_project") and "python" in langs:
        scores["03_bug_repro_regression"] += 0.25
        reasons["03_bug_repro_regression"].append("工程中已存在 Python 源码")

    # 04: code review & repair
    if any(k in text for k in ("审查", "review", "重构", "静态检查", "审计", "代码质量")):
        scores["04_code_review_repair"] += 0.45
        reasons["04_code_review_repair"].append("目标包含独立代码审查或质量整改要求")
    if not signals.get("is_empty_project") and signals.get("has_tests"):
        scores["04_code_review_repair"] += 0.15

    # 02: python / general software dev
    if signals.get("is_empty_project"):
        scores["02_python_general_dev"] += 0.55
        reasons["02_python_general_dev"].append("目标目录为空项目，适合从需求到交付的通用开发流")
    if any(k in text for k in ("从零", "新项目", "cli", "工具", "实现", "开发", "python", "build", "create")):
        scores["02_python_general_dev"] += 0.35
        reasons["02_python_general_dev"].append("目标包含新功能/新项目实现关键词")

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    best_id, best_score = ranked[0]
    best_tpl = tpls[best_id]
    return {
        "template_id": best_id,
        "title": best_tpl["title"],
        "summary": best_tpl["summary"],
        "match_score": round(min(1.0, best_score), 3),
        "match_reasons": reasons[best_id] or ["综合项目特征与目标语义匹配"],
        "all_scores": {tid: round(min(1.0, sc), 3) for tid, sc in ranked},
        "baseline_stages": [dict(s) for s in best_tpl["stages"]],
    }
