"""副屏工作台（-1707,0）：连接 / 断开 / 暂停 / 恢复 / 急停 / 日志 / 状态刷新。

认证设计（L02 修正 K04 的 `?token=` URL）：
- 不在 URL、DOM、日志、截图里放任何凭证；
- 首次“顶层导航”在 20 秒配对窗口内换一个 HttpOnly + SameSite=Strict 的会话
  Cookie，随后立刻关闭配对窗口；
- 所有 /api/* 必须带 Cookie；POST 还必须带 `X-L02-Panel: 1`（自定义头，
  跨站表单无法伪造）且同源；
- `/api/state` 只返回脱敏状态：没有 cap_id、secret、nonce、confirm_code。
"""
from __future__ import annotations

import ctypes
import hmac
import json
import os
import secrets
import subprocess
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from agenthub_cu.errors import CuError

from .paths import PANEL_DIR

STATIC_TYPES = {".html": "text/html; charset=utf-8",
                ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".png": "image/png", ".svg": "image/svg+xml"}
EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True


class L02Panel:
    def __init__(self, gateway, *, host="127.0.0.1", port=8799, display=None,
                 refresh_ms=1200, pair_seconds=20.0):
        self.gateway = gateway
        self.host = host
        self.port = int(port)
        self.display = display or {"x": -1707, "y": 0, "width": 1707, "height": 1019}
        self.refresh_ms = int(refresh_ms)
        self.session_token = secrets.token_urlsafe(24)
        self.pair_until = time.time() + float(pair_seconds)
        self.paired = False
        self._shot_cache: tuple[float, bytes] | None = None
        self._lock = threading.Lock()
        self.browser_proc = None
        self.httpd = _Server((host, self.port), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.panel = self
        self.port = self.httpd.server_port

    @property
    def url(self) -> str:
        return "http://%s:%d/" % (self.host, self.port)

    # -- pairing ----------------------------------------------------------
    def try_pair(self, *, is_navigation: bool, cookie_ok: bool) -> bool:
        if cookie_ok:
            return True
        if self.paired or time.time() > self.pair_until or not is_navigation:
            return False
        self.paired = True
        return True

    def pair_remaining(self) -> float:
        return max(0.0, round(self.pair_until - time.time(), 1))

    def rearm_pairing(self, seconds: float = 20.0) -> dict:
        """仅用于自动验收：给即将启动的浏览器重新开一个配对窗口。

        已签发的 Cookie 不受影响（session_token 不变）。
        """
        self.paired = False
        self.pair_until = time.time() + float(seconds)
        return {"rearmed": True, "seconds": seconds}

    # -- data -------------------------------------------------------------
    def shot(self) -> bytes:
        with self._lock:
            if self._shot_cache and time.time() - self._shot_cache[0] < 0.9:
                return self._shot_cache[1]
            png = self.gateway.screenshot_png(1280)
            self._shot_cache = (time.time(), png)
            return png

    def state(self) -> dict:
        payload = self.gateway.status()
        payload["panel"] = {
            "url": self.url, "port": self.port, "paired": self.paired,
            "pair_remaining_s": self.pair_remaining(),
            "display": self.display, "refresh_ms": self.refresh_ms,
            "token_in_url": False, "token_in_log": False,
        }
        payload["at"] = _now()
        return payload

    def action(self, payload: dict) -> dict:
        op = str(payload.get("op") or "")
        try:
            if op == "connect":
                return {"ok": True, "result": self.gateway.connect()}
            if op == "disconnect":
                return {"ok": True, "result": self.gateway.disconnect()}
            if op == "pause":
                return {"ok": True, "result": self.gateway.pause("panel pause")}
            if op == "resume":
                return {"ok": True, "result": self.gateway.resume()}
            if op == "stop":
                return {"ok": True, "result": self.gateway.emergency_stop(
                    str(payload.get("reason") or "panel emergency stop"), "panel")}
            if op == "refresh":
                return {"ok": True, "result": {"refreshed_at": _now()}}
            if op == "guest-click":
                return {"ok": True, "result": self.gateway.click_screen(
                    int(payload.get("x", 0)), int(payload.get("y", 0)))} 
            if op == "approve-connect":
                task = payload.get("task_id") or self.gateway.task_id
                if not task:
                    task = self.gateway.new_task()
                info = self.gateway.request_approval("workspace.session.start", task,
                                                     "panel connect")
                return {"ok": True, "needs_human_grant": True,
                        "approval": {k: v for k, v in info.items() if k != "confirm_code"}}
            if op == "grant":
                approval = self.gateway.grant_approval(
                    str(payload.get("approval_id")), str(payload.get("confirm_code")))
                return {"ok": True, "result": approval}
            return {"ok": False, "error": {"code": "UNKNOWN_OP", "detail": op}}
        except CuError as exc:
            payload = exc.to_dict()
            if payload.get("code") == "APPROVAL_REQUIRED":
                task = payload.get("extra") or {}
                return {"ok": False, "needs_approval": True, "error": payload,
                        "approval": task}
            return {"ok": False, "error": payload}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": {"code": "PANEL_ERROR", "detail": repr(exc)[:200]}}

    def serve_forever(self) -> None:
        self.httpd.serve_forever(poll_interval=0.2)


def _cookie_ok(panel: L02Panel, handler) -> bool:
    cookie = handler.headers.get("Cookie", "")
    for part in cookie.split(";"):
        part = part.strip()
        if part.startswith("l02sid="):
            return hmac.compare_digest(part.split("=", 1)[1], panel.session_token)
    return False


class _Handler(BaseHTTPRequestHandler):
    server_version = "l02-panel/0.1"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def log_error(self, fmt, *args):
        pass

    @property
    def panel(self) -> L02Panel:
        return self.server.panel

    def _security_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")

    def _deny(self, code: int = 401, error: str = "E_PANEL_AUTH") -> None:
        body = json.dumps({"ok": False, "error_code": error}).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _set_cookie(self) -> None:
        self.send_header("Set-Cookie",
                         "l02sid=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=3600"
                         % self.panel.session_token)

    def do_GET(self):  # noqa: N802
        url = urlparse(self.path)
        path = url.path
        cookie_ok = _cookie_ok(self.panel, self)
        if path in ("/", "/index.html"):
            if not cookie_ok:
                navigation = (self.headers.get("Sec-Fetch-Mode") == "navigate"
                              or "Mozilla" in (self.headers.get("User-Agent") or ""))
                if not self.panel.try_pair(is_navigation=navigation, cookie_ok=False):
                    self._deny()
                    return
                self.send_response(303)
                self.send_header("Location", "/")
                self._set_cookie()
                self._security_headers()
                self.end_headers()
                return
            self._index()
            return
        if not cookie_ok:
            self._deny()
            return
        if path == "/api/state":
            self._json(self.panel.state())
            return
        if path == "/api/shot":
            try:
                png = self.panel.shot()
            except CuError as exc:
                self._json({"ok": False, "error": exc.to_dict()}, 503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png)))
            self._security_headers()
            self.end_headers()
            self.wfile.write(png)
            return
        if path == "/api/events":
            self._events()
            return
        if path.startswith("/static/"):
            self._static(path[len("/static/"):])
            return
        self._deny(404, "E_NOT_FOUND")

    def _events(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self._security_headers()
        self.end_headers()
        last = 0
        tail = self.panel.gateway.log_tail(20)
        if tail:
            last = int(tail[-1].get("seq") or 0)
        try:
            for _ in range(180):
                for item in self.panel.gateway.log_tail(60):
                    seq = int(item.get("seq") or 0)
                    if seq <= last:
                        continue
                    last = seq
                    data = json.dumps(item, ensure_ascii=False)
                    self.wfile.write(("id: %d\nevent: log\ndata: %s\n\n"
                                      % (seq, data)).encode("utf-8"))
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
                time.sleep(1.0)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):  # noqa: N802
        if not _cookie_ok(self.panel, self):
            self._deny()
            return
        if self.headers.get("X-L02-Panel") != "1":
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

    def _index(self) -> None:
        try:
            html = open(os.path.join(PANEL_DIR, "index.html"), "r", encoding="utf-8").read()
        except OSError:
            self._json({"ok": False, "error_code": "E_NO_INDEX"}, 500)
            return
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _static(self, name: str) -> None:
        safe = os.path.normpath(name).replace("\\", "/")
        if safe.startswith("../") or "/../" in safe:
            self._deny(400, "E_PATH")
            return
        path = os.path.join(PANEL_DIR, safe)
        if not os.path.isfile(path):
            self._deny(404, "E_NOT_FOUND")
            return
        data = open(path, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type",
                         STATIC_TYPES.get(os.path.splitext(path)[1],
                                          "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(data)


def find_browser() -> str | None:
    for path in EDGE_CANDIDATES:
        if os.path.exists(path):
            return path
    return None


def _enable_physical_coordinates() -> None:
    """让本进程按物理像素工作，避免 150% 缩放下窗口被系统再缩放。"""
    try:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        u.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except Exception:
        pass


def _place_window(title_prefix: str, display: dict, timeout: float = 12.0) -> dict | None:
    """只移动 L02 自有窗口，SWP_NOACTIVATE 不抢焦点、不改 Z 序。"""
    from .sysprobe import windows_with_prefix
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                               ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               ctypes.c_uint]
    u.SetWindowPos.restype = ctypes.c_bool
    SWP_NOZORDER, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0004, 0x0010, 0x0040
    deadline = time.time() + timeout
    window = None
    while time.time() < deadline:
        window = next((w for w in windows_with_prefix("L02")
                       if "Workspace" in w["title"]), None)
        if window:
            break
        time.sleep(0.3)
    if not window:
        return None
    ok = u.SetWindowPos(ctypes.c_void_p(window["hwnd"]), None,
                        int(display.get("x", -1707)), int(display.get("y", 0)),
                        int(display.get("width", 1707)), int(display.get("height", 1019)),
                        SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW)
    time.sleep(0.6)
    window = next((w for w in windows_with_prefix("L02")
                   if "Workspace" in w["title"]), window)
    window["place_ok"] = bool(ok)
    return window


def launch_browser(panel: L02Panel) -> dict:
    exe = find_browser()
    if not exe:
        return {"event": "browser_not_found"}
    _enable_physical_coordinates()
    display = panel.display
    profile = os.path.join(panel.gateway.runtime, "edge-l02-profile")
    args = [exe, "--app=%s" % panel.url, "--new-window",
            "--window-position=%d,%d" % (display.get("x", -1707), display.get("y", 0)),
            "--window-size=%d,%d" % (display.get("width", 1707),
                                      display.get("height", 1019)),
            "--force-device-scale-factor=1",
            "--user-data-dir=%s" % profile,
            "--no-first-run", "--no-default-browser-check", "--no-proxy-server"]
    try:
        proc = subprocess.Popen(args, close_fds=True)
        panel.browser_proc = proc
        window = _place_window("L02", display)
        return {"event": "browser_launched", "pid": proc.pid,
                "position": [display.get("x"), display.get("y")],
                "window": window}
    except OSError as exc:
        return {"event": "browser_launch_failed", "reason": str(exc)[:120]}


def close_browser(panel: L02Panel) -> dict:
    proc = getattr(panel, "browser_proc", None)
    if proc is None or proc.poll() is not None:
        return {"closed": False, "reason": "no managed browser"}
    try:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       capture_output=True, text=True, timeout=15)
        return {"closed": True, "pid": proc.pid}
    except Exception as exc:  # noqa: BLE001
        return {"closed": False, "reason": str(exc)[:120]}
