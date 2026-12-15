# -*- coding: utf-8 -*-
"""VMware readiness and the honest browser fallback.

Fact order: is VMware installed → is there a VM definition → is there a
*managed, authorized* session.  Only all three make the real VM usable.  Until
then the page says so plainly and points at the browser workspace that already
ships with the console (no new VM, no new dependency).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from . import paths

SCHEMA = "agenthub.ux.vm/1"

_CANDIDATES = [
    r"%ProgramFiles(x86)%\VMware\VMware Workstation\vmware.exe",
    r"%ProgramFiles%\VMware\VMware Workstation\vmware.exe",
    r"%ProgramFiles(x86)%\VMware\VMware Player\vmplayer.exe",
    r"%ProgramFiles%\VMware\VMware Player\vmplayer.exe",
    r"%ProgramFiles(x86)%\VMware\VMware Workstation\vmrun.exe",
]

SERVICES = ["VMware Authorization Service", "VMware Workstation Server"]


def _installed() -> dict:
    for raw in _CANDIDATES:
        candidate = os.path.expandvars(raw)
        if candidate and Path(candidate).is_file():
            return {"installed": True, "path": candidate}
    vmrun = shutil.which("vmrun")
    if vmrun:
        return {"installed": True, "path": vmrun}
    return {"installed": False, "path": ""}


def _services() -> list[dict]:
    rows = []
    if os.name != "nt":
        return rows
    for name in SERVICES:
        try:
            out = subprocess.run(["sc", "query", name], capture_output=True,
                                 text=True, timeout=6, encoding="utf-8",
                                 errors="replace")
        except (OSError, subprocess.TimeoutExpired):
            continue
        text = (out.stdout or "").upper()
        state = "STOPPED"
        for token in ("RUNNING", "STOPPED", "PAUSED"):
            if token in text:
                state = token
                break
        rows.append({"name": name, "state": state, "present": "FAILED" not in text})
    return rows


def _vm_definitions() -> list[str]:
    found = []
    for root in (paths.data_root() / "vm", paths.APP_ROOT / "workspace" / "vm",
                 paths.APP_ROOT / "data" / "vm"):
        if not root.is_dir():
            continue
        for item in root.rglob("*.vmx"):
            found.append(str(item))
            if len(found) >= 8:
                return found
    return found


def _managed_session() -> dict | None:
    try:
        from app.l05 import l05_probe  # type: ignore
        session = l05_probe.managed_session("vm")
        return session if isinstance(session, dict) and session else None
    except Exception:  # noqa: BLE001 - panel absent / not importable
        return None


def _browser_mode() -> dict:
    url = paths.panel_url() + "/?view=workspace"
    tools = {
        "local_bridge": (paths.APP_ROOT / "tools" / "local_bridge").is_dir(),
        "browser_module": (paths.APP_ROOT / "tools" / "browser").is_dir()
        or (paths.APP_ROOT / "tools" / "l03").is_dir(),
    }
    return {
        "id": "browser_light",
        "label": "浏览器轻量模式",
        "available": all(tools.values()),
        "url": url,
        "tools": tools,
        "detail": ("AI 只在独立浏览器窗口里操作页面，不进入虚拟机；"
                   "适合网页类任务与轻量联调。"),
    }


def summary() -> dict:
    inst = _installed()
    services = _services()
    vms = _vm_definitions()
    session = _managed_session()
    browser = _browser_mode()
    reasons = []
    if not inst["installed"]:
        reasons.append("未检测到 VMware Workstation/Player")
    if not vms:
        reasons.append("没有可用的 .vmx 虚拟机定义")
    if not session:
        reasons.append("没有已登记的授权 VM 会话")
    ready = not reasons
    detail = ("真实 VMware 就绪（%s）" % inst["path"] if ready else
              "真实 VMware 未就绪：" + "；".join(reasons))
    return {
        "schema": SCHEMA,
        "ready": ready,
        "detail": detail,
        "vmware": inst,
        "services": services,
        "vmx": vms,
        "authorized_session": bool(session),
        "session": {k: session.get(k) for k in ("id", "kind", "project", "since")
                    if isinstance(session, dict)} if session else None,
        "browser": browser,
        "fallback": ("使用已有浏览器轻量模式：%s（不创建 VM、不安装依赖）" % browser["url"]
                     if not ready else "真实 VM 与浏览器模式都可用"),
        "actions": [
            {"id": "open-workspace", "label": "在独立窗口打开工作空间",
             "enabled": browser["available"], "url": browser["url"]},
        ],
            "note": ("没有授权会话时不自动启动、不自动操作虚拟机；"
                     "需要真实 VM 时由集成者按部署清单登记会话。"),
    }


def write_report(path: Path | None = None) -> Path:
    target = path or (paths.ensure_state_dir() / "vm_state.json")
    target.write_text(json.dumps(summary(), ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return target
