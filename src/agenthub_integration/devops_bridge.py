# -*- coding: utf-8 -*-
"""Read-only bridge to the S09 snapshot produced inside the data root.

The panel never asks S09 to scan an arbitrary directory: the CLI writes
``<data root>/devops/snapshot.json`` and the console only reads that file.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import data_root


def snapshot_path() -> Path:
    return data_root.root() / "devops" / "snapshot.json"


def describe() -> dict:
    try:
        target = snapshot_path()
    except data_root.DataRootRefusal as exc:
        return {"state": "refused", "path": "", "error": exc.code}
    if not target.is_file():
        return {"state": "absent", "path": str(target).replace("\\", "/"), "error": ""}
    try:
        doc = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {"state": "invalid", "path": str(target).replace("\\", "/"),
                "error": "%s: %s" % (type(exc).__name__, exc)}
    return {"state": "ok", "path": str(target).replace("\\", "/"),
            "goal": (doc.get("goal") or {}).get("goal_id") if isinstance(doc, dict) else ""}


def get():
    info = describe()
    if info["state"] != "ok":
        return 404, {"ok": False, "data": info, "error": "S09 快照不可用",
                     "code": "DEVOPS_SNAPSHOT_" + info["state"].upper()}
    doc = json.loads(snapshot_path().read_text(encoding="utf-8-sig"))
    return 200, {"ok": True, "data": doc, "error": None, "code": ""}
