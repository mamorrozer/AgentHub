"""Unified capability registry (the interface TASK45 consumes).

One record per client per plane.  ``availability`` is one of:

    AVAILABLE        verified for this plane right now
    MANUAL_REQUIRED  a human step (login, permission) is the only blocker
    BLOCKED          a verified client-side or environment-side blocker exists
    CONFIG_DISABLED  the project configuration routes away from this client
    NOT_INSTALLED    the executable was not found

Every record carries the evidence paths that justify it, so a caller can audit
without trusting this file's summary.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import config as policy_config
from . import paths

SCHEMA = "agenthub.capabilities/1"

PERF_ALIASES = {
    "codex": ("codex", "codex-cli"),
    "workbuddy": ("workbuddy", "workbuddy-headless"),
    "doubao": ("doubao", "doubao-cli"),
}


def _perf_entry(perf_summary, client_id):
    clients = (perf_summary or {}).get("clients") or {}
    for alias in PERF_ALIASES.get(client_id, (client_id,)):
        if alias in clients:
            return clients[alias]
    return {}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build(*, discovery, acp=None, cu=None, perf_summary=None, config_doc=None,
          project="agenthub") -> dict:
    config_doc = config_doc or policy_config.load()
    clients = (discovery or {}).get("clients") or {}
    acp = acp or {}
    cu = cu or {}
    gate = policy_config.codex_gate(config_doc, project, registry=None)

    records = []

    codex = clients.get("codex") or {}
    auth_status = (codex.get("auth") or {}).get("status")
    codex_available = (codex.get("installed")
                       and auth_status == "LOGGED_IN"
                       and gate["eligible"])
    codex_blockers = []
    if not codex.get("installed"):
        codex_blockers.append("CODEX_CLI_NOT_INSTALLED")
    elif auth_status != "LOGGED_IN":
        codex_blockers.append("CODEX_AUTH_UNVERIFIED" if auth_status in (None, "UNVERIFIED")
                              else "CODEX_NOT_LOGGED_IN")
    codex_blockers += gate["reasons"]
    records.append({
        "client_id": "codex",
        "display_name": "Codex CLI",
        "vendor": "OpenAI",
        "plane": "code_execution",
        "availability": "AVAILABLE" if codex_available else (
            "CONFIG_DISABLED" if gate["reasons"] else "MANUAL_REQUIRED"),
        "runtime_availability": "UNKNOWN",
        "official_interface": {
            "exec": "codex exec --json --output-schema -o -C --sandbox",
            "resume": "codex exec resume <thread_id>",
            "app_server": "codex app-server (stdio JSON-RPC)",
            "version": codex.get("version"),
        },
        "verified": {
            "execute": False,
            "structured_output": True,
            "session_resume": True,
            "cancel": "broker process-tree kill",
            "artifact_write": "workspace-write sandbox",
        },
        "models": codex.get("models") or [],
        "quota": codex.get("quota") or {},
        "policy": {"enabled_by_project": gate["enabled"],
                   "subscription_status": gate["subscription_status"]},
        "blockers": codex_blockers if not codex_available else [],
        "computer_use": cu.get("codex") or {"verified": False, "status": "NOT_SUPPORTED"},
        "evidence": ["evidence/probe/discovery.json",
                     "evidence/probe/codex_schema/",
                     "evidence/codex/run1/", "evidence/codex/runner_run.json",
                     "evidence/codex/resume_run.json", "evidence/codex/cancel_run.json"],
    })

    workbuddy = clients.get("workbuddy") or {}
    wb_blockers = []
    if not workbuddy.get("installed"):
        wb_blockers.append("WORKBUDDY_CLI_NOT_FOUND")
    else:
        wb_blockers += ["WORKBUDDY_LOGIN_REQUIRED"]
    records.append({
        "client_id": "workbuddy",
        "display_name": "WorkBuddy / CodeBuddy CLI",
        "vendor": "Tencent",
        "plane": "code_execution",
        "availability": "MANUAL_REQUIRED" if workbuddy.get("installed") else "NOT_INSTALLED",
        "official_interface": {
            "headless": "codebuddy -p <prompt> --output-format stream-json",
            "structured_output": "codebuddy --json-schema <schema>",
            "resume": "codebuddy -r <session_id>",
            "acp": "codebuddy --acp (ndJsonStream over stdio)",
            "serve": "codebuddy --serve (REST/Web UI/ACP over HTTP SSE)",
            "version": workbuddy.get("version"),
        },
        "verified": {
            "execute": False,
            "headless": bool(workbuddy.get("headless")),
            "stream_json": bool(workbuddy.get("stream_json")),
            "structured_output": bool(workbuddy.get("json_schema")),
            "session_resume": bool(workbuddy.get("session_resume")),
            "acp_handshake": (acp.get("workbuddy") or {}).get("ok") is True,
            "cancel": "broker process-tree kill",
        },
        "models": workbuddy.get("models") or [],
        "quota": workbuddy.get("quota") or {},
        "policy": {"enabled_by_project": True, "subscription_status": "personal-account"},
        "blockers": wb_blockers,
        "computer_use": cu.get("workbuddy") or {"verified": False, "status": "BLOCKED"},
        "evidence": ["evidence/probe/discovery.json", "evidence/workbuddy/run1/stdout.jsonl",
                     "evidence/workbuddy/acp_initialize.json",
                     "evidence/workbuddy/runner_run.json"],
        "manual_action": "codebuddy /login (interactive, user-owned account)",
    })

    doubao = clients.get("doubao") or {}
    doubao_available = (doubao.get("installed")
                        and (doubao.get("auth") or {}).get("status") == "LOGGED_IN")
    records.append({
        "client_id": "doubao",
        "display_name": "Doubao CLI",
        "vendor": "ByteDance",
        "plane": "code_execution",
        "availability": "AVAILABLE" if doubao_available else "MANUAL_REQUIRED",
        "official_interface": {
            "headless": "doubao -p <prompt> --output-format json",
            "stream_json": "doubao -p ... --output-format stream-json",
            "resume": "doubao --resume <session_id>",
            "acp": "doubao acp serve (ACP v1 over stdio)",
            "version": doubao.get("version"),
        },
        "verified": {
            "execute": bool(doubao_available),
            "structured_output": "client-side validated (no --output-schema flag)",
            "session_resume": True,
            "cancel": "broker process-tree kill",
            "acp_handshake": (acp.get("doubao") or {}).get("ok") is True,
            "artifact_write": "BLOCKED: Write tool unavailable, shell sandbox init fails",
        },
        "models": (acp.get("doubao") or {}).get("models") or doubao.get("models") or [],
        "quota": doubao.get("quota") or {},
        "policy": {"enabled_by_project": True, "subscription_status": "personal-account"},
        "blockers": [] if doubao_available else ["DOUBAO_NOT_LOGGED_IN"],
        "environment_blockers": ["DOUBAO_SANDBOX_SDK_UNAVAILABLE"],
        "computer_use": cu.get("doubao") or {"verified": False, "status": "NOT_SUPPORTED"},
        "evidence": ["evidence/probe/discovery.json", "evidence/doubao/run1/stdout.json",
                     "evidence/doubao/acp_initialize.json"],
    })

    for record in records:
        record["plane"] = "code_execution"
        perf_entry = _perf_entry(perf_summary, record["client_id"])
        record["perf"] = perf_entry
        if perf_entry:
            runs = perf_entry.get("runs") or 0
            rate = perf_entry.get("success_rate")
            if rate == 0 and runs >= 2:
                runtime = "DEGRADED"
            elif rate:
                runtime = "OK"
            else:
                runtime = "UNVERIFIED"
            record["runtime"] = {
                "status": runtime,
                "success_rate": rate,
                "exec_median_seconds": perf_entry.get("exec_median_seconds"),
                "reason_codes": perf_entry.get("reason_codes") or {},
                "note": ("last measured window: client-side failures are reported as-is, "
                         "never retried silently"),
            }
        record["measured_at"] = (discovery or {}).get("generated_at")

    local_cu = {
        "client_id": "local_api",
        "display_name": "AgentHub Local Desktop API",
        "vendor": "AgentHub",
        "plane": "computer_use",
        "availability": "AVAILABLE" if (cu.get("local_api") or {}).get("ok") else "BLOCKED",
        "official_interface": {
            "primitives": ["list_windows", "find_window", "list_children", "find_child",
                           "focus_window", "post_text", "post_key", "click", "click_button",
                           "screenshot", "type_text"],
            "transport": "in-process Win32/GDI",
        },
        "verified": {"execute": bool((cu.get("local_api") or {}).get("ok")),
                     "exclusive_lock": True,
                     "screenshot": bool((cu.get("local_api") or {}).get("screenshot"))},
        "blockers": [] if (cu.get("local_api") or {}).get("ok") else ["LOCAL_API_PROBE_FAILED"],
        "computer_use": {"verified": bool((cu.get("local_api") or {}).get("ok")),
                         "desktop_gui": True},
        "evidence": ["evidence/computer_use/local_api/probe.json",
                     "evidence/computer_use/local_api/window_after.png"],
    }
    records.insert(0, local_cu)

    matrix = {
        "schema": SCHEMA,
        "generated_at": _now(),
        "project": project,
        "planes": {"code_execution": "CLI/agent execution",
                   "computer_use": "desktop GUI control"},
        "clients": records,
        "routing": {
            "code_execution": policy_config.resolve(config_doc, project),
            "codex_unavailable_scenario": (
                policy_config.resolve(config_doc, "codex_subscription_down")
                if "codex_subscription_down" in (config_doc.get("projects") or {})
                else None),
            "computer_use": {"order": ["local_api", "workbuddy", "doubao", "codex"],
                             "rule": "Local API first; a client only when verified"},
        },
    }
    return matrix


def save(matrix, path=None) -> Path:
    target = (Path(path) if path
              else paths.evidence_root() / "capability_matrix.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def to_task45(matrix) -> dict:
    """Flattened, stable export for TASK45's capability registry."""
    capabilities = []
    for record in matrix.get("clients") or []:
        capabilities.append({
            "id": record["client_id"],
            "plane": record["plane"],
            "availability": record["availability"],
            "official_interface": record.get("official_interface"),
            "verified": record.get("verified"),
            "models": record.get("models"),
            "quota": record.get("quota"),
            "blockers": record.get("blockers"),
            "evidence": record.get("evidence"),
            "policy": record.get("policy"),
        })
    return {
        "schema": "agenthub.task45.capability-registry/1",
        "source": SCHEMA,
        "generated_at": matrix.get("generated_at"),
        "project": matrix.get("project"),
        "capabilities": capabilities,
        "routing": matrix.get("routing"),
    }
