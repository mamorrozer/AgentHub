#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AgentHub V1.0 个人版 - 用户操作面板 HTTP 服务。

设计边界：
  * 仅绑定 127.0.0.1，不监听局域网地址。
  * 所有任务状态均通过子进程调用主线 CLI（personal/cli.py）获得；
    本服务不维护任何任务状态、缓存或数据库。
  * 进程内仅保存一个 UI 便利性的 project 路径，且每次请求都可通过
    ?project= / body.project 覆盖，权威状态永远来自 CLI。
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

try:  # Python 3.7+ 原生提供 ThreadingHTTPServer
    from http.server import ThreadingHTTPServer
except ImportError:  # pragma: no cover - 兼容老版本
    from socketserver import ThreadingMixIn

    class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True


PANEL_DIR = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))
# 统一工作区：.../personal/panel -> 发行根目录（相对 __file__ 解析，可移植）
WORKSPACE = os.path.abspath(os.path.join(PANEL_DIR, "..", ".."))
# V1.2：面板本地任务存储；以脚本方式运行或以包方式被 cli.py 导入均可。
if PANEL_DIR not in sys.path:
    sys.path.insert(0, PANEL_DIR)
import task_store  # noqa: E402

WORKSPACE_DIR = os.path.abspath(os.path.join(PANEL_DIR, "..", ".."))
if WORKSPACE_DIR not in sys.path:
    sys.path.insert(0, WORKSPACE_DIR)
from personal import routing, templates, workbench  # noqa: E402
from personal import runtime as _runtime  # noqa: E402
import client_catalog  # noqa: E402

CLI_PATH = "personal/cli.py"  # 相对 WORKSPACE
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
CLI_TIMEOUT = 60

def _default_project():
    """默认项目路径：环境变量优先，否则取 demo 下首个已初始化的项目。"""
    env = os.environ.get("AGENTHUB_PROJECT", "").strip()
    if env:
        return env
    demo = str(_runtime.demo_root())
    if os.path.isdir(demo):
        for name in sorted(os.listdir(demo)):
            candidate = os.path.join(demo, name)
            if os.path.isdir(os.path.join(candidate, ".agenthub_personal")):
                return candidate
    return ""


# 仅 UI 便利性：最近一次使用的 project 路径，非任务状态。
SESSION = {"project": _default_project()}

APP_VERSION = "0.4.0-preview"

# N01：版本事实源与轻量握手。旧安装没有 agenthub_runtime 时保持原行为，
# 只有明确判定为不兼容（REFUSE）才拒绝启动，避免“面板悄悄跑旧版本”。
try:
    from agenthub_runtime import handshake as _runtime_handshake
except Exception:  # pragma: no cover - 兼容未带 runtime 包的旧发行包
    _runtime_handshake = None

if _runtime_handshake is not None:
    try:
        _runtime_handshake.require("panel")
    except _runtime_handshake.RuntimeRefusal as exc:
        sys.stderr.write("[AgentHub panel] %s\n" % exc)
        raise SystemExit(3)

GRANT_CLIENTS = {"codex", "doubao", "antigravity", "opencode", "workbuddy"}


def _read_json_file(path, default):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _project_abs(project):
    if not project:
        return None
    try:
        return workbench.resolve(project)
    except (OSError, ValueError, FileNotFoundError):
        return None


def _norm_project(project):
    """Panel clients send data-root-relative paths; conversation expects abs."""
    resolved = _project_abs(project)
    return str(resolved) if resolved is not None else project


def _project_worker_block(proj, worker_policy):
    """Find the project block without inventing a default-project inheritance."""
    if proj is None:
        return None, ""
    per_project = _read_json_file(
        os.path.join(str(proj), ".agenthub_personal", "worker_policy.json"), None)
    if isinstance(per_project, dict) and per_project:
        return per_project, "project"
    projects = (worker_policy.get("projects") or {}) if isinstance(worker_policy, dict) else {}
    for key in (str(proj), proj.name):
        if key in projects and isinstance(projects[key], dict):
            return projects[key], "global:" + key
    return None, ""


