#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""L05 consolidated console gateway.

* Loopback only (127.0.0.1).
* Serves the reused K10 eight-page UI.
* Uses the single J05 AgentHub Core read-only; no second core copy.
* LIVE values come from core state; FIXTURE is an isolated, labelled source.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

APP_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = Path(__file__).resolve().parents[2]
for _entry in (APP_DIR, ROOT_DIR, ROOT_DIR / "src"):
    if str(_entry) not in sys.path:
        sys.path.insert(0, str(_entry))

from l05 import (l05_actions, l05_core, l05_fixture, l05_paths, l05_probe,  # noqa: E402
                 l05_security, l05_v030, l05_views)

try:  # P03 usability layer; optional so an older tree keeps working
    from agenthub_ux import panel_api as ux_api
except Exception:  # noqa: BLE001
    ux_api = None

try:  # S03 project onboarding workbench; optional on older trees
    from agenthub_projects import api as s03_api
except Exception:  # noqa: BLE001
    s03_api = None

try:  # v0.4.0 unified registry: one hook for all module APIs and pages
    from agenthub_integration import panel_modules as v04_panel
except Exception:  # noqa: BLE001
    v04_panel = None

HOST = "127.0.0.1"
DEFAULT_PORT = 8910
UI_DIR = l05_paths.UI_DIR
FIXTURE_DIR = l05_paths.FIXTURE_DIR
S03_UI_DIR = ROOT_DIR / "agenthub_projects" / "ui"

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".json": "application/json; charset=utf-8",
    ".ico": "image/x-icon",
}

SECURITY = l05_security.Security(DEFAULT_PORT)


def _mode(query: dict, payload: dict | None = None) -> str:
    if payload and str(payload.get("mode") or "").strip():
        return "fixture" if str(payload["mode"]).strip() == "fixture" else "live"
    if os.environ.get("L05_MODE", "").strip() == "fixture":
        return "fixture"
    value = (query.get("mode", [""])[0] or "").strip()
    return "fixture" if value == "fixture" else "live"


def _result(data) -> dict:
    return {"ok": True, "data": data, "error": None}


def _error(message: str, code: str, status: int = 400) -> dict:
    return {"ok": False, "data": {}, "error": message, "code": code}


