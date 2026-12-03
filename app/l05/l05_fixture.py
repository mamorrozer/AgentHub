# -*- coding: utf-8 -*-
"""Fixture data source for L05 UI validation.

A fixture response is always ``mode=fixture`` / ``data_state=fixture`` and all
actions are simulated.  This module never imports a core module, never writes a
ledger and never starts a process.
"""
from __future__ import annotations

import copy

from . import l05_core, l05_paths

_DOC = None

LIMITATIONS = [
    "FIXTURE：本页全部为合成数据，用于验证八页界面与接口契约。",
    "Fixture 不进入 LIVE 状态、不写预算账本、不启动 Worker / 浏览器 / VM。",
    "真实数值请切换 LIVE；LIVE 下未实现能力显示“不可用/未配置”。",
]


def load() -> dict:
    global _DOC
    if _DOC is None:
        doc = l05_core.read_json(l05_paths.FIXTURE_DIR / "l05_fixture.json", {})
        if not isinstance(doc, dict) or not isinstance(doc.get("views"), dict):
            raise ValueError("fixture 文件缺失或结构不正确")
        _DOC = doc
    return _DOC


def _matrix() -> list:
    states = [
        ("L01", "Worker 能力与状态", "fixture", "合成客户端矩阵；不请求真实 Worker"),
        ("L02", "Workspace / Computer Use", "fixture", "合成桌面会话；非真实截图"),
        ("L03", "Browser / Local Bridge", "fixture", "合成浏览器会话；未连接桥接"),
        ("L04", "协作调度 / 成本画像", "fixture", "合成调用量与费用；不写账本"),
        ("L05", "综合控制台", "fixture", "Fixture 界面，仅用于验收"),
    ]
    return [{"id": i, "label": l, "state": s, "source": "fixture/l05_fixture.json",
             "detail": d} for i, l, s, d in states]


def view(name: str, project: str | None = None) -> dict:
    doc = load()
    entry = (doc.get("views") or {}).get(name)
    if not entry:
        raise KeyError("fixture 缺少视图: %s" % name)
    summary = copy.deepcopy(entry.get("summary") or {})
    blocks = copy.deepcopy(entry.get("blocks") or {})
    if project:
        summary["project"] = project
        if isinstance(blocks.get("current"), dict):
            blocks["current"]["project"] = project
    blocks["l05"] = {"matrix": _matrix(), "guard": "fixture=true；未连接核心",
                     "session_registry": {"registered": 2, "authorized": 2}}
    actions = {
        "workspace": [
            {"id": "pause", "label": "暂停", "path": "/api/l05/workspace/control", "enabled": True},
            {"id": "resume", "label": "继续", "path": "/api/l05/workspace/control", "enabled": True},
            {"id": "stop", "label": "停止", "path": "/api/l05/workspace/control", "enabled": True},
        ],
    }.get(name, [])
    return l05_core.envelope(
        name, "fixture", "fixture",
        {"kind": "fixture", "detail": "fixture/l05_fixture.json（合成）"},
        summary, blocks,
        capabilities=[
            l05_core.capability("fixture", "Fixture 数据", "fixture",
                                "仅用于 UI 验证；不连接真实 Worker、模型或虚拟机"),
        ],
        limitations=LIMITATIONS,
        actions=actions,
        provenance=l05_core.provenance("fixture", [], [], ["all"], fixture=True),
    )


def bootstrap(state_token: str = "") -> dict:
    doc = load()
    return {
        "schema": "agenthub.l05.bootstrap/1",
        "version": "0.5.0-l05-fixture",
        "mode": "fixture",
        "data_state": "fixture",
        "generated_at": l05_core.now_iso(),
        "views": ["home", "ai", "tasks", "workspace", "cost", "files", "history", "settings"],
        "settings": {"schema": "agenthub.l05.settings/1", "ui_mode": "basic",
                     "default_view": "home", "updated_at": l05_core.now_iso()},
        "projects": copy.deepcopy((doc.get("views", {}).get("home", {}).get("blocks", {})
                                  .get("projects") or [])),
        "current": doc.get("project") or "fixture/demo-pay",
        "services": [],
        "security": {"state_token": state_token, "token_header": "X-L05-Token",
                     "origin_required": True, "session_cookie": "l05_session"},
        "approval": {"owner": "fixture-owner", "pending": 1},
        "runtime": {"python": "fixture", "data_root": "<FIXTURE>",
                    "core_root": "<NONE>"},
        "limitations": LIMITATIONS,
    }


