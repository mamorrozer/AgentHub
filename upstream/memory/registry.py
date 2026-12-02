"""Multi-project registry and isolation guards.

Each project gets a key derived from its canonical root, so two projects can
never share a store directory even when they are called the same thing.
`assert_isolated` proves, by content, that a pack built for A contains no
distinctive path from B.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import config as C
from .store import ProjectStore, ProjectConflict, make_key
from .util import atomic_write_json, now_iso, read_json, real


class Registry:
    def __init__(self, store_root: str | Path | None = None):
        self.store_root = Path(store_root or C.DEFAULT_STORE_ROOT)
        self.file = self.store_root / "registry.json"
        self.store_root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ io
    def _load(self) -> dict:
        payload = read_json(self.file, {}) or {}
        if payload.get("schema") != C.SCHEMA_REGISTRY:
            payload = {"schema": C.SCHEMA_REGISTRY, "projects": {}}
        payload.setdefault("projects", {})
        return payload

    def _save(self, payload: dict) -> None:
        payload["updated_at"] = now_iso()
        atomic_write_json(self.file, payload)

    # ------------------------------------------------------------------ api
    def register(self, root: str | Path, name: str | None = None, goal: str | None = None) -> ProjectStore:
        root_path = Path(root)
        if not root_path.exists():
            raise FileNotFoundError(f"project root does not exist: {root_path}")
        name = name or root_path.name
        key = make_key(name, root_path)
        store = ProjectStore(self.store_root, key, root_path, name)
        meta = store.ensure()
        if goal and not (store.load_memory() or {}).get("goal", {}).get("text"):
            from . import model

            memory = model.new_memory({**meta, "goal": goal})
            store.save_memory(memory, author="registry", reason="initial goal")
        registry = self._load()
        entry = registry["projects"].get(key) or {
            "key": key,
            "name": name,
            "root": str(real(root_path)),
            "created_at": now_iso(),
        }
        entry["name"] = name
        entry["root"] = str(real(root_path))
        entry["last_seen"] = now_iso()
        registry["projects"][key] = entry
        self._save(registry)
        return store

    def find_by_root(self, root: str | Path) -> ProjectStore | None:
        registry = self._load()
        target = os.path.normcase(str(real(root)))
        for key, entry in registry["projects"].items():
            if os.path.normcase(os.path.realpath(entry.get("root", ""))) == target:
                return ProjectStore(self.store_root, key, entry["root"], entry.get("name", key))
        return None

    def get(self, key_or_name: str) -> ProjectStore:
        registry = self._load()
        if key_or_name in registry["projects"]:
            entry = registry["projects"][key_or_name]
            return ProjectStore(self.store_root, entry["key"], entry["root"], entry.get("name", entry["key"]))
        lowered = key_or_name.lower()
        for key, entry in registry["projects"].items():
            if entry.get("name", "").lower() == lowered:
                return ProjectStore(self.store_root, key, entry["root"], entry.get("name", key))
        raise KeyError(f"unknown project: {key_or_name}")

    def list_projects(self) -> list[dict]:
        registry = self._load()
        rows = []
        for key, entry in sorted(registry["projects"].items(), key=lambda kv: kv[1].get("name", "")):
            store = ProjectStore(self.store_root, key, entry["root"], entry.get("name", key))
            memory = store.load_memory() or {}
            index = store.read_index() or {}
            rows.append({
                "key": key,
                "name": entry.get("name"),
                "root": entry.get("root"),
                "revision": int(memory.get("revision", 0) or 0),
                "index_revision": int(index.get("revision", 0) or 0),
                "files": int((index.get("totals") or {}).get("files", 0) or 0),
                "tasks": len(store.tasks()),
                "goal": (memory.get("goal") or {}).get("text", "")[:80],
            })
        return rows

    def forget(self, key: str, delete: bool = False) -> None:
        """Remove from the registry only; store data is kept unless delete=True."""
        import shutil

        registry = self._load()
        entry = registry["projects"].pop(key, None)
        self._save(registry)
        if delete and entry:
            base = self.store_root / "projects" / key
            if base.exists() and base.is_dir():
                shutil.rmtree(base, ignore_errors=True)

    # ------------------------------------------------------------------ isolation
    def assert_isolated(self, pack: dict, store: ProjectStore, other: ProjectStore) -> dict:
        """Assert a pack for `store` contains no path that belongs only to `other`."""
        root_self = os.path.normcase(str(real(store.root)))
        root_other = os.path.normcase(str(real(other.root)))
        if root_self == root_other:
            raise ProjectConflict("two projects share the same root")
        other_paths = {e.get("path", "").lower() for e in (other.read_index() or {}).get("entries", [])}
        self_paths = {e.get("path", "").lower() for e in (store.read_index() or {}).get("entries", [])}
        leaked = []
        text = (pack.get("text") or "").lower()
        for path in other_paths - self_paths:
            if path and (path in text or Path(path).name.lower() in text and len(Path(path).name) > 8):
                leaked.append(path)
        return {
            "ok": not leaked,
            "project": store.key,
            "other": other.key,
            "leaked": leaked[:5],
            "checked_at": now_iso(),
            "shared_paths": len(other_paths & self_paths),
        }
