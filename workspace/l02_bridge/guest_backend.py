"""K05 Backend 适配层：把 12 个 CU 工具投到 K04 真实 Guest Agent 服务。

这一层不是第二套协议：所有请求都由 K04 的 `GuestClient` 生成
HMAC-SHA256 签名头（X-AH-*），带一次性 nonce 与本任务 capability，
由 Guest 端 K04 `verify_request` 逐请求校验 scope。

与 K05 自带 `backends/guest.py` 的差别（也是 L02 修的 bug）：
- K05 原来把工具 POST 到不存在的 `/v1/tool/<name>`；
- L02 按工具映射到 K04 原生端点，K04 没有的工具才走 `/v1/tool/*` 扩展端点；
- screenshot 是 GET + image/png，不是 JSON/base64。
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from agenthub_cu.backends.base import (STATUS_ADAPTER, Backend, tool_capability)
from agenthub_cu.errors import BackendUnavailable, CuError

from .profiles import TOOL_ENDPOINT, TOOL_SCOPE

SCREENSHOT_TOOLS = ("screenshot",)


def png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return 0, 0
    return (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"))


class K04GuestBackend(Backend):
    name = "k04_guest"
    environment = "isolated_guest"
    focus_policy = "no_steal"

    def __init__(self, policy, gateway, context: dict | None = None):
        self.policy = policy
        self.gateway = gateway
        self.context = context or {}

    # -- capability -------------------------------------------------------
    def available(self) -> bool:
        return bool(self.gateway.connected and self.gateway.has_channel())

    def capabilities(self) -> dict:
        status = STATUS_ADAPTER if self.available() else "declared"
        note = ("已连接 K04 真实 Guest Agent；L02 合成显示 + dry-run 输入"
                if self.available() else "尚未连接 Guest Agent")
        tools = {}
        for tool, scope in TOOL_SCOPE.items():
            mode = "guest-canvas" if tool == "screenshot" else "http-hmac"
            tools[tool] = tool_capability(status=status, mode=mode,
                                          requires_foreground=False,
                                          evidence="docs/SECURITY_BOUNDARY.md",
                                          note="%s / scope=%s / %s" % (self.name, scope, note))
        return {"backend": self.name, "environment": self.environment,
                "focus_policy": self.focus_policy, "tools": tools}

    # -- transport --------------------------------------------------------
    def _client(self, timeout: float = 6.0):
        if not self.available():
            raise BackendUnavailable("GUEST_NOT_CONNECTED",
                                     "K04 Guest Agent 未连接；先 connect()")
        return self.gateway.client(timeout)

    def _error(self, exc: Exception) -> CuError:
        payload = getattr(exc, "payload", None)
        if isinstance(payload, dict):
            code = payload.get("error_code") or "GUEST_HTTP_%d" % getattr(exc, "status", 0)
            return CuError(code, payload.get("message") or code,
                           status=getattr(exc, "status", None))
        return CuError("GUEST_UNREACHABLE", str(exc)[:160])

    def _call(self, tool: str, payload: dict, timeout: float = 6.0) -> dict:
        self.gateway.assert_dispatch_allowed(tool)
        from agenthub_ws.client import GuestHttpError, GuestUnavailable
        method, path = TOOL_ENDPOINT[tool]
        try:
            if method == "GET":
                return self._client(timeout).get_json(path)
            return self._client(timeout).post_json(path, payload)
        except GuestHttpError as exc:
            raise self._error(exc) from exc
        except GuestUnavailable as exc:
            raise CuError("GUEST_UNREACHABLE", str(exc)[:160]) from exc

    @staticmethod
    def _target(target) -> dict:
        if isinstance(target, dict):
            body = {}
            for key in ("hwnd", "title", "exe"):
                if target.get(key):
                    body[key] = target[key]
            return body
        if isinstance(target, str) and target:
            return {"title": target}
        return {}

    # -- tools ------------------------------------------------------------
    def list_windows(self, filter=None, only_allowed=False, **kwargs) -> list[dict]:
        windows = self._call("list_windows", {"filter": filter,
                                              "only_allowed": only_allowed}).get("data", {}).get("windows", [])
        if only_allowed:
            windows = [w for w in windows
                       if self.policy.match_app(w)
                       and not self.policy.forbidden_reason(w.get("title") or "")]
        return windows

    def get_window(self, target, **kwargs) -> dict:
        window = self._call("get_window", {"target": self._target(target)}).get("data", {}).get("window")
        if not window:
            raise CuError("TARGET_NOT_FOUND", "guest 未返回窗口")
        rule = self.policy.match_app(window)
        window["allowlisted"] = rule is not None
        window["app_id"] = rule.app_id if rule else None
        window["workspace"] = rule.workspace if rule else None
        return window

    resolve = get_window

    def screenshot(self, target, *, screenshot_id=None, save_path=None, fmt="png",
                   max_width=1600, timeout_seconds=None, **kwargs) -> dict:
        self.gateway.assert_dispatch_allowed("screenshot")
        from agenthub_ws.client import GuestHttpError, GuestUnavailable
        path = "/v1/screenshot?max_width=%d" % int(max_width)
        try:
            png = self._client(float(timeout_seconds or 8.0)).get_png(path)
        except GuestHttpError as exc:
            raise self._error(exc) from exc
        except GuestUnavailable as exc:
            raise CuError("GUEST_UNREACHABLE", str(exc)[:160]) from exc
        width, height = png_size(png)
        out = Path(save_path) if save_path else Path("shot_%s.png" % (screenshot_id or "x"))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(png)
        hwnd = None
        if isinstance(target, dict):
            hwnd = target.get("hwnd")
        return {"screenshot_id": screenshot_id, "path": str(out), "width": width,
                "height": height, "bytes": len(png),
                "sha256": hashlib.sha256(png).hexdigest(), "format": "png",
                "method": "guest-canvas", "mode": "synthetic-guest-frame",
                "focus_stolen": False, "target_hwnd": hwnd,
                "host_desktop_captured": False, "at": round(time.time(), 3)}

    def click(self, target, x, y, *, button="left", **kwargs) -> dict:
        return self._call("click", {"target": self._target(target),
                                    "x": int(x), "y": int(y), "space": "client",
                                    "button": button}).get("data", {})

    def double_click(self, target, x, y, **kwargs) -> dict:
        return self._call("double_click", {"target": self._target(target),
                                           "x": int(x), "y": int(y),
                                           "space": "client"}).get("data", {})

    def type_text(self, target, text, *, replace=False, submit=False, **kwargs) -> dict:
        return self._call("type_text", {"target": self._target(target), "text": str(text),
                                        "replace": bool(replace),
                                        "submit": bool(submit)}).get("data", {})

    def press_key(self, target, key, *, times=1, **kwargs) -> dict:
        return self._call("press_key", {"target": self._target(target), "key": str(key),
                                        "times": int(times)}).get("data", {})

    def scroll(self, target, x, y, delta, *, horizontal=False, **kwargs) -> dict:
        return self._call("scroll", {"target": self._target(target),
                                     "x": int(x), "y": int(y), "delta": int(delta),
                                     "horizontal": bool(horizontal)}).get("data", {})

    def wait_for(self, condition, *, target=None, value=None, timeout_ms=5000,
                 interval_ms=250, state_path=None, **kwargs) -> dict:
        return self._call("wait_for", {
            "condition": str(condition), "target": self._target(target),
            "value": value, "timeout_ms": int(timeout_ms),
            "interval_ms": int(interval_ms),
        }, timeout=max(6.0, timeout_ms / 1000.0 + 2.0)).get("data", {})

    def read_ui_tree(self, target, *, max_depth=4, max_nodes=200,
                     include_values=True, timeout_seconds=None, **kwargs) -> dict:
        return self._call("read_ui_tree", {"target": self._target(target),
                                           "max_depth": int(max_depth),
                                           "max_nodes": int(max_nodes)}).get("data", {})

    def launch(self, app_rule, arguments, *, token=None, evidence_dir=None,
               timeout_ms=8000, **kwargs) -> dict:
        self.gateway.authorize_launch(app_rule.app_id)
        data = self._call("launch_allowed_app", {
            "app_id": app_rule.app_id, "arguments": list(arguments or []),
        }, timeout=max(6.0, timeout_ms / 1000.0)).get("data", {})
        data["workspace"] = app_rule.workspace
        return data

    def stop(self, **kwargs) -> dict:
        data = self._call("stop_execution", {
            "reason": kwargs.get("reason", "manual_stop"), "scope": "task",
        }).get("data", {})
        return {"backend_ack": bool(data.get("stopped")), **data}

    def close(self) -> None:
        """不断开 Guest：生命周期归网关/工作台，会话关闭不应杀 agent。"""
        return None