def _settings_view(project):
    from personal import quota

    proj = _project_abs(project)
    auth_policy = _read_json_file(
        os.path.join(str(WORKSPACE), "config", "authorization_policy.json"), {})
    worker_policy = _read_json_file(
        os.path.join(str(WORKSPACE), "config", "worker_policy.json"), {})
    block, block_source = _project_worker_block(proj, worker_policy)

    snapshot = {}
    snapshot_error = ""
    if proj is not None:
        try:
            snapshot = quota.snapshot(str(proj))
        except Exception as exc:  # noqa: BLE001 - settings must not 500
            snapshot_error = "%s: %s" % (type(exc).__name__, exc)
    ledger = {}
    for bucket in snapshot.get("buckets") or []:
        ledger.setdefault(bucket.get("client"), {})[bucket.get("role")] = bucket

    try:
        policy = quota.load_policy()
    except Exception:  # noqa: BLE001
        policy = {}
    catalog = client_catalog.catalog("balanced")
    clients = []
    for row in catalog.get("clients") or []:
        agent = row.get("agent")
        budgets = (policy.get("budgets") or {}).get(agent) or {}
        bucket = (ledger.get(agent) or {}).get("execute")
        enabled = None
        if isinstance(block, dict):
            entry = block.get(agent)
            if isinstance(entry, dict):
                enabled = bool(entry.get("enabled"))
        clients.append({
            "agent": agent,
            "label": row.get("label") or agent,
            "selectable": bool(row.get("selectable")),
            "block_reason": row.get("block_reason") or "",
            "status": row.get("status") or "UNKNOWN",
            "auth": row.get("auth") or {},
            "online_verified": bool(row.get("online_verified")),
            "verification": row.get("verification") or {},
            "policy": {
                "execute": budgets.get("execute", 0),
                "plan": budgets.get("plan", 0),
                "review": budgets.get("review", 0),
            },
            "ledger": bucket,
            "project_enabled": enabled,
        })

    return {
        "schema": "agenthub.panel.settings/1",
        "version": APP_VERSION,
        "build": {
            "app_root": str(WORKSPACE),
            "data_root": str(_runtime.data_root()),
            "frozen": bool(_runtime.is_frozen()),
        },
        "project": {
            "path": str(proj) if proj is not None else "",
            "initialized": bool(proj is not None and (proj / ".agenthub_personal").is_dir()),
            "worker_policy_source": block_source,
            "worker_policy": block or {},
        },
        "authorization": {
            "policy": auth_policy,
            "deny_unknown_clients": bool(auth_policy.get("deny_unknown_clients")),
            "deny_unknown_models": bool(auth_policy.get("deny_unknown_models")),
            "origin_forbid_clients": auth_policy.get("origin_forbid_clients") or {},
            "global_forbid_clients": auth_policy.get("global_forbid_clients") or [],
            "note": "显式项目授权只增加预算，不替代认证、订阅与在线验证。",
        },
        "clients": clients,
        "ledger": {
            "available": bool(proj is not None and not snapshot_error),
            "error": snapshot_error,
            "buckets": snapshot.get("buckets") or [],
        },
        "advanced": {
            "dag": "developer",
            "tools": "experimental",
            "token_saver": "experimental",
            "adapters": "experimental",
        },
        "limitations": [
            "本地预览版未执行真实在线客户端派发；非 Local 客户端一律标记未在线验证。",
            "不承诺 Token 节省百分比；Token-Saver 为实验性功能。",
            "预算只显示账本中的 limit/spent/reserved；客户端剩余额度保持 UNKNOWN。",
        ],
    }


def _control_view(project, action):
    """Apply pause/resume/stop; resume relaunches a paused scheduler.

    Pausing makes the scheduler exit after the current step and leaves PENDING
    steps behind.  Clearing the pause flag alone would leave them stuck, so a
    resume with no live process starts a fresh run for the remaining steps.
    """
    target = project or SESSION["project"]
    result = workbench.control(target, action)
    if action == "resume":
        status = workbench.process_status(target)
        if not status.get("running"):
            view = workbench.view(target)
            pending = [s for s in (view.get("steps") or [])
                       if s.get("status") in ("PENDING", "RUNNING")]
            if pending:
                result["restarted"] = workbench.start_run(target)
                result["note"] = "没有存活进程，已为剩余 PENDING 步骤重新启动"
    return result


def _grant_view(payload, project):
    from personal import quota

    proj = _project_abs(project)
    if proj is None:
        raise ValueError("请先选择项目")
    if not (proj / ".agenthub_personal").is_dir():
        raise ValueError("项目尚未初始化，先在首页生成计划或新建项目")
    client = str(payload.get("client") or "").strip().lower()
    if client not in GRANT_CLIENTS:
        raise ValueError("该客户端不支持在线授权: %s" % (client or "(空)"))
    role = str(payload.get("role") or "execute").strip().lower()
    if role != "execute":
        raise ValueError("首发只开放 execute 预算授权")
    try:
        amount = int(payload.get("amount") or 0)
    except (TypeError, ValueError):
        raise ValueError("增加次数必须是整数")
    if amount < 1 or amount > 5:
        raise ValueError("单次授权范围是 1–5 次")
    result = quota.grant(str(proj), client, role, amount)
    result["note"] = "授权只写入当前项目账本；不会调用客户端，也不会自动执行。"
    return result


