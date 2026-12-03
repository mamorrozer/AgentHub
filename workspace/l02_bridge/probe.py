"""直接对 Guest 发原始 HTTP 请求，用于证明“认证/重放/scope/任务 ID”边界。

这些探针故意绕开 K05 Backend，直接命中 K04 的 HTTP 服务；这样任何
“客户端把错误藏起来”的可能性都被排除。
"""
from __future__ import annotations

import http.client
import json
import time

from agenthub_ws import protocol as P
from agenthub_ws.client import GuestClient, GuestHttpError


def request(host: str, port: int, method: str, path: str, headers: dict | None = None,
            body: bytes | None = None, timeout: float = 5.0) -> tuple[int, dict, bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=body or b"", headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        return response.status, dict(response.getheaders()), data
    finally:
        conn.close()


def _json(data: bytes) -> dict:
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}


def unauthenticated(host: str, port: int, path: str = "/v1/hello") -> dict:
    status, headers, body = request(host, port, "GET", path)
    payload = _json(body)
    return {"status": status, "error_code": payload.get("error_code"),
            "leaks_business_fields": bool(payload.get("data")),
            "body_keys": sorted(payload.keys())}


def replay(host: str, port: int, secret: bytes, cap: P.Capability) -> dict:
    headers = P.build_auth_headers(secret, "GET", "/v1/hello", b"", cap)
    first = request(host, port, "GET", "/v1/hello", headers)
    second = request(host, port, "GET", "/v1/hello", headers)
    return {"first": first[0], "second": second[0],
            "second_code": _json(second[2]).get("error_code")}


def tampered_body(host: str, port: int, secret: bytes, cap: P.Capability) -> dict:
    signed = b'{"text":"signed"}'
    sent = b'{"text":"tampered"}'
    headers = P.build_auth_headers(secret, "POST", "/v1/input/type", signed, cap)
    headers["Content-Type"] = "application/json"
    status, _headers, body = request(host, port, "POST", "/v1/input/type", headers, sent)
    return {"status": status, "error_code": _json(body).get("error_code")}


def skew(host: str, port: int, secret: bytes, cap: P.Capability) -> dict:
    headers = P.build_auth_headers(secret, "GET", "/v1/hello", b"", cap,
                                   now=time.time() - 3600)
    status, _headers, body = request(host, port, "GET", "/v1/hello", headers)
    return {"status": status, "error_code": _json(body).get("error_code")}


def task_mismatch(host: str, port: int, secret: bytes, cap: P.Capability) -> dict:
    headers = P.build_auth_headers(secret, "GET", "/v1/hello", b"", cap)
    headers["X-AH-Task"] = "l02-not-this-task"
    status, _headers, body = request(host, port, "GET", "/v1/hello", headers)
    return {"status": status, "error_code": _json(body).get("error_code")}


def unknown_capability(host: str, port: int, secret: bytes, task_id: str) -> dict:
    fake = P.Capability(cap_id="cap_" + "0" * 16, task_id=task_id, scopes=(),
                        issued_at=time.time(), expires_at=time.time() + 60)
    headers = P.build_auth_headers(secret, "GET", "/v1/hello", b"", fake)
    status, _headers, body = request(host, port, "GET", "/v1/hello", headers)
    return {"status": status, "error_code": _json(body).get("error_code")}


def single(host: str, port: int, secret: bytes, cap: P.Capability,
           method: str = "GET", path: str = "/v1/hello", body: bytes = b"") -> dict:
    headers = P.build_auth_headers(secret, method, path, body, cap)
    if method != "GET":
        headers["Content-Type"] = "application/json"
    status, _headers, raw = request(host, port, method, path, headers, body)
    return {"status": status, "error_code": _json(raw).get("error_code")}


def scope_probe(gateway, cap: P.Capability, calls: list[tuple[str, str, dict]]) -> list[dict]:
    """用指定 capability 逐工具调用，记录 401 E_SCOPE 的工具。"""
    results = []
    client = GuestClient(gateway.base_url, gateway._secret(), cap)
    for tool, path, body in calls:
        try:
            if path.startswith("/v1/screenshot"):
                client.get_png(path)
                results.append({"tool": tool, "ok": True})
            else:
                client.post_json(path, body)
                results.append({"tool": tool, "ok": True})
        except GuestHttpError as exc:
            results.append({"tool": tool, "ok": False, "status": exc.status,
                            "error_code": (exc.payload or {}).get("error_code")})
        except Exception as exc:  # noqa: BLE001
            results.append({"tool": tool, "ok": False, "status": None,
                            "error_code": type(exc).__name__, "detail": str(exc)[:80]})
    return results


SCOPE_CALLS = [
    ("screenshot", "/v1/screenshot?max_width=640", {}),
    ("list_windows", "/v1/tool/list_windows", {}),
    ("click", "/v1/input/click", {"target": {"hwnd": 21001}, "x": 120, "y": 180,
                                  "space": "client"}),
    ("type_text", "/v1/tool/type_text", {"target": {"hwnd": 21001}, "text": "scope" }),
    ("file_put", "/v1/file/put", {"name": "scope_probe.txt", "sha256": "0" * 64,
                                  "data_b64": ""}),
    ("file_get", "/v1/file/get", {"name": "task_result.txt"}),
    ("launch_allowed_app", "/v1/tool/launch_allowed_app", {"app_id": "l02_probe"}),
    ("pause", "/v1/pause", {"reason": "scope-probe"}),
]
