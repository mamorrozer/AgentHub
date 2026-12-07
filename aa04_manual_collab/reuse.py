# -*- coding: utf-8 -*-
"""Read-only reuse of the existing AgentHub modules.

Nothing in this file writes to the release tree or to the lab assets.  It only
puts the existing packages on ``sys.path`` and reports the exact files (and
hashes) that were imported, so a report can prove which code was reused.
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

from . import util

PROJECT_ROOT = Path(os.environ.get("AGENTHUB_PROJECT_ROOT") or Path.cwd())
WORKSPACE_ROOT = Path(__file__).resolve().parents[1]

RELEASE_DEFAULT = PROJECT_ROOT / "release" / "AgentHub_v0.4.0-preview-final" / "AgentHub_v0.4.0-preview"
LAB_ROOT = PROJECT_ROOT / "lab" / "v050_preparation"
W12_ROOT = LAB_ROOT / "W12_collaboration_policy"
W13_ROOT = LAB_ROOT / "W13_task_identity"


def release_root(explicit=None) -> Path:
    value = explicit or os.environ.get("AA04_RELEASE_ROOT") or str(RELEASE_DEFAULT)
    return Path(value).resolve()


def bootstrap(explicit_release=None) -> dict:
    """Import the reused modules; return handles plus provenance."""
    root = release_root(explicit_release)
    added = []
    for path in (root, W12_ROOT, W13_ROOT):
        text = str(path)
        if path.is_dir() and text not in sys.path:
            sys.path.insert(0, text)
            added.append(text)

    handles = {"release_root": str(root), "sys_path_added": added,
               "degraded": [], "sources": {}}

    def _imp(name, label):
        try:
            module = importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001 - reuse is optional, record it
            handles[label] = None
            handles["degraded"].append({"module": name, "error":
                                        "%s: %s" % (type(exc).__name__, exc)})
            return None
        handles[label] = module
        source = getattr(module, "__file__", "") or ""
        if source and Path(source).is_file():
            handles["sources"][label] = {
                "module": name, "file": str(Path(source).resolve()),
                "sha256": util.sha256_file(source),
            }
        return module

    _imp("n04_workflows.hashing", "hashing")
    _imp("n04_workflows.ownership", "ownership")
    _imp("n04_workflows.verification", "verification")
    _imp("n04_workflows.policy", "n04_policy")
    _imp("agenthub_collab.conflicts", "w12_conflicts")
    _imp("agenthub_task_identity.ids", "w13_ids")

    handles["ok"] = not handles["degraded"]
    handles["note"] = ("reused read-only; AA04 never writes to these trees"
                       if handles["ok"] else
                       "reuse degraded; checks that depend on a missing module "
                       "are reported as SKIPPED, never as PASS")
    return handles


class Reuse:
    """Small façade so callers do not care whether a module was importable."""

    def __init__(self, explicit_release=None):
        self.map = bootstrap(explicit_release)

    def __getattr__(self, item):
        if item in self.map:
            return self.map[item]
        raise AttributeError(item)

    def require(self, label: str):
        module = self.map.get(label)
        if module is None:
            raise RuntimeError("reused module unavailable: %s (degraded=%s)"
                               % (label, self.map.get("degraded")))
        return module

    def provenance(self) -> dict:
        return {"release_root": self.map["release_root"],
                "sources": self.map["sources"],
                "degraded": self.map["degraded"],
                "ok": self.map["ok"]}
