"""PERSONAL_LOCAL launch integration.

This package is a personal-edition bridge only. It makes no production,
enterprise, sandbox or network-isolation claim. It imports the frozen TASK 28
worker contract modules from ``agenthub_workers`` without modifying them.
"""
from __future__ import annotations

import sys
from pathlib import Path

# The package lives in <workspace>/personal/workers; agenthub_workers is a
# sibling of personal/. Make imports work regardless of the caller's cwd.
_WORKSPACE = Path(__file__).resolve().parents[2]
if str(_WORKSPACE) not in sys.path:
    sys.path.insert(0, str(_WORKSPACE))

from .bridge import cancel_active, execute_step  # noqa: E402,F401

__all__ = ["execute_step", "cancel_active"]
