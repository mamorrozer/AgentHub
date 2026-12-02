"""Per-project durable store: layout, atomic writes, versions, backups, locks.

Layout (one directory per project, never shared between projects):

    <store>/projects/<key>/
        project.json
        memory.json
        index/index.json          index/cache.json      index/summaries/<xx>/<id>.json
        tasks/tasks.jsonl
        versions/memory/000001.json   versions/manifest.jsonl
        backups/<stamp>_r<rev>.zip
        context/                  (optional emitted packs)

Isolation is structural: every artefact of project A lives under A's key and
nothing in the API can address another project's directory.
"""
from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from typing import Any

from . import config as C
from .util import (FileLock, append_jsonl, atomic_write_json, atomic_write_text, now_iso,
                   now_stamp, read_json, read_jsonl, sha256_text, slug)


class ProjectConflict(RuntimeError):
    pass


def make_key(name: str, root: str | Path) -> str:
    from .util import sha256_text

    norm = os.path.normcase(os.path.realpath(str(root)))
    digest = sha256_text(norm)[:10]
    return f"{slug(name)}-{digest}"


class ProjectStore:
    def __init__(self, store_root: str | Path, key: str, root: str | Path, name: str):
        self.store_root = Path(store_root)
        self.key = key
        self.root = Path(os.path.realpath(str(root)))
        self.name = name
        self.base = self.store_root / "projects" / key
        self.project_file = self.base / "project.json"
        self.memory_file = self.base / "memory.json"
        self.index_dir = self.base / "index"
        self.index_file = self.index_dir / "index.json"
        self.cache_file = self.index_dir / "cache.json"
        self.summary_dir = self.index_dir / "summaries"
        self.tasks_file = self.base / "tasks" / "tasks.jsonl"
        self.events_file = self.base / "tasks" / "events.jsonl"
        self.versions_dir = self.base / "versions"
        self.memory_versions = self.versions_dir / "memory"
        self.version_manifest = self.versions_dir / "manifest.jsonl"
        self.backups_dir = self.base / "backups"
        self.context_dir = self.base / "context"
        self.lock_file = self.base / "store.lock"

    # ------------------------------------------------------------------ setup
    def ensure(self) -> dict:
        for d in (self.base, self.index_dir, self.summary_dir, self.memory_versions,
                  self.tasks_file.parent, self.backups_dir, self.context_dir):
            d.mkdir(parents=True, exist_ok=True)
        meta = read_json(self.project_file)
        if not meta:
            meta = {
                "schema": C.SCHEMA_PROJECT,
                "key": self.key,
                "name": self.name,
                "root": str(self.root),
                "created_at": now_iso(),
                "updated_at": now_iso(),
            }
            atomic_write_json(self.project_file, meta)
        else:
            stored = os.path.normcase(os.path.realpath(meta.get("root", "")))
            if stored != os.path.normcase(str(self.root)):
                raise ProjectConflict(
                    f"store key {self.key} already bound to {meta.get('root')} (requested {self.root})")
        return meta

    def lock(self, timeout: float = 10.0) -> FileLock:
        return FileLock(self.lock_file, timeout=timeout)

    # ------------------------------------------------------------------ project
    def load_project(self) -> dict:
        return read_json(self.project_file, {}) or {}

    def save_project(self, meta: dict) -> None:
        meta["updated_at"] = now_iso()
        atomic_write_json(self.project_file, meta)

    # ------------------------------------------------------------------ memory
    def load_memory(self) -> dict | None:
        return read_json(self.memory_file)

    def save_memory(self, memory: dict, author: str, reason: str) -> dict:
        """Bump revision, snapshot to versions/, then atomically replace memory.json."""
        with self.lock():
            revision = int(memory.get("revision", 0)) + 1
            memory["revision"] = revision
            memory["updated_at"] = now_iso()
            memory["last_write"] = {"author": author or "UNKNOWN", "reason": reason or ""}
            text = json.dumps(memory, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
            version_file = self.memory_versions / f"{revision:06d}.json"
            atomic_write_text(version_file, text)
            append_jsonl(self.version_manifest, {
                "entity": "memory",
                "rev": revision,
                "at": memory["updated_at"],
                "author": memory.get("last_write", {}).get("author", ""),
                "reason": reason,
                "sha256": sha256_text(text),
            })
            atomic_write_text(self.memory_file, text)
        return memory

    def history(self) -> list[dict]:
        return read_jsonl(self.version_manifest)

    def read_version(self, rev: int) -> dict | None:
        return read_json(self.memory_versions / f"{int(rev):06d}.json")

    # ------------------------------------------------------------------ index
    def read_index(self) -> dict:
        return read_json(self.index_file, {}) or {}

    def write_index(self, index: dict) -> None:
        atomic_write_json(self.index_file, index)

    def bump_index_revision(self) -> int:
        current = int((self.read_index() or {}).get("revision", 0) or 0)
        return current + 1

    def read_cache(self) -> dict:
        return read_json(self.cache_file, {}) or {}

    def write_cache(self, cache: dict) -> None:
        atomic_write_json(self.cache_file, cache)

    def summary_path(self, summary_id: str) -> Path:
        sid = str(summary_id or "")
        return self.summary_dir / sid[:2] / f"{sid}.json"

    def read_summary(self, summary_id: str) -> dict | None:
        return read_json(self.summary_path(summary_id))

    def write_summary(self, summary_id: str, payload: dict) -> Path:
        return atomic_write_json(self.summary_path(summary_id), payload)

    # ------------------------------------------------------------------ tasks
    def append_task(self, record: dict) -> dict:
        append_jsonl(self.tasks_file, record)
        return record

    def tasks(self) -> list[dict]:
        return read_jsonl(self.tasks_file)

    def append_event(self, event: dict) -> dict:
        append_jsonl(self.events_file, {"at": now_iso(), **event})
        return event

    def events(self) -> list[dict]:
        return read_jsonl(self.events_file)

    # ------------------------------------------------------------------ context metrics
    def append_context_metric(self, metric: dict) -> dict:
        append_jsonl(self.context_dir / "metrics.jsonl", metric)
        return metric

    def context_metrics(self) -> list[dict]:
        return read_jsonl(self.context_dir / "metrics.jsonl")

    def next_task_seq(self) -> int:
        seq = len(self.tasks()) + 1
        for task in self.tasks():
            tid = str(task.get("task_id", ""))
            if tid.startswith("TASK-") and tid[5:].isdigit():
                seq = max(seq, int(tid[5:]) + 1)
        return seq

    # ------------------------------------------------------------------ backups
    def backup(self, label: str = "") -> dict:
        stamp = now_stamp()
        memory = self.load_memory() or {}
        rev = int(memory.get("revision", 0) or 0)
        target = self.backups_dir / f"{stamp}_r{rev:04d}.zip"
        payload = {
            "project.json": self.project_file,
            "memory.json": self.memory_file,
            "index/index.json": self.index_file,
            "tasks/tasks.jsonl": self.tasks_file,
            "versions/manifest.jsonl": self.version_manifest,
        }
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for arc, path in payload.items():
                if path.exists():
                    zf.write(str(path), arcname=arc)
            versions = sorted(self.memory_versions.glob("*.json"))
            for path in versions[-20:]:
                zf.write(str(path), arcname=f"versions/memory/{path.name}")
        manifest = self.base / "backups" / "manifest.jsonl"
        append_jsonl(manifest, {
            "file": target.name, "rev": rev, "label": label, "at": now_iso(),
            "bytes": target.stat().st_size, "sha256": sha256_file_short(target),
        })
        self._prune_backups()
        return {"file": str(target), "bytes": target.stat().st_size, "rev": rev}

    def _prune_backups(self, keep: int = 12) -> None:
        zips = sorted(self.backups_dir.glob("*.zip"), key=lambda p: p.stat().st_mtime)
        for path in zips[:-keep]:
            try:
                path.unlink()
            except OSError:
                pass

    def list_backups(self) -> list[dict]:
        entries = []
        for path in sorted(self.backups_dir.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
            entries.append({
                "file": path.name,
                "path": str(path),
                "bytes": path.stat().st_size,
                "at": None,
            })
        return entries

    def restore(self, zip_path: str | Path, author: str = "operator") -> dict:
        path = Path(zip_path)
        if not path.is_absolute():
            path = self.backups_dir / path
        if not path.exists():
            raise FileNotFoundError(str(path))
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            if "memory.json" not in names:
                raise ValueError("backup has no memory.json")
            incoming = json.loads(zf.read("memory.json").decode("utf-8"))
            project = json.loads(zf.read("project.json").decode("utf-8")) if "project.json" in names else {}
        if project.get("key") and project["key"] != self.key:
            raise ProjectConflict(f"backup belongs to {project['key']}, not {self.key}")
        # keep the current state recoverable before overwriting it
        self.backup(label="pre-restore")
        incoming["revision"] = int((self.load_memory() or {}).get("revision", 0) or 0)
        incoming["last_write"] = {"author": author, "reason": f"restore from {path.name}"}
        return self.save_memory(incoming, author=author, reason=f"restore from {path.name}")

    # ------------------------------------------------------------------ metadata
    def stats(self) -> dict:
        memory = self.load_memory() or {}
        index = self.read_index() or {}
        return {
            "key": self.key,
            "name": self.name,
            "root": str(self.root),
            "base": str(self.base),
            "revision": int(memory.get("revision", 0) or 0),
            "index_revision": int(index.get("revision", 0) or 0),
            "tasks": len(self.tasks()),
            "indexed_files": int((index.get("totals") or {}).get("files", 0) or 0),
        }


def sha256_file_short(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            h.update(block)
    return h.hexdigest()[:16]
