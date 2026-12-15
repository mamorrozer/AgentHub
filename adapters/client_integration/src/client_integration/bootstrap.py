# -*- coding: utf-8 -*-
"""Import bootstrap for the vendored TASK27 broker.

All modules in this package import :mod:`client_integration.bootstrap` first.
The distribution root is placed ahead of ``vendor`` so exactly one
``agenthub_workers`` package is ever imported (the root/TASK46 one); the old
vendored copy is kept under ``vendor/_legacy_*`` and is not on ``sys.path``.
No global configuration, system permission or credential is touched.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # <dist>/adapters/client_integration
PRODUCT_ROOT = ROOT.parents[1] if ROOT.parent.name == "adapters" else ROOT.parent
VENDOR = ROOT / "vendor"
SRC = ROOT / "src"

for _path in (str(PRODUCT_ROOT), str(PRODUCT_ROOT / "src"), str(VENDOR / "task27_src"), str(SRC), str(VENDOR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

__all__ = ["ROOT", "VENDOR", "SRC", "PRODUCT_ROOT"]
