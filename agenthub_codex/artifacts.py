"""Atomic artifact publishing for Codex workers.

Why this exists: a client writes into ``work/``; verification reads
``outputs/``.  A naive copy loop leaves half a deliverable visible when the
second required file is missing - the historical "one of two files landed"
bug.  Publishing here is all-or-nothing:

1. every declared artifact is copied into ``outputs/.staging-<id>/`` and hashed;
2. any required file missing, unsafe path, or hash mismatch aborts the whole
   publish (nothing becomes visible);
3. only then are the files moved into ``outputs/`` with ``os.replace``, and an
   existing target refuses the publish unless ``overwrite`` is explicit;
4. a failed move is rolled back file by file; leftovers go to ``quarantine/``
   and the result says ``rollback`` truthfully (never a fake success).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "agenthub.codex.artifact-publish/1"

_SENSITIVE = ("auth", "credential", "token", "cookie", "secret", "password",
              ".env", "id_rsa")


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_relative(value):
    if not isinstance(value, str) or not value:
        return None
    text = value.replace("\\", "/")
    path = Path(text)
    if path.is_absolute() or ".." in path.parts:
        return None
    lowered = text.lower()
    if any(marker in lowered for marker in _SENSITIVE):
        return None
    return path


def _fsync_file(path):
    try:
        with open(path, "rb+") as stream:
            os.fsync(stream.fileno())
    except (OSError, ValueError):
        pass


def quarantine(run_root, staging_dir, *, label="publish"):
    run_root = Path(run_root)
    target = run_root / "quarantine" / ("%s-%s" % (_stamp(), label))
    if staging_dir and Path(staging_dir).exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(str(staging_dir), str(target))
            return str(target)
        except OSError:
            shutil.copytree(str(staging_dir), str(target), dirs_exist_ok=True)
            shutil.rmtree(str(staging_dir), ignore_errors=True)
            return str(target)
    return None


def publish(run_root, expected, *, overwrite=False, source_root=None):
    """Publish declared artifacts from ``source_root`` (default ``work/``).

    ``source_root`` lets a session use one stable workspace while the run's own
    directory only holds evidence, request and outputs.
    """
    run_root = Path(run_root)
    work = Path(source_root) if source_root is not None else run_root / "work"
    outputs = run_root / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    publish_id = uuid.uuid4().hex[:12]
    staging = outputs / (".staging-" + publish_id)
    staging.mkdir(parents=True, exist_ok=True)

    records = []
    failures = []
    for entry in expected or []:
        entry = dict(entry) if isinstance(entry, dict) else {"path": entry}
        relative = safe_relative(entry.get("path"))
        record = {
            "path": entry.get("path"), "required": bool(entry.get("required", True)),
            "present": False, "sha256": None, "bytes": None,
            "hash_match": None, "published": False, "reason": None,
        }
        if relative is None:
            record["reason"] = "ARTIFACT_UNSAFE_PATH"
            failures.append(record)
            records.append(record)
            continue
        source = work / relative
        if not source.is_file() or source.is_symlink():
            record["reason"] = "ARTIFACT_MISSING"
            if record["required"]:
                failures.append(record)
            records.append(record)
            continue
        try:
            staged = staging / relative
            staged.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, staged)
            _fsync_file(staged)
            digest = _sha256(staged)
        except OSError as exc:
            record["reason"] = "ARTIFACT_COPY_FAILED"
            record["detail"] = str(exc)[:200]
            failures.append(record)
            records.append(record)
            continue
        record.update({"present": True, "sha256": digest,
                       "bytes": staged.stat().st_size})
        expected_sha = entry.get("sha256")
        if expected_sha:
            record["hash_match"] = digest.lower() == str(expected_sha).lower()
            if not record["hash_match"]:
                record["reason"] = "ARTIFACT_HASH_MISMATCH"
                failures.append(record)
        records.append(record)

    if failures:
        quarantined = quarantine(run_root, staging, label="failed-" + publish_id)
        return {
            "schema": SCHEMA, "ok": False,
            "reason_code": failures[0]["reason"] or "ARTIFACT_PUBLISH_FAILED",
            "publish_id": publish_id, "published": [], "artifacts": records,
            "quarantined": quarantined, "rollback": None,
            "detail": "nothing was published; %d artifact problem(s)" % len(failures),
        }

    # Existing targets refuse the publish before anything moves.
    conflicts = []
    for record in records:
        if not record["present"]:
            continue
        target = outputs / safe_relative(record["path"])
        if target.exists() and not overwrite:
            conflicts.append(record["path"])
    if conflicts:
        quarantined = quarantine(run_root, staging, label="conflict-" + publish_id)
        return {
            "schema": SCHEMA, "ok": False,
            "reason_code": "ARTIFACT_ALREADY_EXISTS",
            "publish_id": publish_id, "published": [], "artifacts": records,
            "quarantined": quarantined, "rollback": None,
            "detail": "existing outputs would be overwritten: %s" % ", ".join(conflicts),
        }

    backups = {}
    published = []
    try:
        for record in records:
            if not record["present"]:
                continue
            relative = safe_relative(record["path"])
            target = outputs / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and overwrite:
                backup = run_root / "quarantine" / ("backup-" + publish_id) / relative
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(target, backup)
                backups[str(relative)] = backup
            os.replace(str(staging / relative), str(target))
            record["published"] = True
            published.append(str(relative))
        shutil.rmtree(str(staging), ignore_errors=True)
        return {
            "schema": SCHEMA, "ok": True, "reason_code": "OK",
            "publish_id": publish_id, "published": published,
            "artifacts": records, "quarantined": None, "rollback": None,
        }
    except OSError as exc:
        rollback = {"attempted": True, "restored": [], "removed": [], "failed": []}
        for relative in published:
            target = outputs / relative
            try:
                target.unlink()
                rollback["removed"].append(relative)
            except OSError:
                rollback["failed"].append(relative)
        for relative, backup in backups.items():
            try:
                shutil.copyfile(backup, outputs / relative)
                rollback["restored"].append(relative)
            except OSError:
                rollback["failed"].append(relative)
        quarantined = quarantine(run_root, staging, label="rollback-" + publish_id)
        return {
            "schema": SCHEMA, "ok": False, "reason_code": "ARTIFACT_PUBLISH_ROLLED_BACK",
            "publish_id": publish_id, "published": [], "artifacts": records,
            "quarantined": quarantined, "rollback": rollback,
            "detail": str(exc)[:200],
        }
