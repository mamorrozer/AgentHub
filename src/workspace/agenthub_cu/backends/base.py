"""后端抽象与能力声明。

能力等级（capability level）：
- ``native``    本进程直接实现并已在本机验证；
- ``adapter``   通过协议适配到已存在的服务（如 K04 Guest Agent）；
- ``declared``  只声明接口，当前环境没有可验证的实现；
- ``unsupported`` 明确不支持。

任何后端对任何工具都必须显式声明，未声明即视为 unsupported，
路由器不会"尝试"调用未验证的能力。
"""
from __future__ import annotations

from ..errors import BackendUnavailable

TOOLS = ("screenshot", "list_windows", "get_window", "launch_allowed_app",
         "click", "double_click", "type_text", "press_key", "scroll",
         "wait_for", "read_ui_tree", "stop_execution")

STATUS_NATIVE = "native"
STATUS_ADAPTER = "adapter"
STATUS_DECLARED = "declared"
STATUS_UNSUPPORTED = "unsupported"


def tool_capability(*, status: str = STATUS_UNSUPPORTED, mode: str = "",
                    requires_foreground: bool = False, evidence: str = "",
                    note: str = "") -> dict:
    return {"status": status, "mode": mode, "requires_foreground": requires_foreground,
            "evidence": evidence, "note": note}


class Backend:
    name = "base"
    environment = "host"          # host | isolated_guest | synthetic
    focus_policy = "no_steal"     # no_steal | foreground_required

    def capabilities(self) -> dict:
        raise NotImplementedError

    def capability(self, tool: str) -> dict:
        return (self.capabilities().get("tools") or {}).get(
            tool, tool_capability(note="not declared"))

    def require(self, tool: str) -> dict:
        cap = self.capability(tool)
        if not self.available() or cap.get("status") in (STATUS_UNSUPPORTED, STATUS_DECLARED):
            raise BackendUnavailable("BACKEND_CAPABILITY_MISSING",
                                     "后端 %s 不支持工具 %s（status=%s）"
                                     % (self.name, tool, cap.get("status")),
                                     backend=self.name, tool=tool, capability=cap)
        return cap

    def available(self) -> bool:
        return True

    # --- 工具实现 --------------------------------------------------------
    def list_windows(self, **kwargs) -> list[dict]:
        raise BackendUnavailable("NOT_IMPLEMENTED", "list_windows", backend=self.name)

    def get_window(self, target, **kwargs) -> dict:
        raise BackendUnavailable("NOT_IMPLEMENTED", "get_window", backend=self.name)

    def screenshot(self, target, **kwargs) -> dict:
        raise BackendUnavailable("NOT_IMPLEMENTED", "screenshot", backend=self.name)

    def launch(self, app_rule, arguments, **kwargs) -> dict:
        raise BackendUnavailable("NOT_IMPLEMENTED", "launch_allowed_app", backend=self.name)

    def click(self, target, x, y, **kwargs) -> dict:
        raise BackendUnavailable("NOT_IMPLEMENTED", "click", backend=self.name)

    def double_click(self, target, x, y, **kwargs) -> dict:
        raise BackendUnavailable("NOT_IMPLEMENTED", "double_click", backend=self.name)

    def type_text(self, target, text, **kwargs) -> dict:
        raise BackendUnavailable("NOT_IMPLEMENTED", "type_text", backend=self.name)

    def press_key(self, target, key, **kwargs) -> dict:
        raise BackendUnavailable("NOT_IMPLEMENTED", "press_key", backend=self.name)

    def scroll(self, target, x, y, delta, **kwargs) -> dict:
        raise BackendUnavailable("NOT_IMPLEMENTED", "scroll", backend=self.name)

    def wait_for(self, condition, **kwargs) -> dict:
        raise BackendUnavailable("NOT_IMPLEMENTED", "wait_for", backend=self.name)

    def read_ui_tree(self, target, **kwargs) -> dict:
        raise BackendUnavailable("NOT_IMPLEMENTED", "read_ui_tree", backend=self.name)

    def stop(self, **kwargs) -> dict:
        raise BackendUnavailable("NOT_IMPLEMENTED", "stop_execution", backend=self.name)

    def close(self) -> None:
        return None


class CapabilityMatrix:
    """把多个后端的能力汇总成可发布的声明文件。"""

    def __init__(self, backends: list[Backend]):
        self.backends = backends

    def document(self) -> dict:
        return {
            "schema": "agenthub.cu.backends/1",
            "tools": list(TOOLS),
            "backends": [{
                "backend": b.name,
                "environment": b.environment,
                "focus_policy": b.focus_policy,
                "available": b.available(),
                "tools": {tool: b.capability(tool) for tool in TOOLS},
            } for b in self.backends],
        }

    def supports(self, tool: str, *, require_native: bool = False) -> list[str]:
        out = []
        for backend in self.backends:
            cap = backend.capability(tool)
            if not backend.available():
                continue
            if cap.get("status") in (STATUS_NATIVE, STATUS_ADAPTER):
                if require_native and cap.get("status") != STATUS_NATIVE:
                    continue
                out.append(backend.name)
        return out
