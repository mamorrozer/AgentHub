# -*- coding: utf-8 -*-
"""Portable replacement for K09's development-tree bridge.

The original ``k09_efficiency/bridge.py`` located the production tree through
two hard-coded developer paths and a ``PYTHONPATH`` shim.  This version keeps
the same small surface (``ops``, ``session_cost``, ``status``, ``tools_dir``,
``agent_root``) but resolves everything from :mod:`l04_collab.paths`, and loads
modules **by file path** so nothing has to be pre-installed on ``PYTHONPATH``.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from l04_collab import paths


def agent_root() -> Path:
    return paths.root()


def tools_dir() -> Path:
    return paths.root() / "tools"


def _load(path: Path, module_name: str):
    if module_name in sys.modules:
        return sys.modules[module_name]
    if not path.is_file():
        raise FileNotFoundError("expected module missing: %s" % path)
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def ops(name: str):
    """Load one engineering-ops module by file path (no PYTHONPATH)."""
    return _load(tools_dir() / "engineering_ops" / ("%s.py" % name),
                 "agenthub_l04_ops_%s" % name)


def session_cost():
    return _load(paths.root() / "token_saver" / "session_cost.py",
                 "agenthub_l04_session_cost")


def status() -> dict:
    try:
        base = str(paths.root())
        return {"schema": "agenthub.l04.k09-bridge/1", "ok": True,
                "root": base,
                "source": "l04_collab.paths",
                "pythonpath_dependency": False}
    except Exception as exc:  # noqa: BLE001
        return {"schema": "agenthub.l04.k09-bridge/1", "ok": False,
                "error": "%s: %s" % (type(exc).__name__, exc)}
