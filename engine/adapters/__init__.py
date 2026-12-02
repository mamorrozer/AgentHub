"""Dispatcher v0.2 adapters.

No adapter in this build may launch a real model process. Capability status is
reported honestly; unimplemented surfaces return UNSUPPORTED / MANUAL_REQUIRED.
"""

from .base import AgentAdapter, RESULT_FIELDS, make_result, redact
from .doubao_cli import DoubaoAdapter
from .opencode_cli import OpenCodeAdapter
from .workbuddy_gui import WorkBuddyGuiAdapter

__all__ = [
    "AgentAdapter",
    "RESULT_FIELDS",
    "make_result",
    "redact",
    "DoubaoAdapter",
    "OpenCodeAdapter",
    "WorkBuddyGuiAdapter",
]
