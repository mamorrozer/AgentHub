# -*- coding: utf-8 -*-
"""Thin adapter over the existing AgentHub project registry.

The registry stays ``personal.workbench`` / ``agenthub.panel.projects/1``.
This module adds no second project list: it reads and updates the same JSON,
and safe exit only flips ``registered`` to ``false`` while preserving the
entry and every project file.
"""
from __future__ import annotations

from pathlib import Path

from .util import S03Error, now_iso, norm_key


def _workbench():
    try:
        from personal import workbench  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise S03Error("既有项目注册表不可用: %s" % exc, "REGISTRY_UNAVAILABLE") from exc
    return workbench


def registry_path() -> Path:
    return Path(_workbench().REGISTRY_PATH)


def entries() -> list[dict]:
    document = _workbench()._registry()
    return [item for item in document.get("projects", []) if isinstance(item, dict)]


def rel(project: Path) -> str:
    return _workbench().rel(Path(project).resolve())


def find_entry(project) -> dict | None:
    path = Path(project).expanduser().resolve()
    key = rel(path)
    keys = {norm_key(key), norm_key(path), norm_key(str(path))}
    for entry in entries():
        value = str(entry.get("path") or "")
        if not value:
            continue
        candidate = Path(value)
        if not candidate.is_absolute():
            try:
                from personal import runtime as _runtime  # type: ignore
                candidate = Path(_runtime.resolve(value)).resolve()
            except Exception:  # noqa: BLE001
                candidate = (Path(_workbench().WORKSPACE) / value).resolve()
        if norm_key(candidate) in keys or norm_key(value) in keys:
            return entry
    return None


def is_registered(project) -> bool:
    entry = find_entry(project)
    return bool(entry and entry.get("registered", True) is not False)


def register(project, display_name: str, goal: str = "",
             template_id: str | None = None, project_id: str | None = None) -> dict:
    workbench = _workbench()
    try:
        return workbench.register_project(Path(project).resolve(), display_name,
                                          goal, template_id, project_id=project_id)
    except Exception as exc:  # noqa: BLE001
        raise S03Error("注册项目失败: %s" % exc, "REGISTRY_WRITE_FAILED") from exc


def unregister(project, *, reason: str = "s03_safe_exit") -> dict:
    """Flip ``registered`` to false; keep the entry and all files."""
    workbench = _workbench()
    path = Path(project).expanduser().resolve()
    key = rel(path)
    document = workbench._registry()
    changed = False
    matched = None
    for entry in document.get("projects", []):
        if not isinstance(entry, dict):
            continue
        if str(entry.get("path") or "") == key:
            entry["registered"] = False
            entry["unregistered_at"] = now_iso()
            entry["unregister_reason"] = reason
            changed = True
            matched = entry
            break
    if not changed:
        for entry in document.get("projects", []):
            if not isinstance(entry, dict):
                continue
            value = str(entry.get("path") or "")
            candidate = Path(value)
            if not candidate.is_absolute():
                try:
                    from personal import runtime as _runtime  # type: ignore
                    candidate = Path(_runtime.resolve(value)).resolve()
                except Exception:  # noqa: BLE001
                    continue
            if norm_key(candidate) == norm_key(path):
                entry["registered"] = False
                entry["unregistered_at"] = now_iso()
                entry["unregister_reason"] = reason
                changed = True
                matched = entry
                break
    if changed:
        workbench._save_registry(document)
    return {"registry_path": str(registry_path()), "key": key,
            "changed": changed, "entry": matched,
            "note": "仅解除登记；没有删除项目目录、项目文件或 .agenthub_personal"}


def count_registered() -> dict:
    items = entries()
    active = sum(1 for item in items if item.get("registered", True) is not False)
    return {"total": len(items), "registered": active,
            "unregistered": len(items) - active, "path": str(registry_path())}
