# -*- coding: utf-8 -*-
"""Reuse the existing Panel + runtime manifest for client/model/version facts.

The panel document (``panel/n03_panel_config.json``) is already written to be
safe to persist and render: it carries client display names, declared
versions, roles and *capability state* — never credentials.  The task centre
does not re-scan clients; it reads that document and maps it onto tasks.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

SAFE_FIELDS = ("key", "display_name", "kind", "version", "family", "readiness",
               "capability_state", "capabilities", "roles", "execution_verified",
               "auth", "selected_entry")


def _read(path: Path | None):
    if not path:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def panel(panel_path: Path | None) -> dict:
    doc = _read(panel_path)
    if not isinstance(doc, dict):
        return {"state": "unavailable", "path": str(panel_path or ""),
                "clients": {}, "modes": {}, "summary": {}}
    clients = {}
    for item in doc.get("clients") or []:
        key = str(item.get("key") or "")
        if not key:
            continue
        clients[key] = {field: item.get(field) for field in SAFE_FIELDS}
    return {
        "state": "ok",
        "schema": doc.get("schema"),
        "generated_at": doc.get("generated_at"),
        "summary": doc.get("summary") or {},
        "policy": doc.get("policy") or {},
        "clients": clients,
        "modes": doc.get("modes") or {},
    }


def _manifest_doc(path: Path):
    """Read the authoritative product manifest.

    ``agenthub_runtime.version`` is the product version authority (VERSION.json
    at the app root); the raw JSON read is only a fallback for a tree that does
    not ship that module.  The returned source string tells the caller which
    path answered, so a report never presents a guess as the product version.
    """
    root = Path(path).parent
    try:
        from agenthub_runtime import version as runtime_version
        doc = runtime_version.load_manifest(root)
        if doc.get("manifest_present") and not doc.get("_error"):
            return doc, "agenthub_runtime.version.load_manifest"
    except Exception:  # noqa: BLE001 - older trees without the module
        pass
    raw = _read(path)
    if isinstance(raw, dict):
        return raw, "VERSION.json"
    return None, ""


def runtime_version(controller_tree: str, extra_candidates: list | None = None) -> dict:
    """Product/build identity from the VERSION.json the console ships."""
    candidates = []
    for value in (os.environ.get("AGENTHUB_ROOT"), controller_tree):
        if value:
            candidates.append(Path(value) / "VERSION.json")
    for value in extra_candidates or []:
        candidates.append(Path(value) / "VERSION.json")
    for path in candidates:
        doc, source = _manifest_doc(path)
        if not isinstance(doc, dict):
            continue
        return {
            "state": "ok",
            "version": doc.get("version"),
            "product_version": doc.get("version"),
            "baseline_id": doc.get("baseline_id"),
            "baseline_label": doc.get("baseline_label"),
            "build_id": doc.get("build_id"),
            "channel": doc.get("channel"),
            "built_at": doc.get("built_at"),
            "capabilities": sorted((doc.get("capabilities") or {}).keys())
            if isinstance(doc.get("capabilities"), dict) else [],
            "path": str(path),
            "source": source,
            "rule": "产品版本只从 VERSION.json 读取；baseline_id 是基线标识，不是产品版本",
        }
    return {"state": "unavailable", "detail": "没有找到 VERSION.json",
            "candidates": [str(p) for p in candidates]}


def client_label(panel_doc: dict, key: str) -> str:
    item = (panel_doc.get("clients") or {}).get(key) or {}
    return str(item.get("display_name") or key)


def client_facts(panel_doc: dict, key: str) -> dict:
    item = (panel_doc.get("clients") or {}).get(key) or {}
    return {
        "client": key,
        "display_name": item.get("display_name") or key,
        "kind": item.get("kind"),
        "version": item.get("version"),
        "capability_state": item.get("capability_state"),
        "roles": item.get("roles") or [],
        "execution_verified": bool(item.get("execution_verified")),
        "in_panel": bool(item),
    }
