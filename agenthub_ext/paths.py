"""Path resolution for the external-workers package (dev tree + merged release)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
# dev layout: <dev>/src/agenthub_ext  -> <dev>
# merged layout: <release>/agenthub_ext -> <release>
DEV_ROOT = (PACKAGE_ROOT.parents[1] if PACKAGE_ROOT.parent.name == "src"
            else PACKAGE_ROOT.parent)

BASELINE_ENV = "AGENTHUB_BASELINE"
# The external-workers package is part of the same distribution, so its
# baseline is the distribution root.  Callers that need a different checkout
# must opt in explicitly through the environment variable.
DEFAULT_BASELINE = DEV_ROOT


def baseline_root() -> Path:
    value = os.environ.get(BASELINE_ENV)
    if value:
        return Path(value).resolve()
    return DEFAULT_BASELINE


def ensure_baseline_on_path() -> Path:
    root = baseline_root()
    entry = str(root)
    if entry not in sys.path:
        sys.path.append(entry)
    return root


def evidence_root() -> Path:
    value = os.environ.get("AGENTHUB_EXTERNAL_EVIDENCE")
    if value:
        return Path(value).resolve()
    return DEV_ROOT / "evidence"


def config_dir() -> Path:
    value = os.environ.get("AGENTHUB_EXTERNAL_CONFIG")
    if value:
        return Path(value).resolve()
    nested = DEV_ROOT / "config" / "external_workers"
    if nested.is_dir():
        return nested
    return DEV_ROOT / "config"


def state_root() -> Path:
    value = os.environ.get("AGENTHUB_EXTERNAL_STATE")
    if value:
        return Path(value).resolve()
    return DEV_ROOT / "state"
