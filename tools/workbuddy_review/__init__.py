# -*- coding: utf-8 -*-
"""D01 · WorkBuddy 最小可用接入复核（离线优先）。

This package does not add a new adapter or a new state machine.  It reviews
whether the existing TASK46 WorkBuddy headless path can be trusted, from
recorded evidence first and from a single approved real run second.
"""

from .gate import evaluate
from .parser import parse_stream
from .discovery import discover

__all__ = ["evaluate", "parse_stream", "discover"]
