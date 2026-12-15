# -*- coding: utf-8 -*-
"""Reasons, redaction and a copyable diagnostic bundle.

The shipped doctor printed counts ("clients errors: 2").  This module answers
"which client, why, and what do I do" - and produces one redacted block that a
user can paste into a support thread without leaking tokens or their home path.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from . import SCHEMA_DIAGNOSTIC, __version__, status_card

_RULES = [
    (re.compile(r"(?i)(sk-[A-Za-z0-9]{8})[A-Za-z0-9_-]+"), r"\1<redacted>"),
    (re.compile(r"(?i)(gh[pousr]_[A-Za-z0-9]{4})[A-Za-z0-9]+"), r"\1<redacted>"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._-]+"), r"\1<redacted>"),
    (re.compile(r"(?i)((?:token|password|passwd|secret|cookie|api_key|apikey)\s*[=:]\s*)\S+"),
     r"\1<redacted>"),
    (re.compile(r"(?i)(authorization:\s*)\S+"), r"\1<redacted>"),
]

CODE_MAP = {
    "venv": ("E_VENV_MISSING", "install"),
    "python": ("E_VENV_MISSING", "install"),
    "venv_provenance": ("E_VENV_PROVENANCE", "install"),
    "dependencies": ("E_DEPS", "install"),
    "first_run_config": ("E_CONFIG", "install"),
    "shipped_doctor": ("E_INTERNAL_CHECK", "install"),
    "core": ("E_CORE_MISSING", "install"),
    "console": ("E_CONSOLE_MISSING", "install"),
    "ctl": ("E_CTL_MISSING", "install"),
    "panel": ("E_PANEL", "runtime"),
    "credential_leaks": ("E_CREDENTIAL_LEAK", "security"),
    "data": ("E_DATA_ROOT", "data"),
}


def explain_check(check: dict) -> dict:
    cid = check.get("id") or check.get("name") or "?"
    code, owner = CODE_MAP.get(cid, ("E_CHECK_%s" % cid, "runtime"))
    status = check.get("status")
    if status == "PASS":
        return {"id": cid, "status": status, "code": "OK", "owner": "-",
                "reason": str(check.get("detail") or ""), "fix": "", "action": "none"}
    files = check.get("files") or []
    reason = str(check.get("detail") or "")
    if files:
        reason = (reason + "：" + ", ".join(str(f) for f in files[:5]) +
                  (" 等 %d 个" % len(files) if len(files) > 5 else ""))
    fix = check.get("fix") or check.get("hint") or ""
    if code == "E_CREDENTIAL_LEAK" and not fix:
        fix = "把该文件移出数据根或删除；若是随包运行时文件，请在 diagnose 中标注来源后复检。"
    return {"id": cid, "status": status, "code": code, "owner": owner,
            "reason": reason, "fix": fix,
            "action": "run wizard.cmd" if cid == "first_run_config" or
                      (cid == "shipped_doctor" and check.get("pending")) else
                      "run install.cmd --resume" if owner == "install" else
                      "start.cmd / stop.cmd" if owner == "runtime" else "read the reason above"}


def client_reasons(root) -> list[dict]:
    """The actual reason per client - never just an error count."""
    try:
        from agenthub_install import clients  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001
        return [{"client": "-", "status": "PROBE_UNAVAILABLE",
                 "reason": "%s: %s" % (type(exc).__name__, exc)}]
    rows = []
    for name in ("local", "codex", "antigravity", "doubao"):
        doc = clients.probe(name, root)
        rows.append({"client": name, "label": doc.get("label") or name,
                     "status": doc.get("status"),
                     "reason": doc.get("detail") or "-",
                     "fix": doc.get("hint") or "",
                     "evidence": doc.get("executable") or "(PATH / install-dir probe)"})
    return rows


def redact(text: str) -> str:
    home = os.environ.get("USERPROFILE") or str(Path.home())
    local = os.environ.get("LOCALAPPDATA") or ""
    out = str(text or "")
    if home:
        out = re.sub(re.escape(home), "%USERPROFILE%", out, flags=re.I)
    if local:
        out = re.sub(re.escape(local), "%LOCALAPPDATA%", out, flags=re.I)
    user = os.environ.get("USERNAME") or ""
    if user and len(user) > 2:
        out = re.sub(r"(?i)(\\Users\\)%s(\\|$)" % re.escape(user), r"\1<user>\2", out)
    for pattern, repl in _RULES:
        out = pattern.sub(repl, out)
    return out


def machine_tag() -> str:
    import hashlib
    raw = "%s|%s|%s" % (os.environ.get("COMPUTERNAME", ""), os.environ.get("USERNAME", ""),
                        sys.platform)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]


def bundle(root, *, extra: dict | None = None) -> dict:
    root = Path(root).resolve()
    doc = status_card.build(root)
    lines = [
        "AgentHub 脱敏诊断  machine=%s  %s  layer=%s  python=%s"
        % (machine_tag(), time.strftime("%Y-%m-%dT%H:%M:%S"), __version__, sys.version.split()[0]),
        "[status]",
        status_card.render(doc),
        "[clients: reason per client]",
    ]
    for row in client_reasons(root):
        lines.append("  %-10s %-14s %s" % (row.get("client"), row.get("status"), row.get("reason")))
        if row.get("fix"):
            lines.append("             -> %s" % row["fix"])
    if extra:
        for section in ("checks", "install"):
            if section in extra:
                lines.append("[%s]" % section)
                for item in extra[section]:
                    lines.append("  %s" % json.dumps(item, ensure_ascii=False)[:400])
    text = redact("\n".join(lines))
    outdir = root / ".af04_state" / "diagnostics"
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / ("diag-%s.txt" % time.strftime("%Y%m%d-%H%M%S"))
    path.write_text(text + "\n", encoding="utf-8")
    return {"schema": SCHEMA_DIAGNOSTIC, "text": text, "path": str(path),
            "machine": machine_tag(),
            "redactions": ["%USERPROFILE%", "%LOCALAPPDATA%", "<user>", "tokens", "cookies", "bearer"]}


def copy_to_clipboard(text: str) -> bool:
    """CF_UNICODETEXT via ctypes - no shell, no lossy console pipe."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        if not user32.OpenClipboard(None):
            return False
        try:
            user32.EmptyClipboard()
            data = ctypes.create_unicode_buffer(text)
            size = ctypes.sizeof(data)
            kernel32.GlobalAlloc.restype = ctypes.c_void_p
            handle = kernel32.GlobalAlloc(0x0042, size)  # GMEM_MOVEABLE | GMEM_ZEROINIT
            if not handle:
                return False
            ptr = kernel32.GlobalLock(ctypes.c_void_p(handle))
            ctypes.memmove(ptr, data, size)
            kernel32.GlobalUnlock(ctypes.c_void_p(handle))
            return bool(user32.SetClipboardData(13, ctypes.c_void_p(handle)))
        finally:
            user32.CloseClipboard()
    except Exception:  # noqa: BLE001
        return False
