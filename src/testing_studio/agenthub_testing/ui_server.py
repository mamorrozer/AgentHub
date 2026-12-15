# -*- coding: utf-8 -*-
"""Loopback-only server for the S07 testing workbench.

It serves the standalone UI and proxies the testing API to the same runner used
by the CLI.  There is exactly one in-process job slot; no queue, no scheduler.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import ui_api, util

ROOT = Path(__file__).resolve().parents[1]
UI_DIR = ROOT / "ui"
HOST = "127.0.0.1"
DEFAULT_PORT = 8921
SECRET = secrets.token_bytes(32)
COOKIE = "s07_sid"
SESSIONS = {}

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml; charset=utf-8",
}


def _token(sid: str) -> str:
    return hmac.new(SECRET, sid.encode("utf-8"), hashlib.sha256).hexdigest()


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentHubS07/0.1"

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

    def _result(self, data):
        self._json({"ok": True, "data": data, "error": None})

    def _error(self, message, code, status=400):
        self._json({"ok": False, "data": {}, "error": message, "code": code}, status)

    def _cookie_sid(self):
        header = self.headers.get("Cookie", "")
        for part in header.split(";"):
            if "=" in part:
                key, value = part.strip().split("=", 1)
                if key == COOKIE:
                    return value
        return ""

    def _new_sid(self):
        sid = secrets.token_urlsafe(24)
        SESSIONS[sid] = time.time()
        return sid

    def _check_host(self) -> bool:
        host = (self.headers.get("Host") or "").strip()
        return host in ("127.0.0.1:%d" % self.server.server_port,
                        "localhost:%d" % self.server.server_port)

    def _check_origin(self) -> bool:
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        return origin in ("http://127.0.0.1:%d" % self.server.server_port,
                          "http://localhost:%d" % self.server.server_port)

    def _page(self, name: str):
        sid = self._cookie_sid()
        if sid not in SESSIONS:
            sid = self._new_sid()
        body = (UI_DIR / name).read_bytes()
        self._send_bytes(body, "text/html; charset=utf-8", headers={
            "Set-Cookie": "%s=%s; Path=/; HttpOnly; SameSite=Strict" % (COOKIE, sid),
            "Vary": "Cookie",
        })

    def _static(self, path: str):
        rel = unquote(path.lstrip("/")) or "index.html"
        target = (UI_DIR / rel.replace("/", os.sep)).resolve()
        try:
            target.relative_to(UI_DIR.resolve())
        except ValueError:
            self._error("禁止访问目录之外的文件", "PATH_FORBIDDEN", 403)
            return
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            self._error("文件不存在", "NOT_FOUND", 404)
            return
        self._send_bytes(target.read_bytes(),
                         CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream"))

    # ---------------- GET ----------------
    def do_GET(self):
        if not self._check_host():
            self._error("HOST_NOT_ALLOWED", "HOST_NOT_ALLOWED", 403)
            return
        parsed = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
        if parsed.path in ("/", "/testing.html", "/index.html"):
            self._page("index.html")
            return
        if parsed.path == "/favicon.ico":
            self._send_bytes(b"", "image/x-icon", 204)
            return
        if parsed.path == "/api/testing/session":
            sid = self._cookie_sid()
            if sid not in SESSIONS:
                self._error("SESSION_REQUIRED", "请先打开工作台页面", 401)
                return
            self._result({"csrf": _token(sid)})
            return
        if parsed.path == "/api/testing/download":
            self._download(qs.get("run_id", ""), qs.get("path", ""))
            return
        if parsed.path.startswith("/api/testing/"):
            status, doc = ui_api.handle_get(parsed.path, qs)
            if status == 200:
                self._result(doc)
            else:
                self._error(doc.get("error") or "API 失败", doc.get("code") or "API_FAILED", status)
            return
        self._static(parsed.path)

    def _download(self, run_id: str, rel: str):
        try:
            base = ui_api.run_dir(run_id)
            target = (base / rel.replace("\\", "/")).resolve()
            target.relative_to(base)
        except (ValueError, FileNotFoundError):
            self._error("非法或不存在", "BAD_PATH", 400)
            return
        if not target.is_file():
            self._error("文件不存在", "NOT_FOUND", 404)
            return
        name = target.name
        disp = 'attachment; filename="%s"; filename*=UTF-8\'\'%s' % (
            name.encode("ascii", "ignore").decode("ascii") or "artifact", quote(name))
        self._send_bytes(target.read_bytes(),
                         CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream"),
                         headers={"Content-Disposition": disp})

    def do_HEAD(self):
        self.do_GET()

    # ---------------- POST ----------------
    def do_POST(self):
        if not self._check_host() or not self._check_origin():
            self._error("ORIGIN_REJECTED", "ORIGIN_REJECTED", 403)
            return
        sid = self._cookie_sid()
        if sid not in SESSIONS:
            self._error("SESSION_REQUIRED", "缺少会话 Cookie", 401)
            return
        if self.headers.get("X-S07-Token", "") != _token(sid):
            self._error("CSRF_REJECTED", "CSRF 令牌不匹配", 403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._error("BAD_LENGTH", "无效 Content-Length", 400)
            return
        try:
            payload = json.loads((self.rfile.read(length) if length else b"{}").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._error("BAD_JSON", "请求体不是合法 JSON", 400)
            return
        if not isinstance(payload, dict):
            self._error("BAD_JSON", "请求体必须是对象", 400)
            return
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/testing/"):
            self._error("UNKNOWN_API", "未知 API", 404)
            return
        status, doc = ui_api.handle_post(parsed.path, payload)
        if status == 200:
            self._result(doc)
        else:
            self._error(doc.get("error") or "API 失败", doc.get("code") or "API_FAILED", status)

    def log_message(self, fmt, *args):
        sys.stderr.write("[s07] %s - %s\n" % (self.address_string(), fmt % args))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="S07 测试工作台（仅本机回环）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if args.host not in ("127.0.0.1", "localhost"):
        raise SystemExit("S07 只能绑定 127.0.0.1")
    httpd = ThreadingHTTPServer((HOST, args.port), Handler)
    url = "http://%s:%d/" % (HOST, args.port)
    print("S07 测试工作台: %s" % url)
    print("数据目录: %s" % util.rel(ROOT, ROOT / "runs"))
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
