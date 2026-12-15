"""All-or-nothing artifact delivery with per-file atomic publication.

The client writes into ``<run>/work``.  Declared artifacts are copied into a
private staging tree, verified there (path, size, hash, JSON schema/task ids)
while the public ``outputs`` tree is still untouched, and only then published
with ``os.replace``.  The verification manifest is written last, after every
published file has been re-hashed from its final location.

If any required artifact fails, nothing is published: a successful-looking
client process cannot turn a partial or tampered tree into a deliverable.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

from agenthub_workers.manifest import MAX_ARTIFACT_BYTES
from agenthub_workers.storage import atomic_write_json, sha256_file, utc_now


class DeliveryError(ValueError):
    pass


def _sha256_path(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative(relative):
    if not isinstance(relative, str) or not relative:
        raise DeliveryError("ARTIFACT_UNSAFE_PATH")
    path = Path(relative.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or ":" in relative:
        raise DeliveryError("ARTIFACT_UNSAFE_PATH")
    return path


def _is_link(path):
    path = Path(path)
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _source_path(work_dir, relative):
    work_dir = Path(work_dir).resolve()
    candidate = work_dir / _safe_relative(relative)
    current = candidate
    while True:
        if _is_link(current):
            raise DeliveryError("ARTIFACT_UNSAFE_PATH")
        if current == work_dir or current.parent == current:
            break
        current = current.parent
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise DeliveryError("ARTIFACT_UNSAFE_PATH") from exc
    if not resolved.is_relative_to(work_dir):
        raise DeliveryError("ARTIFACT_UNSAFE_PATH")
    if not resolved.is_file():
        raise DeliveryError("ARTIFACT_MISSING")
    if resolved.stat().st_size > MAX_ARTIFACT_BYTES:
        raise DeliveryError("ARTIFACT_TOO_LARGE")
    return resolved


def _copy_atomic(source, target):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp.%d" % os.getpid())
    with Path(source).open("rb") as reader, temp.open("xb") as writer:
        shutil.copyfileobj(reader, writer, length=65536)
        writer.flush()
        os.fsync(writer.fileno())
    os.replace(temp, target)
    return target


def _schema_ok(path, entry, task):
    if entry.get("schema") is None:
        return True, None
    try:
        with Path(path).open("r", encoding="utf-8-sig") as stream:
            document = json.load(stream)
        if not isinstance(document, dict):
            raise ValueError("artifact JSON must be an object")
        if document.get("schema") != entry["schema"]:
            raise ValueError("artifact schema mismatch")
        if document.get("task_id") != task["task_id"]:
            raise ValueError("artifact task_id mismatch")
        if document.get("run_id") != task["run_id"]:
            raise ValueError("artifact run_id mismatch")
    except (OSError, ValueError) as exc:
        return False, str(exc)
    return True, None


def _record(entry):
    return {
        "path": entry["path"], "required": entry.get("required", True),
        "present": False, "sha256": None, "bytes": None,
        "hash_match": None, "schema": entry.get("schema"),
        "schema_match": None, "verified": False, "reason": None,
    }


def stage_and_publish(run_root, expected, task, *, work_dir):
    run_root = Path(run_root).resolve()
    staging = run_root / ".publish" / str(task.get("attempt_id") or "attempt")
    backup = staging / "_backup"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    outputs = run_root / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    records = []
    staged = {}
    all_ok = True
    failure = None

    for entry in expected:
        record = _record(entry)
        records.append(record)
        relative = entry["path"]
        try:
            source = _source_path(work_dir, relative)
            staged_path = staging / "files" / relative
            _copy_atomic(source, staged_path)
        except DeliveryError as exc:
            record["reason"] = str(exc)
            if entry.get("required", True):
                all_ok = False
            continue
        except OSError as exc:
            record["reason"] = "ARTIFACT_IO_ERROR"
            record["detail"] = str(exc)[:200]
            if entry.get("required", True):
                all_ok = False
            continue
        record["present"] = True
        record["bytes"] = staged_path.stat().st_size
        record["sha256"] = _sha256_path(staged_path)
        expected_hash = entry.get("sha256")
        if expected_hash is not None:
            record["hash_match"] = record["sha256"].lower() == str(expected_hash).lower()
            if not record["hash_match"]:
                record["reason"] = "ARTIFACT_HASH_MISMATCH"
                if entry.get("required", True):
                    all_ok = False
                continue
        if entry.get("schema") is not None:
            ok, detail = _schema_ok(staged_path, entry, task)
            record["schema_match"] = ok
            if not ok:
                record["reason"] = "ARTIFACT_SCHEMA_INVALID"
                record["schema_detail"] = detail
                if entry.get("required", True):
                    all_ok = False
                continue
        record["verified"] = True
        staged[relative] = {"path": staged_path, "sha256": record["sha256"],
                            "bytes": record["bytes"]}

    if not all_ok:
        reason = next((item["reason"] for item in records if item.get("reason")),
                      "ARTIFACT_MISSING")
        shutil.rmtree(staging, ignore_errors=True)
        return {"verified": False, "artifacts": records, "published": [],
                "reason": reason, "atomic": True, "staging_discarded": True}

    published = []
    moved_backups = []
    try:
        for relative, info in staged.items():
            target = outputs / relative
            if _is_link(target):
                raise DeliveryError("ARTIFACT_UNSAFE_PATH")
            if target.exists():
                backup_path = backup / relative
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(target, backup_path)
                moved_backups.append(relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(info["path"], target)
            published.append(relative)
        for relative in published:
            target = outputs / relative
            if _sha256_path(target) != staged[relative]["sha256"]:
                raise DeliveryError("ARTIFACT_PUBLISH_HASH_MISMATCH")
    except (OSError, DeliveryError) as exc:
        failure = str(exc)
        for relative in published:
            target = outputs / relative
            try:
                if target.is_file():
                    target.unlink()
            except OSError:
                pass
        for relative in moved_backups:
            backup_path = backup / relative
            try:
                if backup_path.is_file():
                    target = outputs / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(backup_path, target)
            except OSError:
                pass
        shutil.rmtree(staging, ignore_errors=True)
        reason = "ARTIFACT_UNSAFE_PATH" if "nsafe" in failure else (
            "ARTIFACT_PUBLISH_HASH_MISMATCH" if "HASH" in failure else "ARTIFACT_PUBLISH_FAILED")
        for record in records:
            if record["present"] and record["reason"] is None:
                record["verified"] = False
                record["reason"] = reason
        return {"verified": False, "artifacts": records, "published": [],
                "reason": reason, "detail": failure[:300], "atomic": True,
                "staging_discarded": True}

    receipt = {
        "schema": "agenthub.k01.artifact-publication/1",
        "task_id": task["task_id"], "run_id": task["run_id"],
        "attempt_id": task["attempt_id"],
        "atomicity": "stage_verify_publish_reverify",
        "verified": True,
        "policy": "fail_before_publish",
        "published": [{"path": item, "sha256": staged[item]["sha256"],
                       "bytes": staged[item]["bytes"]} for item in published],
        "backups": moved_backups,
        "published_at": utc_now(),
        "test_only": not bool(task.get("real_mode")),
    }
    atomic_write_json(run_root / "artifact_publication.json", receipt)
    shutil.rmtree(staging, ignore_errors=True)
    return {"verified": True, "artifacts": records, "published": published,
            "reason": None, "atomic": True, "receipt": "artifact_publication.json",
            "staging_discarded": True}


def verify_published(run_root, expected, task):
    """Independent re-verification of the public tree (never trusts a receipt)."""
    outputs = Path(run_root).resolve() / "outputs"
    records = []
    all_ok = True
    for entry in expected:
        record = _record(entry)
        target = outputs / entry["path"]
        try:
            if _is_link(target) or not target.is_file():
                raise DeliveryError("ARTIFACT_MISSING")
            record["present"] = True
            record["bytes"] = target.stat().st_size
            record["sha256"] = sha256_file(target)
            expected_hash = entry.get("sha256")
            if expected_hash is not None:
                record["hash_match"] = record["sha256"].lower() == str(expected_hash).lower()
                if not record["hash_match"]:
                    raise DeliveryError("ARTIFACT_HASH_MISMATCH")
            if entry.get("schema") is not None:
                ok, detail = _schema_ok(target, entry, task)
                record["schema_match"] = ok
                if not ok:
                    record["schema_detail"] = detail
                    raise DeliveryError("ARTIFACT_SCHEMA_INVALID")
            record["verified"] = True
        except DeliveryError as exc:
            record["reason"] = str(exc)
            if entry.get("required", True):
                all_ok = False
        records.append(record)
    return {"verified": all_ok, "artifacts": records,
            "reason": None if all_ok else next(
                (item["reason"] for item in records if item.get("reason")), "ARTIFACT_MISSING")}
