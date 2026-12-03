"""S08 入口薄壳：在 L02 里启动独立桌面工作台，不复制任何控制面。

用法（在程序根目录执行）：
  python -m l02_bridge.s08_entry --connect-simulated
  python -m l02_bridge.s08_entry --no-window --port 8798

真正的实现、Gateway/授权/停止链都在 S08 模块里；这里只转发参数。
默认根目录按集成布局推导（<program root>/modules/s08_desktop_workspace），
不写死任何实验机器路径。
"""
from __future__ import annotations

import os
import sys

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
PROGRAM_ROOT = os.path.dirname(os.path.dirname(PACKAGE_DIR))


def default_root() -> str:
    return os.path.join(PROGRAM_ROOT, "modules", "s08_desktop_workspace")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    root = os.environ.get("S08_ROOT") or default_root()
    if not os.path.isdir(root):
        print("S08 not deployed: %s (set S08_ROOT)" % root, file=sys.stderr)
        return 2
    if root not in sys.path:
        sys.path.insert(0, root)
    from agenthub_desktop_workspace.cli import main as s08_main
    return int(s08_main(["serve"] + argv) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
