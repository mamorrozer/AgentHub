# -*- coding: utf-8 -*-
"""AF05 migration toolkit: v0.3.0 / v0.4.0-preview / v0.4.1-preview → v0.4.2.

Public surface:

    from ahmig import upgrade
    upgrade({"mode": "preflight", "data_root": "..."})
    upgrade({"mode": "apply", "data_root": "...", "app_root": "..."})
    upgrade({"mode": "rollback", "data_root": "..."})

Nothing is imported from the product at module import time; the product's
execution-history module is reached only through ``ae04_bridge`` at apply time.
"""
from __future__ import annotations

from .api import upgrade, report_documents
from .errors import CODES, Refusal
from .matrix import build as compatibility_matrix

__all__ = ["upgrade", "report_documents", "Refusal", "CODES", "compatibility_matrix"]
__version__ = "0.4.2.af05"
