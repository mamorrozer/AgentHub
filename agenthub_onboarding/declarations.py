# -*- coding: utf-8 -*-
"""Capability declarations written after a successful wizard run.

AF04's onboarding card reads two *files*, not assumptions:

* ``config/collab_entry.json`` (schema ``agenthub.collab-entry/1``) tells the
  wizard where the AE03 collaboration view lives;
* ``config/migration.json`` (schema ``agenthub.migration/1``) tells it whether
  AF05 can move a data root.

Before v0.4.2 nothing in the product tree wrote them, so a fully merged tree
still advertised ``NOT_MERGED``.  This module only declares a capability when
the module is actually importable from the program root, and it never
overwrites a declaration a user already edited.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from . import SCHEMA_COLLAB, SCHEMA_MIGRATION, __version__

COLLAB_ROUTES = [
    "/api/collab/overview", "/api/collab/state", "/api/collab/detail",
]
MIGRATION_ENTRY = "tools/af05_migration (python -m ahmig)"


def _importable(root: Path, name: str) -> bool:
    entry = str(root)
    added = False
    if entry not in sys.path:
        sys.path.insert(0, entry)
        added = True
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False
    finally:
        if added:
            try:
                sys.path.remove(entry)
            except ValueError:
                pass


def _write_once(path: Path, payload: dict) -> dict:
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            existing = None
        return {"path": str(path), "written": False,
                "reason": "EXISTS" if existing else "EXISTS_UNREADABLE"}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")
    return {"path": str(path), "written": True, "schema": payload.get("schema")}


def ensure(root, data_root=None, port: int | None = None) -> dict:
    root = Path(root)
    target = Path(data_root) if data_root else root
    out: dict = {"collab": None, "migration": None}

    if _importable(root, "agenthub_collab_ui"):
        url = "http://127.0.0.1:%d/api/collab/overview" % int(port or 8765)
        out["collab"] = _write_once(target / "config" / "collab_entry.json", {
            "schema": SCHEMA_COLLAB, "provider": "AE03",
            "version": __version__, "enabled": True,
            "entry_point": "panel", "entry_url": url,
            "routes": COLLAB_ROUTES,
            "note": "只读协作视图；所有写入仍由 panel/N02 的既有确认链承担。",
        })

    if _importable(root / "tools" / "af05_migration", "ahmig"):
        out["migration"] = _write_once(target / "config" / "migration.json", {
            "schema": SCHEMA_MIGRATION, "provider": "AF05",
            "version": __version__, "supported": True,
            "strategy": "snapshot+journal+byte-verify",
            "entry": MIGRATION_ENTRY,
            "note": "迁移只读真实账本，先快照后可回滚；不迁移真实用户数据除非显式执行。",
        })
    return out
