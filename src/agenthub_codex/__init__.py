"""AgentHub K02 - deep Codex worker integration (lab package).

Modules are intentionally independent of the release tree except
:mod:`agenthub_codex.adapter`, which binds to the existing
``agenthub_workers`` lifecycle instead of re-implementing it.
"""

from __future__ import annotations

__version__ = "1.0.0"

__all__ = [
    "artifacts", "auth", "argv", "backend", "context", "recursion", "result",
    "runner", "sessions", "supervisor", "usage",
]


def __getattr__(name):
    if name in __all__:
        import importlib
        return importlib.import_module("agenthub_codex." + name)
    if name == "CodexDeepAdapter":
        from .adapter import CodexDeepAdapter
        return CodexDeepAdapter
    if name == "NativeSessionRunner":
        from .runner import NativeSessionRunner
        return NativeSessionRunner
    raise AttributeError(name)
