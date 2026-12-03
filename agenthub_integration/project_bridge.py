# -*- coding: utf-8 -*-
"""Project registry projection: S03 (owner) -> S02 view / N02 execution.

There is one project authority (S03 catalog).  S02 and N02 do not keep a
competing registry; this module *projects* S03's active projects into their
read models, and writes the minimal ``project.json`` marker only inside the
S03-managed copy (never into the user's source folder).
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from . import data_root


def n02_id(project_id: str) -> str:
    """N02 protocol wants lowercase dash words; S03 ids use underscores."""
    return "s03-" + str(project_id).replace("_", "-").lower()


def from_n02_id(value: str) -> str:
    text = str(value)
    if text.startswith("s03-"):
        return text[4:].replace("-", "_")
    return text


def view_root(project_id: str) -> Path:
    """N02 only accepts content under a fixed ``files/`` directory.

    S03 keeps the real copy in its own layout, so the integration layer
    materialises a read model (copied inputs) under the data root instead of
    rewriting the S03-managed tree.
    """
    return data_root.root() / "projects" / "_n02_views" / n02_id(project_id)


def _sync_view(row: dict) -> str:
    src = Path(row["path"])
    dst = view_root(row["project_id"])
    files = dst / "files"
    if files.exists():
        shutil.rmtree(files)
    files.mkdir(parents=True, exist_ok=True)
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if not path.is_file() or rel.as_posix() == "project.json" \
                or rel.parts[0] == ".agenthub":
            continue
        target = files / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    marker = {
        "schema": "agenthub.n02.project/1",
        "project_id": n02_id(row["project_id"]),
        "name": row["display_name"],
        "content_root": "files",
        "goal": "v0.4.0 acceptance",
        "note": "projected read model from S03 catalog",
        "s03_project_id": row["project_id"],
        "workflow": {
            "enabled": True,
            "synthetic": True,
            "fake_workers_only": True,
            "allow_local_execution": True,
            "templates": [],
        },
    }
    (dst / "project.json").write_text(
        json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
    return (Path("projects") / "_n02_views" / n02_id(row["project_id"])).as_posix()


def catalog_path() -> Path:
    return data_root.root() / "s03" / "catalog.json"


def load_catalog() -> list:
    try:
        doc = json.loads(catalog_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    rows = []
    raw = doc.get("projects") or []
    if isinstance(raw, dict):
        raw = list(raw.values())
    for item in raw:
        if not isinstance(item, dict):
            continue
        if str(item.get("status") or "active").lower() not in ("active", "registered"):
            continue
        target = ((item.get("target") or {}).get("path") or "").strip()
        if not target:
            continue
        rows.append({
            "project_id": item.get("project_id"),
            "n02_id": n02_id(item.get("project_id") or ""),
            "display_name": item.get("display_name") or item.get("project_id"),
            "path": str(Path(target)),
            "goal": item.get("goal") or "",
            "stack": (item.get("stack") or {}).get("primary") or "",
            "source": "s03-catalog",
        })
    return rows


def augment_configured(projects_map: dict) -> list:
    """Add S03 projects to a read-model map (N02-shaped view under the data root)."""
    added = []
    for row in load_catalog():
        pid = row["n02_id"]
        if not pid:
            continue
        if pid not in projects_map:
            added.append(pid)
        _sync_view(row)
        projects_map[pid] = view_root(row["project_id"])
    return added


def marker_for(project_id: str) -> dict:
    wanted = from_n02_id(project_id)
    for row in load_catalog():
        if row["project_id"] in (project_id, wanted):
            return {
                "schema": "agenthub.n02.project/1",
                "project_id": n02_id(row["project_id"]),
                "s03_project_id": row["project_id"],
                "name": row["display_name"],
                "content_root": "files",
                "goal": row["goal"],
                "created_at": "",
                "note": "projected from S03 catalog (read-only view)",
            }
    return {}


def find_project(project_id: str) -> dict:
    wanted = from_n02_id(project_id)
    for row in load_catalog():
        if row["project_id"] in (project_id, wanted):
            return row
    return {}


def ensure_marker(project_id: str) -> dict:
    """Create ``project.json`` in the S03-managed copy if it is missing."""
    row = find_project(project_id)
    if not row:
        return {"ok": False, "code": "S03_PROJECT_UNKNOWN"}
    root = Path(row["path"])
    if not data_root.is_inside(data_root.root(), root):
        return {"ok": False, "code": "S03_TARGET_OUTSIDE_DATA_ROOT"}
    marker = root / "project.json"
    if marker.is_file():
        return {"ok": True, "state": "kept", "path": str(marker)}
    doc = marker_for(project_id)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return {"ok": True, "state": "created", "path": str(marker)}


def sync_n02() -> dict:
    """Project active S03 projects into the single N02 config (no duplication)."""
    n02_config = data_root.root() / "config" / "n02.json"
    if not n02_config.is_file():
        return {"ok": False, "code": "N02_CONFIG_MISSING"}
    doc = json.loads(n02_config.read_text(encoding="utf-8-sig"))
    projects = doc.setdefault("projects", {})
    added, kept = [], []
    root = data_root.root()
    for row in load_catalog():
        pid = row["n02_id"]
        if not pid:
            continue
        _sync_view(row)
        rel = os.path.relpath(view_root(row["project_id"]), str(root)).replace("\\", "/")
        if rel.startswith(".."):
            continue
        if pid in projects:
            kept.append(pid)
        else:
            added.append(pid)
        projects[pid] = {"root": rel}
    if added or kept:
        n02_config.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")
    return {"ok": True, "added": added, "kept": kept,
            "config": str(n02_config), "project_count": len(projects)}
