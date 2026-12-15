"""Backend 通用接口。"""
from __future__ import annotations

from typing import Any


class BackendUnsupported(Exception):
    """后端不支持该动作；必须如实上报，不能用假数据顶替。"""

    def __init__(self, action: str, reason: str):
        self.action = action
        self.reason = reason
        super().__init__(f"{action} unsupported: {reason}")


class Backend:
    kind = "base"

    def __init__(self, name: str, spec: dict, runtime_dir: str):
        self.name = name
        self.spec = spec
        self.runtime_dir = runtime_dir

    # -- info --------------------------------------------------------------
    def describe(self) -> dict:
        return {"name": self.name, "kind": self.kind, "spec": self.spec}

    def status(self) -> dict:
        raise NotImplementedError

    def hello(self) -> dict:
        raise NotImplementedError

    # -- lifecycle ---------------------------------------------------------
    def start_agent(self, approval: dict | None) -> dict:
        raise BackendUnsupported("guest_agent.start", f"{self.kind} backend has no agent lifecycle")

    def stop_agent(self, approval: dict | None) -> dict:
        raise BackendUnsupported("guest_agent.stop", f"{self.kind} backend has no agent lifecycle")

    # -- io ----------------------------------------------------------------
    def screenshot(self) -> tuple[bytes, dict]:
        raise BackendUnsupported("screenshot", f"{self.kind} backend cannot capture guest screen")

    def file_put(self, local_path: str, remote_name: str | None) -> dict:
        raise BackendUnsupported("file_exchange", f"{self.kind} backend has no file channel")

    def file_get(self, remote_name: str, local_path: str) -> dict:
        raise BackendUnsupported("file_exchange", f"{self.kind} backend has no file channel")

    # -- control -----------------------------------------------------------
    def pause(self, reason: str) -> dict:
        raise BackendUnsupported("pause", f"{self.kind} backend cannot pause")

    def resume(self) -> dict:
        raise BackendUnsupported("resume", f"{self.kind} backend cannot resume")

    def emergency_stop(self, reason: str, power_off: bool = False) -> dict:
        raise BackendUnsupported("emergency_stop", f"{self.kind} backend cannot stop")

    # -- vm lifecycle (only vmrun backend implements) -----------------------
    def vm_action(self, action: str, approval: dict | None) -> dict:
        raise BackendUnsupported(action, f"{self.kind} backend does not manage VM power")

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind}
