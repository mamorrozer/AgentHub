# -*- coding: utf-8 -*-
"""The four engineering workflow entry points.

These are *entries*, not a scheduler: picking one prefills the goal box with the
template id and shows what the template will do.  Execution still runs through
the existing planner/controller and the existing approval gates.  When N04 is
not merged the entries stay visible but honestly labelled ``not_integrated``.
"""
from __future__ import annotations

import json

from . import paths

SCHEMA = "agenthub.ux.workflows/1"

FALLBACK = {
    "A_quick_fix": {
        "title": "快速修复",
        "summary": "定位单个缺陷、改一处、跑一次真实回归；不强制独立审查。",
        "stages": ["定位", "修复", "回归取证"],
        "choose_when": "一个已知原因的小 bug，或一个文件内的小改动。",
        "requires": ["项目已初始化", "本地测试命令可运行"],
    },
    "B_parallel_dev": {
        "title": "并行开发",
        "summary": "两条互不重叠的改动轨道同时推进，再合并回归。",
        "stages": ["拆轨道", "并行实现", "合并回归"],
        "choose_when": "两个模块可同时改，且文件所有权不重叠。",
        "requires": ["明确的文件所有权", "共享状态锁（N04）"],
    },
    "C_software_testing": {
        "title": "软件测试",
        "summary": "需求分析 → 用例设计 → 真实执行取证 → 缺陷清单。",
        "stages": ["需求分析", "用例设计", "真实执行", "缺陷报告"],
        "choose_when": "要交付测试证据，而不是只跑一次现有测试。",
        "requires": ["可运行的项目", "测试命令与期望结果"],
    },
    "D_release": {
        "title": "版本发行",
        "summary": "冻结源码、定向测试、隐私检查、打包并生成本地发布草稿（不 push）。",
        "stages": ["冻结", "定向测试", "打包", "发布草稿"],
        "choose_when": "要给一个可交付的版本包，而不是改代码。",
        "requires": ["版本号与变更说明", "发布范围清单"],
    },
}

ORDER = ["A_quick_fix", "B_parallel_dev", "C_software_testing", "D_release"]


def _templates() -> tuple[dict, str]:
    try:
        from n04_workflows import catalog  # type: ignore
        data = getattr(catalog, "TEMPLATES", None)
        if isinstance(data, dict) and data:
            return data, "n04_catalog"
    except Exception:  # noqa: BLE001 - N04 not merged
        pass
    return {}, "fallback"


def entries() -> list[dict]:
    templates, source = _templates()
    items = []
    for key in ORDER:
        base = FALLBACK[key]
        live = templates.get(key) or {}
        stages = live.get("stages") or base["stages"]
        if isinstance(stages, list):
            labels = []
            for stage in stages:
                if isinstance(stage, dict):
                    labels.append(str(stage.get("title") or stage.get("id") or stage))
                else:
                    labels.append(str(stage))
            stages = labels
        items.append({
            "id": key.split("_")[0],
            "template": key,
            "title": live.get("title") or base["title"],
            "summary": live.get("summary") or base["summary"],
            "stages": stages,
            "choose_when": base["choose_when"],
            "requires": base["requires"],
            "ready": bool(templates),
            "status": "ready" if templates else "not_integrated",
            "start_url": "/?view=home&template=%s" % key,
            "cli": ("python -m n04_workflows.cli run --batch <batch> --dry-run"
                    if templates else "python personal/cli.py --project <project> plan"),
            "note": ("模板来自 N04 catalog" if templates else
                     "N04 未合并：入口可见，执行仍走现有 planner（没有并行/发行模板）"),
        })
    return items


def summary() -> dict:
    templates, source = _templates()
    items = entries()
    return {
        "schema": SCHEMA,
        "available": bool(templates),
        "source": source,
        "count": len(items),
        "items": items,
        "policy": ("选模板只是预填目标；执行仍需要项目、计划与本地审批。"
                   "面板不提供预算授予或远程任务批准。"),
    }


def describe() -> str:
    lines = []
    for item in entries():
        lines.append("%s（%s）· %s" % (item["title"], item["template"], item["status"]))
        lines.append("  何时用：%s" % item["choose_when"])
        lines.append("  阶段：%s" % " → ".join(item["stages"]))
    return "\n".join(lines)