# --------------------------------------------------------------------------
# CLI 调用
# --------------------------------------------------------------------------
def _cli_command(subargs, project=None):
    """构造 python -B -X utf8 personal/cli.py [--project P] <subargs>"""
    cmd = [sys.executable, "-B", "-X", "utf8", CLI_PATH]
    proj = project if project is not None else SESSION["project"]
    if proj:
        cmd += ["--project", str(proj)]
    cmd += [str(a) for a in subargs]
    return cmd


def _error_result(cmd, message, returncode=None, stdout="", stderr="", degraded=False):
    return {
        "ok": False,
        "degraded": degraded,
        "error": message,
        "command": " ".join(shlex.quote(c) for c in cmd),
        "returncode": returncode,
        "stdout": stdout,
        "stderr": stderr,
        "data": {},
    }


def _invoke(subargs, project=None, timeout=CLI_TIMEOUT):
    """调用 CLI，返回统一结构（data 为 CLI 输出解析后的 JSON）。"""
    cmd = _cli_command(subargs, project)
    abs_cli = os.path.join(WORKSPACE, CLI_PATH)
    if not os.path.isfile(abs_cli):
        return _error_result(
            cmd,
            "主线 CLI 尚不可用（未找到 %s），面板以降级模式运行。" % CLI_PATH,
            degraded=True,
        )
    try:
        proc = subprocess.run(
            cmd,
            cwd=WORKSPACE,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return _error_result(cmd, "CLI 执行超时（%s 秒）" % timeout)
    except OSError as exc:
        return _error_result(cmd, "CLI 启动失败: %s" % exc)

    stdout, stderr = proc.stdout or "", proc.stderr or ""
    data = None
    stripped = stdout.strip()
    if stripped:
        try:
            data = json.loads(stripped)
        except (json.JSONDecodeError, ValueError):
            data = {"raw": stdout}

    ok = proc.returncode == 0
    result = {
        "ok": ok,
        "degraded": False,
        "error": None
        if ok
        else (stderr.strip() or "CLI 返回非零退出码 %d" % proc.returncode),
        "command": " ".join(shlex.quote(c) for c in cmd),
        "returncode": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "data": data if data is not None else {},
    }
    return result


def _panel_result(fn):
    """V1.2 面板本地 API 的统一返回壳（不经过 CLI 子进程）。"""
    try:
        return {"ok": True, "error": None, "data": fn()}
    except Exception as exc:  # noqa: BLE001 - 面板边界，统一转成 JSON 错误
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "data": {}}


def _doctor_view():
    return workbench.core.doctor()


def _runtime_view():
    """N01：面板实际加载路径 + 版本握手结果（只读，不触发任何进程）。"""
    if _runtime_handshake is None:
        return {"schema": "agenthub.runtime.handshake/1", "component": "panel",
                "status": "UNAVAILABLE", "compatible": True,
                "detail": "运行环境未安装 agenthub_runtime（旧安装）",
                "panel": {"file": os.path.realpath(__file__), "app_version": APP_VERSION}}
    doc = _runtime_handshake.hello("panel")
    doc["panel"] = {"file": os.path.realpath(__file__), "app_version": APP_VERSION,
                    "python": sys.executable, "root": WORKSPACE}
    return doc


def _v14():
    """V1.4 增量模块的延迟导入（面板进程内只导入一次）。"""
    from personal.v14 import (adaptive, conversation, dashboard, memory, modes,  # noqa: F401
                              planner, projects, sessions, tools)
    return {"adaptive": adaptive, "conversation": conversation, "dashboard": dashboard,
            "memory": memory, "modes": modes, "planner": planner, "projects": projects,
            "sessions": sessions, "tools": tools}

# --------------------------------------------------------------------------
# HTTP 处理
# --------------------------------------------------------------------------
_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".ico": "image/x-icon",
}



def _security(handler):
    from app.l05.l05_security import Security
    if not hasattr(handler.server, "agenthub_security"):
        # HTTPServer invokes handlers only after construction completes.
        handler.server.agenthub_security = Security(handler.server.server_port)
    return handler.server.agenthub_security