def _project_path(project: str) -> Path:
    target = l05_probe._project_bounds(project)
    if target is None:
        raise PermissionError("项目不在 L05 授权数据区")
    return target


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentHubL05/0.5"

    # ---------------- response helpers ----------------
    def _send_bytes(self, body: bytes, ctype: str, status: int = 200, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; "
                         "style-src 'self' 'unsafe-inline'; script-src 'self'")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, status: int = 200, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, "application/json; charset=utf-8", status, headers)

    def _static(self, path: str):
        rel = unquote(path.lstrip("/")) or "index.html"
        if rel.startswith("fixture/"):
            root, rel = FIXTURE_DIR, rel[len("fixture/"):]
        else:
            root = UI_DIR
        target = (root / rel.replace("/", os.sep)).resolve()
        try:
            if os.path.commonpath([str(root.resolve()), str(target)]) != str(root.resolve()):
                self._json(_error("禁止访问目录之外的文件", "PATH_FORBIDDEN", 403), 403)
                return
        except ValueError:
            self._json(_error("非法路径", "PATH_FORBIDDEN", 403), 403)
            return
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            self._json(_error("文件不存在: %s" % rel, "NOT_FOUND", 404), 404)
            return
        ctype = CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
        self._send_bytes(target.read_bytes(), ctype)

    # ---------------- GET ----------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query, keep_blank_values=True)
        project = (qs.get("project", [""])[0] or "").strip()
        mode = _mode(qs)
        api = path.startswith("/api/")
        ok, code = SECURITY.get_ok(self, api=api)
        if not ok:
            status = 403 if code in ("HOST_NOT_ALLOWED", "ORIGIN_REJECTED") else 401
            self._json(_error(code, code, status), status)
            return
        try:
            if path in ("/", "/index.html"):
                self._static("index.html")
                return
            if path == "/favicon.ico":
                self._send_bytes(b"", "image/x-icon", 204)
                return
            if path in ("/projects", "/projects.html", "/projects.js", "/projects.css",
                        "/task_center.html", "/testing.html", "/devops.html",
                        "/devops.js", "/devops.css", "/integration.html"):
                if v04_panel is None:
                    self._json(_error("统一接入层未安装（缺 agenthub_integration）",
                                      "V04_UNAVAILABLE", 501), 501)
                    return
                entry = v04_panel.page(path.lstrip("/"))
                if entry is None:
                    self._json(_error("页面未部署：%s" % path, "PAGE_UNAVAILABLE", 404), 404)
                    return
                _serve_module_page(self, entry)
                return
            if (path.startswith("/api/v04/") or path.startswith("/api/v040/")
                    or path.startswith("/api/taskcenter/")
                    or path.startswith("/api/s03/")
                    or path.startswith("/api/l05/testing/")
                    or path.startswith("/api/l06/")):
                if v04_panel is None:
                    self._json(_error("统一接入层未安装（缺 agenthub_integration）",
                                      "V04_UNAVAILABLE", 501), 501)
                    return
                status, doc = v04_panel.handle_get(
                    path, {k: v[-1] for k, v in qs.items()})
                self._json(doc, status)
                return
            if path == "/api/l05/health":
                runtime = l05_v030.runtime_block()
                self._json(_result({
                    "schema": "agenthub.l05.health/1", "ok": True, "mode": mode,
                    "version": l05_views.APP_VERSION, "generated_at": l05_core.now_iso(),
                    "core": l05_core.redact(str(l05_paths.core_dir())),
                    "runtime": {"status": runtime.get("status"),
                                "version": runtime.get("version"),
                                "build_id": runtime.get("build_id"),
                                "channel": runtime.get("channel")},
                }))
                return
            if path == "/api/l05/v030/runtime":
                self._json(_result(l05_v030.runtime_block()))
                return
            if path == "/api/l05/v030/clients":
                probe = (qs.get("probe", [""])[0] or "").strip() in ("1", "true", "yes")
                self._json(_result(l05_v030.clients_block(probe=probe)))
                return
            if path == "/api/l05/v030/tasks":
                self._json(_result(l05_v030.tasks_block()))
                return
            if path == "/api/l05/v030/workflows":
                self._json(_result(l05_v030.workflows_block()))
                return
            if path == "/api/l05/v030/cost":
                self._json(_result(l05_v030.cost_mode_block(project or None)))
                return
            if path == "/api/l05/bootstrap":
                token = SECURITY.state_token(SECURITY.cookies(self).get(
                    l05_security.SESSION_COOKIE, ""))
                data = (l05_fixture.bootstrap(token) if mode == "fixture"
                        else l05_views.bootstrap(token))
                self._json(_result(data))
                return
            if path.startswith("/api/l05/") and path.split("/")[-1] in l05_views.VIEWS:
                name = path.split("/")[-1]
                data = (l05_fixture.view(name, project or None) if mode == "fixture"
                        else l05_views.view(name, project or None))
                self._json(_result(data))
                return
            if path == "/api/l05/artifact":
                if mode == "fixture":
                    self._json(_error("Fixture 模式没有真实产物", "FIXTURE_NO_ARTIFACT", 409), 409)
                    return
                self._artifact(project, (qs.get("path", [""])[0] or "").strip())
                return
            if path == "/api/l05/artifact/download":
                if mode == "fixture":
                    self._json(_error("Fixture 模式没有真实产物", "FIXTURE_NO_ARTIFACT", 409), 409)
                    return
                self._download(project, (qs.get("path", [""])[0] or "").strip())
                return
            if path == "/api/l05/handoff/download":
                if mode == "fixture":
                    self._json(_error("Fixture 模式没有真实交接文件", "FIXTURE_NO_ARTIFACT", 409), 409)
                    return
                self._handoff_download((qs.get("name", [""])[0] or "").strip())
                return
            if path == "/api/l05/workspace/shot":
                if mode == "fixture":
                    self._json(_error("Fixture 截图是合成示意，不提供文件", "FIXTURE_NO_ARTIFACT", 409), 409)
                    return
                self._shot((qs.get("session", [""])[0] or "").strip())
                return
            if path.startswith("/api/l05/ux/"):
                if ux_api is None:
                    self._json(_error("使用层未安装（缺 agenthub_ux）", "UX_UNAVAILABLE", 501), 501)
                    return
                outcome = ux_api.handle_get(path, {k: v[0] for k, v in qs.items()})
                if outcome is None:
                    self._json(_error("未知 API: %s" % path, "UNKNOWN_API", 404), 404)
                    return
                status, doc = outcome
                if status == 200:
                    self._json(_result(doc))
                else:
                    self._json(_error(doc.get("error") or "使用层请求失败",
                                      doc.get("code") or "UX_FAILED", status), status)
                return
            if api:
                self._json(_error("未知 API: %s" % path, "UNKNOWN_API", 404), 404)
                return
            self._static(path)
        except PermissionError as exc:
            self._json(_error(str(exc), "PATH_FORBIDDEN", 403), 403)
        except FileNotFoundError as exc:
            self._json(_error(str(exc), "NOT_FOUND", 404), 404)
        except Exception as exc:  # noqa: BLE001 - gateway boundary
            self._json(_error("%s: %s" % (type(exc).__name__, exc), "VIEW_FAILED", 500), 500)

    def _artifact(self, project: str, rel: str):
        if not project:
            raise PermissionError("缺少项目")
        base = _project_path(project)
        parts = Path(rel.replace("\\", "/")).parts
        if not rel or rel.startswith(("/", "\\")) or ".." in parts:
            raise PermissionError("禁止读取项目目录之外的产物")
        data = l05_core.mod("workbench").artifact_preview(str(base), rel)
        l05_core.audit("artifact_preview", "%s/%s" % (project, rel))
        self._json(_result(l05_core.redact_obj(data)))

    def _download(self, project: str, rel: str):
        if not project or not rel:
            raise PermissionError("缺少项目或产物路径")
        base = _project_path(project)
        target = (base / rel.replace("\\", "/")).resolve()
        try:
            if os.path.commonpath([str(base), str(target)]) != str(base):
                raise PermissionError("禁止读取项目目录之外的产物")
        except ValueError as exc:
            raise PermissionError("非法产物路径") from exc
        if not target.is_file():
            raise FileNotFoundError("产物不存在")
        name = target.name
        disp = 'attachment; filename="%s"; filename*=UTF-8\'\'%s' % (
            name.encode("ascii", "ignore").decode("ascii") or "artifact", quote(name))
        self._send_bytes(target.read_bytes(),
                         CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream"),
                         headers={"Content-Disposition": disp})
        l05_core.audit("artifact_download", "%s/%s" % (project, rel))

    def _handoff_download(self, name: str):
        if "/" in name or "\\" in name or not name.endswith(".md"):
            raise PermissionError("非法交接文件名")
        target = (l05_paths.state_dir() / "handoffs" / name).resolve()
        if not target.is_file():
            raise FileNotFoundError("交接文件不存在")
        self._send_bytes(target.read_bytes(), "text/markdown; charset=utf-8",
                         headers={"Content-Disposition":
                                  "attachment; filename*=UTF-8''%s" % quote(name)})

    def _shot(self, session_id: str):
        row = next((s for s in l05_probe.load_sessions() if s.get("id") == session_id), None)
        if not row or not row.get("authorized"):
            raise PermissionError("截图会话未授权")
        base = _project_path(str(row.get("project") or ""))
        workspace = (base / str(row.get("workspace") or "")).resolve()
        try:
            if os.path.commonpath([str(base), str(workspace)]) != str(base):
                raise PermissionError("工作空间越界")
        except ValueError as exc:
            raise PermissionError("工作空间越界") from exc
        target = (workspace / str(row.get("screenshot") or "")).resolve()
        if not target.is_file() or target.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            raise FileNotFoundError("授权工作空间内没有截图")
        self._send_bytes(target.read_bytes(),
                         CONTENT_TYPES.get(target.suffix.lower(), "image/png"))
        l05_core.audit("workspace_screenshot", session_id)

    def do_HEAD(self):
        self.do_GET()

    # ---------------- POST ----------------
    def do_POST(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query, keep_blank_values=True)
        name = parsed.path[len("/api/l05/"):].strip("/") if parsed.path.startswith("/api/l05/") else ""
        if parsed.path.startswith("/api/v040/"):
            # The unified UI is read-only by design: no approve / grant /
            # run / budget path exists under /api/v040/.
            self._json(_error("统一界面为只读接口；审批、授予与执行只在本机 CLI",
                              "MANUAL_CLI_REQUIRED", 410), 410)
            return
        # v0.3.0: these approval endpoints are gone for good. Answer 410 before
        # any CSRF/session check so the removal is unambiguous to old clients.
        if name in ("settings/grant", "budget/approve", "budget/reject",
                    "approve", "reject", "grant"):
            self._json(_error("面板审批/直接授予接口已移除；请在真实控制台运行 "
                              "agenthub-admin.cmd", "MANUAL_CLI_REQUIRED", 410), 410)
            return
        ok, code = SECURITY.post_ok(self)
        if not ok:
            status = 403 if code in ("HOST_NOT_ALLOWED", "ORIGIN_REJECTED",
                                     "STATE_TOKEN_REQUIRED", "SESSION_REQUIRED") else 400
            self._json(_error(code, code, status), status)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._json(_error("无效的 Content-Length", "BAD_LENGTH"), 400)
            return
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(_error("请求体不是合法 JSON", "BAD_JSON"), 400)
            return
        if not isinstance(payload, dict):
            self._json(_error("请求体必须是 JSON 对象", "BAD_JSON"), 400)
            return
        if (parsed.path.startswith("/api/s03/action")
                or parsed.path == "/api/taskcenter/action"):
            if v04_panel is None:
                self._json(_error("统一接入层未安装（缺 agenthub_integration）",
                                  "V04_UNAVAILABLE", 501), 501)
                return
            status, doc = v04_panel.handle_post(parsed.path, payload)
            self._json(doc, status)
            return
        mode = _mode(qs, payload)
        name = parsed.path[len("/api/l05/"):].strip("/") if parsed.path.startswith("/api/l05/") else ""
        if parsed.path == "/api/l05/action":
            name = str(payload.get("action") or "").strip("/")
        try:
            if parsed.path == "/api/l05/ux/action":
                if ux_api is None:
                    self._json(_error("使用层未安装（缺 agenthub_ux）", "UX_UNAVAILABLE", 501), 501)
                    return
                outcome = ux_api.handle_post(parsed.path, payload)
                status, doc = outcome if outcome else (404, {"error": "未知 API"})
                if status == 200:
                    self._json(_result(doc))
                else:
                    self._json(_error(doc.get("error") or "使用层请求失败",
                                      doc.get("code") or "UX_FAILED", status), status)
                return
            if mode == "fixture":
                self._json(_result(l05_fixture.action(name, payload)))
                return
            if name in ("settings/grant", "budget/approve", "budget/reject",
                    "approve", "reject", "grant"):
                self._json(_error("面板审批/直接授予接口已移除；请在真实控制台运行 "
                                  "agenthub-admin.cmd", "MANUAL_CLI_REQUIRED", 410), 410)
                return
            if name not in l05_actions.ACTIONS:
                self._json(_error("未知操作: %s" % name, "UNKNOWN_ACTION", 404), 404)
                return
            data = l05_actions.run(name, payload)
            self._json(_result(data))
        except PermissionError as exc:
            self._json(_error(str(exc), "PERMISSION_DENIED", 403), 403)
        except l05_actions.ActionConflict as exc:
            self._json(_error(str(exc), "CONFLICT", 409), 409)
        except FileNotFoundError as exc:
            self._json(_error(str(exc), "NOT_FOUND", 404), 404)
        except ValueError as exc:
            self._json(_error(str(exc), "INVALID", 400), 400)
        except Exception as exc:  # noqa: BLE001
            self._json(_error("%s: %s" % (type(exc).__name__, exc), "ACTION_FAILED", 500), 500)

    def log_message(self, fmt, *args):
        sys.stderr.write("[l05] %s - %s\n" % (self.address_string(), fmt % args))


