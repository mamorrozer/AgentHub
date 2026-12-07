# -*- coding: utf-8 -*-
"""AF04 onboarding layer for AgentHub v0.4.2.

Scope (see ONBOARDING_FLOW.md):
* one first-run card: install path, interpreter, data root, port, path class;
* a bounded installer: per-step timeout, progress, checkpoint resume, and a
  kill path that only ever terminates the child tree this installer created;
* diagnostics that name the *reason* a client or check failed, and a redacted,
  copyable bundle;
* status facts (version, build, data root, running instance) in one place;
* port-conflict attribution that distinguishes this root, an adjacent
  installation and a foreign application;
* a C-probe fallback that is verified under a non-ASCII path;
* two read-only integration hooks: AE03 collaboration entry, AF05 migration.

The layer never re-implements the installer or the console lifecycle: it calls
``src/agenthub_install`` and ``scripts/l05_ctl.py`` exactly as shipped.
"""
from __future__ import annotations

import json
import time

__version__ = "0.4.2-af04"

SCHEMA_PREFLIGHT = "agenthub.onboarding.preflight/1"
SCHEMA_STATUS = "agenthub.onboarding.status/1"
SCHEMA_DIAGNOSTIC = "agenthub.diagnostic/1"
SCHEMA_INSTALL_STEP = "agenthub.onboarding.install-step/1"
SCHEMA_PORT = "agenthub.onboarding.port/1"
SCHEMA_CPROBE = "agenthub.onboarding.cprobe/1"
SCHEMA_COLLAB = "agenthub.collab-entry/1"
SCHEMA_MIGRATION = "agenthub.migration/1"
SCHEMA_MIGRATION_REQUEST = "agenthub.migration-request/1"

STATE_DIRNAME = ".af04_state"
PORT_CONFIG_REL = "config/panel_port.json"


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def dump(doc) -> str:
    return json.dumps(doc, ensure_ascii=False, indent=2)
