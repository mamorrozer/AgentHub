# -*- coding: utf-8 -*-
"""``runtime_doctor.cmd`` 的 Python 入口（保持与 ``-m agenthub_runtime doctor`` 等价）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_runtime.cli import main  # noqa: E402

if __name__ == "__main__":
    argv = sys.argv[1:]
    if "--json" in argv:
        raise SystemExit(main(["doctor", "--json"] + [a for a in argv if a != "--json"]))
    raise SystemExit(main(["doctor", "--text"] + argv))
