"""Data-root local provider configuration overlay (read/write inside data_root).

Keeps the program root strictly read-only: owner-verified executable paths,
SHA-256 pins, and auth_mode overrides live in
``<data_root>/config/providers.local.json`` rather than mutating shipped
program files.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from .storage import atomic_write_json, read_json, utc_now

PROVIDERS_LOCAL_SCHEMA = "agenthub.providers-local/1"


def _resolve_data_root(data_root: Path | str | None = None) -> Path | None:
    if data_root is not None:
        return Path(data_root).resolve()
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        import agenthub_data_root
        return agenthub_data_root.resolve("provider_config")
    except Exception:
        return None


def providers_local_path(data_root: Path | str | None = None) -> Path | None:
    resolved = _resolve_data_root(data_root)
    if resolved is None:
        return None
    return resolved / "config" / "providers.local.json"


def load_providers_local(data_root: Path | str | None = None) -> dict[str, Any]:
    path = providers_local_path(data_root)
    if path is None or not path.is_file():
        return {"schema": PROVIDERS_LOCAL_SCHEMA, "providers": {}}
    try:
        doc = read_json(path)
    except Exception:
        return {"schema": PROVIDERS_LOCAL_SCHEMA, "providers": {}}
    if not isinstance(doc, dict) or doc.get("schema") != PROVIDERS_LOCAL_SCHEMA:
        return {"schema": PROVIDERS_LOCAL_SCHEMA, "providers": {}}
    providers = doc.get("providers")
    return {
        "schema": PROVIDERS_LOCAL_SCHEMA,
        "updated_at": doc.get("updated_at"),
        "providers": dict(providers) if isinstance(providers, dict) else {},
    }


def get_provider_override(provider_id: str, data_root: Path | str | None = None) -> dict[str, Any]:
    doc = load_providers_local(data_root)
    providers = doc.get("providers") or {}
    entry = providers.get(provider_id)
    if not isinstance(entry, dict) and provider_id in {"codex-cli", "codex-deep"}:
        entry = providers.get("codex")
    return dict(entry) if isinstance(entry, dict) else {}


def save_provider_override(
    provider_id: str,
    entry: dict[str, Any],
    data_root: Path | str | None = None,
) -> Path:
    path = providers_local_path(data_root)
    if path is None:
        raise RuntimeError("DATA_ROOT_UNSET: cannot save providers.local.json without a data root")
    doc = load_providers_local(data_root)
    providers = dict(doc.get("providers") or {})
    merged = dict(providers.get(provider_id) or {})
    merged.update(entry)
    merged["updated_at"] = utc_now()
    providers[provider_id] = merged
    out = {
        "schema": PROVIDERS_LOCAL_SCHEMA,
        "updated_at": utc_now(),
        "providers": providers,
    }
    atomic_write_json(path, out)
    return path


def is_valid_sha256(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip().lower()
    return len(text) == 64 and all(ch in "0123456789abcdef" for ch in text)


__all__ = [
    "PROVIDERS_LOCAL_SCHEMA",
    "get_provider_override",
    "is_valid_sha256",
    "load_providers_local",
    "providers_local_path",
    "save_provider_override",
]
