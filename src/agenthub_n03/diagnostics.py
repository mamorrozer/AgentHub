# -*- coding: utf-8 -*-
"""No-model connection checks and configuration diagnosis."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .util import utc_now

SEVERITY_ORDER = {"ERROR": 3, "WARNING": 2, "INFO": 1}


def _finding(code: str, severity: str, client: str, message: str,
             fix: str = "", detail: Any = None) -> dict:
    return {"code": code, "severity": severity, "client": client,
            "message": message, "fix": fix, "detail": detail}


def static_findings(scan: dict) -> list[dict]:
    findings = []
    for item in scan.get("clients") or []:
        key = item.get("key")
        if key == "local":
            findings.append(_finding(
                "LOCAL_DETERMINISTIC_AVAILABLE", "INFO", key,
                "Local is deterministic and needs no credential.",
                "python -m agenthub_n03 plan --mode both"))
            continue
        if not item.get("installed"):
            findings.append(_finding(
                "CLIENT_NOT_FOUND", "WARNING", key,
                "%s executable was not found." % item.get("display_name"),
                "Install the client or add its real executable to PATH, then rerun scan."))
            continue
        if item.get("shim_status") == "BROKEN":
            findings.append(_finding(
                "BROKEN_SHIM", "ERROR", key,
                "Every discovered wrapper points to a missing target; none was selected.",
                "Repair or reinstall the client. Do not trust the first PATH shim.",
                item.get("candidates")))
        if item.get("duplicates"):
            for duplicate in item["duplicates"]:
                findings.append(_finding(
                    "DUPLICATE_INSTALL", "WARNING", key,
                    "Multiple installations found (%s); the wizard selected by version and stability, not PATH order."
                    % ", ".join(duplicate.get("versions") or []),
                    "Remove the older copy only after confirming no other tool depends on it.",
                    duplicate))
        if item.get("auth_state") == "MISSING":
            findings.append(_finding(
                "CREDENTIAL_MISSING", "ERROR", key,
                "No local credential source was detected.",
                "python -m agenthub_n03 credentials show --client %s" % key))
        elif item.get("auth_state") == "UNKNOWN_SETTINGS_PRESENT":
            findings.append(_finding(
                "AUTH_SETTINGS_UNREAD", "INFO", key,
                "A client settings file exists but was not read; authentication is unknown.",
                "Run the client once to confirm login, then use credentials check."))
        elif item.get("auth_state") == "PRESENT_UNVERIFIED":
            findings.append(_finding(
                "CREDENTIAL_PRESENT_UNVERIFIED", "INFO", key,
                "A credential source exists; its validity was not tested because that would require a model request.",
                "Use verify plan/run with an independent approval when ready."))
        if item.get("capability_state") == "PARTIAL":
            findings.append(_finding(
                "CAPABILITY_DECLARED_NOT_VERIFIED", "WARNING", key,
                "At least one capability is advertised but not execution-verified.",
                "Keep the capability gate closed until real evidence exists."))
        gates = item.get("gates") or {}
        if gates.get("billing") == "UNKNOWN_BLOCKED":
            findings.append(_finding(
                "CODEX_BILLING_UNKNOWN", "ERROR", key,
                "Codex uses a third-party or unresolved provider; billing is unknown, so it is not auto-started.",
                "Confirm the billing account, then use verify plan/run with a billing acknowledgement."))
        if key == "doubao" and gates.get("file_write") == "CLOSED_UNVERIFIED":
            findings.append(_finding(
                "DOUBAO_FILE_WRITE_CLOSED", "WARNING", key,
                "File write remains advertised but unverified; the gate stays closed.",
                "Use Doubao for text only, or complete a separately approved verification."))
        if key == "workbuddy":
            findings.append(_finding(
                "WORKBUDDY_MANUAL_ONLY", "INFO", key,
                "No verified headless path; manual handoff only.",
                "Use the manual handoff card."))
        if key == "opencode":
            findings.append(_finding(
                "OPENCODE_COOLDOWN", "WARNING", key,
                "K03 marks OpenCode COOLDOWN; the wizard will not auto-spend its free quota.",
                "Wait for quota recovery or use another worker."))
        if item.get("warnings"):
            for warning in item["warnings"]:
                code = str(warning.get("code") or "CLIENT_WARNING")
                if code in {"BROKEN_SHIM_PRESENT", "OLDER_DUPLICATE_PRESENT",
                            "VERSION_PROBE_FAILED", "CODEX_BILLING_UNKNOWN",
                            "DOUBAO_FILE_WRITE_UNVERIFIED", "DEEPSEEK_CREDENTIAL_MISSING"}:
                    continue
                findings.append(_finding(code, str(warning.get("severity") or "WARNING"),
                                         key, str(warning.get("detail") or ""),
                                         str(warning.get("fix") or "")))
    findings.append(_finding(
        "GLOBAL_CONFIG_UNTOUCHED", "INFO", "*",
        "The wizard did not read credentials and did not write any global client config.",
        "All generated MCP files are project-scoped."))
    findings.append(_finding(
        "NO_MODEL_REQUESTS", "INFO", "*",
        "Diagnosis used executable metadata and --version only; no prompt was sent.",
        "Real verification requires a separate approval record."))
    findings.sort(key=lambda item: (-SEVERITY_ORDER.get(item["severity"], 0),
                                    str(item["client"]), str(item["code"])))
    return findings


def summary(findings: list[dict]) -> dict:
    counts = {"ERROR": 0, "WARNING": 0, "INFO": 0}
    for item in findings:
        counts[item["severity"]] = counts.get(item["severity"], 0) + 1
    return {
        "errors": counts["ERROR"],
        "warnings": counts["WARNING"],
        "info": counts["INFO"],
        "verdict": "BLOCKED" if counts["ERROR"] else ("ATTENTION" if counts["WARNING"] else "OK"),
    }


def mcp_ping(python: str, server: Path, root: Path, *, timeout: float = 15.0) -> dict:
    """Read-only MCP stdio handshake.  No model call, no network, no state write."""
    if not Path(server).is_file():
        return {"ok": False, "code": "MCP_SERVER_NOT_FOUND", "model_requests": 0}
    env = {"PATH": os.environ.get("PATH", ""), "SystemRoot": os.environ.get("SystemRoot", ""),
           "USERPROFILE": os.environ.get("USERPROFILE", ""),
           "PYTHONPATH": str(root), "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    argv = [str(python), "-u", str(server)]
    proc = None
    try:
        proc = subprocess.Popen(argv, cwd=str(root), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace",
                                env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        def ask(payload):
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
            return json.loads(line) if line.strip() else None
        init = ask({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                               "clientInfo": {"name": "n03-diagnose", "version": "n03.0.1"}}})
        if not init:
            return {"ok": False, "code": "MCP_NO_INITIALIZE_RESPONSE", "model_requests": 0}
        proc.stdin.write(json.dumps({"jsonrpc": "2.0",
                                     "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()
        listing = ask({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = ((listing or {}).get("result") or {}).get("tools") or []
        return {
            "ok": bool(tools),
            "code": "MCP_HANDSHAKE_OK" if tools else "MCP_TOOLS_EMPTY",
            "protocol": ((init or {}).get("result") or {}).get("protocolVersion"),
            "server": ((init or {}).get("result") or {}).get("serverInfo"),
            "tool_count": len(tools),
            "tool_names": [item.get("name") for item in tools][:30],
            "model_requests": 0,
            "state_write": "NONE_EXPECTED",
        }
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"ok": False, "code": "MCP_PING_FAILED",
                "detail": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
                "model_requests": 0}
    finally:
        if proc is not None:
            try:
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 3,
                                             "method": "shutdown"}) + "\n")
                proc.stdin.flush()
            except OSError:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except (OSError, subprocess.SubprocessError):
                pass
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream:
                        stream.close()
                except OSError:
                    pass


def run(*, probe: bool = False, mcp_check: bool = False,
        agenthub_root: Path | None = None) -> dict:
    from .inventory import scan
    from .mcp import default_agenthub_root, server_spec
    document = scan(probe=probe)
    findings = static_findings(document)
    connection = {"performed": False, "model_requests": 0}
    if mcp_check:
        root = Path(agenthub_root) if agenthub_root else default_agenthub_root()
        spec = server_spec(root)
        python = spec["command"]
        result = mcp_ping(python, Path(spec["server_file"]), root)
        connection = {"performed": True, **result}
        findings.append(_finding(
            "MCP_HANDSHAKE_OK" if result.get("ok") else "MCP_HANDSHAKE_FAILED",
            "INFO" if result.get("ok") else "ERROR", "*",
            "Controller MCP stdio handshake %s." % ("passed" if result.get("ok") else "failed"),
            "python -m agenthub_n03 diagnose --mcp-ping --allow-process",
            result))
    return {
        "schema": "agenthub.n03.diagnosis/1",
        "generated_at": utc_now(),
        "model_requests": 0,
        "probe_performed": bool(probe),
        "summary": summary(findings),
        "findings": findings,
        "connection": connection,
        "scan": document,
    }
