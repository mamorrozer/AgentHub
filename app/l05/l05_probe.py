# -*- coding: utf-8 -*-
"""Read-only probes for L01-L04 and managed workspace sessions.

Rules enforced here:

* never probe an external browser's CDP port;
* browser / VM / Computer Use stay ``unavailable`` until a *managed* session is
  registered in ``data/l05/sessions.json`` and its workspace is an authorized
  L05 project;
* a screenshot is served only when its file lives inside that managed
  workspace; the user's own desktop is never captured.
"""
from __future__ import annotations

import json
import os
import platform
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import l05_core, l05_paths

_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}


def is_loopback(url: str) -> bool:
    if not str(url or "").lower().startswith(("http://127.0.0.1", "http://localhost",
                                              "http://[::1]")):
        return False
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "").lower()
    return host in _ALLOWED_HOSTS


def endpoints() -> list:
    doc = l05_core.read_json(l05_paths.endpoints_path(), {})
    rows = doc.get("services") if isinstance(doc, dict) else []
    return rows if isinstance(rows, list) else []


def probe_services() -> list:
    results = []
    for entry in endpoints():
        sid = str(entry.get("id") or "")
        health = str(entry.get("health") or entry.get("base_url") or "").strip()
        if not health:
            fallback = str(entry.get("fallback") or "")
            if "core." in fallback:
                state, detail = "live", "未配置 endpoint；由唯一 Core 事实源提供"
            else:
                state, detail = "unconfigured", "未配置 endpoint（无托管会话/桥接）"
        elif not is_loopback(health):
            state, detail = "rejected", "只允许 http://127.0.0.1 / localhost"
        else:
            try:
                with urllib.request.urlopen(health, timeout=0.8) as resp:
                    state = "connected" if resp.status < 500 else "error"
                    detail = "HTTP %s" % resp.status
            except (urllib.error.URLError, ValueError, OSError) as exc:
                state, detail = "unreachable", "%s: %s" % (type(exc).__name__, exc)
                detail = l05_core.redact(detail)
        results.append({
            "id": sid, "label": entry.get("label") or sid,
            "contract": entry.get("contract") or "agenthub.l05.adapter/1",
            "state": state, "detail": detail,
            "url": l05_core.redact(health),
            "fallback": entry.get("fallback") or "",
        })
    return results


def load_sessions() -> list:
    doc = l05_core.read_json(l05_paths.sessions_path(), {"sessions": []})
    rows = doc.get("sessions") if isinstance(doc, dict) else []
    return rows if isinstance(rows, list) else []


def _project_bounds(project: str) -> Path | None:
    """Return the absolute project path only if it is a registered L05 project."""
    root = l05_paths.projects_root().resolve()
    raw = str(project or "").replace("\\", "/").strip()
    if raw.startswith("projects/"):
        raw = raw[len("projects/"):]
    target = (root / raw).resolve()
    try:
        if os.path.commonpath([str(root), str(target)]) != str(root):
            return None
    except ValueError:
        return None
    if not (target / ".agenthub_personal" / "state.json").is_file():
        return None
    return target


def managed_session(kind: str) -> dict:
    """Return the first authorized managed session of ``kind``."""
    for row in load_sessions():
        if str(row.get("kind") or "") != kind:
            continue
        if not row.get("authorized"):
            continue
        project = _project_bounds(str(row.get("project") or ""))
        if project is None:
            continue
        workspace = (project / str(row.get("workspace") or "")).resolve()
        try:
            if os.path.commonpath([str(project), str(workspace)]) != str(project):
                continue
        except ValueError:
            continue
        if not workspace.is_dir():
            continue
        return {"id": row.get("id"), "kind": kind, "workspace": workspace,
                "project": str(row.get("project")), "screenshot": row.get("screenshot") or "",
                "label": row.get("label") or kind}
    return {}


def screenshot_record() -> dict:
    session = managed_session("workspace")
    if not session:
        return {"state": "unavailable", "url": "", "captured_at": "",
                "reason": "没有授权工作空间内的托管会话；L05 不截取用户本机桌面"}
    name = str(session.get("screenshot") or "")
    if not name:
        return {"state": "unavailable", "url": "", "captured_at": "",
                "reason": "托管会话没有登记截图文件"}
    target = (session["workspace"] / name).resolve()
    try:
        if os.path.commonpath([str(session["workspace"]), str(target)]) != str(session["workspace"]):
            raise ValueError("outside")
    except ValueError:
        return {"state": "unavailable", "url": "", "captured_at": "",
                "reason": "截图路径越出授权工作空间"}
    if not target.is_file() or target.suffix.lower() not in (".png", ".jpg", ".jpeg"):
        return {"state": "unavailable", "url": "", "captured_at": "",
                "reason": "授权工作空间内没有有效截图"}
    return {"state": "live", "url": "/api/l05/workspace/shot?session=%s" % session["id"],
            "captured_at": str(target.stat().st_mtime_ns), "reason": "来自授权工作空间",
            "session": session["id"]}


