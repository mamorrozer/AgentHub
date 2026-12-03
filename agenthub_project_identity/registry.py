# -*- coding: utf-8 -*-
"""Adapter over the one existing AgentHub Project Registry.

There is exactly one production registry: the Panel registry file
``<panel_state>/projects.json`` (schema ``agenthub.panel.projects/1``) that
``personal.workbench`` has always used.  This module does not create a second
table; it reads and writes the same file, extends each entry with the identity
fields (project_id / state_root / workspace_root / kind / origin), and keeps
legacy entries readable by assigning a deterministic id on first touch.

Concurrency: every write takes a cross-process byte lock next to the registry
file and re-reads the document inside the lock, so two registrations can never
overwrite each other.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from . import paths
from .errors import DuplicateName, RegistryError

SCHEMA = "agenthub.panel.projects/1"
IDENTITY_SCHEMA = "agenthub.project-identity/1"
MARKER_DIR = ".agenthub_personal"
MARKER_NAME = "project_identity.json"
STATE_NAME = ".agenthub_personal"

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def default_panel_state() -> Path:
    """Resolve the panel state directory exactly like ``personal.runtime``.

    No implicit historical root: an undeclared data root is a refusal.
    """
    try:
        from personal import runtime as _runtime
        return Path(_runtime.panel_state())
    except Exception:  # pragma: no cover - standalone import (tests/tools)
        root = os.environ.get("AGENTHUB_DATA_DIR")
        if root:
            return Path(root) / "panel" / "state"
        from agenthub_data_root import resolve
        return resolve("identity") / "panel" / "state"


def new_project_id() -> str:
    return "prj_" + secrets.token_hex(6)


def legacy_project_id(path: str) -> str:
    """Deterministic id for a pre-existing entry that never had one."""
    digest = hashlib.sha256(paths.norm_key(path).encode("utf-8")).hexdigest()
    return "prj_" + digest[:12]


class _FileLock:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+b")
        deadline = time.time() + 30.0
        while True:
            try:
                self.handle.seek(0)
                if msvcrt is not None:
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.time() >= deadline:
                    self.handle.close()
                    raise RegistryError("registry lock busy: %s" % self.path,
                                        path=str(self.path))
                time.sleep(0.02)

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.handle is not None:
                self.handle.seek(0)
                if msvcrt is not None:
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            if self.handle is not None:
                self.handle.close()
                self.handle = None
        return False


class Registry:
    """Read/modify the shared panel registry document."""

    def __init__(self, path: str | Path | None = None, *, state_dir: str | Path | None = None):
        if path is not None:
            self.path = Path(path)
        else:
            base = Path(state_dir) if state_dir else default_panel_state()
            self.path = base / "projects.json"
        self.lock_path = self.path.with_suffix(".lock")
        self._thread_lock = threading.RLock()
        self.recovered_from: str | None = None

    # ---------------------------------------------------------------- read
    def _read_unlocked(self) -> dict:
        if not self.path.is_file():
            return {"schema": SCHEMA, "projects": [], "current": None}
        try:
            text = self.path.read_text(encoding="utf-8-sig")
            doc = json.loads(text)
        except (OSError, ValueError):
            backup = self.path.with_suffix(".corrupt.%d.json" % int(time.time()))
            try:
                self.path.replace(backup)
                self.recovered_from = str(backup)
            except OSError:
                pass
            return {"schema": SCHEMA, "projects": [], "current": None}
        if not isinstance(doc, dict):
            return {"schema": SCHEMA, "projects": [], "current": None}
        doc.setdefault("schema", SCHEMA)
        if not isinstance(doc.get("projects"), list):
            doc["projects"] = []
        return doc

    def read(self) -> dict:
        with self._thread_lock:
            return self._read_unlocked()

    def _write_unlocked(self, doc: dict) -> None:
        doc["schema"] = SCHEMA
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + ".tmp")
        text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
        with open(temp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, self.path)

    # ------------------------------------------------------------- records
    def entries(self, *, ensure_ids: bool = False) -> list:
        """Normalized entries.  ``ensure_ids`` persists legacy ids once."""
        doc = self.read()
        rows = [self._normalize(e) for e in doc.get("projects", []) if isinstance(e, dict)]
        if ensure_ids and any(r.get("_needs_identity") for r in rows):
            rows = self._assign_legacy_ids()
        return rows

    @staticmethod
    def _normalize(entry: dict) -> dict:
        row = dict(entry)
        state = paths.norm_display(row.get("state_root") or row.get("path") or "")
        workspace = paths.norm_display(row.get("workspace_root") or "")
        row["state_root"] = state
        row["workspace_root"] = workspace or state
        row.setdefault("display_name", Path(state).name if state else "")
        row.setdefault("kind", "managed")
        row.setdefault("origin", "legacy")
        row.setdefault("registered", True)
        if not row.get("project_id"):
            row["project_id"] = legacy_project_id(state or row.get("path") or "")
            row["_needs_identity"] = True
        row.setdefault("aliases", [])
        return row

    def _assign_legacy_ids(self) -> list:
        with self._thread_lock, _FileLock(self.lock_path):
            doc = self._read_unlocked()
            changed = False
            for entry in doc.get("projects", []):
                if not isinstance(entry, dict):
                    continue
                if entry.get("project_id"):
                    continue
                state = paths.norm_display(entry.get("state_root") or entry.get("path") or "")
                entry["project_id"] = legacy_project_id(state)
                entry.setdefault("state_root", state)
                entry.setdefault("workspace_root", paths.norm_display(entry.get("workspace_root") or state))
                entry.setdefault("kind", "managed")
                entry.setdefault("origin", "legacy")
                entry.setdefault("registered", True)
                entry["updated_at"] = _now()
                changed = True
            if changed:
                self._write_unlocked(doc)
            return [self._normalize(e) for e in doc.get("projects", []) if isinstance(e, dict)]

    def find_by_id(self, project_id: str) -> dict | None:
        key = (project_id or "").strip().lower()
        for row in self.entries():
            if str(row.get("project_id", "")).lower() == key:
                return row
        return None

    def find_by_path(self, path: str | Path) -> dict | None:
        key = paths.norm_key(path)
        for row in self.entries():
            if key == paths.norm_key(row.get("state_root", "")):
                return row
            if key == paths.norm_key(row.get("workspace_root", "")):
                return row
        return None

    def find_by_name(self, name: str) -> list:
        key = (name or "").strip().casefold()
        hits = []
        for row in self.entries():
            names = [row.get("short_name") or "", row.get("display_name") or ""]
            names += list(row.get("aliases") or [])
            if any(str(n).strip().casefold() == key for n in names if n):
                hits.append(row)
        return hits

    # ---------------------------------------------------------------- write
    def upsert(self, record: dict, *, allow_name_conflict: bool = False) -> dict:
        """Insert or update one identity record, atomically."""
        incoming = dict(record)
        state_key = paths.norm_key(incoming.get("state_root", ""))
        if not state_key:
            raise RegistryError("record without state_root")
        with self._thread_lock, _FileLock(self.lock_path):
            doc = self._read_unlocked()
            rows = doc.setdefault("projects", [])
            target = None
            for entry in rows:
                if not isinstance(entry, dict):
                    continue
                pid = str(entry.get("project_id") or "").lower()
                if pid and pid == str(incoming.get("project_id") or "").lower():
                    target = entry
                    break
                if paths.norm_key(entry.get("state_root") or entry.get("path") or "") == state_key:
                    target = entry
                    break
            if target is None:
                target = {"path": incoming.get("state_rel") or incoming.get("state_root")}
                rows.append(target)
            if not allow_name_conflict:
                name = str(incoming.get("short_name") or "").strip().casefold()
                for entry in rows:
                    if entry is target or not isinstance(entry, dict):
                        continue
                    others = [entry.get("short_name") or "", entry.get("display_name") or ""]
                    others += list(entry.get("aliases") or [])
                    if name and any(str(o).strip().casefold() == name for o in others if o):
                        raise DuplicateName(
                            "短名冲突：%s 已被 %s 使用" % (incoming.get("short_name"),
                                                     entry.get("project_id")),
                            name=incoming.get("short_name"),
                            conflicting_project_id=entry.get("project_id"),
                            conflicting_state_root=entry.get("state_root") or entry.get("path"),
                        )
            merged = dict(target)
            merged.update({k: v for k, v in incoming.items() if v not in (None, "", [])})
            merged.setdefault("created_at", incoming.get("created_at") or _now())
            merged["updated_at"] = _now()
            merged["schema"] = IDENTITY_SCHEMA
            merged.pop("_needs_identity", None)
            target.clear()
            target.update(merged)
            if target.get("state_root"):
                target["path"] = incoming.get("state_rel") or target.get("state_rel") or target["state_root"]
            doc["schema"] = SCHEMA
            self._write_unlocked(doc)
            return self._normalize(target)

    def remove(self, project_id: str) -> bool:
        key = (project_id or "").lower()
        with self._thread_lock, _FileLock(self.lock_path):
            doc = self._read_unlocked()
            rows = doc.get("projects", [])
            kept = [e for e in rows
                    if not (isinstance(e, dict) and str(e.get("project_id") or "").lower() == key)]
            if len(kept) == len(rows):
                return False
            doc["projects"] = kept
            self._write_unlocked(doc)
            return True

    def all_ids(self) -> Iterable[str]:
        return [str(e.get("project_id")) for e in self.entries() if e.get("project_id")]


def marker_path(state_root: str | Path) -> Path:
    return Path(state_root) / MARKER_DIR / MARKER_NAME


def read_marker(state_root: str | Path) -> dict:
    path = marker_path(state_root)
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def write_marker(state_root: str | Path, record: dict) -> Path:
    path = marker_path(state_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {k: record.get(k) for k in
               ("schema", "project_id", "display_name", "short_name", "aliases",
                "state_root", "workspace_root", "kind", "origin", "created_at", "updated_at")}
    payload["schema"] = IDENTITY_SCHEMA
    payload["updated_at"] = _now()
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)
    return path


__all__ = [
    "Registry", "SCHEMA", "IDENTITY_SCHEMA", "MARKER_NAME", "STATE_NAME",
    "new_project_id", "legacy_project_id", "marker_path", "read_marker",
    "write_marker", "default_panel_state",
]
