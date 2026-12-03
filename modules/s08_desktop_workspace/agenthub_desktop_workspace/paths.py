"""路径解析与导入引导。

v0.4.0 集成布局：S08 位于 <program root>/modules/s08_desktop_workspace，
L02 位于同一个程序根的 workspace/ 下。所有默认值都由程序根推导，
不写死任何实验机器路径。

L02 根目录优先级：
1. 环境变量 S08_L02_ROOT
2. config/desktop_workspace.json 的 l02_root
3. <program root>/workspace
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
S08_ROOT = os.path.dirname(PACKAGE_DIR)
PROGRAM_ROOT = os.path.dirname(os.path.dirname(S08_ROOT))
UI_DIR = os.path.join(PACKAGE_DIR, "ui")
CONFIG_PATH = os.path.join(S08_ROOT, "config", "desktop_workspace.json")
RUNTIME_DIR = os.path.join(S08_ROOT, "runtime")
EVIDENCE_DIR = os.path.join(S08_ROOT, "evidence")

DEFAULT_L02_ROOT = os.path.join(PROGRAM_ROOT, "workspace")
DEFAULT_K04_ROOT = ""
DEFAULT_K05_ROOT = ""


def load_config(path: str | None = None) -> dict[str, Any]:
    with open(path or CONFIG_PATH, "r", encoding="utf-8") as handle:
        document = json.load(handle)
    if document.get("schema") != "s08.desktop-workspace/1":
        raise ValueError("unexpected config schema: %r" % document.get("schema"))
    return document


def _resolve(value: str | None, default: str, env: str) -> str:
    if os.environ.get(env):
        return os.environ[env]
    if value and os.path.isabs(value):
        return value
    if value:
        candidate = os.path.join(S08_ROOT, value)
        if os.path.isdir(candidate):
            return candidate
    return default


def roots(config: dict | None = None) -> dict[str, str]:
    config = config or load_config()
    return {
        "s08": S08_ROOT,
        "l02": _resolve(config.get("l02_root"), DEFAULT_L02_ROOT, "S08_L02_ROOT"),
        "k04": _resolve(config.get("k04_root"), DEFAULT_K04_ROOT, "S08_K04_ROOT"),
        "k05": _resolve(config.get("k05_root"), DEFAULT_K05_ROOT, "S08_K05_ROOT"),
    }


def ensure_import_paths(config: dict | None = None) -> dict[str, str]:
    """把 L02/K04/K05 加进 sys.path。只读追加，不重排已有路径。"""
    table = roots(config)
    added = {}
    for key in ("l02", "k04", "k05"):
        path = table[key]
        added[key] = bool(path and os.path.isdir(path))
        if added[key] and path not in sys.path:
            sys.path.append(path)
    if S08_ROOT not in sys.path:
        sys.path.insert(0, S08_ROOT)
    return added


def _state_root() -> str:
    """Mutable S08 state lives under the external data root when one is bound."""
    value = os.environ.get("AGENTHUB_DATA_DIR") or os.environ.get("AGENTHUB_TEST_DATA_ROOT")
    if value:
        return os.path.join(os.path.abspath(value), "s08")
    return S08_ROOT


def runtime_path(config: dict) -> str:
    rel = (config.get("gateway") or {}).get("runtime_dir") or "runtime/gateway"
    path = rel if os.path.isabs(rel) else os.path.join(_state_root(), rel)
    os.makedirs(path, exist_ok=True)
    return path


def enable_child_shim() -> str:
    """把 support/ 放到子进程 PYTHONPATH 最前（sitecustomize 绕开坏 WMI）。

    只影响 S08 启动的 Python 子进程；不写全局环境变量、不碰系统配置。
    """
    support = os.path.join(S08_ROOT, "support")
    parts = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    if support not in parts:
        os.environ["PYTHONPATH"] = os.pathsep.join([support] + parts)
    return support


def edge_profile_dir(config: dict) -> str:
    rel = (config.get("panel") or {}).get("edge_profile") or "runtime/edge-s08-profile"
    path = rel if os.path.isabs(rel) else os.path.join(_state_root(), rel)
    os.makedirs(path, exist_ok=True)
    return path