def action(name: str, payload: dict) -> dict:
    doc = load()
    common = {"fixture": True, "simulated": True, "ledger_written": False}
    if name == "plan":
        steps = [
            {"step_id": "STEP-01", "title": "读取需求与验收契约", "agent": "local",
             "role": "requirements", "status": "PENDING"},
            {"step_id": "STEP-02", "title": "实现了对账器", "agent": "antigravity",
             "role": "implement", "status": "PENDING"},
        ]
        return {**common, "project": "fixture/demo-pay", "steps": steps,
                "note": "Fixture 模拟计划；不创建工程、不启动任务。"}
    if name == "execute":
        return {**common, "project": payload.get("project") or "fixture/demo-pay",
                "run": {"run_id": "run_fixture_sim", "pid": 0, "simulated": True},
                "note": "Fixture 模拟执行；没有启动任何进程。"}
    if name == "task/control":
        return {**common, "project": payload.get("project") or "fixture/demo-pay",
                "action": payload.get("control"), "note": "Fixture 模拟；不操作真实调度器。"}
    if name == "workspace/control":
        env_id = str(payload.get("kind") or payload.get("environment") or "")
        act = str(payload.get("action") or "")
        for env in doc["views"]["workspace"]["blocks"]["environments"]:
            if env["id"] != env_id:
                continue
            env["state"] = {"pause": "paused", "resume": "connected",
                            "stop": "stopped"}.get(act)
            if not env["state"]:
                raise ValueError("未知工作区操作: %s" % act)
            return {**common, "environment": env_id, "state": env["state"],
                    "note": "Fixture 模拟，不操作真实进程或虚拟机。"}
        raise ValueError("未知环境: %s" % env_id)
    if name in ("files/revoke", "files/restore"):
        target = str(payload.get("project") or "")
        for row in doc["views"]["files"]["blocks"]["projects"]:
            if row["project"] == target:
                row["authorized"] = name == "files/restore"
                row["revoked"] = name == "files/revoke"
                row["auth_state"] = "revoked" if name == "files/revoke" else "authorized"
                return {**common, "project": target, "authorized": row["authorized"],
                        "note": "Fixture 模拟；不调用核心授权层，不改真实策略。"}
        raise ValueError("未知项目: %s" % target)
    if name == "settings/mode":
        mode = str(payload.get("ui_mode") or "basic")
        if mode not in ("basic", "advanced"):
            raise ValueError("ui_mode 只能是 basic 或 advanced")
        doc["views"]["settings"]["blocks"]["ui"]["ui_mode"] = mode
        return {**common, "ui_mode": mode, "note": "Fixture 模拟；不写真实设置。"}
    if name == "budget/request":
        return {**common, "request": {"id": "BR-FIXTURE", "status": "pending",
                                      "amount": payload.get("amount"), "client": payload.get("client")},
                "approval_code": "FIXTURE", "note": "Fixture 模拟；不写账本。"}
    if name == "budget/approve":
        return {**common, "request_id": "BR-FIXTURE", "granted": payload.get("amount"),
                "note": "Fixture 模拟；未调用 quota.grant，未写账本。"}
    if name in ("budget/reject",):
        return {**common, "request_id": payload.get("request_id"), "status": "rejected"}
    if name == "history/resume":
        return {**common, "session": {"id": payload.get("session") or "SES-FIXTURE"},
                "resume": {"draft_id": "DRAFT-FIXTURE", "pending": ["STEP-02"]}}
    if name == "history/handoff":
        return {**common, "content": doc["views"]["history"]["blocks"]["handoff"]["preview"],
                "note": "Fixture 模拟；不写文件。"}
    if name == "project/open":
        return {**common, "project": payload.get("project")}
    raise ValueError("未知 Fixture 操作: %s" % name)
