# -*- coding: utf-8 -*-
"""L05 path layout.

The L05 panel never owns a second AgentHub core.  ``CORE_DIR`` points at the
single J05 release tree (the factual source); all mutable L05 state lives under
``L05_DATA_DIR`` (default ``<L05>/data``).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

L05_ROOT = Path(__file__).resolve().parents[3]
APP_DIR = L05_ROOT / "app"
UI_DIR = L05_ROOT / "ui"
FIXTURE_DIR = L05_ROOT / "config" / "fixtures" / "l05"
CONFIG_DIR = L05_ROOT / "config"

_DEFAULT_CORE = L05_ROOT


def _config() -> dict:
    path = CONFIG_DIR / "l05.json"
    try:
        body = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}


def core_dir() -> Path:
    env = os.environ.get("L05_CORE_DIR", "").strip().strip('"')
    value = env or str(_config().get("core_dir") or "")
    candidate = Path(value) if value else _DEFAULT_CORE
    if not candidate.is_absolute():
        candidate = L05_ROOT / candidate
    candidate = candidate.resolve()
    # Current releases keep the importable product core under src/personal.
    # Resolve that layout when the configured install root has no legacy
    # top-level personal package.
    if not (candidate / "personal" / "workbench.py").is_file():
        source_core = candidate / "src"
        if (source_core / "personal" / "workbench.py").is_file():
            return source_core
    return candidate


def data_dir() -> Path:
    """Mutable state root: delegated to the single authority.

    ``L05_DATA_DIR`` is an alias only.  If it disagrees with the declared
    root the authority refuses with ``DATA_ROOT_PATH_CONFLICT``.
    """
    import sys as _sys
    if str(L05_ROOT) not in _sys.path:
        _sys.path.insert(0, str(L05_ROOT))
    from agenthub_data_root import DataRootRefusal, resolve
    try:
        return resolve("panel", app_root_override=L05_ROOT)
    except DataRootRefusal as exc:
        raise RuntimeError("%s: %s" % (exc.code, exc.message))


def ensure_dirs() -> Path:
    root = data_dir()
    for sub in ("projects", "logs", "l05", "l05/approvals", "l05/backups",
                "l05/sessions", "l05/screenshots"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def state_dir() -> Path:
    return data_dir() / "l05"


def settings_path() -> Path:
    return state_dir() / "settings.json"


def audit_path() -> Path:
    return state_dir() / "access_audit.jsonl"


def approvals_path() -> Path:
    return state_dir() / "approvals.json"


def revocations_path() -> Path:
    return state_dir() / "revocations.json"


def sessions_path() -> Path:
    return state_dir() / "sessions.json"


def endpoints_path() -> Path:
    return CONFIG_DIR / "l05_endpoints.json"


def pricing_path() -> Path:
    return CONFIG_DIR / "l05_pricing.json"


def policy_path() -> Path:
    return CONFIG_DIR / "l05_policy.json"


def local_bridge_policy() -> Path:
    return L05_ROOT / "tools" / "local_bridge" / "config" / "projects.json"


def projects_root() -> Path:
    return data_dir() / "projects"
