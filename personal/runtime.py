"""Runtime data locations for the personal edition.

The data root is resolved by :mod:`agenthub_data_root`, the single authority.
A missing declaration is a refusal, not a historical default.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def data_root() -> Path:
    """Single authority (W06): no historical fallback, no implicit directory."""
    import sys as _sys
    _root = Path(__file__).resolve().parents[1]
    if str(_root) not in _sys.path:
        _sys.path.insert(0, str(_root))
    from agenthub_data_root import resolve
    return resolve("cli", app_root_override=_root)


def describe() -> dict:
    """Describe immutable app and mutable data roots for the shipped doctor."""
    app_root = Path(__file__).resolve().parents[1]
    return {
        "schema": "agenthub.runtime/1",
        "app_root": str(app_root),
        "data_root": str(data_root()),
        "frozen": bool(getattr(sys, "frozen", False)),
    }


def projects_root() -> Path:
    return data_root() / "projects"


def workers_root() -> Path:
    return data_root() / "workers"


def panel_root() -> Path:
    return data_root() / "panel" / "state"


def panel_state() -> Path:
    return panel_root()


def demo_root() -> Path:
    return projects_root()


def resolve(path) -> Path:
    p = Path(str(path)).expanduser()
    return p if p.is_absolute() else data_root() / p


def rel_to_data(path) -> str:
    p = Path(path).resolve()
    try:
        return p.relative_to(data_root()).as_posix()
    except ValueError:
        return str(p)
