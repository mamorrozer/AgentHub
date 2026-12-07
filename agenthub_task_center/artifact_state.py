# -*- coding: utf-8 -*-
"""Artifact truth: registered vs present vs verified.

The ledger records what a task *declared* it produced (the ``artifacts`` table
and the N02/N04 result documents).  Only a file that is actually on disk and
whose bytes still hash to the recorded SHA-256 is a trusted artifact.  This
module answers those three questions in one place so the report, the CLI and
the panel cannot drift apart:

* ``registered`` — the number of distinct records the ledger/result carries;
* ``present``    — records whose file was found at a resolved path;
* ``verified``   — present records whose recomputed SHA-256 matches the record.

A missing or tampered file is never counted as trusted.  Hashing is skipped
for files larger than ``MAX_HASH_BYTES`` and reported as ``unverified_large``
instead of silently verifying them.
"""
from __future__ import annotations

from pathlib import Path

from . import paths

SCHEMA = "agenthub.taskcenter.artifact-state/1"
MAX_HASH_BYTES = 64 * 1024 * 1024

TRUSTED = ("verified",)
PRESENT_STATES = ("verified", "mismatch", "unhashed", "unverified", "unverified_large")


def sha256_file(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _basename(rel: str) -> str:
    return str(rel or "").replace("\\", "/").rsplit("/", 1)[-1]


def candidates(source, task_id: str, rel: str, project_id: str = "") -> list:
    """Every place a recorded artifact may legitimately live.

    Order matters: the task outbox is the canonical result location, then the
    project workspace, then the engineering root.  The first existing file wins.
    """
    cleaned = str(rel or "").replace("\\", "/").strip("/")
    name = _basename(cleaned)
    out = []
    if not cleaned:
        return out

    def add(base, suffix):
        try:
            out.append(Path(base) / suffix)
        except (TypeError, ValueError):
            pass

    if source.outbox:
        add(source.outbox, Path(task_id) / cleaned)
        add(source.outbox, Path(task_id) / name)
    project = (source.projects or {}).get(project_id)
    if project:
        add(project, Path("tasks") / task_id / cleaned)
        add(project, Path("tasks") / task_id / name)
    if source.workspace:
        add(source.workspace, cleaned)
        add(source.workspace, Path(task_id) / cleaned)
    if source.engineering_root:
        add(source.engineering_root, Path("tasks") / task_id / cleaned)
        add(source.engineering_root, Path("tasks") / task_id / name)
    if source.inbox:
        add(Path(source.inbox).parent.parent, cleaned)
    seen = set()
    unique = []
    for item in out:
        key = str(item).lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def inspect(source, task_id: str, records: list, *, project_id: str = "",
            verify_hashes: bool = True) -> dict:
    """Inspect artifact records; return items plus registered/present/verified."""
    items = []
    seen = set()
    for record in records or []:
        rel = str((record or {}).get("rel_path") or "").replace("\\", "/")
        name = str(record.get("name") or _basename(rel))
        step_id = record.get("step_id")
        key = (name, step_id, rel)
        if key in seen:
            continue
        seen.add(key)
        expected = str(record.get("sha256") or "").lower()
        item = {"name": name, "step_id": step_id, "rel_path": rel,
                "sha256": expected, "bytes": record.get("bytes"),
                "status": "missing", "path": "", "actual": "", "exists": False}
        for candidate in candidates(source, task_id, rel, project_id):
            try:
                if not candidate.is_file():
                    continue
                size = candidate.stat().st_size
            except OSError:
                continue
            item["path"] = paths.as_posix(candidate)
            item["bytes"] = size
            item["exists"] = True
            if not expected:
                item["status"] = "unhashed"
            elif not verify_hashes:
                item["status"] = "unverified"
            elif size > MAX_HASH_BYTES:
                item["status"] = "unverified_large"
            else:
                try:
                    actual = sha256_file(candidate)
                except OSError:
                    item["status"] = "unreadable"
                    break
                item["actual"] = actual
                item["status"] = "verified" if actual == expected else "mismatch"
            break
        items.append(item)
    counts = {state: 0 for state in ("verified", "mismatch", "missing",
                                     "unhashed", "unverified", "unverified_large",
                                     "unreadable")}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    present = sum(1 for item in items if item["status"] in PRESENT_STATES)
    registered = len(items)
    return {
        "schema": SCHEMA,
        "registered": registered,
        "present": present,
        "verified": counts["verified"],
        "missing": counts["missing"],
        "mismatch": counts["mismatch"],
        "unverified": counts["unverified"] + counts["unverified_large"],
        "counts": counts,
        "items": items,
        "rule": ("登记数来自账本/结果文档；存在数来自磁盘；校验通过只统计"
                 "重新计算 SHA-256 与记录一致的产物。缺失或篡改不计入可信产物。"),
    }
