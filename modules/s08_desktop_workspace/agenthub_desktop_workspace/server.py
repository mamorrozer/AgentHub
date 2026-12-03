"""独立工作台 UI 服务（127.0.0.1:8798）。

安全模型与 L02 panel 对齐，但不复用它的页面：
- 凭证不进 URL / DOM / 日志；
- 首次顶层导航在配对窗口内换 HttpOnly + SameSite=Strict Cookie；
- 所有 POST 必须带 ``X-S08-Workspace: 1`` 且同源；
- /api/state 只输出脱敏状态，没有 cap_id / secret / confirm_code。

所有动作仍然走 L02 Gateway / capability / 授权 / 停止链。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import errors, layout, state
from .capabilities import EDGE_CANDIDATES
from .paths import UI_DIR, edge_profile_dir

STATIC_TYPES = {".html": "text/html; charset=utf-8",
                ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".png": "image/png", ".svg": "image/svg+xml"}


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True


class S08WorkspaceServer:
    def __init__(self, controller, config: dict, *, host: str | None = None,
                 port: int | None = None):
        self.controller = controller
        self.config = config
        panel = config.get("panel") or {}
        self.host = host or panel.get("host") or "127.0.0.1"
        self.port = int(port or panel.get("port") or 8798)
        self.session_token = secrets.token_urlsafe(24)
        self.pair_seconds = float(panel.get("pair_seconds") or 25)
        self.pair_until = time.time() + self.pair_seconds
        self.paired = False
        self.browser_proc = None
        self.httpd = _Server((self.host, self.port), _Handler)
        self.httpd.panel = self
        self.port = self.httpd.server_port

    @property
    def url(self) -> str:
        return "http://%s:%d/" % (self.host, self.port)

    @property
    def browser_url(self) -> str:
        path = (self.config.get("browser_entry") or {}).get("path") or "/browser"
        return self.url.rstrip("/") + path

    def ok_cookie(self, handler) -> bool:
        for part in (handler.headers.get("Cookie") or "").split(";"):
            part = part.strip()
            if part.startswith("s08sid="):
                return hmac.compare_digest(part.split("=", 1)[1], self.session_token)
        return False

    def try_pair(self, *, navigation: bool) -> bool:
        if self.paired or time.time() > self.pair_until or not navigation:
            return False
        self.paired = True
        return True

    def pair_remaining(self) -> float:
        return max(0.0, round(self.pair_until - time.time(), 1))

    def rearm_pairing(self, seconds: float = 25.0) -> dict:
        self.paired = False
        self.pair_until = time.time() + float(seconds)
        return {"rearmed": True, "seconds": seconds}

    def serve_forever(self) -> None:
        self.httpd.serve_forever(poll_interval=0.2)

    def shutdown(self) -> None:
        try:
            self.httpd.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.httpd.server_close()
        except Exception:  # noqa: BLE001
            pass

    # -- state -------------------------------------------------------------
    def state(self) -> dict:
        payload = state.redact(self.controller.state())
        payload["panel"] = {
            "url": self.url, "port": self.port, "paired": self.paired,
            "pair_remaining_s": self.pair_remaining(),
            "refresh_ms": int((self.config.get("panel") or {}).get("refresh_ms") or 2200),
            "browser_entry": self.browser_url,
            "token_in_url": False, "token_in_dom": False, "token_in_log": False,
        }
        payload["at"] = state.now_iso()
        return payload

    # -- actions -----------------------------------------------------------
    def action(self, payload: dict) -> dict:
        op = str(payload.get("op") or "")
        ctl = self.controller
        try:
            if op == "request-session":
                return {"ok": True, "result": ctl.request_session()}
            if op == "grant-connect":
                return {"ok": True, "result": ctl.grant_and_connect(
                    str(payload.get("approval_id") or ""), str(payload.get("code") or ""))}
            if op == "disconnect":
                return {"ok": True, "result": ctl.disconnect()}
            if op == "pause":
                return {"ok": True, "result": ctl.pause()}
            if op == "resume":
                return {"ok": True, "result": ctl.resume()}
            if op == "stop":
                return {"ok": True, "result": ctl.emergency_stop(
                    str(payload.get("reason") or "S08 emergency stop"))}
            if op == "refresh":
                return {"ok": True, "result": ctl.refresh_now()}
            if op == "set-low-resource":
                return {"ok": True, "result": ctl.set_low_resource(
                    bool(payload.get("enabled")), payload.get("preset"))}
            if op == "set-layout":
                return {"ok": True, "result": ctl.set_layout_target(
                    str(payload.get("target") or "side"))}
            if op == "apply-layout":
                plan = ctl.set_layout_target(str(payload.get("target") or ctl.layout_target))
                placed = layout.place_own_window("S08", plan["window"])
                return {"ok": True, "result": {"plan": plan, "window": placed}}
            if op == "set-width":
                return {"ok": True, "result": ctl.set_screenshot_width(
                    int(payload.get("width") or 960))}
            if op == "refresh-windows":
                return {"ok": True, "result": {"windows": ctl._refresh_windows()}}
            if op == "redetect":
                return {"ok": True, "result": ctl.capability(force=True)}
            if op == "deploy-preview":
                return {"ok": True, "result": ctl.vmware_preview(force=True)}
            if op == "launch-app":
                return {"ok": True, "result": ctl.launch_app(str(payload.get("app_id") or ""))}
            if op == "grant-launch":
                return {"ok": True, "result": ctl.grant_and_launch(
                    str(payload.get("approval_id") or ""), str(payload.get("code") or ""),
                    str(payload.get("app_id") or ""))}
            if op == "demo-put":
                return {"ok": True, "result": self._demo_put()}
            if op == "demo-get":
                return {"ok": True, "result": ctl.get_file("task_result.txt")}
            if op == "reset-transfers":
                ctl.book.clear()
                return {"ok": True, "result": {"cleared": True}}
            if op == "open-browser":
                return {"ok": True, "result": self.launch_browser_window(
                    self.browser_url, "main")}
            return {"ok": False, "error": {"code": "UNKNOWN_OP", "detail": op}}
        except errors.IssueError as exc:
            return {"ok": False, "error": errors.issue(exc.code, detail=exc.detail).to_dict()}
        except Exception as exc:  # noqa: BLE001
            issue = errors.classify(exc, source=op)
            return {"ok": False, "error": issue.to_dict()}

    def _demo_put(self) -> dict:
        runtime = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "runtime", "probe")
        os.makedirs(runtime, exist_ok=True)
        path = os.path.join(runtime, "s08_probe.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("s08 desktop workspace probe\nat=%s\ntask=%s\n"
                         % (state.now_iso(),
                            (self.controller.gateway.task_id if self.controller.gateway else "-")))
        return self.controller.put_file(path, "s08_probe.txt")

    # -- windows -----------------------------------------------------------
    def launch_browser_window(self, url: str, target: str = "side") -> dict:
        exe = next((p for p in EDGE_CANDIDATES if os.path.exists(p)), "")
        if not exe:
            return {"launched": False, "reason": "Edge/Chrome not found"}
        plan = layout.plan(self.config, target)
        rect = plan["window"]
        profile = edge_profile_dir(self.config)
        args = [exe, "--app=%s" % url, "--new-window",
                "--window-position=%d,%d" % (rect["x"], rect["y"]),
                "--window-size=%d,%d" % (rect["width"], rect["height"]),
                "--force-device-scale-factor=1", "--user-data-dir=%s" % profile,
                "--no-first-run", "--no-default-browser-check", "--no-proxy-server"]
        try:
            proc = subprocess.Popen(args, close_fds=True)
        except OSError as exc:
            return {"launched": False, "reason": str(exc)[:120]}
        self.browser_proc = proc
        placed = layout.place_own_window("S08", rect)
        return {"launched": True, "pid": proc.pid, "url": url,
                "target": target, "rect": rect, "window": placed}


def _cookie_ok(server: S08WorkspaceServer, handler) -> bool:
    return server.ok_cookie(handler)


class _Handler(BaseHTTPRequestHandler):
    server_version = "s08-workspace/0.1"
    sys_version = ""

    def log_message(self, fmt, *args):  # noqa: D401
        pass

    def log_error(self, fmt, *args):
        pass

    @property
    def panel(self) -> S08WorkspaceServer:
        return self.server.panel

    def _headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data: blob:; "
                         "script-src 'self'; style-src 'self' 'unsafe-inline'")

    def _json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._headers()
        self.end_headers()
        self.wfile.write(body)

    def _deny(self, code: int = 401, error: str = "E_PANEL_AUTH") -> None:
        self._json({"ok": False, "error": {"code": error}}, code)

    def _file(self, path: str, content_type: str = "") -> None:
        if not os.path.isfile(path):
            self._deny(404, "E_NOT_FOUND")
            return
        data = open(path, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", content_type
                         or STATIC_TYPES.get(os.path.splitext(path)[1],
                                             "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self._headers()
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        url = urlparse(self.path)
        path = url.path
        cookie = _cookie_ok(self.panel, self)
        if path in ("/", "/index.html", "/browser"):
            if not cookie:
                navigation = (self.headers.get("Sec-Fetch-Mode") == "navigate"
                              or "Mozilla" in (self.headers.get("User-Agent") or ""))
                if not self.panel.try_pair(navigation=navigation):
                    self._deny()
                    return
                self.send_response(303)
                self.send_header("Location", path)
                self.send_header("Set-Cookie",
                                 "s08sid=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=3600"
                                 % self.panel.session_token)
                self._headers()
                self.end_headers()
                return
            name = "browser.html" if path == "/browser" else "index.html"
            self._file(os.path.join(UI_DIR, name), "text/html; charset=utf-8")
            return
        if not cookie:
            self._deny()
            return
        if path == "/api/state":
            self._json({"ok": True, "state": self.panel.state()})
            return
        if path == "/api/shot":
            self._shot()
            return
        if path == "/api/events":
            self._events()
            return
        if path == "/api/health":
            self._json({"ok": True, "schema": "s08.health/1",
                        "at": state.now_iso(), "port": self.panel.port})
            return
        if path.startswith("/static/"):
            name = os.path.normpath(path[len("/static/"):]).replace("\\", "/")
            if name.startswith("../") or "/../" in name:
                self._deny(400, "E_PATH")
                return
            self._file(os.path.join(UI_DIR, name))
            return
        self._deny(404, "E_NOT_FOUND")

    def _shot(self) -> None:
        try:
            shot = self.panel.controller.screenshot()
        except Exception as exc:  # noqa: BLE001
            issue = errors.classify(exc, source="api_shot")
            self._json({"ok": False, "error": issue.to_dict()}, 503)
            return
        data, meta = shot["data"], dict(shot["meta"])
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-S08-Frame", str(meta.get("source") or "guest-canvas"))
        self.send_header("X-S08-Mode", str(meta.get("mode") or ""))
        self.send_header("X-S08-Simulated", "1" if meta.get("simulated") else "0")
        self.send_header("X-S08-Frame-Sha256", str(meta.get("sha256") or ""))
        self.send_header("X-S08-Seq", str(meta.get("seq") or 0))
        self._headers()
        self.end_headers()
        self.wfile.write(data)

    def _events(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self._headers()
        self.end_headers()
        last = 0
        gw = self.panel.controller.gateway
        if gw is not None:
            tail = gw.log_tail(30)
            if tail:
                last = int(tail[-1].get("seq") or 0)
        try:
            for _ in range(240):
                gw = self.panel.controller.gateway
                if gw is not None:
                    for item in gw.log_tail(60):
                        seq = int(item.get("seq") or 0)
                        if seq <= last:
                            continue
                        last = seq
                        payload = json.dumps(state.redact(item), ensure_ascii=False)
                        self.wfile.write(("id: %d\nevent: log\ndata: %s\n\n"
                                          % (seq, payload)).encode("utf-8"))
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
                time.sleep(1.0)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):  # noqa: N802
        if not _cookie_ok(self.panel, self):
            self._deny()
            return
        if self.headers.get("X-S08-Workspace") != "1":
            self._deny(403, "E_CSRF_HEADER")
            return
        origin = self.headers.get("Origin")
        if origin and origin.rstrip("/") != self.panel.url.rstrip("/"):
            self._deny(403, "E_ORIGIN")
            return
        if urlparse(self.path).path != "/api/action":
            self._deny(404, "E_NO_ROUTE")
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except ValueError:
            self._json({"ok": False, "error": {"code": "BAD_JSON"}}, 400)
            return
        self._json(self.panel.action(payload))


def find_browser() -> str | None:
    return next((p for p in EDGE_CANDIDATES if os.path.exists(p)), None)
