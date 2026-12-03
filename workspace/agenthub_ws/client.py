"""主机侧签名客户端：只发已签名请求，不实现任何输入注入。"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request

from agenthub_ws import protocol as P


class GuestUnavailable(Exception):
    pass


class GuestHttpError(Exception):
    def __init__(self, status: int, payload: dict):
        self.status = status
        self.payload = payload
        super().__init__(f"HTTP {status}: {payload.get('error_code', '')}")


class GuestClient:
    def __init__(self, base_url: str, secret: bytes, capability: P.Capability, timeout: float = 6.0):
        self.base_url = base_url.rstrip("/")
        self.secret = secret
        self.cap = capability
        self.timeout = timeout

    def _request(self, method: str, path: str, body: bytes | None = None) -> tuple[int, bytes, str]:
        body = body or b""
        headers = P.build_auth_headers(self.secret, method, path, body, self.cap)
        headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=(body if method != "GET" else None),
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.read(), resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                payload = {"error_code": "E_HTTP_" + str(exc.code)}
            raise GuestHttpError(exc.code, payload) from exc
        except (urllib.error.URLError, socket.timeout, ConnectionError) as exc:
            raise GuestUnavailable(str(exc)) from exc

    def get_json(self, path: str) -> dict:
        status, raw, _ = self._request("GET", path)
        return json.loads(raw.decode("utf-8"))

    def post_json(self, path: str, payload: dict) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        status, raw, _ = self._request("POST", path, body)
        return json.loads(raw.decode("utf-8"))

    def get_png(self, path: str = "/v1/screenshot") -> bytes:
        status, raw, ctype = self._request("GET", path)
        if "image/png" not in ctype:
            raise GuestUnavailable(f"unexpected content-type {ctype}")
        return raw
