# -*- coding: utf-8 -*-
"""What must survive an update, and proof that it did.

The shipped installer only writes program files.  This module records the
protected locations *before* an update and verifies they still exist afterwards,
so "更新后我的项目和记忆还在" is a check someone can run, not a promise.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import identity, paths

SCHEMA = "agenthub.ux.update/1"
MARKER = "install_marker.json"


def protected_paths() -> list[tuple[str, Path]]:
    data = paths.data_root()
    items = [
        ("projects", data / "projects"),
        ("console-state", paths.l05_data_root() / "l05"),
        ("memory", data / "memory"),
        ("permissions", data / "permissions"),
        ("runtime-data", data / "runtime"),
        ("config", paths.APP_ROOT / "config"),
        ("personal-registry", data / "personal_registry.json"),
    ]
    return items


def _size(path: Path, limit: int = 4000) -> dict:
    if not path.exists():
        return {"exists": False, "files": 0, "bytes": 0}
    if path.is_file():
        return {"exists": True, "files": 1, "bytes": path.stat().st_size}
    files = 0
    total = 0
    capped = False
    for item in path.rglob("*"):
        if not item.is_file():
            continue
        files += 1
        try:
            total += item.stat().st_size
        except OSError:
            pass
        if files >= limit:
            capped = True
            break
    return {"exists": True, "files": files, "bytes": total, "capped": capped}


def state() -> dict:
    items = []
    for name, path in protected_paths():
        info = _size(path)
        items.append({"name": name, "path": str(path), "label": paths.rel(path), **info})
    missing = [i for i in items if not i["exists"] and i["name"] in
               ("projects", "console-state", "config")]
    return {
        "schema": SCHEMA,
        "items": items,
        "must_survive": ["projects", "console-state", "config"],
        "missing": [i["name"] for i in missing],
        "note": ("升级只替换程序文件（app/ ui/ scripts/ personal/ 等）；"
                 "data/ 下的项目、控制台状态、记忆、权限、运行数据都不在覆盖范围。"
                 "不要为了“干净”而删除 data/ 或 config/。"),
        "rule": "更新前后都可以运行 agenthub.cmd update-check 对比。",
    }


def snapshot(label: str = "before") -> dict:
    doc = state()
    record = {"schema": SCHEMA, "label": label, "at": identity.now(),
              "version": identity.identity().get("version"),
              "items": doc["items"]}
    paths.ensure_state_dir()
    target = paths.state_dir() / ("update-%s.json" % label)
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    marker = paths.state_dir() / MARKER
    try:
        marker.write_text(json.dumps({"at": record["at"], "label": label,
                                      "protected": doc["must_survive"]},
                                     ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    except OSError:
        pass
    return {"ok": True, "path": str(target), "state": doc}


def compare(label: str = "before") -> dict:
    try:
        old = json.loads((paths.state_dir() / ("update-%s.json" % label)
                          ).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {"ok": False, "error": "没有 %s 快照；先运行 agenthub.cmd update-check --snapshot" % label}
    now = state()
    before = {i["name"]: i for i in old.get("items") or []}
    after = {i["name"]: i for i in now["items"]}
    changed = []
    for name, info in after.items():
        prev = before.get(name) or {}
        if prev.get("exists") and not info["exists"]:
            changed.append({"name": name, "change": "消失", "path": info["path"]})
        elif info["exists"] and prev.get("files") not in (None, None) and \
                info["files"] != prev.get("files"):
            changed.append({"name": name, "change": "文件数 %s → %s" % (
                prev.get("files"), info["files"]), "path": info["path"]})
    return {"ok": not changed, "changes": changed, "state": now,
            "message": "受保护数据完整" if not changed else "有受保护目录变化，请核对后再删任何文件"}
