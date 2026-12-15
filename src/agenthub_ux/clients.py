# -*- coding: utf-8 -*-
"""AI client connection status + guided next steps.

Reads N03's exported panel document when the integrator ships it.  Without it
the layer reports ``source: unavailable`` and shows the built-in wizard steps
instead of inventing a health state.

The wizard never accepts, displays or stores a credential, and never grants a
real-model approval: the last step always happens on the local console.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import identity, paths

SCHEMA = "agenthub.ux.clients/1"

GATES_ORDER = ["autostart", "real_model_request", "credential", "file_write"]

WIZARD = [
    {"id": "pick", "title": "1. 选一个客户端",
     "detail": "Codex / Claude Code / Gemini CLI / DeepSeek / 本地模型。一个项目只绑定一个主客户端。"},
    {"id": "project-config", "title": "2. 生成项目级 MCP 配置",
     "command": "python -m agenthub_n03 mcp generate --client <client> --project-dir <project>",
     "detail": "只写项目目录；全局配置与凭据存储被拒绝。"},
    {"id": "credential", "title": "3. 本机配置凭据",
     "command": "python -m agenthub_n03 credentials show --client <client>",
     "detail": "向导只显示“是否已配置”，不读取也不保存密钥。"},
    {"id": "verify", "title": "4. 规划一次真实校验（需独立批准）",
     "command": "python -m agenthub_n03 verify plan --client <client> --probe-help",
     "detail": "真实模型请求只在本机命令行批准；面板没有批准入口。"},
    {"id": "status", "title": "5. 回读状态",
     "command": "python -m agenthub_n03 diagnose --json",
     "detail": "把输出粘回本页即可核对；状态不会自动变绿。"},
]


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _row_from_n03(client: dict) -> dict:
    gates = client.get("gates") or {}
    warnings = client.get("warnings") or []
    auth = client.get("auth") or {}
    return {
        "key": client.get("key"),
        "name": client.get("display_name") or client.get("key"),
        "family": client.get("family"),
        "installed": bool(client.get("installed")),
        "cli_usable": bool(client.get("cli_usable")),
        "version": client.get("version") or "",
        "readiness": client.get("readiness") or "UNKNOWN",
        "auth": auth.get("state") or "UNKNOWN",
        "billing": auth.get("billing") or "unknown",
        "verified": bool(client.get("execution_verified")),
        "gates": {k: gates.get(k, "UNKNOWN") for k in GATES_ORDER},
        "entry": client.get("selected_entry") or "",
        "warnings": warnings,
    }


def summary(project: str | None = None) -> dict:
    doc = _read(paths.n03_config())
    if isinstance(doc, dict) and isinstance(doc.get("clients"), list):
        summary_doc = doc.get("summary") or {}
        rows = [_row_from_n03(c) for c in doc["clients"] if isinstance(c, dict)]
        actions = [a for a in (doc.get("actions") or []) if isinstance(a, dict)]
        installed = sum(1 for r in rows if r["installed"])
        verified = sum(1 for r in rows if r["verified"])
        return {
            "schema": SCHEMA,
            "source": "n03_panel_config",
            "generated_at": doc.get("generated_at") or "",
            "available": True,
            "counts": {"total": len(rows), "installed": installed, "verified": verified},
            "installed": installed,
            "execution_verified": verified,
            "verdict": summary_doc.get("verdict") or "UNKNOWN",
            "errors": summary_doc.get("errors"),
            "warnings": summary_doc.get("warnings"),
            "model_requests": doc.get("model_requests", "not_run"),
            "global_config_written": doc.get("global_config_written", False),
            "items": rows,
            "actions": actions,
            "wizard": WIZARD,
            "panel_rule": "面板只显示状态与命令；批准与凭据都在本机命令行完成。",
        }

    # Fallback: the core client catalog, if this tree has one.
    try:
        from personal.panel import client_catalog  # type: ignore
        catalog = client_catalog.catalog("balanced") if hasattr(client_catalog, "catalog") else None
    except Exception:  # noqa: BLE001
        catalog = None
    if isinstance(catalog, dict) and catalog.get("clients"):
        rows = []
        for item in catalog["clients"]:
            auth_doc = item.get("auth") if isinstance(item.get("auth"), dict) else {}
            billing_doc = item.get("billing") if isinstance(item.get("billing"), dict) else {}
            rows.append({
                "key": item.get("agent") or item.get("key") or item.get("id"),
                "name": item.get("label") or item.get("name") or item.get("agent"),
                "family": item.get("agent") or item.get("family") or "",
                "installed": bool(item.get("installed")),
                "cli_usable": bool(item.get("installed")),
                "version": item.get("version") or "UNKNOWN",
                "readiness": item.get("status") or item.get("state") or "UNKNOWN",
                "auth": auth_doc.get("state") or "UNKNOWN",
                "auth_label": auth_doc.get("label") or "",
                "billing": billing_doc.get("source") or "unknown",
                "verified": bool(item.get("online_verified")),
                "gates": {k: "UNKNOWN" for k in GATES_ORDER},
                "entry": item.get("executable") or item.get("path") or "",
                "warnings": [item["block_reason"]] if item.get("block_reason") else [],
            })
        installed = sum(1 for r in rows if r["installed"])
        verified = sum(1 for r in rows if r["verified"])
        return {"schema": SCHEMA, "source": "core_catalog", "available": True,
                "counts": {"total": len(rows), "installed": installed, "verified": verified},
                "installed": installed, "execution_verified": verified,
                "verdict": "INSTALLED_CLI_READY" if installed else "UNVERIFIED",
                "items": rows, "actions": [],
                "wizard": WIZARD,
                "panel_rule": "目录来自核心清单与本机数据根证据；面板不替代命令行授权与审批。"}

    return {"schema": SCHEMA, "source": "unavailable", "available": False,
            "counts": {"total": 0, "installed": 0, "verified": 0},
            "installed": 0, "execution_verified": 0, "verdict": "UNKNOWN",
            "items": [], "actions": [], "wizard": WIZARD,
            "fix": "集成 N03（panel/n03_panel_config.json 或 agenthub_n03）后此处可用",
            "panel_rule": "没有状态就不显示“已连接”。"}
