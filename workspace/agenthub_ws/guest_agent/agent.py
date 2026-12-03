"""Guest Agent：跑在客体内部的受限执行服务。

硬约束：
- 默认只绑定 127.0.0.1 / ::1；非回环绑定必须显式 --allow-private-bind 且地址必须是私网段。
- 每个请求都必须通过 HMAC 签名 + nonce 防重放 + capability 作用域校验。
- 不提供通用 shell、不提供任意路径读写、不接受任意 URL。
- 所有输入合成只在客体侧发生（input_exec）；不做任何主机侧注入。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import os
import re
import signal
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from agenthub_ws import protocol as P
from agenthub_ws.guest_agent.canvas import capture_screen_png, screen_size
from agenthub_ws.guest_agent.input_exec import InputExecutor, InputRefused, machine_kind

MAX_BODY = 8 * 1024 * 1024
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
DENY_EXT = {".exe", ".dll", ".msi", ".bat", ".cmd", ".ps1", ".scr", ".jar", ".so", ".dylib", ".sh", ".vbs"}
SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(password|passwd|secret|token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{12,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"ghp_[A-Za-z0-9]{30,}"),
    re.compile(r"sk-[A-Za-z0-9]{24,}"),
    re.compile(r"[\"']?refresh_token[\"']?\s*[:=]"),
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AuditLog:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._lock = threading.Lock()

    def write(self, event: str, payload: dict) -> None:
        line = json.dumps({"at": now_iso(), "event": event, "payload": payload}, ensure_ascii=False)
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def tail(self, n: int = 30) -> list[dict]:
        if not os.path.exists(self.path):
            return []
        with open(self.path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()[-n:]
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
        return out


class GuestState:
    def __init__(self, sandbox: str, dry_run: bool, allow_host_sim: bool, audit: AuditLog):
        self.started = time.time()
        self.paused = False
        self.pause_reason = ""
        self.sandbox = os.path.abspath(sandbox)
        os.makedirs(os.path.join(self.sandbox, "inbox"), exist_ok=True)
        os.makedirs(os.path.join(self.sandbox, "outbox"), exist_ok=True)
        self.machine = machine_kind()
        self.executor = InputExecutor(dry_run=dry_run, allow_host_simulation=allow_host_sim,
                                      audit=audit.write)
        self.audit = audit
        self.lock = threading.Lock()
        self.counters = {"requests": 0, "auth_fail": 0, "clicks": 0, "files_in": 0, "files_out": 0}
        try:
            self.screen = screen_size()
        except Exception:
            self.screen = (1280, 720)

    def bump(self, key: str, n: int = 1) -> None:
        with self.lock:
            self.counters[key] = self.counters.get(key, 0) + n


def safe_name(name: str) -> tuple[str, str]:
    if not isinstance(name, str) or not SAFE_NAME.match(name):
        raise P.ProtocolError("E_BAD_NAME", "file name must match [A-Za-z0-9][A-Za-z0-9._-]{0,63}")
    ext = os.path.splitext(name)[1].lower()
    if ext in DENY_EXT:
        raise P.ProtocolError("E_DENY_EXT", f"extension {ext} is not allowed for exchange")
    return name, os.path.join(name)


def scan_secrets(data: bytes) -> bool:
    try:
        text = data.decode("utf-8", "ignore")
    except Exception:
        return False
    return any(p.search(text) for p in SECRET_PATTERNS)


class Handler(BaseHTTPRequestHandler):
    server_version = "k04-guest/" + P.AGENT_VERSION
    sys_version = ""

    # ---- plumbing --------------------------------------------------------
    def log_message(self, fmt, *args):  # 不写默认访问日志，避免泄漏路径
        pass

    def _send_json(self, code: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_png(self, png: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(png)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(png)

    def _guard(self, scope: str):
        state: GuestState = self.server.state
        state.bump("requests")
        try:
            cap = P.verify_request(
                self.server.secret, self.command, self.path, self.headers, self._body,
                caps=self.server.caps, nonces=self.server.nonces, required_scope=scope,
                audit=state.audit.write,
            )
            return cap
        except P.ProtocolError as exc:
            state.bump("auth_fail")
            state.audit.write("auth_fail", {"path": self.path, "code": exc.code,
                                            "remote": self.client_address[0]})
            self._send_json(401, {"ok": False, "error_code": exc.code, "schema": "k04.guest/1"})
            return None

    def _read_body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise P.ProtocolError("E_BODY_TOO_LARGE", f"body {n} > {MAX_BODY}")
        return self.rfile.read(n) if n else b""

    def _json_body(self) -> dict:
        if not self._body:
            return {}
        try:
            raw = json.loads(self._body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise P.ProtocolError("E_BAD_JSON", str(exc)) from exc
        if not isinstance(raw, dict):
            raise P.ProtocolError("E_BAD_JSON", "body must be object")
        return raw

    def _dispatch(self, method: str) -> None:
        path = urlparse(self.path).path
        self._body = b""
        try:
            self._body = self._read_body()
        except P.ProtocolError as exc:
            self._send_json(413, {"ok": False, "error_code": exc.code})
            return

        state: GuestState = self.server.state
        routes = self.server.routes
        route = routes.get((method, path))
        if route is None:
            self._send_json(404, {"ok": False, "error_code": "E_NO_ROUTE"})
            return

        handler, scope, mutating = route
        cap = self._guard(scope)
        if cap is None:
            return

        if mutating and state.paused and path not in ("/v1/resume", "/v1/stop"):
            self._send_json(423, {"ok": False, "error_code": "E_PAUSED",
                                  "pause_reason": state.pause_reason})
            return

        try:
            handler(self, state, cap)
        except InputRefused as exc:
            self._send_json(403, {"ok": False, "error_code": "E_INPUT_REFUSED", "message": str(exc)})
        except P.ProtocolError as exc:
            self._send_json(400, {"ok": False, "error_code": exc.code, "message": exc.message})
        except Exception as exc:  # 不把堆栈回给调用方
            state.audit.write("handler_error", {"path": path, "error": repr(exc)[:200],
                                                "trace": traceback.format_exc()[-800:]})
            self._send_json(500, {"ok": False, "error_code": "E_INTERNAL"})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")


# ---- route handlers -----------------------------------------------------
def host_label() -> str:
    if hasattr(os, "uname"):
        try:
            return os.uname().nodename
        except OSError:
            pass
    return os.environ.get("COMPUTERNAME", "unknown")


def h_hello(h: Handler, st: GuestState, cap: P.Capability) -> None:
    h._send_json(200, {
        "schema": "k04.guest/1", "ok": True, "agent": P.AGENT_VERSION,
        "data": {
            "hostname": host_label(),
            "os": sys.platform, "pid": os.getpid(), "machine": st.machine,
            "screen": list(st.screen), "sandbox": st.sandbox,
            "capabilities": list(cap.scopes), "task_id": cap.task_id,
            "input_policy": st.executor.stats(),
            "uptime_s": round(time.time() - st.started, 1),
        },
    })


def h_status(h: Handler, st: GuestState, cap: P.Capability) -> None:
    h._send_json(200, {
        "schema": "k04.guest/1", "ok": True,
        "data": {"paused": st.paused, "pause_reason": st.pause_reason,
                 "counters": dict(st.counters), "uptime_s": round(time.time() - st.started, 1),
                 "audit_tail": st.audit.tail(12)},
    })


def h_screenshot(h: Handler, st: GuestState, cap: P.Capability) -> None:
    png, w, hn = capture_screen_png(1280)
    st.bump("screens")
    h._send_png(png)


def h_click(h: Handler, st: GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    x, y = int(body.get("x", 0)), int(body.get("y", 0))
    if not (0 <= x < 20000 and 0 <= y < 20000):
        raise P.ProtocolError("E_BAD_COORD", "coordinate out of range")
    st.bump("clicks")
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": st.executor.click(x, y, str(body.get("button", "left")))})


def h_key(h: Handler, st: GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": st.executor.key(str(body.get("key", "")), int(body.get("times", 1)))})


def h_type(h: Handler, st: GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": st.executor.type_text(str(body.get("text", "")))})


def h_file_put(h: Handler, st: GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    name, _ = safe_name(body.get("name"))
    data = base64.b64decode(body.get("data_b64") or "", validate=True)
    if len(data) > MAX_BODY:
        raise P.ProtocolError("E_BODY_TOO_LARGE", "file too large")
    if hashlib.sha256(data).hexdigest() != body.get("sha256"):
        raise P.ProtocolError("E_HASH_MISMATCH", "sha256 mismatch")
    if scan_secrets(data):
        st.audit.write("file_denied_credentials", {"name": name})
        raise P.ProtocolError("E_CREDENTIAL_CONTENT", "file content looks like credentials; refused")
    target = os.path.join(st.sandbox, "inbox", name)
    tmp = target + ".part"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, target)
    st.bump("files_in")
    st.audit.write("file_put", {"name": name, "bytes": len(data)})
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {"name": name, "bytes": len(data),
                                "path": os.path.join("inbox", name), "sha256": hashlib.sha256(data).hexdigest()}})


def h_file_get(h: Handler, st: GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    name, _ = safe_name(body.get("name"))
    path = os.path.join(st.sandbox, "outbox", name)
    if not os.path.isfile(path) or os.path.islink(path):
        raise P.ProtocolError("E_NOT_FOUND", "file not in outbox")
    data = open(path, "rb").read()
    if scan_secrets(data):
        st.audit.write("file_out_denied_credentials", {"name": name})
        raise P.ProtocolError("E_CREDENTIAL_CONTENT", "file content looks like credentials; refused")
    st.bump("files_out")
    st.audit.write("file_get", {"name": name, "bytes": len(data)})
    h._send_json(200, {"schema": "k04.guest/1", "ok": True,
                       "data": {"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                                "data_b64": base64.b64encode(data).decode("ascii")}})


def h_pause(h: Handler, st: GuestState, cap: P.Capability) -> None:
    body = h._json_body()
    st.paused = True
    st.pause_reason = str(body.get("reason", "manual pause"))[:120]
    st.audit.write("pause", {"reason": st.pause_reason})
    h._send_json(200, {"schema": "k04.guest/1", "ok": True, "data": {"paused": True}})


def h_resume(h: Handler, st: GuestState, cap: P.Capability) -> None:
    st.paused = False
    st.pause_reason = ""
    st.audit.write("resume", {})
    h._send_json(200, {"schema": "k04.guest/1", "ok": True, "data": {"paused": False}})


def h_stop(h: Handler, st: GuestState, cap: P.Capability) -> None:
    st.audit.write("stop_requested", {"by_task": cap.task_id})
    h._send_json(200, {"schema": "k04.guest/1", "ok": True, "data": {"stopping": True}})
    threading.Thread(target=lambda: (time.sleep(0.2), os.kill(os.getpid(), signal.SIGINT)), daemon=True).start()


ROUTES = {
    ("GET", "/v1/hello"): (h_hello, P.SCOPE_PROC_INFO, False),
    ("GET", "/v1/status"): (h_status, P.SCOPE_PROC_INFO, False),
    ("GET", "/v1/screenshot"): (h_screenshot, P.SCOPE_SCREEN_READ, False),
    ("POST", "/v1/input/click"): (h_click, P.SCOPE_INPUT_CLICK, True),
    ("POST", "/v1/input/key"): (h_key, P.SCOPE_INPUT_KEY, True),
    ("POST", "/v1/input/type"): (h_type, P.SCOPE_INPUT_TYPE, True),
    ("POST", "/v1/file/put"): (h_file_put, P.SCOPE_FILE_PUT, True),
    ("POST", "/v1/file/get"): (h_file_get, P.SCOPE_FILE_GET, False),
    ("POST", "/v1/pause"): (h_pause, P.SCOPE_LIFECYCLE, True),
    ("POST", "/v1/resume"): (h_resume, P.SCOPE_LIFECYCLE, True),
    ("POST", "/v1/stop"): (h_stop, P.SCOPE_LIFECYCLE, False),
}


class AgentHTTPServer(ThreadingHTTPServer):
    # 禁止 SO_REUSEADDR：端口被占用时直接失败，避免两个 agent 抢同一端口
    allow_reuse_address = False
    daemon_threads = True


def bind_allowed(host: str, allow_private: bool) -> bool:
    if host in ("127.0.0.1", "localhost", "::1"):
        return True
    if not allow_private:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private and not ip.is_loopback


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="K04 Guest Agent")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--secret-file", required=True)
    ap.add_argument("--capability-file", required=True)
    ap.add_argument("--sandbox", default=os.path.join(os.getcwd(), "guest_sandbox"))
    ap.add_argument("--audit", default=os.path.join(os.getcwd(), "guest_audit.jsonl"))
    ap.add_argument("--dry-run-input", action="store_true", help="只记录不注入（模拟/测试）")
    ap.add_argument("--allow-host-simulation", action="store_true",
                    help="允许在物理主机上演习输入（会产生真实光标移动，仅测试用）")
    ap.add_argument("--allow-private-bind", action="store_true")
    args = ap.parse_args(argv)

    if not bind_allowed(args.host, args.allow_private_bind):
        print(f"refuse to bind {args.host}: guest agent only listens on loopback "
              f"(private bind needs --allow-private-bind)", file=sys.stderr)
        return 2

    secret = P.load_secret(args.secret_file)
    caps = P.CapabilityStore()
    count = caps.load_json(args.capability_file)
    if count == 0:
        print("no capabilities loaded; refusing to start", file=sys.stderr)
        return 3

    audit = AuditLog(args.audit)
    try:
        state = GuestState(args.sandbox, args.dry_run_input, args.allow_host_simulation, audit)
    except InputRefused as exc:
        print(f"input policy refusal: {exc}", file=sys.stderr)
        return 4

    try:
        httpd = AgentHTTPServer((args.host, args.port), Handler)
    except OSError as exc:
        print(json.dumps({"event": "bind_failed", "host": args.host, "port": args.port,
                          "reason": str(exc)[:120]}, ensure_ascii=False), flush=True)
        return 5
    httpd.state = state
    httpd.secret = secret
    httpd.caps = caps
    httpd.nonces = P.NonceCache()
    httpd.routes = ROUTES

    def _shutdown(signum, frame):
        audit.write("shutdown", {"signal": signum})
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    try:
        signal.signal(signal.SIGTERM, _shutdown)
    except (ValueError, OSError):
        pass

    print(json.dumps({
        "event": "guest_agent_listening", "host": args.host, "port": args.port,
        "agent": P.AGENT_VERSION, "capabilities": count,
        "virtual_machine": state.machine["virtual"], "dry_run_input": args.dry_run_input,
        "sandbox": state.sandbox,
    }, ensure_ascii=False), flush=True)

    try:
        httpd.serve_forever(poll_interval=0.2)
    finally:
        httpd.server_close()
        audit.write("exit", {"counters": state.counters})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
