# -*- coding: utf-8 -*-
"""Optional AI summary hook — disabled by default and never called implicitly.

The product requirement is explicit: deterministic summarisation first, with an
optional model-written summary behind a switch that is off unless the operator
turns it on.  This module only defines the seam; it does not import a client, a
key or a network stack, and it refuses to run while disabled.
"""
from __future__ import annotations

from . import config as C


class Disabled(RuntimeError):
    pass


def status() -> dict:
    return {
        "enabled": False,
        "default": "DISABLED",
        "reason": "S06 默认全部由确定性处理生成；模型摘要会引入不可复现的输出",
        "requires": ["explicit opt-in", "provider budget", "measured token receipt"],
        "schema": "agenthub.context.ai-summary/1",
    }


def generate(summary: dict, *, enabled: bool = False, caller=None) -> dict:
    """Return a model summary *only* when the caller explicitly enables it.

    ``caller`` is a callable supplied by the host; this package never creates
    one.  Without both switches the function refuses instead of silently
    returning a plausible-looking string.
    """
    if not enabled:
        raise Disabled("AI summary is disabled by default; deterministic summary is authoritative")
    if caller is None:
        raise Disabled("no caller supplied: this package does not own model credentials")
    text = caller(summary)
    return {
        "schema": "agenthub.context.ai-summary/1",
        "enabled": True,
        "text": str(text),
        "authoritative": False,
        "note": "模型摘要仅作阅读辅助，不作为事实来源；事实仍以 claims 为准",
        "tokens": C.TOKEN_UNKNOWN,
    }
