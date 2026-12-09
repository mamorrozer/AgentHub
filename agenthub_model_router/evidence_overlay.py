"""Read-only overlay for owner-recorded provider verification evidence.

Bundled ``config/model_resources.json`` stays strictly untouched and conservative
(``UNVERIFIED`` / ``NOT_RUN``).  When an owner runs a bounded verification via
``provider_cli verify-run``, the resulting summary can be stored in
``<data_root>/config/provider_evidence.json`` and surfaced read-only without
mutating the program root.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

OVERLAY_SCHEMA = "agenthub.provider-evidence-overlay/1"


def _resolve_data_root(data_root: Path | str | None = None) -> Path | None:
    if data_root is not None:
        return Path(data_root).resolve()
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        import agenthub_data_root
        return agenthub_data_root.resolve("model_router_overlay")
    except Exception:
        return None


def overlay_path(data_root: Path | str | None = None) -> Path | None:
    resolved = _resolve_data_root(data_root)
    if resolved is None:
        return None
    return resolved / "config" / "provider_evidence.json"


def load_evidence_overlay(data_root: Path | str | None = None) -> dict[str, Any]:
    path = overlay_path(data_root)
    if path is None or not path.is_file():
        return {"schema": OVERLAY_SCHEMA, "records": {}}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {"schema": OVERLAY_SCHEMA, "records": {}}
    if not isinstance(doc, dict) or doc.get("schema") != OVERLAY_SCHEMA:
        return {"schema": OVERLAY_SCHEMA, "records": {}}
    records = doc.get("records")
    return {
        "schema": OVERLAY_SCHEMA,
        "updated_at": doc.get("updated_at"),
        "records": dict(records) if isinstance(records, dict) else {},
        "path": str(path),
    }


def merge_overlay_into_catalog(services: list[dict[str, Any]],
                               overlay: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return a new list of service dicts enriched only with verified overlay data."""
    if overlay is None:
        overlay = load_evidence_overlay()
    records = (overlay or {}).get("records") or {}
    if not records:
        return [dict(item) for item in services]
    merged: list[dict[str, Any]] = []
    for svc in services:
        copy = dict(svc)
        key = f"{svc.get('channel_id')}:{svc.get('model_id')}"
        rec = records.get(key) or records.get(str(svc.get("model_id") or ""))
        if isinstance(rec, dict) and rec.get("execution_verified") is True:
            copy["execution"] = {
                "verified": True,
                "auto_executable": bool(rec.get("auto_executable", False)),
                "scope": str(rec.get("scope") or "OWNER_BOUNDED_VERIFICATION"),
                "evidence": list(rec.get("evidence") or []),
            }
            if rec.get("availability"):
                copy["availability"] = str(rec["availability"])
            if rec.get("auth_state"):
                copy["auth"] = {"state": str(rec["auth_state"])}
        merged.append(copy)
    return merged


__all__ = [
    "OVERLAY_SCHEMA",
    "load_evidence_overlay",
    "merge_overlay_into_catalog",
    "overlay_path",
]
