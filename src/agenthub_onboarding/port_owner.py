# -*- coding: utf-8 -*-
"""Who owns the console port?

A port number is not an identity.  This module answers one question with
evidence: is the listener (a) this program root's console, (b) an adjacent
AgentHub installation (another root / another data root), or (c) a foreign
application?  It never terminates anything.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

ENTRY = "l05_server.py"


def _run(argv, timeout=12) -> str:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace")
        return proc.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def listening_pids(port: int) -> list[int]:
    if os.name != "nt":
        return []
    out = _run(["netstat", "-ano", "-p", "TCP"])
    found = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or "LISTENING" not in parts:
            continue
        if parts[1].rsplit(":", 1)[-1] == str(port):
            try:
                pid = int(parts[-1])
            except ValueError:
                continue
            if pid and pid not in found:
                found.append(pid)
    return found


def cmdline(pid: int) -> str:
    if os.name != "nt":
        return ""
    query = '(Get-CimInstance Win32_Process -Filter "ProcessId=%d").CommandLine' % int(pid)
    return _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", query]).strip()


def process_name(pid: int) -> str:
    if os.name != "nt":
        return ""
    query = '(Get-Process -Id %d -ErrorAction SilentlyContinue).ProcessName' % int(pid)
    return _run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", query]).strip()


def _extract_root(line: str) -> str:
    """The program root is the part of the command line before app/server/..."""
    norm = str(line or "").replace("/", "\\")
    match = re.search(r"([A-Za-z]:\\[^\"']*?)\\(?:src\\)?app\\server\\l05_server\.py",
                      norm, re.I)
    if match:
        return match.group(1)
    match = re.search(r"([A-Za-z]:\\[^\"']*?)\\scripts\\l05_ctl\.py", norm, re.I)
    if match:
        return match.group(1)
    return ""


def _port_in(line: str) -> int:
    match = re.search(r"--port[= ](\d+)", line or "")
    return int(match.group(1)) if match else 0


def classify(port: int, root) -> dict:
    """Return a stable classification for the listener(s) on ``port``."""
    root = Path(root).resolve()
    pids = listening_pids(port)
    if not pids:
        return {"schema": "agenthub.onboarding.port/1", "port": int(port), "owned": "FREE",
                "pids": [], "detail": "端口空闲", "action": "PROCEED"}
    rows = []
    for pid in pids:
        line = cmdline(pid)
        owner_root = _extract_root(line)
        same_root = bool(owner_root) and os.path.normcase(owner_root) == os.path.normcase(str(root))
        is_console = bool(owner_root) and ENTRY in line
        rows.append({"pid": pid, "cmdline": line[:400], "owner_root": owner_root,
                     "is_console": is_console, "same_root": same_root,
                     "port_in_cmdline": _port_in(line), "name": process_name(pid)})
    consoles = [r for r in rows if r["is_console"]]
    if consoles and all(r["same_root"] for r in consoles):
        return {"schema": "agenthub.onboarding.port/1", "port": int(port), "owned": "SELF_ROOT",
                "pids": pids, "rows": rows, "action": "ADOPT",
                "detail": "端口由本程序根的控制台占用（可复用/可直接停）"}
    if consoles:
        return {"schema": "agenthub.onboarding.port/1", "port": int(port), "owned": "ADJACENT_INSTANCE",
                "pids": pids, "rows": rows, "action": "REFUSE",
                "adjacent_root": consoles[0]["owner_root"],
                "detail": "端口被另一个 AgentHub 安装（相邻实例）占用：%s" % consoles[0]["owner_root"]}
    return {"schema": "agenthub.onboarding.port/1", "port": int(port), "owned": "FOREIGN_APP",
            "pids": pids, "rows": rows, "action": "REFUSE",
            "detail": "端口被非 AgentHub 进程占用：%s (pid %s)"
                      % ((rows[0]["name"] or "unknown"), pids[0]) if rows else "未知进程"}


def conflict_message(doc: dict, alt_port: int) -> dict:
    """Human message + fix + stable code, for start.cmd to print."""
    owned = doc.get("owned")
    if owned == "ADJACENT_INSTANCE":
        return {"code": "E_PORT_ADJACENT_INSTANCE",
                "message": "端口 %d 属于相邻实例（另一个安装）：%s" % (doc["port"], doc.get("adjacent_root")),
                "detail": "本实例不会终止它。",
                "fix": "① 在该安装里运行 stop.cmd；② 或本实例换端口：start.cmd --port %d" % alt_port}
    if owned == "FOREIGN_APP":
        return {"code": "E_PORT_FOREIGN_APP",
                "message": "端口 %d 被其它程序占用：%s" % (doc["port"], doc.get("detail")),
                "detail": "按命令行核对归属后自行处理；AgentHub 不会代你结束它。",
                "fix": "换端口启动：start.cmd --port %d" % alt_port}
    return {"code": "E_PORT_SELF_UNHEALTHY",
            "message": "端口 %d 的监听属于本程序根，但未通过健康检查。" % doc["port"],
            "detail": "可能是上次启动残留或启动中。",
            "fix": "先 stop.cmd，再 start.cmd；若仍失败看诊断：diagnose.cmd --copy"}
