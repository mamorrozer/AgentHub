# -*- coding: utf-8 -*-
"""Read-only inventory + classification of a project/release tree."""

from __future__ import annotations

import hashlib
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

VERSION_DIR = re.compile(r"AgentHub_V(?:1\.\d+\.\d+|1\.\d+|1)(?:_Personal)?", re.I)
SKIP_PARTS = {"__pycache__", ".venv", "venv", "node_modules", ".git",
              ".mypy_cache", ".pytest_cache"}
ACTIVE_PARTS = {"projects", "results", "inbox", "runtime", "sessions",
                ".sessions", "queues", "tasks"}
EVIDENCE_PARTS = {"evidence", "artifact", "artifacts"}
CACHE_PARTS = {"cache", "caches", "temp", "tmp", "__pycache__",
               ".mypy_cache", ".pytest_cache", ".cache"}
TRASH_PREFIX = "_trash_v14"
TOOL_PARTS = {"models", "tools", "bin", "vendor", "deps", "node_modules"}


def _sha256(path, chunk=1024 * 1024):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _parts(rel):
    return [part.lower() for part in Path(rel).parts]


def _version_number(text):
    number = re.sub(r"(?i)agenthub_v", "", text)
    number = re.sub(r"(?i)_personal$", "", number)
    return number


def _release_version(parts):
    for part in parts:
        match = VERSION_DIR.search(part)
        if match:
            number = _version_number(match.group(0))
            try:
                return tuple(int(piece) for piece in number.split("."))
            except ValueError:
                return None
    return None


def classify(relative, latest=None):
    """Return ``(ownership, reason)`` using path shape only."""
    parts = _parts(relative)
    text = "/".join(parts)
    if any(part.startswith(TRASH_PREFIX) for part in parts):
        return "TRASH", "explicit _trash_v14 directory"
    version = _release_version(parts)
    if version is not None and latest is not None and version < latest:
        return "HISTORICAL_RELEASE", "older than the newest release in this tree"
    if any(part in CACHE_PARTS for part in parts):
        return "CACHE", "cache/temp directory"
    if text.endswith((".log", ".out", ".err")):
        return "LOG", "log file"
    if any(part in EVIDENCE_PARTS for part in parts):
        return "REFERENCED_EVIDENCE", "evidence directory; may be cited"
    if version is not None and any(part in ACTIVE_PARTS for part in parts):
        return "ACTIVE_TASK", "current release runtime/project directory"
    if version is not None and not any(part in ACTIVE_PARTS for part in parts):
        return "CURRENT_RELEASE", "newest release, keep"
    if any(part in TOOL_PARTS for part in parts):
        return "TOOL_COPY", "vendor/tool/model copy"
    return "UNKNOWN", "ownership not established"


def _known_versions(parts):
    versions = []
    for part in parts:
        match = VERSION_DIR.search(part)
        if match:
            number = _version_number(match.group(0))
            try:
                versions.append(tuple(int(piece) for piece in number.split(".")))
            except ValueError:
                pass
    return versions


def _latest(root):
    versions = []
    for child in Path(root).iterdir():
        if child.is_dir():
            versions.extend(_known_versions([child.name.lower()]))
    return max(versions, default=None)


def scan(root, max_files=20000, max_seconds=60, large_bytes=50 * 1024 * 1024,
         hash_min_bytes=1024 * 1024):
    root = Path(root)
    latest = _latest(root)
    root_version = max(_known_versions([root.name.lower()]), default=None)
    if root_version and (latest is None or root_version > latest):
        latest = root_version
    started = time.monotonic()
    files = []
    skipped = 0
    truncated = False
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [name for name in dirnames if name.lower() not in SKIP_PARTS]
        if time.monotonic() - started > max_seconds:
            truncated = True
            break
        for filename in filenames:
            if len(files) >= max_files or time.monotonic() - started > max_seconds:
                truncated = True
                break
            path = Path(dirpath) / filename
            try:
                stat = path.stat()
            except OSError:
                skipped += 1
                continue
            if not path.is_file():
                skipped += 1
                continue
            relative = path.relative_to(root)
            ownership, reason = classify(Path(root.name) / relative, latest=latest)
            files.append({
                "path": relative.as_posix(),
                "bytes": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
                "ownership": ownership,
                "reason": reason,
            })
        if truncated:
            break
    return {"root_name": root.name, "files": files, "skipped": skipped,
            "truncated": truncated, "scan_seconds": round(time.monotonic() - started, 2)}


