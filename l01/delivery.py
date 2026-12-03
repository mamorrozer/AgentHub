"""Atomic project delivery for worker artifacts.

Adapters publish a verified tree under the run's `outputs/`.  This step copies
that tree into the user's project as one batch:

1. every declared artifact is staged and hashed;
2. the project target must not have changed since the run started;
3. existing files are backed up, all staged files are replaced, then re-hashed;
4. any failure restores the complete pre-run project tree.

A partial set is never made visible.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path

SENSITIVE = ("auth", "credential", "token", "cookie", "secret", "password",
             ".env", "id_rsa")


class DeliveryError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_relative(value) -> str | None:
    text = str(value or "").replace("\\", "/")
    if not text:
        return None
    path = Path(text)
    if path.is_absolute() or ".." in path.parts or ":" in text or "\x00" in text:
        return None
    if any(marker in text.lower() for marker in SENSITIVE):
        return None
    return text


def snapshot(project: Path, expected) -> dict:
    project = Path(project).resolve()
    out = {}
    for entry in expected or []:
        rel = entry.get("path") if isinstance(entry, dict) else entry
        rel = safe_relative(rel)
        if rel is None:
            continue
        target = project / rel
        out[rel] = sha256_file(target) if target.is_file() and not target.is_symlink() else None
    return out


def _expected_paths(expected) -> list[dict]:
    out = []
    for entry in expected or []:
        if isinstance(entry, str):
            entry = {"path": entry, "required": True}
        item = dict(entry)
        rel = safe_relative(item.get("path"))
        if rel is None:
            raise DeliveryError("ARTIFACT_UNSAFE_PATH")
        item["path"] = rel
        out.append(item)
    return out


def publish(project: Path, run_root: Path, expected, *, before=None, overwrite=True) -> dict:
    """Publish all declared artifacts from `run_root/outputs` into the project."""
    project = Path(project).resolve()
    run_root = Path(run_root).resolve()
    outputs = (run_root / "outputs").resolve()
    entries = _expected_paths(expected)
    before = dict(before or {})
    publish_id = uuid.uuid4().hex[:12]
    staging = project / ".agenthub_personal" / "tmp" / ("l01-publish-" + publish_id)
    backups = project / ".agenthub_personal" / "tmp" / ("l01-backup-" + publish_id)
    records = []
    failures = []
    staged = []
    try:
        for item in entries:
            rel = item["path"]
            source = (outputs / rel).resolve()
            record = {"path": rel, "required": bool(item.get("required", True)),
                      "present": False, "sha256": None, "bytes": None,
                      "verified": False, "reason": None}
            records.append(record)
            if not source.is_relative_to(outputs) or not source.is_file() or source.is_symlink():
                record["reason"] = "ARTIFACT_MISSING"
                if record["required"]:
                    failures.append(record)
                continue
            target = project / rel
            if target.is_symlink():
                record["reason"] = "ARTIFACT_UNSAFE_PATH"
                if record["required"]:
                    failures.append(record)
                continue
            current = sha256_file(target) if target.is_file() else None
            if current != before.get(rel):
                record["reason"] = "PROJECT_ARTIFACT_CHANGED_DURING_RUN"
                if record["required"]:
                    failures.append(record)
                continue
            stage = staging / rel
            stage.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, stage)
            digest = sha256_file(stage)
            if item.get("sha256") and digest.lower() != str(item["sha256"]).lower():
                record["reason"] = "ARTIFACT_HASH_MISMATCH"
                if record["required"]:
                    failures.append(record)
                continue
            record.update({"present": True, "sha256": digest,
                           "bytes": stage.stat().st_size, "verified": True})
            staged.append((rel, stage, target, digest))
    except OSError as exc:
        return {"schema": "agenthub.l01.artifact-publish/1", "ok": False,
                "reason_code": "ARTIFACT_IO_ERROR", "detail": str(exc)[:300],
                "publish_id": publish_id, "artifacts": records,
                "published": [], "rollback": None, "quarantine": str(staging)}

    if failures:
        reason = failures[0].get("reason") or "ARTIFACT_MISSING"
        return {"schema": "agenthub.l01.artifact-publish/1", "ok": False,
                "reason_code": reason, "publish_id": publish_id,
                "artifacts": records, "published": [], "rollback": None,
                "quarantine": str(staging),
                "detail": "nothing was published; %d declared artifact problem(s)" % len(failures)}

    moved = []
    written = []
    try:
        for rel, stage, target, digest in staged:
            if target.is_file():
                if not overwrite:
                    raise DeliveryError("ARTIFACT_ALREADY_EXISTS")
                backup = backups / rel
                backup.parent.mkdir(parents=True, exist_ok=True)
                os.replace(target, backup)
                moved.append(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage, target)
            written.append((rel, target, digest))
        for rel, target, digest in written:
            if sha256_file(target).lower() != digest.lower():
                raise DeliveryError("ARTIFACT_PUBLISH_VERIFY_FAILED")
    except (OSError, DeliveryError) as exc:
        rollback = {"attempted": True, "removed": [], "restored": [], "failed": []}
        for rel, target, _digest in reversed(written):
            try:
                target.unlink(missing_ok=True)
                rollback["removed"].append(rel)
            except OSError:
                rollback["failed"].append(rel)
        for rel in reversed(moved):
            backup = backups / rel
            try:
                if backup.is_file():
                    target = project / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(backup, target)
                    rollback["restored"].append(rel)
            except OSError:
                rollback["failed"].append(rel)
        return {"schema": "agenthub.l01.artifact-publish/1", "ok": False,
                "reason_code": ("ARTIFACT_ALREADY_EXISTS"
                                if "ALREADY_EXISTS" in str(exc)
                                else "ARTIFACT_PUBLISH_ROLLED_BACK"),
                "publish_id": publish_id, "artifacts": records, "published": [],
                "rollback": rollback, "detail": str(exc)[:300],
                "quarantine": str(staging)}
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        if backups.is_dir():
            shutil.rmtree(backups, ignore_errors=True)

    for record in records:
        record["verified"] = record.get("present") is True and record.get("reason") is None
    return {"schema": "agenthub.l01.artifact-publish/1", "ok": True, "reason_code": "OK",
            "publish_id": publish_id, "artifacts": records,
            "published": [{"path": rel, "sha256": digest}
                          for rel, _target, digest in written],
            "rollback": None, "quarantine": None}


def verify_project(project: Path, expected) -> dict:
    project = Path(project).resolve()
    records = []
    ok = True
    for item in _expected_paths(expected):
        rel = item["path"]
        target = project / rel
        record = {"path": rel, "present": target.is_file() and not target.is_symlink(),
                  "verified": False, "sha256": None, "reason": None}
        if not record["present"]:
            record["reason"] = "ARTIFACT_MISSING"
            ok = False if item.get("required", True) else ok
        elif item.get("sha256") and sha256_file(target).lower() != str(item["sha256"]).lower():
            record["reason"] = "ARTIFACT_HASH_MISMATCH"
            ok = False if item.get("required", True) else ok
        else:
            record["verified"] = True
            record["sha256"] = sha256_file(target)
        records.append(record)
    return {"schema": "agenthub.l01.artifact-verify/1", "ok": ok,
            "reason_code": "OK" if ok else "ARTIFACT_VERIFY_FAILED", "artifacts": records}


def write_receipt(path: Path, document: dict) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path
