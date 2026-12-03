# -*- coding: utf-8 -*-
"""AgentHub v0.4.0 unified integration layer.

This package is the single join point between L05 and the eight S-modules:

* ``data_root``        fail-closed AGENTHUB_DATA_DIR / test-root policy;
* ``panel_modules``    one registry for every module API prefix and page;
* ``identity``         one product identity for v0.4.0-preview;
* ``devops_bridge``    read-only S09 snapshot for the panel.

No second scheduler, budget ledger or authorisation authority lives here.
"""
from __future__ import annotations

import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _version_doc() -> dict:
    try:
        return json.loads((_ROOT / "VERSION.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


_DOC = _version_doc()

# The packaged VERSION.json is the identity the whole product reads.  The
# literals are only a fallback for a source checkout without a manifest.
VERSION = str(_DOC.get("version") or "0.4.0-preview")
BUILD_ID = str(_DOC.get("build_id") or "v040-20261204-PREVIEW-R1")
CHANNEL = str(_DOC.get("channel") or "dev")
SCHEMA = "agenthub.integration/1"
