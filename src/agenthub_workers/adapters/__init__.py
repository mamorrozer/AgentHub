"""Adapter registry.  Codex and WorkBuddy are project-gated real adapters."""

from __future__ import annotations

import sys
from pathlib import Path

from .codex import CodexExecAdapter
from .doubao import DoubaoWorkerAdapter
from .manual import CodexDisabledAdapter, WorkBuddyManualAdapter
from .opencode import OpenCodeWorkerAdapter
from .workbuddy import WorkBuddyAcpAdapter
from .workbuddy_headless import WorkBuddyHeadlessAdapter
from .workbuddy_http import WorkBuddyHttpModelAdapter


def _deepseek_adapter(client_id, config, broker, state_root):
    """Lazily import the K01 DeepSeek adapter; no hard-coded local path."""
    from k01.adapter import DeepSeekWorkerAdapter
    return DeepSeekWorkerAdapter(config, broker, state_root, client_id=client_id)


def _codex_deep_adapter(client_id, config, broker, state_root):
    """Lazily import the K02 Codex adapter; startup does not require it."""
    from agenthub_codex.adapter import CodexDeepAdapter
    return CodexDeepAdapter(config, broker, state_root)


ADAPTERS = {
    "opencode-cli": OpenCodeWorkerAdapter,
    "doubao-cli": DoubaoWorkerAdapter,
    "workbuddy-acp": WorkBuddyAcpAdapter,
    "workbuddy-manual": WorkBuddyManualAdapter,
    "workbuddy-headless": WorkBuddyHeadlessAdapter,
    "workbuddy-http": WorkBuddyHttpModelAdapter,
    "workbuddy-cn-http": WorkBuddyHttpModelAdapter,
    "codex": CodexExecAdapter,
    "deepseek": _deepseek_adapter,
    "deepseek-cli": _deepseek_adapter,
    "codex-deep": _codex_deep_adapter,
    "codex-cli": CodexExecAdapter,
    "codex-disabled": CodexDisabledAdapter,
}

# Explicit priority/order from TASK 28, extended by TASK39 (agy) and TASK46
# (Codex exec, WorkBuddy headless).  Codex stays first only while the project
# configuration marks it enabled and its subscription available.
PRIORITY = (
    "antigravity-cli",
    "codex",
    "workbuddy-headless",
    "doubao-cli",
    "opencode-cli",
    "workbuddy-acp",
    "workbuddy-manual",
    "codex-disabled",
)


def _antigravity_adapter(client_id, config, broker, state_root):
    """Lazily import the native Antigravity adapter (keeps doubao path untouched)."""
    root = Path(__file__).resolve().parents[3]
    src = root / "antigravity" / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from antigravity_worker.adapter import (  # noqa: WPS433
        AntigravityCliWorkerAdapter,
        AntigravityLocalSessionAdapter,
    )
    if config.get("adapter_kind") == "antigravity-local":
        return AntigravityLocalSessionAdapter(config, broker, state_root, client_id=client_id)
    return AntigravityCliWorkerAdapter(config, broker, state_root, client_id=client_id)


def create_adapter(client_id, config, broker, state_root):
    if client_id.startswith("antigravity-"):
        return _antigravity_adapter(client_id, config, broker, state_root)
    if client_id in {"deepseek", "deepseek-cli"}:
        return _deepseek_adapter(client_id, config, broker, state_root)
    if client_id == "codex-deep":
        return _codex_deep_adapter(client_id, config, broker, state_root)
    try:
        cls = ADAPTERS[client_id]
    except KeyError as exc:
        raise KeyError("unknown client_id: %s" % client_id) from exc
    return cls(config, broker, state_root)


__all__ = ["ADAPTERS", "PRIORITY", "create_adapter"]

