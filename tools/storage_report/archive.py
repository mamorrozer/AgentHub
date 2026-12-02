# -*- coding: utf-8 -*-
"""Copy-verify-restore primitives.  Copy is atomic-ish and verified by hash.

No function deletes or moves the source.  A failed verification removes only
the verified copy this function just created.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _record(path, archive_path):
    return {
        "schema": "agenthub.storage-copy/1",
        "source_name": Path(path).name,
        "archive_name": Path(archive_path).name,
        "bytes": Path(path).stat().st_size,
        "sha256": _sha256(path),
        "copied_at": datetime.now(timezone.utc).isoformat(),
        "verified": False,
    }


def copy_verify(source, dest_dir, *, name=None):
    """Copy one file, verify size+hash, return a manifest record."""
    source = Path(source)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / (name or source.name)
    if target.exists():
        target = dest_dir / ("%s.%s" % (target.stem, uuid.uuid4().hex[:8]))
    record = _record(source, target)
    try:
        shutil.copy2(source, target)
        copied = Path(target)
        if copied.stat().st_size != record["bytes"] or _sha256(copied) != record["sha256"]:
            copied.unlink(missing_ok=True)
            return dict(record, verified=False, error="VERIFY_MISMATCH",
                        archive_path=None)
    except OSError as exc:
        Path(target).unlink(missing_ok=True)
        return dict(record, verified=False, error=type(exc).__name__,
                    archive_path=None)
    return dict(record, verified=True, archive_path=str(target))


def write_manifest(record, manifest_path):
    manifest = Path(manifest_path)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(record, ensure_ascii=False, indent=2,
                                   sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def restore_verified(record_or_path, target_dir):
    """Restore a verified copy to ``target_dir`` and verify the restored hash."""
    if isinstance(record_or_path, (str, Path)):
        record = json.loads(Path(record_or_path).read_text(encoding="utf-8"))
    else:
        record = record_or_path
    if not record.get("verified") or not record.get("archive_path"):
        return {"restored": False, "error": "UNVERIFIED_RECORD"}
    archive = Path(record["archive_path"])
    if not archive.is_file():
        return {"restored": False, "error": "ARCHIVE_MISSING"}
    if _sha256(archive) != record["sha256"]:
        return {"restored": False, "error": "ARCHIVE_HASH_MISMATCH"}
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / record["source_name"]
    if target.exists():
        return {"restored": False, "error": "TARGET_EXISTS"}
    shutil.copy2(archive, target)
    if _sha256(target) != record["sha256"]:
        target.unlink(missing_ok=True)
        return {"restored": False, "error": "RESTORE_HASH_MISMATCH"}
    return {"restored": True, "target": str(target),
            "bytes": record["bytes"], "sha256": record["sha256"]}


def render_plan(report):
    lines = ["# 存储 dry-run 报告", "",
             "只读扫描；**没有删除、移动或上传**。任何清理都需要用户单独批准。", "",
             "| 归属 | 文件 | 字节 | 示例 |", "| --- | --- | --- | --- |"]
    for owner, bucket in sorted(report["ownership"].items()):
        lines.append("| %s | %d | %d | %s |" % (
            owner, bucket["files"], bucket["bytes"],
            "; ".join(bucket["examples"])))
    lines += ["", "## Dry-run 建议", "",
              "| 动作 | 归属 | 文件数 | 字节 | 说明 |",
              "| --- | --- | --- | --- | --- |"]
    for item in report["plan"]:
        lines.append("| %s | %s | %d | %d | %s |" % (
            item["action"], item["ownership"], item["path_count"],
            item["bytes"], item["note"]))
    lines += ["", "估计可回收（仅供评估）：%d 字节" % report["estimated_reclaim_bytes"],
              "重复组：%d；大文件：%d；过期日志：%d" %
              (len(report["duplicates"]), len(report["large_files"]),
               len(report["stale_logs"])), ""]
    return "\n".join(lines)
