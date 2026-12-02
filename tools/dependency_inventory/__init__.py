# -*- coding: utf-8 -*-
"""F02 · dependency and redistributable-component inventory.

Deterministic, offline: scans source, the requirement lock, the interpreter
used to run the tool, and local client binaries.  Nothing is uploaded.
"""

from .inventory import build_inventory, render_markdown
from .scan import scan_source

__all__ = ["build_inventory", "render_markdown", "scan_source"]
