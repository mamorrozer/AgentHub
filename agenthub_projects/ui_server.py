# -*- coding: utf-8 -*-
"""Standalone loopback UI server for S03.

It serves the independent component under ``agenthub_projects/ui`` and proxies
only the S03 API.  It is intentionally separate from the existing console so
the module can be reviewed and tested without modifying the install tree.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import api

UI_DIR = Path(__file__).resolve().parent / "ui"
ASSETS = {
    "/": ("projects.html", "text/html; charset=utf-8"),
    "/projects": ("projects.html", "text/html; charset=utf-8"),
    "/projects.html": ("projects.html", "text/html; charset=utf-8"),
    "/projects.js": ("projects.js", "text/javascript; charset=utf-8"),
    "/projects.css": ("projects.css", "text/css; charset=utf-8"),
}



def _security(handler):
    from app.l05.l05_security import Security
    if not hasattr(handler.server, "agenthub_security"):
        # HTTPServer invokes handlers only after construction completes.
        handler.server.agenthub_security = Security(handler.server.server_port)
    return handler.server.agenthub_security

class Handler(BaseHTTPRequestHandler):
    server_version = "AgentHubS03/0.3.0"

    def log_message(self, fmt, *args):  # noqa: A003 - quiet by default
        if os.environ.get("S03_UI_VERBOSE"):
            sys.stderr.write("[s03-ui] %s\n" % (fmt % args))

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        self.send_header("x-content-type-options", "nosniff")
        self.send_header("referrer-policy", "no-referrer")
        if getattr(self, "_new_session", None):
            self.send_header("Set-Cookie", _security(self).cookie_header(self._new_session))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, doc: dict) -> None:
        body = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        security = _security(self)
        allowed, code = security.get_ok(self, parsed.path.startswith("/api/"))
        if not allowed:
            self._json(403, {"ok": False, "code": code})
            return
        if parsed.path in ASSETS:
            name, content_type = ASSETS[parsed.path]
            path = UI_DIR / name
            if not path.is_file():
                self._json(404, {"ok": False, "code": "E_ASSET", "error": "UI asset missing"})
                return
            body = path.read_bytes()
            if name.endswith(".html"):
                self._new_session, token = security.new_session()
                body = body.replace(b"__L05_STATE_TOKEN__", token.encode("ascii"))
            self._send(200, body, content_type)
            return
        result = api.handle_get(parsed.path, {key: values[-1] for key, values in
                                              parse_qs(parsed.query).items()})
        if result is None:
            self._json(404, {"ok": False, "code": "E_NOT_FOUND", "error": parsed.path})
            return
        status, doc = result
        self._json(status, doc)

    def do_POST(self):  # noqa: N802
        parsed = urlparse(self.path)
        allowed, code = _security(self).post_ok(self)
        if not allowed:
            self._json(403, {"ok": False, "code": code})
            return
        length = int(self.headers.get("content-length") or 0)
        if length > 4_000_000:
            self._json(413, {"ok": False, "code": "E_TOO_LARGE", "error": "body too large"})
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._json(400, {"ok": False, "code": "E_BAD_JSON", "error": "invalid JSON"})
            return
        result = api.handle_post(parsed.path, payload)
        if result is None:
            self._json(404, {"ok": False, "code": "E_NOT_FOUND", "error": parsed.path})
            return
        status, doc = result
        self._json(status, doc)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agenthub-projects serve")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8931)
    parser.add_argument("--data-dir", default="")
    args = parser.parse_args(argv)
    if args.data_dir:
        os.environ["AGENTHUB_S03_DATA"] = args.data_dir
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("[ERROR] S03 UI 只允许 loopback 绑定", file=sys.stderr)
        return 2
    ThreadingHTTPServer.allow_reuse_address = False
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    from app.l05.l05_security import Security
    server.agenthub_security = Security(server.server_port)
    print("S03 projects workbench: http://%s:%d/" % (args.host, args.port))
    print("data root: %s" % (os.environ.get("AGENTHUB_DATA_DIR") or os.environ.get("AGENTHUB_S03_DATA") or "runtime default"))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
