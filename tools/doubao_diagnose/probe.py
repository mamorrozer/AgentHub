# -*- coding: utf-8 -*-
"""Read-only Doubao client probe (no model request, no credential read)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

VERSION = "1.0"


def executable():
    override = os.environ.get("AGENTHUB_DOUBAO_EXE")
    if override and Path(override).is_file():
        return override
    local = os.environ.get("LOCALAPPDATA", "")
    candidate = Path(local) / "doubao_cli" / "app" / "current" / "doubao.exe"
    if candidate.is_file():
        return str(candidate)
    found = shutil.which("doubao")
    return str(Path(found).resolve()) if found else None


def _run(argv, timeout=10):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ran": False, "exit_code": None, "stdout": "", "stderr": "",
                "error": type(exc).__name__}
    return {"ran": True, "exit_code": proc.returncode,
            "stdout": (proc.stdout or "").strip()[:1200],
            "stderr": (proc.stderr or "").strip()[:400]}


def auth_status(exe):
    """``doubao auth status`` is documented as login-state reporting only."""
    if not exe:
        return {"ran": False, "reason": "EXECUTABLE_NOT_FOUND"}
    return _run([exe, "auth", "status"], timeout=10)


def acp_summary(path):
    """Summarise recorded ACP evidence without trusting it for dispatch."""
    path = Path(path) if path else None
    if not path or not path.is_file():
        return {"present": False}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"present": True, "valid_json": False}
    return {
        "present": True,
        "valid_json": True,
        "ok": bool(doc.get("ok")),
        "blocker": doc.get("blocker"),
        "protocol_version": doc.get("protocol_version"),
        "auth_methods": doc.get("auth_methods"),
        "models": ((doc.get("session") or {}).get("models") or {}).get("availableModels", []),
        "command_count": len(((doc.get("transcript") or {}).get("notifications") or [])),
        "usable_for_dispatch": bool(doc.get("ok")),
    }


def probe(*, auth_path=None, with_auth_status=False, acp_evidence=None):
    exe = executable()
    version = _run([exe, "--version"], timeout=8) if exe else {"ran": False}
    auth = auth_status(exe) if (exe and with_auth_status) else {
        "ran": False, "reason": "SKIPPED_NO_EXPLICIT_FLAG"}
    auth_path = Path(auth_path) if auth_path else None
    auth_file = None
    if auth_path and auth_path.is_file():
        auth_file = json.loads(auth_path.read_text(encoding="utf-8"))
    return {
        "schema": "agenthub.doubao-diagnose.probe/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generator": "D02 doubao_diagnose %s" % VERSION,
        "executable": exe,
        "version_probe": version,
        "auth_status": auth,
        "auth_status_evidence_file": None if not auth_file else str(auth_path),
        "acp": acp_summary(acp_evidence),
        "credential_read": False,
        "model_request_issued": False,
    }
