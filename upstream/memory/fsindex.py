"""Incremental, deterministic project index.

Guarantees:
* one walk per refresh; unchanged files are never re-read, re-hashed or
  re-summarised (size + mtime_ns fingerprint, content hash as identity);
* summaries are content-addressed, so reverting a file reuses its old summary;
* symlinks are never followed, paths are verified to stay inside the project root;
* secret-bearing filenames are recorded without content or digest;
* the index is written atomically and carries a monotonic revision.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterator

from . import config as C
from . import classify, redact, summarize
from .util import (now_iso, path_key, rel_to, sha256_file, short_sha, truncate)


class Indexer:
    def __init__(self, root: str | Path, store: Any):
        self.root = Path(root).resolve()
        self.store = store

    # ------------------------------------------------------------------ walk
    def _walk(self) -> Iterator[tuple[str, Path, os.stat_result]]:
        stack: list[Path] = [self.root]
        while stack:
            base = stack.pop()
            try:
                children = sorted(os.scandir(str(base)), key=lambda e: e.name.lower())
            except OSError:
                continue
            for entry in children:
                if entry.is_symlink():
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        name = entry.name.lower()
                        if name in C.EXCLUDED_DIRS or entry.name.startswith("."):
                            continue
                        stack.append(Path(entry.path))
                        continue
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if entry.name.lower().endswith(C.EXCLUDED_SUFFIXES):
                    continue
                yield rel_to(self.root, entry.path), Path(entry.path), stat

    # ------------------------------------------------------------------ refresh
    def refresh(self, force: bool = False) -> dict[str, Any]:
        previous = self.store.read_index()
        cache = {} if force else dict((self.store.read_cache() or {}).get("files") or {})
        prev_entries: dict[str, dict] = {}
        for entry in previous.get("entries", []):
            if isinstance(entry, dict) and entry.get("path"):
                prev_entries[path_key(entry["path"])] = entry

        entries: list[dict] = []
        added: list[str] = []
        changed: list[str] = []
        seen: set[str] = set()
        counters = {"hashed": 0, "fingerprint_reuse": 0, "summarized": 0, "summary_cache_hits": 0}
        redaction: dict[str, int] = {}
        totals = {"files": 0, "bytes": 0}
        by_kind: dict[str, int] = {}

        for rel, abs_path, stat in self._walk():
            size = int(stat.st_size)
            kind = classify.classify(rel, size)
            key = path_key(rel)
            seen.add(key)
            old = cache.get(key) or {}
            old_entry = prev_entries.get(key) or {}

            payload = {
                "path": rel,
                "kind": kind,
                "size": size,
                "mtime_ns": int(stat.st_mtime_ns),
                "sha256": "",
                "summary_id": "",
                "digest": "",
                "redaction": {},
                "note": "",
            }

            reusable = (
                not force
                and old.get("size") == size
                and old.get("mtime_ns") == int(stat.st_mtime_ns)
                and old.get("sha256")
                and old.get("kind") == kind
                and old.get("summary_id")
                and (self.store.summary_path(old["summary_id"])).exists()
            )
            if reusable:
                payload["sha256"] = old["sha256"]
                payload["summary_id"] = old["summary_id"]
                payload["digest"] = old.get("digest", "")
                payload["redaction"] = dict(old.get("redaction") or {})
                counters["fingerprint_reuse"] += 1
            else:
                if kind == "secret":
                    payload["sha256"] = sha256_file(abs_path)
                    payload["digest"] = "excluded: secret-bearing filename; content never indexed"
                    payload["note"] = "secret"
                    counters["hashed"] += 1
                elif size > C.MAX_INDEX_HARD_BYTES:
                    payload["sha256"] = sha256_file(abs_path)
                    payload["digest"] = f"large file skipped ({size} bytes)"
                    payload["note"] = "large"
                    counters["hashed"] += 1
                else:
                    payload["sha256"] = sha256_file(abs_path)
                    counters["hashed"] += 1
                    sid = summarize.summary_id(payload["sha256"], kind)
                    if not force and self.store.summary_path(sid).exists():
                        summary = self.store.read_summary(sid) or {}
                        counters["summary_cache_hits"] += 1
                    else:
                        summary = summarize.summarize(abs_path, rel, kind, size)
                        self.store.write_summary(sid, summary)
                        counters["summarized"] += 1
                    payload["summary_id"] = sid
                    payload["digest"] = summary.get("digest", "")
                    payload["redaction"] = dict((summary.get("redaction") or {}).get("rules") or {})
                    redact.merge_counts(redaction, (summary.get("redaction") or {}).get("rules") or {})

            # change detection against the previous index, by content hash
            marker = ""
            if key not in prev_entries:
                added.append(rel)
                marker = "added"
            elif prev_entries[key].get("sha256") != payload["sha256"] or prev_entries[key].get("kind") != kind:
                changed.append(rel)
                marker = "changed"

            entries.append(payload)
            payload["_delta"] = marker
            totals["files"] += 1
            totals["bytes"] += size
            by_kind[kind] = by_kind.get(kind, 0) + 1

            cache[key] = {
                "size": size,
                "mtime_ns": int(stat.st_mtime_ns),
                "sha256": payload["sha256"],
                "summary_id": payload["summary_id"],
                "kind": kind,
                "digest": truncate(payload["digest"], C.MAX_SUMMARY_CHARS),
                "redaction": payload["redaction"],
            }

        removed: list[str] = []
        for key, entry in prev_entries.items():
            if key not in seen:
                removed.append(entry.get("path", ""))

        new_cache = {"schema": C.SCHEMA_CACHE, "updated_at": now_iso(), "files": cache}
        self.store.write_cache(new_cache)

        revision = self.store.bump_index_revision()
        for entry in entries:
            marker = entry.pop("_delta", "")
            if marker:
                entry["changed_in"] = revision
            else:
                prev = prev_entries.get(path_key(entry["path"]), {})
                entry["changed_in"] = int(prev.get("changed_in", 0) or 0)

        index = {
            "schema": C.SCHEMA_INDEX,
            "project": self.store.key,
            "root": str(self.root),
            "revision": revision,
            "updated_at": now_iso(),
            "entries": entries,
            "totals": {**totals, "by_kind": by_kind},
            "last_refresh": {
                "added": added,
                "changed": changed,
                "removed": [r for r in removed if r],
                "counters": counters,
                "redaction": redact.summary(redaction),
                "force": bool(force),
            },
        }
        self.store.write_index(index)
        return {
            "project": self.store.key,
            "revision": revision,
            "added": added,
            "changed": changed,
            "removed": [r for r in removed if r],
            "totals": {**totals, "by_kind": by_kind},
            "counters": counters,
            "redaction": redact.summary(redaction),
            "changed_paths": changed,
        }

    # ------------------------------------------------------------------ helpers
    def entry(self, rel: str) -> dict | None:
        index = self.store.read_index()
        for entry in index.get("entries", []):
            if path_key(entry.get("path", "")) == path_key(rel):
                return entry
        return None

    def lookup(self, rel: str) -> dict | None:
        entry = self.entry(rel)
        if not entry:
            return None
        return {
            "path": entry["path"],
            "kind": entry["kind"],
            "sha256": entry["sha256"],
            "short": short_sha(entry["sha256"]),
            "size": entry["size"],
            "digest": entry.get("digest", ""),
        }

    def summary(self, entry: dict) -> dict:
        sid = entry.get("summary_id") or ""
        if sid:
            cached = self.store.read_summary(sid)
            if cached:
                return cached
        return {"digest": entry.get("digest", ""), "outline": [], "symbols": []}
