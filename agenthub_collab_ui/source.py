# -*- coding: utf-8 -*-
"""Thin binding to the AC05 tool.  No check logic is re-implemented here.

``aa04_manual_collab`` ships inside this tree (``UI_PATCH/files/aa04_manual_collab``)
as an unmodified copy of the AC05 delivery; ``VENDORED_PROVENANCE.json`` records
every source file's sha256.  If the copy is missing the console degrades with an
explicit message instead of pretending a check passed.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import paths as paths_mod

VENDORED_VERSION = ""


def _import():
    from aa04_manual_collab import (adapter, baseline, checks, manifest, pack,
                                    prompt, results, reuse, snapshot, store,
                                    suggest, util)
    return {"adapter": adapter, "baseline": baseline, "checks": checks,
            "manifest": manifest, "pack": pack, "prompt": prompt,
            "results": results, "reuse": reuse, "snapshot": snapshot,
            "store": store, "suggest": suggest, "util": util}


MOD = None
ERROR = ""


def modules():
    """Import the vendored AC05 package once; return ``None`` if unavailable."""
    global MOD, ERROR, VENDORED_VERSION
    if MOD is not None:
        return MOD
    try:
        MOD = _import()
        import aa04_manual_collab as aa04
        VENDORED_VERSION = getattr(aa04, "__version__", "")
    except Exception as exc:  # noqa: BLE001 - a missing tool must be visible
        ERROR = "%s: %s" % (type(exc).__name__, exc)
        return None
    return MOD


def provenance() -> dict:
    mod = modules()
    if mod is None:
        return {"ok": False, "version": "", "error": ERROR}
    facade = mod["reuse"].Reuse(None)
    return {"ok": True, "version": VENDORED_VERSION,
            "reuse": facade.provenance(),
            "note": ("AC05 的检查器、打包器与导入器原样复用；本模块只做展示与编排"
                     if facade.provenance().get("ok") else
                     "复用部分降级：仅缺第二意见模块，相关项按 SKIPPED 呈现，不当作 PASS")}


# ---------------------------------------------------------------- projects
_CACHE: dict = {}
_PACK_CACHE: dict = {}


def _manifest_sig(path: Path) -> tuple:
    try:
        stat = path.stat()
    except OSError:
        return (0, 0)
    return (stat.st_mtime_ns, stat.st_size)


def load_project(path: Path) -> dict:
    """Load one manifest as a *project* (one AA04 batch)."""
    mod = modules()
    if mod is None:
        raise RuntimeError("AC05 工具不可用：%s" % ERROR)
    raw = paths_mod.read_json(path)
    sig = _manifest_sig(path)
    key = (str(path), sig)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    batch = mod["manifest"].load(path)
    project = {
        "path": Path(path),
        "raw": raw,
        "batch": batch,
        "project_id": batch["batch_id"],
        "name": raw.get("name") or batch["batch_id"],
        "purpose": raw.get("purpose") or "",
        "project_root": batch.get("project_root") or "",
        "manifest_sha256": batch["manifest_sha256"],
        "annotations": _annotations(raw),
    }
    _CACHE.clear()
    _CACHE[key] = project
    return project


def _annotations(raw: dict) -> dict:
    out = {}
    for task in raw.get("tasks") or []:
        tid = str(task.get("task_id") or "")
        if tid:
            out[tid] = list(task.get("annotations") or [])
    return out


def load_all() -> dict:
    base = paths_mod.root()
    if base is None:
        return {"configured": False, "projects": [], "error": "",
                "hint": paths_mod.HINT}
    if not base.is_dir():
        return {"configured": True, "projects": [], "error": "工作区不存在：%s" % base,
                "hint": paths_mod.HINT}
    projects, errors = [], []
    for path in paths_mod.list_manifests(base):
        try:
            projects.append(load_project(path))
        except Exception as exc:  # noqa: BLE001 - one bad manifest must not blank the page
            errors.append({"manifest": str(path),
                           "error": "%s: %s" % (type(exc).__name__, exc)})
    if not projects and not errors:
        errors.append({"manifest": "", "error": "工作区里没有任何批次清单（*.json）"})
    return {"configured": True, "root": str(base), "projects": projects,
            "errors": errors, "hint": ""}


def receipts_of(project: dict) -> list[dict]:
    mod = modules()
    return mod["store"].load_receipts(paths_mod.require_root(), project["project_id"])


def packs_of(project: dict, *, rebuild: bool = False) -> tuple[dict, dict]:
    """Build/load task packs in memory.  Returns ``(packs, errors)``."""
    mod = modules()
    root = paths_mod.require_root()
    batch = project["batch"]
    key = (str(project["path"]), project["manifest_sha256"])
    if not rebuild and key in _PACK_CACHE:
        return _PACK_CACHE[key]
    saved = mod["store"].load_packs(root, project["project_id"])
    facade = mod["reuse"].Reuse(None)
    packs, errors = {}, {}
    for task in batch["tasks"]:
        pack = saved.get(task["task_id"])
        if pack and pack.get("pack_digest") and pack.get("mode") == task["mode"] \
                and pack.get("manifest_sha256") == batch["manifest_sha256"]:
            packs[task["task_id"]] = pack
            continue
        try:
            packs[task["task_id"]] = mod["pack"].build(batch, task, facade)
        except Exception as exc:  # noqa: BLE001
            errors[task["task_id"]] = "%s: %s" % (type(exc).__name__, exc)
    _PACK_CACHE[key] = (packs, errors)
    return packs, errors


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_of(project: dict) -> dict:
    return project["raw"]


def save_manifest(project: dict, raw: dict) -> Path:
    path = paths_mod.write_json_atomic(project["path"], raw)
    _CACHE.clear()
    return path
