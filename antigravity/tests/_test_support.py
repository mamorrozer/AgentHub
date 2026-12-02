# -*- coding: utf-8 -*-
"""Test path bootstrap for antigravity_native."""
from __future__ import annotations

import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
SRC = ROOT / "src"
for _p in (str(ROOT), str(TESTS_DIR), str(SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from antigravity_worker import bootstrap  # noqa: F401,E402
