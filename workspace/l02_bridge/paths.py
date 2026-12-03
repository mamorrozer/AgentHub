"""路径与依赖注入。

K04 / K05 以“源码目录 + import”方式复用，不复制、不改写。
可用环境变量覆盖根目录，便于把同一原型搬到别的机器。
"""
from __future__ import annotations

import os
import sys

L02_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The release bundles K04/K05 beside L02 under <root>/workspace.  Env vars
# remain as an explicit override for development, never as a shipped path.
K04_ROOT = os.path.abspath(os.environ.get(
    "L02_K04_ROOT", os.path.join(L02_ROOT, "agenthub_ws")))
K05_ROOT = os.path.abspath(os.environ.get(
    "L02_K05_ROOT", os.path.join(L02_ROOT, "agenthub_cu")))

CONFIG_DIR = os.path.join(L02_ROOT, "config")
PANEL_DIR = os.path.join(L02_ROOT, "panel")
EVIDENCE_DIR = os.path.join(L02_ROOT, "evidence")
RUNTIME_DIR = os.path.join(L02_ROOT, "runtime")

DEFAULT_CONFIG = os.path.join(CONFIG_DIR, "l02.json")
DEFAULT_CU_POLICY = os.path.join(CONFIG_DIR, "cu_policy.json")
DEFAULT_REGISTRY = os.path.join(CONFIG_DIR, "k04_registry.json")


def ensure_paths() -> None:
    for path in (K05_ROOT, K04_ROOT, L02_ROOT):
        if path and path not in sys.path:
            sys.path.insert(0, path)


def require_reuse_roots() -> dict:
    """确认两个被复用的工作区真实存在；缺失时直接失败，不做降级。"""
    missing = [p for p in (K04_ROOT, K05_ROOT) if not os.path.isdir(p)]
    if missing:
        raise RuntimeError("L02 reuse roots missing: %s" % ", ".join(missing))
    return {"k04": K04_ROOT, "k05": K05_ROOT, "l02": L02_ROOT}