class PanelHandler(BaseHTTPRequestHandler):
    server_version = "AgentHubPanel/1.0"

    # ---------- 响应工具 ----------
    def _send_bytes(self, body, content_type, status=200, cache=False, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if not cache else "public, max-age=60")
        for key, value in (headers or {}).items():
            self.send_header(str(key), str(value))
        if getattr(self, "_new_session", None):
            self.send_header("Set-Cookie", _security(self).cookie_header(self._new_session))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, "application/json; charset=utf-8", status)

    def _serve_static(self, path):
        rel = path.lstrip("/") or "index.html"
        target = os.path.realpath(os.path.join(PANEL_DIR, rel.replace("/", os.sep)))
        if os.path.commonpath([PANEL_DIR, target]) != PANEL_DIR:
            self._send_json({"ok": False, "error": "禁止访问面板目录之外的文件"}, 403)
            return
        if os.path.isdir(target):
            target = os.path.join(target, "index.html")
        if not os.path.isfile(target):
            self._send_json({"ok": False, "error": "文件不存在: %s" % rel}, 404)
            return
        try:
            with open(target, "rb") as fh:
                body = fh.read()
        except OSError as exc:
            self._send_json({"ok": False, "error": "读取失败: %s" % exc}, 500)
            return
        if target.endswith(".html") and getattr(self, "_state_token", None):
            # Add CSRF only to this origin's fetch calls; never forward to external URLs.
            script = ("<script>const ahFetch=window.fetch.bind(window);window.fetch=(u,o={})=>{"
                      "if(new URL(u,location.href).origin===location.origin){"
                      "o={...o,headers:{...o.headers,'X-L05-Token':'%s'}};}"
                      "return ahFetch(u,o);};</script>" % self._state_token)
            body = body.replace(b"<head>", b"<head>" + script.encode("utf-8"), 1)
        ctype = _CONTENT_TYPES.get(os.path.splitext(target)[1].lower(), "application/octet-stream")
        self._send_bytes(body, ctype)

    # ---------- GET ----------
    def do_GET(self):
        parsed = urlparse(self.path)
        security = _security(self)
        allowed, code = security.get_ok(self, parsed.path.startswith("/api/"))
        if not allowed:
            self._send_json({"ok": False, "code": code}, 403)
            return
        if parsed.path in ("/", "/index.html"):
            self._new_session, self._state_token = security.new_session()
        path, qs = parsed.path, parse_qs(parsed.query, keep_blank_values=True)
        project = _norm_project(qs.get("project", [None])[0])
        step = (qs.get("step", [""])[0] or "").strip()

        if path in ("/", "/index.html"):
            self._serve_static("index.html")
            return
        if path == "/api/status":
            # 状态即使降级也返回 200，便于前端渲染占位内容。
            self._send_json(_invoke(["status", "--json"], project))
            return
        if path == "/api/logs":
            sub = ["logs"] + (["--step", step] if step else []) + ["--json"]
            result = _invoke(sub, project)
            if not result.get("ok"):
                # Fresh install / no project: an empty view is still a valid view.
                result = {"ok": True, "logs": "", "entries": [],
                          "note": result.get("error") or "项目未初始化或暂无日志"}
            self._send_json(result, 200)
            return
        if path == "/api/artifacts":
            sub = ["artifacts"] + (["--step", step] if step else []) + ["--json"]
            result = _invoke(sub, project)
            if not result.get("ok"):
                result = {"ok": True, "artifacts": [], "count": 0,
                          "note": result.get("error") or "项目未初始化或暂无产物"}
            self._send_json(result, 200)
            return
        # ---- V1.2 新增（保留上面 V1.1 全部 API 不变） ----
        if path == "/api/projects":
            self._send_json(_panel_result(workbench.list_projects))
            return
        if path == "/api/project":
            self._send_json(_panel_result(lambda: workbench.view(project or SESSION["project"])))
            return
        if path == "/api/templates":
            self._send_json(_panel_result(templates.list_templates))
            return
        if path == "/api/routing":
            self._send_json(_panel_result(routing.describe_matrix))
            return
        if path == "/api/routing/recommend":
            kind = (qs.get("task_type", ["simple_implementation"])[0] or "").strip()
            self._send_json(_panel_result(lambda: routing.recommend_kind(kind)))
            return
        if path == "/api/quota":
            self._send_json(_panel_result(lambda: workbench.quota_view(project or SESSION["project"])))
            return
        if path == "/api/history":
            limit = int((qs.get("limit", ["250"])[0] or 250))
            self._send_json(_panel_result(lambda: workbench.history(project or SESSION["project"], limit)))
            return
        if path == "/api/test-results":
            self._send_json(_panel_result(lambda: workbench.test_results(project or SESSION["project"])))
            return
        if path == "/api/artifact-preview":
            target = (qs.get("path", [""])[0] or "")
            self._send_json(_panel_result(lambda: workbench.artifact_preview(
                project or SESSION["project"], target)))
            return
        if path == "/api/run/status":
            self._send_json(_panel_result(lambda: workbench.process_status(project or SESSION["project"])))
            return
        if path == "/api/run/log":
            self._send_json(_panel_result(lambda: workbench.run_log(project or SESSION["project"])))
            return
        if path == "/api/events":
            limit = int((qs.get("limit", ["120"])[0] or 120))
            self._send_json(_panel_result(lambda: workbench.events(project or SESSION["project"], limit)))
            return
        if path == "/api/doctor":
            self._send_json(_panel_result(_doctor_view))
            return
        if path == "/api/runtime":
            # N01：返回产品版本、源码摘要与面板实际加载路径。
            self._send_json(_runtime_view())
            return
        if path == "/api/project/validate":
            target = (qs.get("path", [None])[0] or project or "")
            self._send_json(_panel_result(lambda: task_store.validate_project(target)))
            return
        if path == "/api/capabilities":
            self._send_json(_panel_result(task_store.capabilities))
            return
        if path == "/api/clients":
            mode = (qs.get("mode", ["balanced"])[0] or "balanced").strip()
            self._send_json(_panel_result(lambda: client_catalog.catalog(mode)))
            return
        if path == "/api/settings":
            self._send_json(_panel_result(lambda: _settings_view(
                project or SESSION["project"])))
            return
        if path == "/api/artifact-download":
            target = (qs.get("path", [""])[0] or "")
            self._artifact_download(project or SESSION["project"], target)
            return
        # ---- V1.4 智能工作台 ----
        if path == "/api/v14/modes":
            self._send_json(_panel_result(lambda: _v14()["modes"].describe()))
            return
        if path == "/api/v14/home":
            target = project or SESSION["project"]
            def _home():
                mods = _v14()
                return mods["dashboard"].home(target) if target else mods["dashboard"].overview()
            self._send_json(_panel_result(_home))
            return
        if path == "/api/v14/overview":
            self._send_json(_panel_result(lambda: _v14()["dashboard"].overview()))
            return
        if path == "/api/v14/adapters":
            def _adapters():
                mods = _v14()
                return {"planner": mods["planner"].upstream_probe(),
                        "memory": mods["memory"].upstream_probe(),
                        "adaptive": mods["adaptive"].upstream_probe()}
            self._send_json(_panel_result(_adapters))
            return
        if path == "/api/v14/draft":
            self._send_json(_panel_result(lambda: _v14()["conversation"].load_draft(
                project or SESSION["project"])))
            return
        if path == "/api/v14/execution":
            self._send_json(_panel_result(lambda: _v14()["adaptive"].collect(
                project or SESSION["project"])))
            return
        if path == "/api/v14/sessions":
            self._send_json(_panel_result(lambda: _v14()["sessions"].list_sessions(
                project or SESSION["project"])))
            return
        if path == "/api/v14/session":
            sid = (qs.get("id", [""])[0] or "").strip()
            self._send_json(_panel_result(lambda: _v14()["sessions"].load(
                project or SESSION["project"], sid)))
            return
        if path == "/api/v14/resume":
            self._send_json(_panel_result(lambda: _v14()["sessions"].resume(
                project or SESSION["project"])))
            return
        if path == "/api/v14/memory":
            target = project or SESSION["project"]
            query = (qs.get("q", [""])[0] or "")
            limit = int((qs.get("limit", ["20"])[0] or 20))
            def _memory():
                mods = _v14()
                if not target:
                    return {"records": [], "count": 0, "query": query}
                return mods["memory"].recall(target, query, limit=limit)
            self._send_json(_panel_result(_memory))
            return
        if path == "/api/v14/tools":
            self._send_json(_panel_result(lambda: _v14()["tools"].inventory(
                project or SESSION["project"])))
            return
        if path == "/api/v14/parallel":
            self._send_json(_panel_result(lambda: _v14()["projects"].parallel_state()))
            return
        if path == "/api/tasks":
            self._send_json(_panel_result(lambda: task_store.get_tasks(project)))
            return
        if path == "/api/workflows":
            self._send_json(_panel_result(task_store.list_workflows))
            return
        if path.startswith("/api/"):
            self._send_json({"ok": False, "error": "未知 API: %s" % path}, 404)
            return
        self._serve_static(path)

    def _artifact_download(self, project, path):
        """下载项目内产物；与预览共用同一套越界检查，绝不读取项目外文件。"""
        try:
            if not project:
                raise ValueError("未选择项目")
            p = workbench.resolve(project)
            raw = str(path or "").replace("\\", "/")
            if not raw:
                raise ValueError("缺少产物路径")
            target = (p / raw).resolve()
            if os.path.commonpath([str(target), str(p)]) != str(p):
                raise ValueError("禁止读取项目目录之外的产物")
            if not target.is_file():
                raise FileNotFoundError("产物不存在: %s" % path)
            body = target.read_bytes()
            ctype = _CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
            from urllib.parse import quote
            name = target.name
            disp = "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (
                name.encode("ascii", "ignore").decode("ascii") or "artifact", quote(name))
            self._send_bytes(body, ctype, headers={"Content-Disposition": disp})
        except FileNotFoundError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 404)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 403 if "越界" in str(exc)
                            or "项目目录之外" in str(exc) else 400)
        except OSError as exc:
            self._send_json({"ok": False, "error": "读取失败: %s" % exc}, 500)

    def do_HEAD(self):
        self.do_GET()

    # ---------- POST ----------
    def do_POST(self):
        allowed, code = _security(self).post_ok(self)
        if not allowed:
            self._send_json({"ok": False, "code": code}, 403)
            return
        parsed = urlparse(self.path)
        if parsed.path not in ("/api/action", "/api/tasks", "/api/workflows",
                               "/api/projects", "/api/templates", "/api/plan",
                               "/api/repair", "/api/run", "/api/control", "/api/handoff",
                               "/api/goal", "/api/v14", "/api/settings"):
            self._send_json({"ok": False, "error": "不支持的 POST 路径"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json({"ok": False, "error": "无效的 Content-Length"}, 400)
            return
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json({"ok": False, "error": "请求体不是合法 JSON"}, 400)
            return
        if not isinstance(payload, dict):
            self._send_json({"ok": False, "error": "请求体必须是 JSON 对象"}, 400)
            return

        action = str(payload.get("action", "")).strip()
        project = _norm_project(payload.get("project"))
        if project:
            SESSION["project"] = str(project)

        # ---- 设置与显式授权（首发新增；只读汇总 + owner grant） ----
        if parsed.path == "/api/settings":
            target = project or SESSION["project"]
            if action == "grant":
                self._send_json({"ok": False, "code": "MANUAL_CLI_REQUIRED"}, 410)
                return
            if action in ("", "refresh"):
                self._send_json(_panel_result(lambda: _settings_view(target)))
                return
            raise ValueError("未知设置操作: %s" % action)

        # ---- V1.4 智能工作台（对话 / 计划 / 执行 / 导入 / 工具） ----
        if parsed.path == "/api/v14":
            mods = _v14()
            target = project or SESSION["project"]

            def _v14_call():
                if action == "chat":
                    result = mods["conversation"].chat(
                        project=project, text=payload.get("text") or "",
                        mode=payload.get("mode") or "balanced",
                        attachments=payload.get("attachments") or [],
                        constraints=payload.get("constraints") or [],
                        display_name=payload.get("name") or "",
                        session_id=payload.get("session") or "",
                        preferred_agent=str(payload.get("preferred_agent") or ""),
                        preferred_model=str(payload.get("preferred_model") or ""),
                        reasoning_effort=str(payload.get("reasoning_effort") or ""))
                    SESSION["project"] = result["abs_project"]
                    return {"session_id": result["session_id"], "project": result["project"],
                            "mode": result["mode"], "created": result["created"],
                            "imported": result["imported"], "reply": result["reply"],
                            "preview": result["preview"], "draft_id": result["draft"]["id"],
                            "step_count": result.get("step_count"),
                            "route": result.get("route"),
                            "route_label": result.get("route_label"),
                            "route_reason": result.get("route_reason"),
                            "complexity": result.get("complexity"),
                            "dag_stats": result.get("dag_stats"),
                            "dag_bypassed": result.get("dag_bypassed")}
                if action == "revise":
                    return mods["conversation"].revise(target, payload.get("instruction") or "",
                                                       payload.get("session") or "")
                if action == "tune":
                    return mods["conversation"].tune(
                        target, agent=str(payload.get("agent") or ""),
                        model=str(payload.get("model") or ""),
                        effort=str(payload.get("effort") or ""),
                        scope=str(payload.get("scope") or "implement"))
                if action == "apply":
                    result = mods["conversation"].apply(target, payload.get("session") or "",
                                                        payload.get("mode") or "")
                    return result
                if action == "discard":
                    return mods["conversation"].discard(target)
                if action == "execute":
                    result = mods["projects"].start_run(
                        target, payload.get("mode") or "",
                        payload.get("repair_rounds"),
                        payload.get("session") or "")
                    SESSION["project"] = target
                    return result
                if action == "import":
                    info = mods["projects"].import_external(
                        payload.get("source"), payload.get("name") or "",
                        payload.get("goal"), payload.get("mode") or "copy",
                        payload.get("folder") or None)
                    SESSION["project"] = info["abs_path"]
                    return info
                if action == "parallel":
                    return mods["projects"].set_concurrency(int(payload.get("max") or 2))
                if action == "memory-forget":
                    return mods["memory"].forget(target, str(payload.get("id") or ""))
                if action == "tool":
                    return mods["tools"].dispatch(target, str(payload.get("tool") or ""),
                                                  payload.get("payload") or {})
                raise ValueError("未知 V1.4 操作: %s（可用 chat/revise/tune/apply/discard/execute/"
                                 "import/parallel/memory-forget/tool）" % action)

            self._send_json(_panel_result(_v14_call))
            return

        # V1.3 多项目工作台：项目、模板、DAG、运行与交接。
        if parsed.path == "/api/projects":
            def _projects_call():
                if action == "list":
                    return workbench.list_projects()
                if action == "create":
                    return workbench.create_project(
                        payload.get("display_name") or payload.get("name"),
                        payload.get("goal"),
                        payload.get("template_id") or None,
                        payload.get("folder") or None)
                raise ValueError("未知项目操作: %s（可用 list/create）" % action)
            self._send_json(_panel_result(_projects_call))
            return
        if parsed.path == "/api/templates":
            def _templates_call():
                if action == "apply":
                    return workbench.apply_template(project or SESSION["project"],
                                                    payload.get("template_id"))
                return templates.list_templates()
            self._send_json(_panel_result(_templates_call))
            return
        if parsed.path == "/api/plan":
            specs = payload.get("specs") or payload.get("tasks") or []
            self._send_json(_panel_result(lambda: workbench.save_dag(
                project or SESSION["project"], specs, payload.get("goal") or None)))
            return
        if parsed.path == "/api/repair":
            self._send_json(_panel_result(lambda: workbench.repair(
                project or SESSION["project"], str(payload.get("step") or "").strip(),
                payload.get("prompt"), payload.get("agent") or None,
                payload.get("model") if payload.get("model") not in (None, "", "UNKNOWN") else None,
                str(payload.get("note") or "")))
            )
            return
        if parsed.path == "/api/run":
            def _run_call():
                if action in ("start", "run"):
                    return workbench.start_run(project or SESSION["project"])
                if action in ("status", "state"):
                    return workbench.process_status(project or SESSION["project"])
                if action in ("log", "logs"):
                    return workbench.run_log(project or SESSION["project"])
                if action == "stop":
                    return workbench.control(project or SESSION["project"], "stop")
                raise ValueError("未知运行操作: %s（可用 start/stop/status/log）" % action)
            self._send_json(_panel_result(_run_call))
            return
        if parsed.path == "/api/control":
            self._send_json(_panel_result(lambda: _control_view(
                project or SESSION["project"], action)))
            return
        if parsed.path == "/api/handoff":
            self._send_json(_panel_result(lambda: workbench.handoff(
                project or SESSION["project"], str(payload.get("step") or "").strip(),
                str(payload.get("actor") or "").strip(),
                str(payload.get("note") or "").strip())))
            return
        if parsed.path == "/api/goal":
            self._send_json(_panel_result(lambda: workbench.save_goal(
                project or SESSION["project"], str(payload.get("goal") or ""))))
            return

        # V1.2：任务与工作流写入面板本地 API（直接走 core.load_state/save_state/append_event）。
        if parsed.path == "/api/tasks":
            self._send_json(_panel_result(lambda: task_store.mutate_tasks(project, action, payload)))
            return
        if parsed.path == "/api/workflows":
            def _workflow_call():
                if action == "list":
                    return task_store.list_workflows()
                if action == "save":
                    return task_store.save_workflow(payload.get("name"), payload.get("config") or payload)
                if action == "load":
                    return task_store.load_workflow(payload.get("name"))
                if action == "delete":
                    return task_store.delete_workflow(payload.get("name"))
                raise ValueError("未知工作流操作: %s（可用 list/save/load/delete）" % action)
            self._send_json(_panel_result(_workflow_call))
            return

        try:
            sub, err = _build_action_args(action, payload)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)
            return
        if err:
            self._send_json({"ok": False, "error": err}, 400)
            return

        result = _invoke(sub, project)
        self._send_json(result, 200 if result["ok"] else 502)

    def log_message(self, fmt, *args):
        # 保留基础访问日志，便于本机排查。
        sys.stderr.write("[panel] %s - %s\n" % (self.address_string(), fmt % args))


def _build_action_args(action, payload):
    """把 /api/action 的 body 映射为 CLI 子命令参数。"""
    sub = []
    if action == "project-init":
        goal = str(payload.get("goal", "")).strip()
        if not goal:
            raise ValueError("project-init 需要提供 goal")
        sub = ["project-init", "--goal", goal]
    elif action == "plan":
        sub = ["plan"]
        agents = payload.get("agents")
        if agents:
            sub += ["--agents", str(agents)]
        for key in ("parallel", "timeout", "budget"):
            val = payload.get(key)
            if val not in (None, ""):
                sub += ["--" + key, str(val)]
    elif action == "run":
        sub = ["run"]
    elif action in ("pause", "resume", "stop"):
        sub = ["control", action]
    elif action == "reconcile":
        # 人工交接：仅 UNCERTAIN 步骤可交接，主线 CLI 强制 by/reason。
        sub = ["reconcile", "--step", str(payload.get("step", "")).strip(),
               "--by", str(payload.get("by", "")).strip(),
               "--reason", str(payload.get("reason", "")).strip()]
        if not payload.get("step") or not payload.get("by") or not payload.get("reason"):
            raise ValueError("reconcile 需要提供 step、by、reason")
    elif action == "review":
        sub = ["review"]
        step = str(payload.get("step", "")).strip()
        decision = str(payload.get("decision", "")).strip()
        evidence = str(payload.get("evidence", "")).strip()
        if not step:
            raise ValueError("review 需要提供 step")
        if decision not in ("ACCEPTED", "REJECTED"):
            raise ValueError("review 的 decision 必须是 ACCEPTED 或 REJECTED")
        if not evidence:
            raise ValueError("review 需要提供 evidence（主线 CLI 强制要求）")
        sub += ["--step", step, "--decision", decision, "--evidence", evidence]
    else:
        raise ValueError(
            "未知 action: %s（可选 project-init/plan/run/pause/resume/stop/reconcile/review）" % action
        )
    return sub, None


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
def _ensure_first_run() -> None:
    """Create the two synthetic sample projects on a fresh install (idempotent)."""
    try:
        scripts = os.path.join(WORKSPACE, "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import init_samples  # noqa: WPS433 - shipped helper, stdlib only

        init_samples.ensure(app_root=WORKSPACE)
    except Exception:  # noqa: BLE001 - never block the panel on a broken sample
        pass


def main(first=None, second=None):
    """两种入口：

    1. 直接运行 server.py：main() 读取 sys.argv。
    2. 主线 CLI 的 `panel` 子命令：main(host, port) 位置参数调用。
       无论传入什么 host，本服务始终绑定回环地址 HOST。
    """
    if isinstance(first, str):
        if first not in (HOST, "localhost"):
            raise ValueError("面板只能绑定 127.0.0.1")
        port = int(second) if second is not None else DEFAULT_PORT
        argv = []
    else:
        argv = list(sys.argv[1:]) if first is None else list(first)
        parser = argparse.ArgumentParser(description="AgentHub 个人版用户操作面板（仅绑定本机）")
        parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="监听端口，默认 8765")
        parser.add_argument("--project", default=SESSION["project"], help="默认项目路径")
        args = parser.parse_args(argv)
        if args.project:
            SESSION["project"] = args.project
        port = args.port

    _ensure_first_run()
    ThreadingHTTPServer.allow_reuse_address = False
    httpd = ThreadingHTTPServer((HOST, port), PanelHandler)
    from app.l05.l05_security import Security
    httpd.agenthub_security = Security(httpd.server_port)
    print("AgentHub 面板已启动: http://%s:%d" % (HOST, port))
    print("工作区: %s" % WORKSPACE)
    print("默认项目: %s" % (SESSION["project"] or "（未设置，请填写项目路径）"))
    print("CLI:      %s%s" % (
        os.path.join(WORKSPACE, CLI_PATH),
        "" if os.path.isfile(os.path.join(WORKSPACE, CLI_PATH)) else "（尚不存在，降级模式）",
    ))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