def workspace_view() -> dict:
    services = probe_services()
    by_id = {s["id"]: s for s in services}
    l03 = by_id.get("L03") or {}
    l02 = by_id.get("L02") or {}

    browser = managed_session("browser")
    computer = managed_session("computer")
    vm = managed_session("vm")
    shot = screenshot_record()

    envs = [
        {"id": "L01_workers", "label": "L01 Worker 能力", "state": "connected",
         "reason": "能力与状态来自唯一 Core 的 client_catalog / authorization / quota；不派发请求",
         "evidence": {"source": "core.client_catalog", "dispatch": "disabled"},
         "controls": {"pause": False, "resume": False, "stop": False,
                      "reason": "Worker 不是托管会话；控制走任务中心 Controller"},
         "screenshot": False},
        {"id": "L02_computer", "label": "L02 Computer Use",
         "state": "connected" if computer else "unavailable",
         "reason": "已登记授权托管会话" if computer else "没有托管的 Computer Use 会话；保持不可用",
         "evidence": {"session": computer.get("id") if computer else None,
                      "endpoint": l02.get("state") or "unconfigured"},
         "controls": {"pause": bool(computer), "resume": bool(computer), "stop": bool(computer),
                      "reason": "" if computer else "无托管会话，不模拟控制"},
         "screenshot": False},
        {"id": "L03_browser", "label": "L03 Browser",
         "state": "connected" if browser else "unavailable",
         "reason": "经 Local Bridge 托管的授权浏览器会话" if browser else
                   "没有由 Local Bridge 托管的浏览器会话；不探测外部浏览器 CDP 端口",
         "evidence": {"session": browser.get("id") if browser else None,
                      "bridge": l03.get("state") or "unconfigured"},
         "controls": {"pause": bool(browser), "resume": bool(browser), "stop": bool(browser),
                      "reason": "" if browser else "无托管浏览器会话"},
         "screenshot": False},
        {"id": "L03_local_bridge", "label": "L03 Local Bridge",
         "state": l03.get("state") or "unconfigured",
         "reason": l03.get("detail") or "未配置本地桥接 endpoint",
         "evidence": {"endpoint": l03.get("url") or "", "contract": l03.get("contract")},
         "controls": {"pause": False, "resume": False, "stop": False,
                      "reason": "本地桥接没有登记可控制会话"},
         "screenshot": False},
        {"id": "L02_vm", "label": "L02 VM / AI Desktop",
         "state": "connected" if vm else "unavailable",
         "reason": "已登记授权 VM 会话" if vm else "没有托管 VM 会话；不启动、不操作虚拟机",
         "evidence": {"session": vm.get("id") if vm else None},
         "controls": {"pause": bool(vm), "resume": bool(vm), "stop": bool(vm),
                      "reason": "" if vm else "无托管 VM 会话"},
         "screenshot": False},
    ]
    connected = [i for i in envs if i["state"] == "connected"]
    return {
        "overall": "connected" if connected else "unavailable",
        "environments": envs,
        "screenshot": shot,
        "k_services": services,
        "l_services": services,
        "host": {"platform": platform.platform(), "python": sys.version.split()[0],
                 "node": platform.node()},
        "counts": {"connected": len(connected),
                   "experimental": sum(1 for i in envs if i["state"] == "experimental"),
                   "unavailable": sum(1 for i in envs if i["state"] == "unavailable")},
    }


def l01_worker_snapshot(project: str) -> dict:
    """Real worker capability/status from the single core, no dispatch."""
    catalog = l05_core.mod("client_catalog").catalog("deep")
    rows = []
    resolved_proj = _project_bounds(project)
    proj_arg = (
        str(resolved_proj)
        if resolved_proj is not None
        else (str(Path(project).resolve()) if project and Path(project).is_absolute() else "")
    )
    try:
        policy_rows = l05_core.mod("authorization").resolve_client(
            project=proj_arg or project, role="execute", entrypoint="panel", candidates=None)
    except Exception as exc:  # noqa: BLE001
        policy_rows = {"allowed": False, "code": "AUTH_EVAL_FAILED", "reason": str(exc),
                       "evaluated": []}
    snapshot = {}
    if proj_arg:
        try:
            snapshot = l05_core.mod("quota").snapshot(proj_arg)
        except Exception:  # noqa: BLE001
            snapshot = {}
    buckets = {}
    for b in snapshot.get("buckets") or []:
        buckets.setdefault(b.get("client"), {})[b.get("role")] = b
    for row in catalog.get("clients") or []:
        agent = str(row.get("agent") or "")
        auth = row.get("auth") or {}
        evaluated = next((e for e in (policy_rows.get("evaluated") or [])
                          if e.get("client") == agent), {})
        bucket = (buckets.get(agent) or {}).get("execute") or {}
        rows.append({
            "client": agent, "label": row.get("label") or agent,
            "installed": bool(row.get("installed")),
            "auth": auth.get("state") or "UNKNOWN",
            "verified": bool(row.get("online_verified")),
            "selectable": bool(row.get("selectable")),
            "policy_allowed": bool(evaluated.get("allowed")),
            "policy_code": evaluated.get("code") or "NOT_EVALUATED",
            "quota_limit": bucket.get("limit", "UNKNOWN"),
            "quota_spent": bucket.get("spent", "UNKNOWN"),
            "quota_reserved": bucket.get("reserved", "UNKNOWN"),
        })
    return {
        "schema": "agenthub.l05.l01.workers/1",
        "source": "core.client_catalog+authorization+quota",
        "dispatch": "disabled",
        "resolve": policy_rows,
        "clients": rows,
        "counts": {"total": len(rows),
                   "selectable": sum(1 for r in rows if r["selectable"]),
                   "policy_allowed": sum(1 for r in rows if r["policy_allowed"])},
    }
