# -*- coding: utf-8 -*-
"""One product identity for AgentHub v0.4.0-preview.

The top-level version is the only product version; module versions stay
sub-versions and are never presented as separate products.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import BUILD_ID, CHANNEL, VERSION
from . import data_root

ROOT = Path(__file__).resolve().parents[1]

# Registered S-modules: id -> (label, version, package, state)
COMPONENTS = {
    "S02": {"label": "AI 协作任务中心", "version": "0.3.0-s02",
            "package": "agenthub_task_center", "role": "任务状态 / 草稿 / 报告"},
    "S03": {"label": "多项目接入与权限", "version": "0.3.0-s03",
            "package": "agenthub_projects", "role": "项目 registry / 授权预览"},
    "S04": {"label": "多模型成本路由", "version": "1.0.0",
            "package": "agenthub_model_router", "role": "模型路由预览（opt-in）"},
    "S05": {"label": "浏览器工作空间", "version": "0.1.0",
            "package": "modules.s05_browser_workspace.agenthub_browser_workspace",
            "role": "独立浏览器 profile（复用 K06）"},
    "S06": {"label": "项目记忆与上下文", "version": "0.3.0-s06",
            "package": "agenthub_context", "role": "任务书 / 上下文包"},
    "S07": {"label": "软件测试工作台", "version": "0.3.0-s07",
            "package": "agenthub_testing", "role": "测试设计 / 执行 / 缺陷"},
    "S08": {"label": "独立桌面工作台", "version": "0.1.0",
            "package": "modules.s08_desktop_workspace.agenthub_desktop_workspace",
            "role": "桌面控制（复用 L02）"},
    "S09": {"label": "自举开发与集成", "version": "1.0.0",
            "package": "agenthub_devops", "role": "补丁/冲突/合并计划"},
}

DEFAULT_POLICY = {
    "online_workers": {
        "enabled": False,
        "count": 0,
        "rule": "所有在线 Worker 默认关闭；本版本不启动任何在线 Worker",
    },
    "online_budget": {
        "limit": 0,
        "currency": "CNY",
        "rule": "默认在线预算 0；任何付费调用需另行人工授权",
    },
    "model_router": {
        "enabled_by_default": False,
        "opt_in_file": ".agenthub_personal/model_router.json",
        "rule": "S04 默认 BYPASS；opt-in 后仍必须经过 L01 / N05 / personal.quota",
    },
    "permissions": {
        "web_approve": False,
        "web_budget": False,
        "rule": "网页不能审批、授予预算或执行；只展示本地 CLI 命令",
    },
    "scheduling": {
        "priority_depends_on": "plan_metadata",
        "rule": "priority / depends_on 未经 N04 实际调度验证前不标为可执行能力",
    },
}

STATUS_MAP = {
    "S02": "done-with-disclosed-incident",
    "S03": "complete",
    "S04": "offline-accepted-gate-closed",
    "S05": "passed",
    "S06": "completed-with-known-limits",
    "S07": "pass-with-1-blocked-case",
    "S08": "simulated-guest",
    "S09": "completed-with-exclusions",
}


def _module_available(package: str) -> bool:
    if package.startswith("modules."):
        return True
    return (ROOT / package.split(".")[0]).is_dir()


def components() -> list:
    rows = []
    for mid in sorted(COMPONENTS):
        meta = COMPONENTS[mid]
        rows.append({
            "id": mid,
            "label": meta["label"],
            "version": meta["version"],
            "role": meta["role"],
            "package": meta["package"],
            "installed": _module_available(meta["package"]),
            "acceptance": STATUS_MAP.get(mid, ""),
        })
    return rows


def _version_json() -> dict:
    path = ROOT / "VERSION.json"
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def build() -> dict:
    """The single identity block every surface reads."""
    data = data_root.describe()
    return {
        "schema": "agenthub.integration.identity/1",
        "product": "AgentHub",
        "version": VERSION,
        "build_id": BUILD_ID,
        "channel": CHANNEL,
        "baseline": {"version": "0.3.0-dev", "build_id": "v030-20261203-S01"},
        "python": {"requires": ">=3.10,<3.14", "tested": "3.12.10"},
        "data_root": data,
        "program_root_readonly": True,
        "components": components(),
        "policy": DEFAULT_POLICY,
        "release_schema": _version_json().get("schema", "agenthub.release/1"),
        "rule": "一个统一产品：顶层 version 是唯一产品版本，模块版本只是子版本。",
    }
