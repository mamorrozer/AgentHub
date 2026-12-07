# -*- coding: utf-8 -*-
"""AG02 — the read-only contract, enforced rather than documented.

v0.4.1 had three silent writes behind "read" entry points:

* ``personal/controller/controller.py:627`` summarize -> ``scheduler.refresh_stats_from_state``
  rewrites ``.agenthub_personal/controller/agent_stats.json``;
* ``controller.py:651`` sessions -> ``session_index.sync_from_project_state``;
* ``personal/workers`` quota snapshots open ``quota.sqlite3`` for write.

A caller that only wants a number must not touch the project.  This module
gives the query surface a way to prove it: snapshot the data root, run the
query, and refuse the result if any byte, size or mtime changed.

Runtime telemetry that genuinely has to be written goes to an explicitly
authorized location outside the queried data root.  With no such location
declared, telemetry is suppressed and the suppression is reported; it is never
silently redirected into the project.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

SCHEMA = "agenthub.read-only/1"
TELEMETRY_ENV = "AGENTHUB_TELEMETRY_ROOT"
_SKIP_DIRS = ("__pycache__",)


class ReadOnlyViolation(RuntimeError):
    def __init__(self, changes: dict):
        super().__init__("READ_ONLY_VIOLATION: %s" % json.dumps(changes, ensure_ascii=False))
        self.changes = changes


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot(root, *, max_bytes: int = 32 * 1024 * 1024) -> dict:
    """Full-tree fingerprint: relative path -> {size, mtime_ns, sha256}.

    Files above ``max_bytes`` keep their size/mtime but get ``sha256: None`` so
    a huge ledger does not dominate the run.
    """
    root = Path(root)
    if not root.is_dir():
        raise ValueError("snapshot root 不存在：%s" % root)
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for name in filenames:
            full = Path(dirpath) / name
            rel = full.relative_to(root).as_posix()
            try:
                st = full.stat()
                entry = {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
                         "sha256": _digest(full) if st.st_size <= max_bytes else None}
            except OSError as exc:
                entry = {"error": str(exc)}
            out[rel] = entry
    return out


def diff(before: dict, after: dict) -> dict:
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    modified = []
    for rel in sorted(set(before) & set(after)):
        a, b = before[rel], after[rel]
        if a.get("sha256") != b.get("sha256") or a.get("size") != b.get("size"):
            modified.append({"path": rel, "reason": "content"})
        elif a.get("mtime_ns") != b.get("mtime_ns"):
            modified.append({"path": rel, "reason": "mtime"})
    return {"added": added, "removed": removed, "modified": modified,
            "clean": not (added or removed or modified),
            "counts": {"added": len(added), "removed": len(removed),
                       "modified": len(modified), "unchanged": len(before) - len(modified) - len(removed)}}


class guard:
    """Context manager: ``with guard(root) as g: ...`` then read ``g.result``."""

    def __init__(self, root, *, raise_on_violation: bool = True):
        self.root = Path(root)
        self.raise_on_violation = raise_on_violation
        self.before = None
        self.result = None

    def __enter__(self):
        self.before = snapshot(self.root)
        self._t0 = time.monotonic()
        return self

    def __exit__(self, exc_type, exc, tb):
        after = snapshot(self.root)
        self.result = diff(self.before, after)
        self.result["elapsed_ms"] = round((time.monotonic() - self._t0) * 1000, 1)
        self.result["root"] = self.root.as_posix()
        if exc_type is not None:
            return False
        if self.raise_on_violation and not self.result["clean"]:
            raise ReadOnlyViolation(self.result)
        return False


def telemetry_root(data_root) -> tuple:
    """(path|None, code).  The location must be absolute and outside the data root."""
    raw = str(os.environ.get(TELEMETRY_ENV) or "").strip().strip('"')
    if not raw:
        return None, "NO_AUTHORIZED_TELEMETRY_ROOT"
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        return None, "TELEMETRY_ROOT_RELATIVE"
    try:
        candidate.resolve().relative_to(Path(data_root).resolve())
        return None, "TELEMETRY_ROOT_INSIDE_DATA_ROOT"
    except ValueError:
        pass
    return candidate.resolve(), ""


def telemetry(record: dict, *, data_root) -> dict:
    """Append one telemetry record; never falls back to the queried root."""
    root, code = telemetry_root(data_root)
    if root is None:
        return {"written": False, "code": code,
                "detail": "未声明独立遥测目录，本次遥测被抑制（不写入被查询数据根）"}
    try:
        root.mkdir(parents=True, exist_ok=True)
        path = root / "query_telemetry.jsonl"
        line = json.dumps(dict(record, schema=SCHEMA), ensure_ascii=False,
                          sort_keys=True, default=str)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return {"written": True, "path": path.as_posix(), "root": root.as_posix()}
    except OSError as exc:
        return {"written": False, "code": "TELEMETRY_WRITE_FAILED", "detail": str(exc)}


__all__ = ["SCHEMA", "TELEMETRY_ENV", "ReadOnlyViolation", "snapshot", "diff",
           "guard", "telemetry_root", "telemetry"]
