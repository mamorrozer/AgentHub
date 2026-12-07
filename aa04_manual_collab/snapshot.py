# -*- coding: utf-8 -*-
"""Freeze a delivery into a run-level evidence snapshot inside this workspace.

A live task folder is not a museum: it gets rewritten by later runs, by the
owner, by other agents.  A receipt that only points at ``lab/.../RESULT.json``
loses its ability to be re-checked the moment that file changes.  So a backfill
receipt can be bound to a *snapshot*: the original result bytes, the artifact
digest list, and (within size caps) the artifact bytes themselves, all copied
here and sealed with SHA256SUMS.

This is copying evidence, not writing into the task.  Nothing here modifies the
source tree.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from . import SCHEMA_SNAPSHOT, util

DEFAULT_MAX_FILE = 2 * 1024 * 1024       # 2 MiB per file
DEFAULT_MAX_TOTAL = 24 * 1024 * 1024     # 24 MiB per snapshot


def snapshot_dir(root, batch_id: str, task_id: str, run_id: str) -> Path:
    return Path(root) / "snapshots" / util.slug(batch_id) / util.slug(task_id) / \
        util.slug(run_id, 64)


def _write_sums(folder: Path) -> Path:
    rows = []
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.name != "SHA256SUMS":
            rows.append("%s  %s" % (util.sha256_file(path),
                                    path.relative_to(folder).as_posix()))
    target = folder / "SHA256SUMS"
    target.write_text("\n".join(rows) + ("\n" if rows else ""), encoding="utf-8",
                      newline="\n")
    return target


def verify_folder(folder) -> dict:
    """Recompute every shadowed digest; a snapshot that drifted is not evidence."""
    folder = Path(folder)
    sums = folder / "SHA256SUMS"
    rows, bad = [], []
    if not sums.is_file():
        return {"ok": False, "reason": "SHA256SUMS missing", "entries": 0,
                "mismatches": []}
    for line in sums.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        digest, _, name = line.partition("  ")
        target = folder / name.strip()
        actual = util.sha256_file(target) if target.is_file() else ""
        rows.append(name.strip())
        if actual != digest.strip():
            bad.append({"path": name.strip(), "declared": digest.strip(),
                        "actual": actual})
    return {"ok": not bad, "entries": len(rows), "mismatches": bad}


def freeze(root, batch: dict, task: dict, source_path, rows: list[dict], *,
           delivery_root: str, run_id: str = "", result_schema: str = "",
           result_status: str = "", max_file: int = DEFAULT_MAX_FILE,
           max_total: int = DEFAULT_MAX_TOTAL, label: str = "",
           baseline_paths: list | None = None,
           baseline_root: str = "") -> dict:
    """Copy the result and (size-capped) artifacts into ``snapshots/``."""
    source = Path(source_path).resolve()
    run = util.slug(run_id or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), 64)
    folder = snapshot_dir(root, batch["batch_id"], task["task_id"], run)
    folder.mkdir(parents=True, exist_ok=True)

    qualified = []
    total = 0
    for row in rows:
        rel = util.norm_rel(row["path"])
        src = Path(delivery_root) / rel
        entry = {"path": rel, "sha256": str(row.get("sha256") or ""),
                 "bytes": src.stat().st_size if src.is_file() else None,
                 "copied": False, "archive_path": ""}
        if not entry["sha256"] and src.is_file():
            entry["sha256"] = util.sha256_file(src)
        if src.is_file() and entry["bytes"] <= max_file and \
                total + entry["bytes"] <= max_total:
            target = folder / "files" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
            entry["copied"] = True
            entry["archive_path"] = target.relative_to(folder).as_posix()
            total += entry["bytes"]
        elif src.is_file():
            entry["skip_reason"] = "larger than the snapshot cap"
        else:
            entry["skip_reason"] = "file not found at freeze time"
        qualified.append(entry)

    shutil.copyfile(source, folder / "RESULT.source.json")
    artifact_digest = util.digest_manifest(
        [{"path": r["path"], "sha256": r["sha256"]} for r in qualified])
    binding_digest = artifact_digest
    if baseline_paths:
        from . import baseline as baseline_mod
        binding = baseline_mod.compute_paths(batch, baseline_root or "project",
                                             list(baseline_paths))
        binding_digest = binding["digest"]
    record = {
        "schema": SCHEMA_SNAPSHOT,
        "batch_id": batch["batch_id"],
        "task_id": task["task_id"],
        "run_id": run,
        "folder": str(folder),
        "label": label or task["title"],
        "created_at": util.now_iso(),
        "source": {
            "path": str(source),
            "sha256": util.sha256_file(folder / "RESULT.source.json"),
            "bytes": (folder / "RESULT.source.json").stat().st_size,
            "schema": result_schema,
            "status": result_status,
            "mtime_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                       time.gmtime(source.stat().st_mtime)),
        },
        "baseline_digest": binding_digest,
        "artifact_digest": artifact_digest,
        "baseline_paths": list(baseline_paths or []),
        "baseline_root": baseline_root or "project",
        "artifact_count": len(qualified),
        "copied_count": sum(1 for r in qualified if r["copied"]),
        "caps": {"max_file_bytes": max_file, "max_total_bytes": max_total},
        "bytes_copied": total,
        "nature": ("observation of an existing delivery at a point in time; "
                   "it grants no write authority and proves nothing about the "
                   "live folder afterwards"),
    }
    util.write_json(folder / "SNAPSHOT.json", record)
    util.write_json(folder / "ARTIFACTS.json", {"schema": "aa04.snapshot-artifacts/1",
                                                "rows": qualified})
    util.write_json(folder / "SOURCE.json", {
        "schema": "aa04.snapshot-source/1",
        "original_path": str(source),
        "original_sha256": record["source"]["sha256"],
        "batch_id": batch["batch_id"], "task_id": task["task_id"], "run_id": run,
        "copy": "RESULT.source.json",
        "note": "原始回传位置与摘要；副本在本目录内，事务外不可修改",
    })
    _write_sums(folder)
    return record


def load(root, batch_id: str, task_id: str, run_id: str = "") -> dict | None:
    base = Path(root) / "snapshots" / util.slug(batch_id) / util.slug(task_id)
    if not base.is_dir():
        return None
    if run_id:
        candidates = [snapshot_dir(root, batch_id, task_id, run_id)]
    else:
        candidates = sorted([p for p in base.iterdir() if p.is_dir()])
    for folder in reversed(candidates):
        record = util.read_json(folder / "SNAPSHOT.json")
        if isinstance(record, dict) and record.get("run_id"):
            record["folder"] = str(folder)
            record["artifacts"] = (util.read_json(folder / "ARTIFACTS.json") or {}).get("rows", [])
            return record
    return None
