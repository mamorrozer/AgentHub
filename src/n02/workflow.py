# -*- coding: utf-8 -*-
"""N02 -> N04 workflow entry.

This module is deliberately tiny: it forwards one already-approved N02 task to
the shared bridge adapter.  It does not approve, schedule, queue or budget
anything.  The Controller's existing state transitions and N04's existing
assignment ledger remain the only gates.
"""
from __future__ import annotations

from .config import Config
from .store import TaskStore


class WorkflowBridgeError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def execute_workflow(config: Config, store: TaskStore, task_id: str, *, epoch_token=None) -> dict:
    if not getattr(config, "workflow_enabled", False):
        raise WorkflowBridgeError("WORKFLOW_DISABLED",
                                  "workflow bridge is disabled in n02.json")
    try:
        from n041_bridge import adapter  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001
        raise WorkflowBridgeError("WORKFLOW_BRIDGE_UNAVAILABLE", str(exc))
    try:
        return adapter.run(config, store, task_id, epoch_token=epoch_token)
    except Exception as exc:  # noqa: BLE001
        code = getattr(exc, "code", None) or "WORKFLOW_BRIDGE_ERROR"
        message = getattr(exc, "message", None) or str(exc)
        raise WorkflowBridgeError(str(code), str(message))