def _serve_page(self, name: str):
    """Serve a page with a fresh session cookie (kept out of the static path)."""
    sid, _token = SECURITY.new_session()
    body = (UI_DIR / name).read_bytes()
    self._send_bytes(body, "text/html; charset=utf-8",
                     headers={"Set-Cookie": SECURITY.cookie_header(sid),
                              "Vary": "Cookie"})


def _serve_index(self):
    _serve_page(self, "index.html")


def _serve_s03_page(self):
    """Serve the S03 page with a session cookie and an injected state token."""
    target = S03_UI_DIR / "projects.html"
    if not target.is_file():
        self._json(_error("S03 UI 缺失: projects.html", "S03_UI_MISSING", 404), 404)
        return
    sid, token = SECURITY.new_session()
    body = target.read_text(encoding="utf-8")
    body = body.replace("__L05_STATE_TOKEN__", token)
    self._send_bytes(body.encode("utf-8"), "text/html; charset=utf-8",
                     headers={"Set-Cookie": SECURITY.cookie_header(sid),
                              "Vary": "Cookie"})


def _serve_s03_asset(self, path: str):
    name = "projects.js" if path.endswith(".js") else "projects.css"
    content_type = CONTENT_TYPES.get(Path(name).suffix, "application/octet-stream")
    target = S03_UI_DIR / name
    if not target.is_file():
        self._json(_error("S03 UI 资源缺失: %s" % name, "S03_ASSET_MISSING", 404), 404)
        return
    self._send_bytes(target.read_bytes(), content_type)


