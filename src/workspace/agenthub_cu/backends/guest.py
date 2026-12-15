"""K04 Guest Agent 客户端（统一协议，不建第二套虚拟机管理器）。

协议来源：``next_features/k04_ai_workspace/agenthub_ws/protocol.py``
- HTTP 回环端点 + ``X-AH-*`` HMAC-SHA256 签名头；
- UTC 时间戳（±60s）+ 一次性 nonce + capability token + 逐请求 scope 校验；
- 本模块**只做客户端**：不启动/停止/快照虚拟机，不写 .vmx，不管理 VM 生命周期。

scope 映射（严格使用 K04 已有的 9 个 scope，不新增）：
- screenshot                -> screen.read
- click / double_click / scroll -> input.click
- type_text                 -> input.type
- press_key                 -> input.key
- list_windows/get_window/read_ui_tree/wait_for -> proc.info
- launch_allowed_app        -> exec.app
- stop_execution            -> agent.lifecycle
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.request
from pathlib import Path

from ..errors import BackendUnavailable, CuError
from .base import (STATUS_ADAPTER, STATUS_DECLARED, Backend, tool_capability)

AGENT_VERSION = "0.1.0-k04"
MAX_SKEW = 60.0

SCOPE_MAP = {
    "screenshot": "screen.read",
    "click": "input.click",
    "double_click": "input.click",
    "scroll": "input.click",
    "type_text": "input.type",
    "press_key": "input.key",
    "list_windows": "proc.info",
    "get_window": "proc.info",
    "read_ui_tree": "proc.info",
    "wait_for": "proc.info",
    "launch_allowed_app": "exec.app",
    "stop_execution": "agent.lifecycle",
}


def _body_sha256(body: bytes) -> str:
    return hashlib.sha256(body or b"").hexdigest()


def build_headers(secret: bytes, method: str, path: str, body: bytes, cap: dict,
                  *, now: float | None = None, nonce: str | None = None) -> dict:
    ts = "%.3f" % (now if now is not None else time.time())
    nonce = nonce or secrets.token_hex(16)
    payload = "\n".join([method.upper(), path, ts, nonce, _body_sha256(body)]).encode()
    signature = hmac.new(secret, payload, hashlib.sha256).hexdigest()
    return {"X-AH-Nonce": nonce, "X-AH-Timestamp": ts, "X-AH-Signature": signature,
            "X-AH-Capability": str(cap["cap_id"]), "X-AH-Task": str(cap["task_id"]),
            "X-AH-Agent": AGENT_VERSION}


class GuestAgentBackend(Backend):
    name = "guest_agent"
    environment = "isolated_guest"
    focus_policy = "no_steal"

    def __init__(self, policy, context: dict | None = None):
        self.policy = policy
        self.context = context or {}
        self.base_url = str(self.context.get("guest_agent_url") or "").rstrip("/")
        self.secret_path = self.context.get("guest_agent_secret")
        self.capability_path = self.context.get("guest_agent_capability")
        self.allow_insecure = bool(self.context.get("guest_agent_allow_remote"))
        self.timeout = float(self.context.get("guest_agent_timeout", 10.0))
        self.last_ok = None
        self.failures = 0

    def available(self) -> bool:
        if not (self.base_url and self.secret_path and self.capability_path):
            return False
        return Path(self.secret_path).is_file() and Path(self.capability_path).is_file()

    def capabilities(self) -> dict:
        status = STATUS_ADAPTER if self.available() else STATUS_DECLARED
        note = ("已配置 K04 回环端点" if self.available()
                else "未配置 guest_agent_url/secret/capability；接口已声明但当前不可用，"
                     "不得视为已验证")
        tools = {tool: tool_capability(status=status, mode="http_hmac",
                                       evidence="docs/GUEST_AGENT_PROTOCOL.md", note=note)
                 for tool in SCOPE_MAP}
        tools["screenshot"].update(requires_foreground=False, mode="guest_capture")
        return {"backend": self.name, "environment": self.environment,
                "focus_policy": self.focus_policy, "tools": tools}

    # -- 传输 --------------------------------------------------------------
    def _load_secret(self) -> bytes:
        raw = Path(self.secret_path).read_bytes().strip()
        if len(raw) < 32:
            raise CuError("GUEST_SECRET_WEAK", "共享密钥长度不足 32 字节")
        return raw

    def _load_cap(self) -> dict:
        data = json.loads(Path(self.capability_path).read_text(encoding="utf-8"))
        caps = data.get("capabilities") or ([data] if data.get("cap_id") else [])
        now = time.time()
        active = [c for c in caps if float(c.get("expires_at", 0)) > now]
        if not active:
            raise CuError("GUEST_CAPABILITY_EXPIRED", "没有未过期的 capability")
        return active[0]

    def _check_url(self):
        if not self.allow_insecure and not any(
                host in self.base_url for host in ("127.0.0.1", "localhost", "[::1]")):
            raise CuError("GUEST_ENDPOINT_NOT_LOOPBACK",
                          "只允许回环地址；远程客体需显式 guest_agent_allow_remote=true")

    def call(self, tool: str, payload: dict) -> dict:
        self._check_url()
        scope = SCOPE_MAP.get(tool)
        if scope is None:
            raise BackendUnavailable("GUEST_TOOL_UNSUPPORTED", "guest 无此工具 %r" % tool)
        cap = self._load_cap()
        if scope not in (cap.get("scopes") or ()):
            raise CuError("GUEST_SCOPE_DENIED",
                          "capability 缺少 scope %s" % scope, scope=scope)
        secret = self._load_secret()
        path = "/v1/tool/%s" % tool
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        headers = build_headers(secret, "POST", path, body, cap)
        headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(self.base_url + path, data=body, headers=headers,
                                         method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
                if response.status != 200:
                    raise CuError("GUEST_HTTP_STATUS", "HTTP %d" % response.status)
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode("utf-8", "replace")
            raise CuError("GUEST_HTTP_ERROR", "HTTP %d: %s" % (exc.code, detail),
                          status=exc.code)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            self.failures += 1
            if self.failures >= 3:
                raise CuError("GUEST_LINK_LOST", "连续 %d 次连接失败：%s"
                              % (self.failures, exc))
            raise CuError("GUEST_UNREACHABLE", "无法连接 Guest Agent：%s" % exc)
        self.failures = 0
        self.last_ok = time.time()
        try:
            document = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise CuError("GUEST_BAD_RESPONSE", raw[:200].decode("utf-8", "replace"))
        if not document.get("ok", True):
            raise CuError("GUEST_ACTION_FAILED", document.get("error") or "unknown",
                          response=document)
        return document

    # -- 工具映射 ----------------------------------------------------------
    def list_windows(self, **kwargs) -> list[dict]:
        return self.call("list_windows", {"filter": kwargs.get("filter"),
                                          "only_allowed": kwargs.get("only_allowed", False)}).get("windows", [])

    def get_window(self, target, **kwargs) -> dict:
        return self.call("get_window", {"target": target}).get("window", {})

    def screenshot(self, target, *, screenshot_id=None, save_path=None, **kwargs) -> dict:
        document = self.call("screenshot", {"target": target,
                                            "screenshot_id": screenshot_id,
                                            "max_width": kwargs.get("max_width", 1600)})
        photo = document.get("screenshot") or {}
        if save_path and photo.get("base64"):
            import base64
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            Path(save_path).write_bytes(base64.b64decode(photo["base64"]))
            photo["path"] = str(save_path)
        return photo

    def click(self, target, x, y, *, button="left", **kwargs) -> dict:
        return self.call("click", {"target": target, "x": x, "y": y,
                                   "button": button})

    def double_click(self, target, x, y, **kwargs) -> dict:
        return self.call("double_click", {"target": target, "x": x, "y": y})

    def type_text(self, target, text, **kwargs) -> dict:
        return self.call("type_text", {"target": target, "text": text,
                                       "replace": kwargs.get("replace", False),
                                       "submit": kwargs.get("submit", False)})

    def press_key(self, target, key, *, times=1, **kwargs) -> dict:
        return self.call("press_key", {"target": target, "key": key, "times": times})

    def scroll(self, target, x, y, delta, *, horizontal=False, **kwargs) -> dict:
        return self.call("scroll", {"target": target, "x": x, "y": y,
                                    "delta": delta, "horizontal": horizontal})

    def wait_for(self, condition, **kwargs) -> dict:
        return self.call("wait_for", {"condition": condition,
                                      "target": kwargs.get("target"),
                                      "value": kwargs.get("value"),
                                      "timeout_ms": kwargs.get("timeout_ms", 5000),
                                      "interval_ms": kwargs.get("interval_ms", 250)})

    def read_ui_tree(self, target, **kwargs) -> dict:
        return self.call("read_ui_tree", {"target": target,
                                          "max_depth": kwargs.get("max_depth", 4),
                                          "max_nodes": kwargs.get("max_nodes", 200)})

    def launch(self, app_rule, arguments, **kwargs) -> dict:
        return self.call("launch_allowed_app", {"app_id": app_rule.app_id,
                                                "arguments": arguments})

    def stop(self, **kwargs) -> dict:
        return self.call("stop_execution", {"reason": kwargs.get("reason", "manual_stop")})
