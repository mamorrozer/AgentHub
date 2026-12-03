"""后端注册表。"""
from __future__ import annotations

from .base import Backend, CapabilityMatrix
from .fixture import FixtureBackend, SyntheticBackend
from .guest import GuestAgentBackend
from .client_native import ClientNativeBackend
from .win32 import Win32Backend


def build_backends(policy, *, backend_name: str = "auto", context: dict | None = None):
    """按策略与运行上下文构造后端列表；auto 时按优先级返回。"""
    context = context or {}
    fixtures = FixtureBackend(policy, context=context)
    synthetic = SyntheticBackend(policy)
    win32 = Win32Backend(policy, context=context)
    guest = GuestAgentBackend(policy, context=context)
    client = ClientNativeBackend(policy, context=context)
    backends = [synthetic, fixtures, win32, guest, client]
    if backend_name != "auto":
        matched = [b for b in backends if b.name == backend_name]
        if not matched:
            from ..errors import BackendUnavailable
            raise BackendUnavailable("UNKNOWN_BACKEND", "未注册后端 %r" % backend_name)
        return matched
    return backends


__all__ = ["Backend", "CapabilityMatrix", "build_backends",
           "Win32Backend", "SyntheticBackend", "FixtureBackend",
           "GuestAgentBackend", "ClientNativeBackend"]
