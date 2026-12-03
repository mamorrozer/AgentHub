"""Workspace management page (localhost only).

Auth model (adapted from L02's panel, tightened):

* nothing secret ever appears in the URL, DOM, log or a screenshot;
* a browser gets the HttpOnly ``s05sid`` cookie by presenting the run's pair
  token in the ``X-S05-Pair`` header - the token is written to
  ``var/run/pair.token`` for the operator and is never rendered;
* every ``/api/*`` needs the cookie, every POST additionally needs
  ``X-S05-Panel: 1`` and a same-origin ``Origin``;
* the listener is bound to 127.0.0.1 and refuses anything else.
"""
from __future__ import annotations

import hmac
import json
import mimetypes
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

from . import policy as policy_mod
from .errors import ErrorCode, WorkspaceError
from .util import now_iso, relative_safe

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".jsonl": "application/jsonl; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
}


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True
    panel = None  # type: ignore[assignment]


class WorkspaceService(object):
    def __init__(self, manager, host: str = "127.0.0.1", port: int = 8799,
                 pair_seconds: int = 90, ui_dir: Optional[str] = None):
        self.manager = manager
        self.config = manager.config
        self.ui_dir = ui_dir or self.config.ui_dir
        self.session_token = secrets.token_urlsafe(24)
        self.pair_token = secrets.token_urlsafe(18)
        self.pair_until = time.time() + float(pair_seconds)
        self.paired_at: Optional[str] = None
        self._frame_cache: Dict[str, Any] = {}
        self._lock = threading.Lock()
        self.httpd = _Server((host, port), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.panel = self
        self.port = self.httpd.server_port
        self._write_pair_token()
        self._thread: Optional[threading.Thread] = None

    # -- identity -----------------------------------------------------------
    @property
    def url(self) -> str:
        return "http://%s:%d/" % (self.httpd.server_address[0], self.port)

    def _write_pair_token(self) -> None:
        os.makedirs(self.config.runtime_dir, exist_ok=True)
        path = os.path.join(self.config.runtime_dir, "pair.token")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(self.pair_token)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        os.makedirs(self.config.logs_dir, exist_ok=True)
        with open(os.path.join(self.config.runtime_dir, "panel.json"), "w", encoding="utf-8") as handle:
            json.dump({"url": self.url, "pairTokenPath": path, "pid": os.getpid(),
                       "startedAt": now_iso()}, handle, ensure_ascii=False, indent=2)

    def pair_remaining(self) -> float:
        return max(0.0, round(self.pair_until - time.time(), 1))

    def accept_pair(self, token: str) -> bool:
        if not token:
            return False
        if not hmac.compare_digest(str(token), self.pair_token):
            return False
        if time.time() > self.pair_until and self.paired_at is not None:
            return False
        self.paired_at = now_iso()
        return True

    def rearm_pair(self, seconds: float = 30.0) -> Dict[str, Any]:
        """Operator action: give a newly launched window another pairing window."""
        self.pair_until = time.time() + float(seconds)
        return {"rearmed": True, "seconds": seconds}

    # -- data ---------------------------------------------------------------
    def state(self) -> Dict[str, Any]:
        payload = self.manager.status()
        payload["panel"] = {
            "url": self.url,
            "port": self.port,
            "pairRemaining": self.pair_remaining(),
            "pairedAt": self.paired_at,
            "tokenInUrl": False,
            "display": None,
        }
        monitor = self.manager.default_monitor()
        payload["panel"]["display"] = {
            "index": monitor["index"] if monitor else None,
            "device": monitor["device"] if monitor else None,
            "primary": monitor["primary"] if monitor else None,
            "bounds": monitor["bounds"] if monitor else None,
        }
        payload["artifacts"] = {ws["wsId"]: self.manager.archive.runs(ws["wsId"])[:3]
                                for ws in payload.get("workspaces", [])}
        payload["at"] = now_iso()
        return payload

    def frame(self, ws_id: str, since: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            cached = self._frame_cache.get(ws_id)
            if cached and time.time() - cached["at"] < 1.2 and not since:
                return cached["result"]
        result = self.manager.frame(ws_id, since=since)
        path = result.get("path")
        if path and os.path.isfile(path):
            with open(path, "rb") as handle:
                result["bytes_data"] = handle.read()
            result["bytes"] = len(result["bytes_data"])
            with self._lock:
                self._frame_cache[ws_id] = {"at": time.time(), "result": result}
        return result

    def policy(self, ws_id: str) -> Dict[str, Any]:
        return policy_mod.snapshot(self.manager, ws_id)

    def artifacts(self, ws_id: str) -> Dict[str, Any]:
        runs = self.manager.archive.runs(ws_id)
        files = self.manager.archive.list_files(ws_id) if runs else []
        return {"wsId": ws_id, "runs": runs, "files": files}

    def action(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        op = str(payload.get("op") or "")
        manager = self.manager
        try:
            if op == "open":
                record = manager.open_workspace(
                    project=str(payload.get("project") or "demo"),
                    task_id=payload.get("taskId") or None,
                    mode=str(payload.get("mode") or "headed"),
                    url=payload.get("url") or None,
                    display=payload.get("display") or "auto",
                    profile_scope=payload.get("profileScope") or None,
                    monitor_index=payload.get("monitorIndex"),
                )
                return {"ok": True, "result": record}
            ws_id = str(payload.get("wsId") or "")
            if not ws_id:
                return {"ok": False, "error": {"code": "INVALID_INPUT", "message": "缺少 wsId"}}
            if op == "state":
                return {"ok": True, "result": manager.snapshot(ws_id)}
            if op == "dom":
                result = manager.dom(ws_id, int(payload.get("maxNodes") or 300),
                                     bool(payload.get("includeOutline")),
                                     payload.get("sinceHash"), bool(payload.get("force")))
                return {"ok": True, "result": result}
            if op == "ax":
                result = manager.ax(ws_id, int(payload.get("maxNodes") or 400),
                                    payload.get("sinceHash"), bool(payload.get("force")))
                return {"ok": True, "result": result}
            if op == "uiShot":
                path = str(payload.get("path") or "")
                absolute = os.path.abspath(path)
                record = manager.store.get(ws_id) or {}
                base = os.path.join(self.config.var_dir, "ui-shots")
                if not os.path.isfile(absolute) or not absolute.startswith(os.path.abspath(base)):
                    return {"ok": False, "error": {"code": "PATH_NOT_AUTHORIZED",
                                                   "message": "截图必须位于 %s 内" % base}}
                shots = list(record.get("uiShots") or []) + [absolute]
                manager.store.update(ws_id, uiShots=shots[-12:])
                return {"ok": True, "result": {"uiShots": shots[-12:]}}
            if op == "rearmPair":
                return {"ok": True, "result": self.rearm_pair(float(payload.get("seconds") or 30))}
            result = manager.action(ws_id, op, payload)
            return {"ok": True, "result": result}
        except WorkspaceError as exc:
            return {"ok": False, "error": exc.to_dict()["error"]}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": {"code": ErrorCode.INTERNAL, "message": repr(exc)[:300]}}

    # -- serving ------------------------------------------------------------
    def serve_forever(self) -> None:
        self.httpd.serve_forever(poll_interval=0.2)

    def start_background(self) -> "WorkspaceService":
        self._thread = threading.Thread(target=self.serve_forever, name="s05-panel")
        self._thread.daemon = True
        self._thread.start()
        return self

    def close(self) -> None:
        try:
            self.httpd.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.httpd.server_close()
        except Exception:  # noqa: BLE001
            pass


def _cookie_ok(service: WorkspaceService, handler) -> bool:
    header = handler.headers.get("Cookie", "")
    for part in header.split(";"):
        part = part.strip()
        if part.startswith("s05sid="):
            return hmac.compare_digest(part.split("=", 1)[1], service.session_token)
    return False


class _Handler(BaseHTTPRequestHandler):
    server_version = "s05-workspace/0.1"
    sys_version = ""

    def log_message(self, fmt, *args):  # noqa: A003
        if os.environ.get("S05_PANEL_DEBUG") == "1":
            BaseHTTPRequestHandler.log_message(self, fmt, *args)

    def handle_one_request(self):
        # Browsers abort frame polls and SSE streams when a window closes or a
        # request is superseded; that is normal traffic, not a server error.
        try:
            BaseHTTPRequestHandler.handle_one_request(self)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            self.close_connection = True

    @property
    def service(self) -> WorkspaceService:
        return self.server.panel

    # -- response helpers ---------------------------------------------------
    def _security_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
                         "script-src 'self'; connect-src 'self'")

    def _json(self, payload: Any, code: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _deny(self, code: int = 401, error: str = "E_PANEL_AUTH") -> None:
        self._json({"ok": False, "error_code": error}, code)

    def _bytes(self, data: bytes, content_type: str, extra: Optional[Dict[str, str]] = None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self._security_headers()
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _set_cookie(self) -> None:
        self.send_header("Set-Cookie",
                         "s05sid=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=3600"
                         % self.service.session_token)

    # -- GET ----------------------------------------------------------------
    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        cookie_ok = _cookie_ok(self.service, self)

        if path in ("/", "/index.html"):
            if not cookie_ok:
                token = self.headers.get("X-S05-Pair", "")
                if not self.service.accept_pair(token):
                    self._deny()
                    return
                self.send_response(303)
                self.send_header("Location", "/")
                self._set_cookie()
                self._security_headers()
                self.end_headers()
                return
            self._serve_index()
            return

        if not cookie_ok:
            self._deny()
            return

        if path == "/api/health":
            self._json({"ok": True, "url": self.service.url, "at": now_iso()})
            return
        if path == "/api/state":
            self._json(self.service.state())
            return
        if path == "/api/monitors":
            self._json(self.service.manager.monitors(refresh=True))
            return
        if path == "/api/frame":
            ws_id = (query.get("ws") or [""])[0]
            since = (query.get("since") or [None])[0]
            if not ws_id:
                self._json({"ok": False, "error": {"code": "INVALID_INPUT", "message": "缺少 ws"}}, 400)
                return
            result = self.service.frame(ws_id, since=since)
            data = result.pop("bytes_data", None)
            if not data:
                self._json({"ok": True, "frame": result})
                return
            etag = '"%s"' % result.get("hash")
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self._security_headers()
                self.end_headers()
                return
            self._bytes(data, "image/jpeg", {"ETag": etag,
                                            "X-Frame-Hash": result.get("hash") or "",
                                            "X-Frame-At": result.get("at") or ""})
            return
        if path == "/api/ops":
            ws_id = (query.get("ws") or [""])[0]
            since = int((query.get("since") or ["0"])[0] or 0)
            self._json({"ok": True, "wsId": ws_id, "ops": self.service.manager.store.ops_since(ws_id, since)})
            return
        if path == "/api/events":
            self._events(query)
            return
        if path == "/api/policy":
            ws_id = (query.get("ws") or [""])[0]
            self._json(self.service.policy(ws_id))
            return
        if path == "/api/artifacts":
            ws_id = (query.get("ws") or [""])[0]
            self._json(self.service.artifacts(ws_id))
            return
        if path == "/api/artifact":
            self._artifact(query)
            return
        if path == "/api/raw":
            ws_id = (query.get("ws") or [""])[0]
            raw_id = (query.get("rawId") or [""])[0]
            try:
                payload = self.service.manager.fetch_raw(
                    ws_id, raw_id,
                    int((query.get("offset") or ["0"])[0] or 0),
                    int((query.get("limit") or ["4000"])[0] or 4000),
                )
            except WorkspaceError as exc:
                self._json({"ok": False, "error": exc.to_dict()["error"]}, 404)
                return
            self._json(payload)
            return
        if path.startswith("/static/"):
            self._static(path[len("/static/"):])
            return
        self._deny(404, "E_NOT_FOUND")

    # -- POST ---------------------------------------------------------------
    def do_POST(self):  # noqa: N802
        if not _cookie_ok(self.service, self):
            self._deny()
            return
        if self.headers.get("X-S05-Panel") != "1":
            self._deny(403, "E_CSRF_HEADER")
            return
        origin = self.headers.get("Origin")
        if origin and origin.rstrip("/") != self.service.url.rstrip("/"):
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
        self._json(self.service.action(payload))

    # -- pieces -------------------------------------------------------------
    def _serve_index(self) -> None:
        try:
            with open(os.path.join(self.service.ui_dir, "index.html"), "r", encoding="utf-8") as handle:
                body = handle.read().encode("utf-8")
        except OSError:
            self._json({"ok": False, "error_code": "E_NO_INDEX"}, 500)
            return
        self._bytes(body, "text/html; charset=utf-8")

    def _static(self, name: str) -> None:
        safe = os.path.normpath(name).replace("\\", "/")
        if safe.startswith("../") or "/../" in safe:
            self._deny(400, "E_PATH")
            return
        path = os.path.join(self.service.ui_dir, safe)
        if not os.path.isfile(path):
            self._deny(404, "E_NOT_FOUND")
            return
        with open(path, "rb") as handle:
            data = handle.read()
        self._bytes(data, STATIC_TYPES.get(os.path.splitext(path)[1], "application/octet-stream"))

    def _artifact(self, query: Dict[str, List[str]]) -> None:
        ws_id = (query.get("ws") or [""])[0]
        run_id = (query.get("run") or [None])[0]
        rel = (query.get("rel") or [""])[0]
        directory = self.service.manager.archive.run_dir(
            ws_id, run_id or self.service.manager.archive.latest_run(ws_id) or "")
        if not os.path.isdir(directory):
            self._deny(404, "E_NO_RUN")
            return
        path = relative_safe(directory, rel)
        if not path or not os.path.isfile(path):
            self._deny(404, "E_NO_FILE")
            return
        if os.path.basename(path) == "manifest.json" or rel.endswith(".json"):
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                self._bytes(handle.read().encode("utf-8"), "application/json; charset=utf-8")
            return
        with open(path, "rb") as handle:
            data = handle.read()
        guessed = mimetypes.guess_type(path)[0] or STATIC_TYPES.get(
            os.path.splitext(path)[1], "application/octet-stream")
        self._bytes(data, guessed)

    def _events(self, query: Dict[str, List[str]]) -> None:
        ws_filter = (query.get("ws") or [""])[0]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self._security_headers()
        self.end_headers()
        cursor: Dict[str, int] = {}
        try:
            for _ in range(300):
                for ws in self.service.manager.store.all():
                    ws_id = ws["wsId"]
                    if ws_filter and ws_id != ws_filter:
                        continue
                    if ws_id not in cursor:
                        cursor[ws_id] = 0
                    for entry in self.service.manager.store.ops_since(ws_id, cursor[ws_id]):
                        cursor[ws_id] = entry["seq"]
                        frames = ("id: %d\nevent: op\ndata: %s\n\n"
                                  % (entry["seq"], json.dumps(entry, ensure_ascii=False)))
                        self.wfile.write(frames.encode("utf-8"))
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
                time.sleep(0.9)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
