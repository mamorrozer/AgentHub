"""Runtime data locations for the personal edition.

Set AGENTHUB_DATA_DIR to keep mutable projects, launch records and evidence
outside the source checkout. The default remains the historical local layout.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def data_root() -> Path:
    value = os.environ.get("AGENTHUB_DATA_DIR")
    return Path(value).expanduser().resolve() if value else Path(__file__).resolve().parents[1]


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
