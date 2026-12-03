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

L05_ROOT = Path(__file__).resolve().parents[2]
APP_DIR = L05_ROOT / "app"
UI_DIR = L05_ROOT / "ui"
FIXTURE_DIR = L05_ROOT / "fixture"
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
    return candidate.resolve()


def data_dir() -> Path:
    env = os.environ.get("L05_DATA_DIR", "").strip().strip('"')
    root = Path(env) if env else (L05_ROOT / "data")
    return root.resolve()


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