def _serve_module_page(self, entry: dict):
    """Serve a registered module page; S03 gets a session cookie + state token."""
    target = Path(entry["file"])
    suffix = target.suffix.lower()
    content_type = CONTENT_TYPES.get(suffix, "application/octet-stream")
    if entry.get("inject"):
        sid, token = SECURITY.new_session()
        body = target.read_text(encoding="utf-8").replace("__L05_STATE_TOKEN__", token)
        self._send_bytes(body.encode("utf-8"), content_type,
                         headers={"Set-Cookie": SECURITY.cookie_header(sid),
                                  "Vary": "Cookie"})
        return
    self._send_bytes(target.read_bytes(), content_type)


# Bind the cookie-aware index handler (and the P03 start page).
Handler._static_original = Handler._static
def _static(self, path: str):
    rel = unquote(path.lstrip("/"))
    if rel in ("", "index.html"):
        _serve_index(self)
        return
    if rel == "start.html":
        _serve_page(self, "start.html")
        return
    Handler._static_original(self, path)
Handler._static = _static


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AgentHub L05 综合控制台（仅本机）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--host", default=HOST)
    args = parser.parse_args(argv)
    if args.host not in ("127.0.0.1", "localhost"):
        raise SystemExit("L05 只能绑定 127.0.0.1")
    try:
        from agenthub_runtime import handshake  # noqa: WPS433
        handshake.require("l05")
    except Exception as exc:  # noqa: BLE001 - RuntimeRefusal is the loud path
        if type(exc).__name__ == "RuntimeRefusal":
            print("[ERROR] %s" % exc, file=sys.stderr)
            return 3
        print("[WARN] runtime handshake unavailable: %s: %s"
              % (type(exc).__name__, exc), file=sys.stderr)
    SECURITY.port = args.port
    l05_paths.ensure_dirs()
    l05_core.init_core()

    class L05HttpServer(ThreadingHTTPServer):
        # Windows SO_REUSEADDR lets a second panel bind an in-use port; two
        # servers then split requests and write the same data root.
        allow_reuse_address = False
        daemon_threads = True

    httpd = L05HttpServer((HOST, args.port), Handler)
    print("L05 控制台: http://%s:%d" % (HOST, args.port))
    print("模式: LIVE（默认）/ FIXTURE（?mode=fixture 或 L05_MODE=fixture）")
    print("Core: %s" % l05_paths.core_dir())
    print("数据区: %s" % l05_paths.data_dir())
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
