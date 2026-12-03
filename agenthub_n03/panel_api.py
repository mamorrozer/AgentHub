# -*- coding: utf-8 -*-
"""Stable JSON interface consumed by the Panel.

The document contains no credential value, no auth-file content and no global
config path.  It is safe to persist under ``panel/`` and to render as-is.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .diagnostics import static_findings, summary as finding_summary
from .inventory import scan
from .policy import mode_view
from .util import utc_now, write_json_atomic

SCHEMA = "agenthub.n03.panel-config/1"


def _actions(records: list[dict], findings: list[dict]) -> list[dict]:
    actions = []
    keys = {item.get("client") for item in findings if item.get("code") == "CREDENTIAL_MISSING"}
    if "deepseek" in keys:
        actions.append({
            "id": "configure_deepseek_credentials",
            "label": "配置 DeepSeek 本机凭据",
            "client": "deepseek",
            "command": "python -m agenthub_n03 credentials show --client deepseek",
            "safety": "local-only; the wizard never accepts or stores the key",
        })
    if any(item.get("code") == "BROKEN_SHIM" for item in findings):
        actions.append({
            "id": "repair_broken_client",
            "label": "修复失效客户端 shim",
            "client": next(item["client"] for item in findings if item["code"] == "BROKEN_SHIM"),
            "command": "python -m agenthub_n03 scan --probe --json",
            "safety": "read-only; no reinstall is performed by the wizard",
        })
    if any(item.get("code") == "DUPLICATE_INSTALL" for item in findings):
        actions.append({
            "id": "review_duplicate_install",
            "label": "核对重复安装",
            "command": "python -m agenthub_n03 diagnose --json",
            "safety": "the wizard never deletes an installation",
        })
    actions.append({
        "id": "generate_project_mcp",
        "label": "生成项目级 MCP 配置",
        "command": "python -m agenthub_n03 mcp generate --client claude-code --project-dir <project>",
        "safety": "project-scoped only; global config is refused",
    })
    actions.append({
        "id": "plan_real_verification",
        "label": "规划一次独立批准的真实校验",
        "command": "python -m agenthub_n03 verify plan --client <client> --probe-help",
        "safety": "plan only; execution needs a separate approval file",
    })
    return actions


def build(*, probe: bool = False, scan_document: dict | None = None) -> dict:
    document = scan_document or scan(probe=probe)
    findings = static_findings(document)
    records = []
    for item in document.get("clients") or []:
        provider = item.get("provider") or {}
        records.append({
            "key": item.get("key"),
            "display_name": item.get("display_name"),
            "family": item.get("family"),
            "kind": item.get("kind"),
            "installed": bool(item.get("installed")),
            "cli_usable": bool(item.get("selected")) or item.get("kind") == "local",
            "version": item.get("version"),
            "readiness": item.get("readiness_level"),
            "shim_status": item.get("shim_status"),
            "auth": {
                "provider_type": provider.get("provider_type"),
                "state": item.get("auth_state"),
                "billing": provider.get("billing"),
                "values_read": False,
            },
            "capability_state": item.get("capability_state"),
            "capabilities": item.get("capability_declared"),
            "execution_verified": bool(item.get("execution_verified")),
            "gates": item.get("gates"),
            "roles": item.get("roles"),
            "duplicates": len(item.get("duplicates") or []),
            "warnings": [warning.get("code") for warning in item.get("warnings") or []],
            "selected_entry": (item.get("selected") or {}).get("entry_path"),
        })
    modes = mode_view(document)["modes"]
    stat = finding_summary(findings)
    return {
        "schema": SCHEMA,
        "generated_at": utc_now(),
        "catalog_version": document.get("catalog_version"),
        "model_requests": 0,
        "credentials_read": False,
        "global_config_written": False,
        "summary": {
            "clients": len(records),
            "installed": sum(1 for item in records if item["installed"]),
            "cli_usable": sum(1 for item in records if item["cli_usable"]),
            "execution_verified": sum(1 for item in records if item["execution_verified"]),
            "errors": stat["errors"],
            "warnings": stat["warnings"],
            "verdict": stat["verdict"],
        },
        "clients": records,
        "modes": modes,
        "actions": _actions(records, findings),
        "findings": findings,
        "policy": {
            "auto_start_external": False,
            "auto_select_expensive_model": False,
            "real_request_requires_independent_approval": True,
            "file_write_gate_doubao": "CLOSED_UNVERIFIED",
            "codex_autostart": "BLOCKED_BILLING_UNKNOWN",
            "workbuddy": "MANUAL_ONLY",
        },
    }


def write(path: Path, *, probe: bool = False) -> Path:
    return write_json_atomic(path, build(probe=probe))
