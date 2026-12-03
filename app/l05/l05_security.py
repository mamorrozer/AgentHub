# -*- coding: utf-8 -*-
"""Loopback gateway security.

Every state-changing call must carry all of:

* a valid loopback ``Host`` header (DNS-rebinding guard);
* the ``l05_session`` HttpOnly / SameSite=Strict cookie issued by ``GET /``;
* the per-session ``X-L05-Token`` header returned only by ``/api/l05/bootstrap``;
* a same-origin ``Origin`` and, when present, ``Sec-Fetch-Site: same-origin``;
* ``Content-Type: application/json`` and a bounded body.

GET API calls require the session cookie.  Project-scoped writes additionally
require the target to be an L05 project with ``.agenthub_personal/state.json``.
"""
from __future__ import annotations

import hmac
import secrets
import threading

SESSION_COOKIE = "l05_session"
TOKEN_HEADER = "X-L05-Token"
MAX_BODY = 64 * 1024


class Security:
    def __init__(self, port: int):
        self.port = int(port)
        self.sessions: dict[str, str] = {}
        self._lock = threading.RLock()

    # ----------------------------- sessions -----------------------------
    def new_session(self) -> tuple[str, str]:
        sid = secrets.token_hex(16)
        token = secrets.token_hex(32)
        with self._lock:
            self.sessions[sid] = token
            if len(self.sessions) > 64:
                for key in list(self.sessions)[:-64]:
                    self.sessions.pop(key, None)
        return sid, token

    def state_token(self, sid: str) -> str:
        with self._lock:
            return self.sessions.get(str(sid or ""), "")

    def cookie_header(self, sid: str) -> str:
        return ("%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=86400"
                % (SESSION_COOKIE, sid))

    @staticmethod
    def cookies(handler) -> dict:
        raw = handler.headers.get("Cookie", "")
        out = {}
        for part in raw.split(";"):
            if "=" in part:
                key, value = part.split("=", 1)
                out[key.strip()] = value.strip()
        return out

    # ----------------------------- host/origin --------------------------
    def host_ok(self, handler) -> bool:
        host = (handler.headers.get("Host") or "").strip().lower()
        allowed = {"127.0.0.1:%d" % self.port, "localhost:%d" % self.port,
                   "[::1]:%d" % self.port}
        return host in allowed

    def origin_ok(self, handler) -> bool:
        origin = (handler.headers.get("Origin") or "").strip().lower()
        allowed = {"http://127.0.0.1:%d" % self.port, "http://localhost:%d" % self.port,
                   "http://[::1]:%d" % self.port}
        if origin not in allowed:
            return False
        site = (handler.headers.get("Sec-Fetch-Site") or "").strip().lower()
        return site in ("", "same-origin", "none")

    # ----------------------------- checks -------------------------------
    def get_ok(self, handler, api: bool) -> tuple[bool, str]:
        if not self.host_ok(handler):
            return False, "HOST_NOT_ALLOWED"
        if not api:
            return True, "OK"
        sid = self.cookies(handler).get(SESSION_COOKIE, "")
        if not self.state_token(sid):
            return False, "SESSION_REQUIRED"
        return True, "OK"

    def post_ok(self, handler) -> tuple[bool, str]:
        if not self.host_ok(handler):
            return False, "HOST_NOT_ALLOWED"
        if not self.origin_ok(handler):
            return False, "ORIGIN_REJECTED"
        sid = self.cookies(handler).get(SESSION_COOKIE, "")
        expected = self.state_token(sid)
        if not expected:
            return False, "SESSION_REQUIRED"
        sent = handler.headers.get(TOKEN_HEADER, "")
        if not sent or not hmac.compare_digest(sent, expected):
            return False, "STATE_TOKEN_REQUIRED"
        ctype = (handler.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return False, "CONTENT_TYPE_REQUIRED"
        try:
            length = int(handler.headers.get("Content-Length", "0"))
        except ValueError:
            return False, "BAD_LENGTH"
        if length < 0 or length > MAX_BODY:
            return False, "BODY_TOO_LARGE"
        return True, "OK"

    def bootstrap(self, sid: str) -> dict:
        return {"session": bool(sid), "state_token": self.state_token(sid),
                "token_header": TOKEN_HEADER,
                "origin_required": True, "content_type": "application/json",
                "mode_switch_fixture_isolated": True}
