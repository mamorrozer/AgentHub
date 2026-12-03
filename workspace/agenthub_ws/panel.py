"""副屏工作台：本地回环 Web 面板 + token 认证 + SSE 日志流。

设计要点：
- 只绑定 127.0.0.1，路径带一次性 token（写入 runtime/panel.token，0600）。
- 面板只读控制器数据 + 调用九个命令；不做任何输入注入，点击走 guest。
- 打开浏览器时用 --window-position 把窗口放到左副屏，避免遮挡主屏。
"""
from __future__ import annotations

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

from agenthub_ws import protocol as P

PANEL_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "panel")
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml"}
EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class _PanelHTTPServer(ThreadingHTTPServer):
    # Windows 上 SO_REUSEADDR 允许绑定到"已在监听"的端口，会出现两个进程抢同一端口、
    # 旧实例继续应答新 token 请求的假象。这里必须关掉，端口被占用就直接失败。
    allow_reuse_address = False


class PanelServer:
    def __init__(self, mgr, host="127.0.0.1", port=8799, workspace="sim-guest-01"):
        self.mgr = mgr
        self.host = host
        self.port = port
        self.workspace = workspace
        self.token = secrets.token_urlsafe(24)
        self.token_path = os.path.join(mgr.runtime, "panel.token")
        self._write_token()
        self.lock = threading.Lock()
        self._shot_cache: dict[str, tuple[float, bytes]] = {}
        self._state_cache: dict = {}
        self._state_at = 0.0
        self.httpd = _PanelHTTPServer((host, port), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.panel = self
        self.port = self.httpd.server_port  # port=0 时回读真实端口，便于测试

    def _write_token(self):
        fd = os.open(self.token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(self.token + "\n")

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/?token={self.token}"

    def shot(self, ws: str) -> bytes:
        now = time.time()
        cached = self._shot_cache.get(ws)
        if cached and now - cached[0] < 1.1:
            return cached[1]
        with self.lock:
            env, png, _meta = self.mgr.screenshot(ws)
        if env["ok"]:
            self._shot_cache[ws] = (time.time(), png)
            return png
        return b""

    def state(self) -> dict:
        now = time.time()
        with self.lock:
            if self._state_cache and now - self._state_at < 3.0 and self._state_cache.get("active_workspace") == self.workspace:
                return self._state_cache
            listing = self.mgr.list_workspaces()
            status = self.mgr.workspace_status(self.workspace)
            logtail = self.mgr.log_tail(40)
            payload = {
                "ok": True, "at": _now(), "active_workspace": self.workspace,
                "active_task": listing["data"].get("active_task"),
                "workspaces": listing["data"]["workspaces"],
                "status": status["data"]["workspaces"],
                "pending_approvals": status["data"]["pending_approvals"],
                "log": logtail,
                "running_vms": listing["data"].get("running_vms"),
            }
            self._state_cache = payload
            self._state_at = now
            return payload

    def action(self, payload: dict) -> dict:
        op = payload.get("op")
        ws = payload.get("ws") or self.workspace
        try:
            with self.lock:
                if op == "switch":
                    self.workspace = ws
                    self._state_at = 0.0
                    return {"ok": True, "active_workspace": ws}
                if op == "pause":
                    return self.mgr.pause(ws, str(payload.get("reason", "panel pause")))
                if op == "resume":
                    return self.mgr.resume(ws)
                if op == "stop":
                    return self.mgr.emergency_stop(ws, str(payload.get("reason", "panel emergency stop")))
                if op == "agent-start":
                    return self.mgr.guest_agent_start(ws)
                if op == "agent-stop":
                    return self.mgr.guest_agent_stop(ws)
                if op == "click":
                    return self.mgr.click(ws, int(payload.get("x", 0)), int(payload.get("y", 0)))
                if op == "check":
                    return self.mgr.connection_check(ws)
                if op == "info":
                    return self.mgr.guest_info(ws)
                return {"ok": False, "error_code": "E_UNKNOWN_OP", "op": op}
        except Exception as exc:
            return {"ok": False, "error_code": "E_PANEL", "reason": repr(exc)[:160]}

    def serve_forever(self):
        self.httpd.serve_forever(poll_interval=0.2)


def _token_ok(panel: PanelServer, handler) -> bool:
    url = urlparse(handler.path)
    q = parse_qs(url.query)
    supplied = (q.get("token") or [""])[0]
    if not supplied:
        cookie = handler.headers.get("Cookie", "")
        for part in cookie.split(";"):
            if part.strip().startswith("k04token="):
                supplied = part.strip().split("=", 1)[1]
    return bool(supplied) and hmac.compare_digest(supplied, panel.token)


class _Handler(BaseHTTPRequestHandler):
    server_version = "k04-panel/0.1"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    @property
    def panel(self) -> PanelServer:
        return self.server.panel

    def _deny(self):
        body = b'{"ok":false,"error_code":"E_PANEL_AUTH"}'
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200, cookie=False):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", f"k04token={self.panel.token}; HttpOnly; SameSite=Strict; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if not _token_ok(self.panel, self):
            self._deny()
            return
        if path in ("/", "/index.html"):
            self._index(cookie=True)
            return
        if path == "/api/state":
            self._json(self.panel.state())
            return
        if path == "/api/shot":
            ws = (parse_qs(urlparse(self.path).query).get("ws") or [self.panel.workspace])[0]
            png = self.panel.shot(ws)
            if not png:
                self._json({"ok": False, "error_code": "E_NO_FRAME"}, 503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(png)
            return
        if path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            last = 0
            try:
                for _ in range(600):
                    tail = self.panel.state()["log"]
                    for item in tail[-8:]:
                        key = hash(json.dumps(item, sort_keys=True))
                        if key == last:
                            continue
                        last = key
                        payload = json.dumps(item, ensure_ascii=False)
                        self.wfile.write(f"event: log\ndata: {payload}\n\n".encode("utf-8"))
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    time.sleep(1.0)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self._static(path.lstrip("/"))

    def do_POST(self):
        if not _token_ok(self.panel, self):
            self._deny()
            return
        if urlparse(self.path).path != "/api/action":
            self._json({"ok": False, "error_code": "E_NO_ROUTE"}, 404)
            return
        n = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception:
            self._json({"ok": False, "error_code": "E_BAD_JSON"}, 400)
            return
        self._json(self.panel.action(payload))

    def _index(self, cookie: bool = False):
        """首页注入 state 快照：首屏无需等待 fetch，无头截图/弱网也能直接出画面。"""
        try:
            html = open(os.path.join(PANEL_DIR, "index.html"), "r", encoding="utf-8").read()
        except OSError:
            self._json({"ok": False, "error_code": "E_NO_INDEX"}, 500)
            return
        try:
            snapshot = json.dumps(self.panel.state(), ensure_ascii=False).replace("</", "<\\/")
        except Exception:
            snapshot = "null"
        body = html.replace("__K04_JSON__", snapshot).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", f"k04token={self.panel.token}; HttpOnly; SameSite=Strict; Path=/")
        self.end_headers()
        self.wfile.write(body)

    def _static(self, name: str, cookie: bool = False):
        safe = os.path.normpath(name).replace("\\", "/")
        if safe.startswith("../") or "/../" in safe:
            self._json({"ok": False, "error_code": "E_PATH"}, 400)
            return
        fp = os.path.join(PANEL_DIR, safe)
        if not os.path.isfile(fp):
            self._json({"ok": False, "error_code": "E_NOT_FOUND"}, 404)
            return
        data = open(fp, "rb").read()
        ctype = STATIC_TYPES.get(os.path.splitext(fp)[1], "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", f"k04token={self.panel.token}; HttpOnly; SameSite=Strict; Path=/")
        self.end_headers()
        self.wfile.write(data)


def find_browser() -> str | None:
    for p in EDGE_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def run_panel(mgr, port: int | None = None, workspace: str = "sim-guest-01",
              open_browser: bool = True) -> int:
    cfg = mgr.registry.get("panel", {})
    port = port or int(cfg.get("port", 8799))
    disp = cfg.get("display", {})
    srv = PanelServer(mgr, host=cfg.get("host", "127.0.0.1"), port=port, workspace=workspace)

    info = {"event": "panel_started", "url": srv.url, "token_file": srv.token_path,
            "workspace": workspace, "display": disp}
    print(json.dumps(info, ensure_ascii=False), flush=True)

    if open_browser:
        exe = find_browser()
        if exe:
            args = [exe, f"--app={srv.url}", "--new-window",
                    f"--window-position={disp.get('x', -1707)},{disp.get('y', 0)}",
                    f"--window-size={disp.get('width', 1707)},{disp.get('height', 1019)}",
                    "--no-first-run", "--no-default-browser-check",
                    # 本机回环不该走系统代理；不加这条在配了代理的机器上会一直转圈
                    "--no-proxy-server"]
            try:
                subprocess.Popen(args, close_fds=True)
            except OSError as exc:
                print(json.dumps({"event": "browser_launch_failed", "reason": str(exc)[:120]}), flush=True)
        else:
            print(json.dumps({"event": "browser_not_found"}), flush=True)

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.httpd.server_close()
        print(json.dumps({"event": "panel_stopped"}), flush=True)
    return 0
