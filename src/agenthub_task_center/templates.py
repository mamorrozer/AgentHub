# -*- coding: utf-8 -*-
"""The four fixed workflow templates, as the task centre needs to describe them.

The authoritative definitions live in ``N04_workflows`` (``policy.py`` for the
contract, ``catalog.py`` / ``workflows/*.json`` for the DAG).  This module holds
a static mirror plus an optional live read of ``workflows/*.json``:

* the mirror is what a page can show when N04 is not on this machine;
* ``load(templates_dir)`` prefers the real files and reports a digest, so a
  changed template is visible instead of silently contradicted.

A step here is a *plan line*, not an execution record.  Execution records
always come from ``RESULT.json`` (``n04_tasks``).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

SELECTABLE = ("A_quick_fix", "B_parallel_dev", "C_software_testing", "D_release")

STATIC = {
    "A_quick_fix": {
        "title": "快速修复",
        "kind": "fix",
        "level": "L1",
        "review_required": False,
        "mode": "saver",
        "owned_prefixes": ["src/", "tests/"],
        "required_capabilities": ["file_write", "run"],
        "min_runtime_seconds": 30,
        "outbox_artifacts": ["RESULT.json", "PROJECT_REPORT.json", "PROJECT_REPORT.md"],
        "goal_hint": "修复定价模块的折扣顺序缺陷：先扣折扣再计税，并用真实 unittest 回归",
        "default_owned_files": ["src/pricing.py", "tests/test_pricing.py"],
        "planned": [
            {"step_id": "L04-W1", "title": "单 Worker 实现（载荷写入工作区）",
             "role": "implement", "agent": "vw-fix"},
            {"step_id": "L04-CHK", "title": "本地验证（run_tests --gate）",
             "role": "verify", "agent": "local"},
        ],
    },
    "B_parallel_dev": {
        "title": "并行开发",
        "kind": "build",
        "level": "L1",
        "review_required": True,
        "mode": "balanced",
        "owned_prefixes": ["src/", "tests/"],
        "required_capabilities": ["file_write", "run"],
        "min_runtime_seconds": 60,
        "outbox_artifacts": ["RESULT.json", "PROJECT_REPORT.json", "PROJECT_REPORT.md"],
        "goal_hint": "按统一接口契约并行新增 reporting 与 exports 两个独立模块，Local 回归后由单一集成者整合",
        "default_owned_files": ["src/reporting.py", "tests/test_reporting.py",
                                "src/exports.py", "tests/test_exports.py",
                                "src/__init__.py"],
        "planned": [
            {"step_id": "L04-LEAD", "title": "统一接口与分支计划", "role": "lead", "agent": "vw-impl"},
            {"step_id": "L04-T1", "title": "实现 reporting 模块与测试", "role": "implement", "agent": "vw-impl"},
            {"step_id": "L04-T2", "title": "实现 exports 模块与测试", "role": "tests", "agent": "vw-tests"},
            {"step_id": "L04-VERIFY", "title": "Local 回归（unittest discover --gate）", "role": "verify", "agent": "local"},
            {"step_id": "L04-REVIEW", "title": "独立审查并在通过后整合", "role": "review", "agent": "vw-integ"},
            {"step_id": "L04-SUM", "title": "汇总交付", "role": "summarize", "agent": "local"},
        ],
    },
    "C_software_testing": {
        "title": "软件测试",
        "kind": "test",
        "level": "L1",
        "review_required": False,
        "mode": "saver",
        "owned_prefixes": ["results/"],
        "required_capabilities": ["file_write", "run"],
        "min_runtime_seconds": 60,
        "outbox_artifacts": ["RESULT.json", "PROJECT_REPORT.json", "PROJECT_REPORT.md"],
        "goal_hint": "对定价模块执行需求分析、用例设计与真实测试取证",
        "default_owned_files": [],
        "planned": [
            {"step_id": "C-REQ", "title": "需求分析（requirement_analysis/v1）", "role": "implement", "agent": "vw-req"},
            {"step_id": "C-CASE", "title": "用例设计（test_case_design/v1）", "role": "tests", "agent": "vw-case"},
            {"step_id": "C-VALIDATE", "title": "按 N02 协议校验需求与用例", "role": "verify", "agent": "local"},
            {"step_id": "C-RUN", "title": "真实执行 unittest 并记录结果", "role": "verify", "agent": "local"},
            {"step_id": "C-DEFECT", "title": "从真实日志提取缺陷证据", "role": "verify", "agent": "local"},
            {"step_id": "C-REPORT", "title": "生成测试报告", "role": "summarize", "agent": "local"},
        ],
    },
    "D_release": {
        "title": "版本发行",
        "kind": "release",
        "level": "L2",
        "review_required": True,
        "mode": "balanced",
        "owned_prefixes": ["release/", "src/", "tests/", "docs/", "results/",
                           "VERSION", "README.md"],
        "required_capabilities": ["file_write", "run", "review"],
        "min_runtime_seconds": 90,
        "outbox_artifacts": ["RESULT.json", "PROJECT_REPORT.json", "PROJECT_REPORT.md"],
        "goal_hint": "冻结源码、针对性测试、隐私检查、打包并生成发布草稿（不 push）",
        "default_owned_files": ["release/**"],
        "planned": [
            {"step_id": "D-FREEZE", "title": "冻结源码摘要", "role": "implement", "agent": "vw-pack"},
            {"step_id": "D-TESTS", "title": "针对性测试", "role": "verify", "agent": "local"},
            {"step_id": "D-PRIVACY", "title": "隐私与凭据检查", "role": "verify", "agent": "local"},
            {"step_id": "D-PACK", "title": "可复现打包", "role": "implement", "agent": "vw-pack"},
            {"step_id": "D-MANIFEST", "title": "生成包清单", "role": "verify", "agent": "local"},
            {"step_id": "D-REVIEW", "title": "独立审查", "role": "review", "agent": "vw-integ"},
            {"step_id": "D-DRAFT", "title": "生成发布草稿（不 push）", "role": "implement", "agent": "vw-pack"},
            {"step_id": "D-SUM", "title": "汇总交付", "role": "summarize", "agent": "local"},
        ],
    },
}

L0_PLAN = [
    {"step_id": "STEP-01", "title": "需求条目抽取（requirements.json）",
     "role": "verify", "agent": "local"},
    {"step_id": "STEP-02", "title": "固定算术自检（synthetic_check.json）",
     "role": "verify", "agent": "local"},
]


class TemplateError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _digest(payload) -> str:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load(templates_dir: Path | None) -> dict:
    """Return the template table, preferring the real N04 workflow files."""
    table = {name: dict(STATIC[name]) for name in SELECTABLE}
    source = "mirror"
    if templates_dir and Path(templates_dir).is_dir():
        found = 0
        for name in SELECTABLE:
            path = Path(templates_dir) / ("%s.json" % name)
            if not path.is_file():
                continue
            try:
                doc = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            found += 1
            steps = []
            if doc.get("steps"):
                for step in doc["steps"]:
                    steps.append({"step_id": step.get("step_id"),
                                  "title": step.get("title"),
                                  "role": step.get("role"),
                                  "agent": step.get("agent")})
            else:
                lead = doc.get("clients") or []
                lead_agent = next((c.get("client") for c in lead
                                   if "lead" in (c.get("roles") or [])), "local")
                steps.append({"step_id": "L04-LEAD", "title": "统一接口与分支计划",
                              "role": "lead", "agent": lead_agent})
                for track in doc.get("tracks") or []:
                    steps.append({"step_id": "L04-%s" % track.get("track_id"),
                                  "title": track.get("title"),
                                  "role": track.get("role"),
                                  "agent": (track.get("candidates") or ["local"])[0]})
                if doc.get("verify"):
                    steps.append({"step_id": "L04-VERIFY", "title": "Local 回归",
                                  "role": "verify", "agent": "local"})
                if (doc.get("review") or {}).get("required"):
                    steps.append({"step_id": "L04-REVIEW", "title": "独立审查",
                                  "role": "review", "agent": "vw-integ"})
                steps.append({"step_id": "L04-SUM", "title": "汇总交付",
                              "role": "summarize", "agent": "local"})
            if steps:
                table[name]["planned"] = steps
            table[name]["workflow_file"] = path.name
            table[name]["workflow_digest"] = _digest(doc)
        if found:
            source = "n04-workflows"
    return {"schema": "agenthub.taskcenter.templates/1", "source": source,
            "templates": table, "selectable": list(SELECTABLE),
            "l0_plan": list(L0_PLAN)}


def get(table: dict, template: str) -> dict:
    item = (table.get("templates") or {}).get(template)
    if not item:
        raise TemplateError("TEMPLATE_UNKNOWN", "未知模板：%s" % template)
    return item


def planned_steps(table: dict, template: str, mode: str = "WORKFLOW") -> list:
    if mode != "WORKFLOW" or template in ("L0_deterministic", "", None):
        return list(table.get("l0_plan") or L0_PLAN)
    return list(get(table, template)["planned"])


def form_spec(table: dict) -> dict:
    """Defaults the draft form fills in for each template."""
    out = {}
    for name in SELECTABLE:
        item = get(table, name)
        out[name] = {
            "template": name,
            "title": item["title"],
            "kind": item["kind"],
            "level": item["level"],
            "review_required": bool(item["review_required"]),
            "goal_hint": item["goal_hint"],
            "required_capabilities": list(item["required_capabilities"]),
            "outbox_artifacts": list(item["outbox_artifacts"]),
            "min_runtime_seconds": int(item["min_runtime_seconds"]),
            "owned_prefixes": list(item["owned_prefixes"]),
            "default_owned_files": list(item.get("default_owned_files") or []),
            "planned": item["planned"],
        }
    return out