def duplicate_groups(files, root, min_bytes):
    root = Path(root)
    by_size = {}
    for row in files:
        if row["bytes"] >= min_bytes:
            by_size.setdefault(row["bytes"], []).append(row)
    groups = []
    for size, rows in by_size.items():
        if len(rows) < 2:
            continue
        by_hash = {}
        for row in rows:
            try:
                digest = _sha256(root / row["path"])
            except OSError:
                continue
            by_hash.setdefault(digest, []).append(row)
        for digest, same in by_hash.items():
            if len(same) >= 2:
                keep = sorted(same, key=lambda item: (
                    item["ownership"] not in {"ACTIVE_TASK", "CURRENT_RELEASE",
                                              "REFERENCED_EVIDENCE"},
                    item["mtime"], len(item["path"]), item["path"]))[0]
                groups.append({
                    "sha256": digest,
                    "bytes_each": size,
                    "count": len(same),
                    "keep": keep["path"],
                    "duplicates": [item["path"] for item in same if item is not keep],
                    "extra_bytes": size * (len(same) - 1),
                })
    groups.sort(key=lambda group: (-group["extra_bytes"], group["sha256"]))
    return groups


def build_report(root, max_files=20000, large_bytes=50 * 1024 * 1024,
                 stale_days=30, now=None, hash_min_bytes=1024 * 1024):
    root = Path(root)
    scan_result = scan(root, max_files=max_files, large_bytes=large_bytes)
    files = scan_result["files"]
    total = sum(row["bytes"] for row in files)
    by_owner = {}
    for row in files:
        bucket = by_owner.setdefault(row["ownership"],
                                     {"files": 0, "bytes": 0, "examples": []})
        bucket["files"] += 1
        bucket["bytes"] += row["bytes"]
        if len(bucket["examples"]) < 3:
            bucket["examples"].append(row["path"])

    now_ts = (now or datetime.now(timezone.utc)).timestamp()
    stale = [row for row in files
             if row["ownership"] in {"LOG", "CACHE"}
             and (now_ts - datetime.fromisoformat(row["mtime"]).timestamp())
             / 86400 >= stale_days]
    large = sorted([row for row in files if row["bytes"] >= large_bytes],
                   key=lambda row: (-row["bytes"], row["path"]))[:30]
    duplicates = duplicate_groups(files, root, min_bytes=hash_min_bytes)

    plan = []

    def add(action, ownership, paths, bytes_, note):
        plan.append({"action": action, "ownership": ownership,
                     "paths": sorted(paths)[:20], "path_count": len(paths),
                     "bytes": bytes_, "note": note,
                     "requires_confirmation": True,
                     "delete": False})

    trash = [row for row in files if row["ownership"] == "TRASH"]
    if trash:
        add("COPY_VERIFY_THEN_REVIEW", "TRASH", [row["path"] for row in trash],
            sum(row["bytes"] for row in trash),
            "copy into archive and verify SHA-256 before any manual cleanup")
    caches = [row for row in files if row["ownership"] == "CACHE"]
    if caches:
        add("COPY_VERIFY_THEN_REVIEW", "CACHE", [row["path"] for row in caches],
            sum(row["bytes"] for row in caches),
            "cache can be regenerated; keep a verified copy during review")
    if stale:
        add("ROTATE_LOG_AFTER_COPY", "LOG/CACHE", [row["path"] for row in stale],
            sum(row["bytes"] for row in stale),
            "older than %d days; copy-verify first" % stale_days)
    for group in duplicates:
        add("DEDUPE_REVIEW", "MIXED", group["duplicates"],
            group["extra_bytes"],
            "keep %s; only remove duplicates after user approval" % group["keep"])
    for row in large:
        if row["ownership"] in {"ACTIVE_TASK", "CURRENT_RELEASE", "REFERENCED_EVIDENCE",
                                "UNKNOWN"}:
            add("REVIEW_ONLY", row["ownership"], [row["path"]], row["bytes"],
                "active/unknown ownership: no automatic action")
    for row in files:
        if row["ownership"] == "UNKNOWN":
            add("REVIEW_ONLY", "UNKNOWN", [row["path"]], row["bytes"],
                "ownership not established; never auto-delete")

    copy_paths = {row["path"] for row in trash + caches + stale}
    dedupe_extra = 0
    for group in duplicates:
        if not any(path in copy_paths for path in group["duplicates"]):
            dedupe_extra += group["extra_bytes"]
    estimated_reclaim = (sum(row["bytes"] for row in trash + caches + stale)
                         + dedupe_extra)
    return {
        "schema": "agenthub.storage-report/1",
        "root_name": root.name,
        "policy": {
            "read_only": True, "delete": False, "move": False, "upload": False,
            "active_or_unknown_auto_delete": False,
            "requires_user_approval_for_any_cleanup": True,
            "estimated_reclaim_is_estimate": True,
        },
        "scan": {"files": len(files), "bytes": total,
                 "skipped": scan_result["skipped"],
                 "truncated": scan_result["truncated"],
                 "seconds": scan_result["scan_seconds"],
                 "limits": {"max_files": max_files,
                            "large_bytes": large_bytes}},
        "ownership": by_owner,
        "large_files": large,
        "duplicates": duplicates,
        "stale_logs": sorted([row["path"] for row in stale])[:50],
        "plan": plan,
        "estimated_reclaim_bytes": min(estimated_reclaim, total),
        "notes": ["plan is dry-run; every action requires explicit user approval",
                  "active or unknown ownership is never proposed for removal",
                  "no real file is copied or deleted by this report"],
    }
