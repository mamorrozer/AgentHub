# -*- coding: utf-8 -*-
"""Read-only bridge to the AgentHub V1.3 personal mainline."""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any

os.environ.setdefault("AGY_CLI_DISABLE_AUTO_UPDATE", "true")


def get_mainline_root() -> Path:
    env = os.environ.get("AGENTHUB_MAINLINE_ROOT", "").strip()
    if env:
        return Path(env).resolve()
    return Path(__file__).resolve().parents[4]


def ensure_mainline_paths() -> Path:
    root = get_mainline_root()
    candidates = [
        root,
        root / "antigravity" / "src",
        root / "engine",
    ]
    for path in reversed(candidates):
        s = str(path)
        if path.is_dir() and s not in sys.path:
            sys.path.insert(0, s)
    return root


def import_core():
    ensure_mainline_paths()
    return importlib.import_module("personal.core")


def import_routing():
    ensure_mainline_paths()
    return importlib.import_module("personal.routing")


def import_templates():
    ensure_mainline_paths()
    return importlib.import_module("personal.templates")


def import_antigravity_broker_integration():
    ensure_mainline_paths()
    return importlib.import_module("antigravity_worker.broker_integration")


def import_antigravity_discovery():
    ensure_mainline_paths()
    return importlib.import_module("antigravity_worker.discovery")


def import_antigravity_routing():
    ensure_mainline_paths()
    return importlib.import_module("antigravity_worker.routing")


def import_broker_bridge():
    ensure_mainline_paths()
    return importlib.import_module("client_integration.broker_bridge")


def load_clients_and_policy() -> tuple[dict[str, Any], dict[str, Any]]:
    root = ensure_mainline_paths()
    clients = json.loads(
        (root / "adapters" / "client_integration" / "configs" / "clients.json").read_text(encoding="utf-8")
    )
    policy = json.loads(
        (root / "adapters" / "client_integration" / "configs" / "personal_local.json").read_text(encoding="utf-8")
    )
    return clients, policy
