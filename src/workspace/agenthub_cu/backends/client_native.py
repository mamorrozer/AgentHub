"""既有客户端原生 Computer Use —— 只做"能力核实"，不代做自动化。

规则：
- 客户端必须提供**可观察证据**（工具清单 / 探针输出），否则一律 ``declared``；
- 未核实的能力不允许被路由，也不会被当成可用后端；
- 本模块不读取客户端私有界面、不保存凭据、不调用未公开接口。
"""
from __future__ import annotations

import json
from pathlib import Path

from ..errors import BackendUnavailable
from .base import STATUS_DECLARED, STATUS_NATIVE, Backend, tool_capability

NATIVE_TOOL_ALIASES = {"computeruse", "computer_use", "computer", "desktop_control"}


class ClientNativeBackend(Backend):
    name = "client_native"
    environment = "host"
    focus_policy = "foreground_required"

    def __init__(self, policy, context: dict | None = None):
        self.policy = policy
        self.context = context or {}
        self.registry_path = self.context.get("client_registry")
        self.entry = self._load_entry()

    def _load_entry(self) -> dict | None:
        if not self.registry_path:
            return None
        path = Path(self.registry_path)
        if not path.is_file():
            return None
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return None
        clients = document.get("clients") or document
        for item in (clients.values() if isinstance(clients, dict) else clients):
            if isinstance(item, dict) and item.get("verified") is True:
                return item
        return None

    def available(self) -> bool:
        return self.entry is not None

    def capabilities(self) -> dict:
        verified = bool(self.entry and self.entry.get("verified") is True)
        status = STATUS_NATIVE if verified else STATUS_DECLARED
        evidence = str((self.entry or {}).get("evidence") or "无核实证据")
        note = ("已核实客户端工具面" if verified
                else "未提供可观察证据，按任务书要求不得视为已验证")
        tools = {tool: tool_capability(status=status, mode="client_native",
                                       requires_foreground=True, evidence=evidence,
                                       note=note)
                 for tool in ("screenshot", "list_windows", "get_window", "click",
                              "double_click", "type_text", "press_key", "scroll",
                              "wait_for", "read_ui_tree")}
        return {"backend": self.name, "environment": self.environment,
                "focus_policy": self.focus_policy, "tools": tools}

    def verify_declaration(self, tools: list[str]) -> dict:
        verified = any(str(name).lower() in NATIVE_TOOL_ALIASES for name in tools)
        return {"verified": verified, "tools": tools,
                "reason": None if verified else "NO_COMPUTER_USE_TOOL_IN_SURFACE"}

    def require(self, tool: str) -> dict:
        if not self.available():
            raise BackendUnavailable("CLIENT_NOT_VERIFIED",
                                     "没有任何客户端通过 Computer Use 能力核实")
        return super().require(tool)
