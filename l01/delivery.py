"""Controlled project delivery for worker artifacts.

All-or-nothing, but with the ordering the W07 review demanded:

1. **Validate before any write.** Every declared name is checked as a name
   first (traversal, absolute / UNC / device paths, alternate data streams,
   reserved device names and characters, trailing dots or spaces, protected
   prefixes, case-insensitive duplicates and file/directory conflicts).  The
   declared set can never be wider than the approved set, and the protected
   set can never be narrower than ``PROTECTED_DEFAULTS``.
2. **Stage in an isolated directory.** Bytes are copied into a staging
   directory that is *outside* the project (or, when the run root lives inside
   the project, a sibling ``.agenthub-publish-<id>`` directory), hashed there,
   and only then considered for publication.  A staging directory is created
   exclusively, so a pre-existing link cannot be followed.
3. **Pin, then write.** For each target the whole directory chain is opened
   and held with a share mode that denies delete/rename (``agenthub_workers.
   fs_security.pin_target``), which closes the check-then-use window; the
   target's existing bytes must still match the pre-run snapshot, and an
   existing hard link or reparse point refuses the artifact.
4. **Re-read the final path from a handle.** After each replace the real path
   is read from a Win32 file handle and compared with the expected path, and
   the bytes are re-hashed.  Any mismatch rolls the whole batch back.
5. **Failure never damages the project.** Replaced files are removed and
   backups restored; if that rollback cannot be proven the result says so and
   the staged bytes stay in quarantine for a human.

This module does not claim complete OS isolation.  It enforces name
validation plus reparse/hard-link detection plus handle-pinned directory
chains; a same-user process can still rewrite file contents between the
replace and the hash check (detected and rolled back), and kernel-level
attacks are out of scope.  See ``DELIVERY_SECURITY_CONTRACT.json``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path

from agenthub_workers import fs_security as fs

SENSITIVE = ("auth", "credential", "token", "cookie", "secret", "password",
             ".env", "id_rsa")

SCHEMA = "agenthub.l01.artifact-publish/1"
VERIFY_SCHEMA = "agenthub.l01.artifact-verify/1"
POLICY = "validate_then_stage_outside_then_pin_and_replace"
SECURITY_VERSION = 1


class DeliveryError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_relative(value) -> str | None:
    """Legacy helper kept for callers that only need a string refusal.

    The authoritative check is ``fs_security.check_relative``; this wrapper
    preserves the historical "returns None instead of raising" contract.
    """
    try:
        text = fs.check_relative(value, label="path")
    except fs.PathSafetyError:
        return None
    if any(marker in text.lower() for marker in SENSITIVE):
        return None
    return text


def _sensitive(rel: str) -> bool:
    return any(marker in rel.lower() for marker in SENSITIVE)


def _expected_entries(expected) -> list[dict]:
    entries = []
    for item in expected or []:
        if isinstance(item, str):
            item = {"path": item, "required": True}
        if not isinstance(item, dict):
            raise DeliveryError("ARTIFACT_UNSAFE_PATH")
        entry = dict(item)
        entry["path"] = fs.check_relative(entry.get("path"), label="expected_artifacts")
        entry["required"] = bool(entry.get("required", True))
        entries.append(entry)
    if not entries:
        raise DeliveryError("ARTIFACT_SET_EMPTY")
    return entries


def _declared_paths(expected, protected_paths, approved_paths) -> list[dict]:
    entries = _expected_entries(expected)
    protected = fs.union_protected(protected_paths)
    rels = fs.check_declared_set([item["path"] for item in entries],
                                 protected=protected)
    if approved_paths is not None:
        approved = set()
        for item in approved_paths:
            rel = item.get("path") if isinstance(item, dict) else item
            approved.add(fs.check_relative(rel, label="approved_outputs").casefold())
        for rel in rels:
            if rel.casefold() not in approved:
                raise DeliveryError("ARTIFACT_NOT_APPROVED")
    for entry, rel in zip(entries, rels):
        if _sensitive(rel):
            raise DeliveryError("ARTIFACT_SENSITIVE_NAME")
        entry["path"] = rel
    return entries


def _target_state(target: Path) -> dict:
    """Inspect a target without following links (no read through a junction)."""
    info = fs._lstat(target)
    if info is None:
        return {"exists": False, "hash": None, "reparse": None, "nlink": 0}
    kind = fs.reparse_kind(target)
    if kind is not None:
        return {"exists": True, "hash": None, "reparse": kind,
                "nlink": int(getattr(info, "st_nlink", 0) or 0)}
    if not os.path.isfile(str(target)):
        return {"exists": True, "hash": None, "reparse": None,
                "nlink": int(getattr(info, "st_nlink", 0) or 0)}
    if int(getattr(info, "st_nlink", 0) or 0) > 1:
        # Reading through a hard link reads a file that also lives elsewhere;
        # the content is not recorded and the publish step refuses to replace it.
        return {"exists": True, "hash": None, "reparse": None,
                "nlink": int(info.st_nlink), "hardlink": True}
    try:
        return {"exists": True, "hash": sha256_file(target), "reparse": None,
                "nlink": 1}
    except OSError:
        return {"exists": True, "hash": None, "reparse": None, "nlink": 0}


def snapshot(project: Path, expected) -> dict:
    project = Path(project).resolve()
    out = {}
    for entry in expected or []:
        rel = entry.get("path") if isinstance(entry, dict) else entry
        try:
            rel = fs.check_relative(rel, label="expected_artifacts")
        except fs.PathSafetyError:
            continue
        out[rel] = _target_state(project / rel)["hash"]
    return out


def _choose_staging_parent(project: Path, run_root: Path, publish_id: str):
    """Pick a directory that is provably outside the project (same volume)."""
    run_candidate = Path(run_root) / "publish-staging"
    if not fs.containment(project, run_candidate) and run_candidate.is_dir():
        return run_candidate, "l01-stage-" + publish_id
    # The run root is inside the project (the normal U01 layout). Use a
    # sibling of the project so staged vendor bytes never live inside the
    # tree they are about to modify.
    return Path(project).parent, ".agenthub-publish-" + publish_id


def _write_stage(stage: Path, source: Path) -> str:
    """Exclusive create + fsync; refuses to follow an existing link."""
    digest = hashlib.sha256()
    with open(source, "rb") as reader:
        with open(stage, "xb") as writer:
            for chunk in iter(lambda: reader.read(65536), b""):
                digest.update(chunk)
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
    actual = sha256_file(stage)
    if actual != digest.hexdigest():
        raise DeliveryError("ARTIFACT_STAGE_HASH_MISMATCH")
    return actual


def _quarantine(staging: Path, publish_id: str, reason: str, records: list,
                detail: str = "") -> str | None:
    """Keep staged bytes for a human; never delete evidence of a refusal."""
    try:
        staging.mkdir(parents=True, exist_ok=True)
        document = {"schema": "agenthub.l01.publish-quarantine/1",
                    "publish_id": publish_id, "reason_code": reason,
                    "detail": str(detail)[:500],
                    "staged": [{"path": item.get("path"), "sha256": item.get("sha256")}
                               for item in records if item.get("present")],
                    "note": "nothing was published; inspect before retrying"}
        (staging / "QUARANTINE.json").write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    return str(staging)


def publish(project: Path, run_root: Path, expected, *, before=None,
            overwrite=True, protected_paths=None, approved_paths=None,
            allow_hardlink=False, staging_root=None) -> dict:
    """Publish every declared artifact from ``run_root/outputs``, or nothing."""
    project = Path(project).resolve()
    run_root = Path(run_root).resolve()
    outputs = (run_root / "outputs").resolve()
    publish_id = uuid.uuid4().hex[:12]
    records: list[dict] = []
    staging = None
    staging_pin = None
    pins: list = []
    base = {"schema": SCHEMA, "security_version": SECURITY_VERSION,
            "policy": POLICY, "publish_id": publish_id,
            "protected": list(fs.union_protected(protected_paths))}

    def refuse(reason: str, detail: str = "", quarantine: str | None = None,
               rollback=None) -> dict:
        return dict(base, ok=False, reason_code=reason, detail=str(detail)[:400],
                    artifacts=records, published=[], rollback=rollback,
                    quarantine=quarantine, security=fs.capabilities())

    # ---------------------------------------------------------------- phase 0
    try:
        entries = _declared_paths(expected, protected_paths, approved_paths)
    except fs.PathSafetyError as exc:
        records.append({"path": None, "reason": exc.code, "verified": False,
                        "present": False, "sha256": None, "bytes": None})
        return refuse(exc.code, exc.detail)
    except DeliveryError as exc:
        return refuse(str(exc), "declared artifact set refused")

    before = dict(before or {})
    # Directory identity, taken before anything is written: a rename + re-create
    # keeps the name but changes the directory the publish thinks it checked.
    identities = {entry["path"]: fs.directory_identities(project, entry["path"])
                  for entry in entries}

    # ---------------------------------------------------------------- phase 1
    try:
        if staging_root is not None:
            parent = Path(staging_root).resolve()
            if fs.containment(project, parent):
                raise fs.PathSafetyError(
                    "ARTIFACT_STAGING_INSIDE_PROJECT",
                    "staging_root is inside the project: %s" % parent)
            name = "l01-stage-" + publish_id
        else:
            parent, name = _choose_staging_parent(project, run_root, publish_id)
        staging_pin = fs.prepare_staging(parent, name)
        staging = staging_pin.target
    except fs.PathSafetyError as exc:
        return refuse("ARTIFACT_STAGING_UNSAFE", exc.detail)

    try:
        for index, entry in enumerate(entries):
            rel = entry["path"]
            record = {"path": rel, "required": entry["required"], "present": False,
                      "sha256": None, "bytes": None, "verified": False,
                      "reason": None, "hash_match": None, "final_path": None,
                      "final_path_from_handle": None,
                      "isolation": {"staging": "outside_project",
                                    "target_reparse": None, "target_hardlinks": 0}}
            records.append(record)
            source = outputs / rel
            try:
                fs.assert_no_links_in_chain(outputs, source,
                                            code="ARTIFACT_UNSAFE_PATH")
            except fs.PathSafetyError as exc:
                record["reason"] = "ARTIFACT_UNSAFE_PATH"
                record["detail"] = exc.detail
                if record["required"]:
                    raise DeliveryError("ARTIFACT_UNSAFE_PATH")
                continue
            if not source.is_file():
                record["reason"] = "ARTIFACT_MISSING"
                if record["required"]:
                    raise DeliveryError("ARTIFACT_MISSING")
                continue
            stage = staging / ("%04d-%s.dat" % (index, hashlib.sha256(
                rel.encode("utf-8")).hexdigest()[:12]))
            try:
                digest = _write_stage(stage, source)
            except (OSError, DeliveryError) as exc:
                record["reason"] = "ARTIFACT_STAGE_FAILED"
                record["detail"] = str(exc)[:200]
                raise DeliveryError("ARTIFACT_STAGE_FAILED")
            record.update({"present": True, "sha256": digest,
                           "bytes": stage.stat().st_size})
            record["hash_match"] = True
            if entry.get("sha256") and digest.lower() != str(entry["sha256"]).lower():
                record["hash_match"] = False
                record["reason"] = "ARTIFACT_HASH_MISMATCH"
                raise DeliveryError("ARTIFACT_HASH_MISMATCH")
            record["stage"] = stage
    except (DeliveryError, OSError) as exc:
        reason = str(exc) if isinstance(exc, DeliveryError) else "ARTIFACT_IO_ERROR"
        if not reason.startswith("ARTIFACT_"):
            reason = "ARTIFACT_IO_ERROR"
        quarantined = _quarantine(staging, publish_id, reason, records, str(exc))
        if staging_pin:
            staging_pin.close()
        return refuse(reason, str(exc), quarantine=quarantined)

    # ---------------------------------------------------------------- phase 2
    written = []      # {"rel","pin","sha256","record"}
    moved = []        # (rel, pin, backup)
    try:
        for record in records:
            rel = record["path"]
            if not record.get("present"):
                if record["required"]:
                    raise DeliveryError(record.get("reason") or "ARTIFACT_MISSING")
                continue
            pin = fs.pin_target(project, rel, allow_hardlink=allow_hardlink)
            pins.append(pin)
            fs.assert_directories_unchanged(project, rel, identities[rel])
            state = _target_state(pin.target)
            record["isolation"]["target_reparse"] = state.get("reparse")
            record["isolation"]["target_hardlinks"] = state.get("nlink")
            current = state.get("hash")
            if current != before.get(rel):
                raise DeliveryError("PROJECT_ARTIFACT_CHANGED_DURING_RUN")
            if state.get("exists") and not state.get("hash") and not state.get("hardlink"):
                raise DeliveryError("PROJECT_ARTIFACT_UNREADABLE")
            backup = None
            if state.get("exists"):
                if not overwrite:
                    raise DeliveryError("ARTIFACT_ALREADY_EXISTS")
                backup = staging / ("backup-%s.dat" % hashlib.sha256(
                    rel.encode("utf-8")).hexdigest()[:16])
                os.replace(str(pin.target), str(backup))
                moved.append((rel, pin, backup))
            os.replace(str(record["stage"]), str(pin.target))
            written.append({"rel": rel, "pin": pin, "sha256": record["sha256"],
                            "record": record})

        for item in written:
            proof = fs.assert_written(item["pin"], item["sha256"], sha256_file)
            item["record"].update({
                "verified": True, "final_path": proof["final_path"],
                "final_path_from_handle": proof["final_path_from_handle"],
                "bytes": proof["bytes"]})
    except fs.PathSafetyError as exc:
        rollback = _rollback(written, moved)
        reason = exc.code
        quarantined = _quarantine(staging, publish_id, reason, records, exc.detail)
        _close(pins)
        if staging_pin:
            staging_pin.close()
        return refuse(reason, exc.detail, quarantine=quarantined, rollback=rollback)
    except (DeliveryError, OSError) as exc:
        rollback = _rollback(written, moved)
        reason = str(exc) if isinstance(exc, DeliveryError) else "ARTIFACT_IO_ERROR"
        if not reason.startswith("ARTIFACT_") \
                and reason != "PROJECT_ARTIFACT_CHANGED_DURING_RUN":
            reason = "ARTIFACT_IO_ERROR"
        quarantined = _quarantine(staging, publish_id, reason, records, str(exc))
        _close(pins)
        if staging_pin:
            staging_pin.close()
        return refuse(reason, str(exc), quarantine=quarantined, rollback=rollback)

    _close(pins)  # release the pinned chain only after every proof passed
    for record in records:
        record.pop("stage", None)
    if staging_pin:
        staging_pin.close()
    shutil.rmtree(staging, ignore_errors=True)

    return dict(base, ok=True, reason_code="OK", artifacts=records,
                published=[{"path": item["rel"], "sha256": item["sha256"],
                            "bytes": item["record"]["bytes"],
                            "final_path": item["record"]["final_path"]}
                           for item in written],
                rollback=None, quarantine=None,
                security=fs.capabilities())


def _close(pins) -> None:
    for pin in pins:
        try:
            pin.close()
        except Exception:  # noqa: BLE001 - closing must never mask the verdict
            pass


def _rollback(written, moved) -> dict:
    """Remove replaced files and restore backups; report what was not proven."""
    report = {"attempted": bool(written or moved), "removed": [], "restored": [],
              "failed": [], "complete": True}
    for item in reversed(written):
        pin = item["pin"]
        try:
            if pin.target.exists() or fs.reparse_kind(pin.target):
                os.unlink(str(pin.target))
            report["removed"].append(item["rel"])
        except OSError as exc:
            report["failed"].append({"path": item["rel"], "error": str(exc)[:160]})
            report["complete"] = False
    for rel, pin, backup in reversed(moved):
        try:
            if backup.is_file():
                os.replace(str(backup), str(pin.target))
                report["restored"].append(rel)
            else:
                report["failed"].append({"path": rel, "error": "backup missing"})
                report["complete"] = False
        except OSError as exc:
            report["failed"].append({"path": rel, "error": str(exc)[:160]})
            report["complete"] = False
    if not report["complete"]:
        report["reason_code"] = "ARTIFACT_ROLLBACK_INCOMPLETE"
        report["manual_review"] = ("a replaced project file could not be restored; "
                                   "the staged and backup copies stay in quarantine")
    return report


def verify_project(project: Path, expected, *, protected_paths=None,
                   approved_paths=None, reference=None) -> dict:
    """Independent re-verification of published files (never writes).

    ``reference`` is a previous ``publish`` result; when an entry carries no
    ``sha256`` the receipt's hash is the expected value.  Without either, only
    presence can be proven and the record says so (``hash_verified`` stays
    false) instead of pretending the bytes were checked.
    """
    project = Path(project).resolve()
    known = {}
    if isinstance(reference, dict):
        for item in reference.get("published") or []:
            rel = item.get("path") if isinstance(item, dict) else None
            if rel:
                known[rel] = item.get("sha256")
    records = []
    ok = True
    try:
        entries = _declared_paths(expected, protected_paths, approved_paths)
    except fs.PathSafetyError as exc:
        return {"schema": VERIFY_SCHEMA, "ok": False, "reason_code": exc.code,
                "security_version": SECURITY_VERSION,
                "artifacts": [{"path": None, "reason": exc.code, "verified": False}]}
    except DeliveryError as exc:
        return {"schema": VERIFY_SCHEMA, "ok": False, "reason_code": str(exc),
                "security_version": SECURITY_VERSION,
                "artifacts": [{"path": None, "reason": str(exc), "verified": False}]}
    for entry in entries:
        rel = entry["path"]
        record = {"path": rel, "present": False, "verified": False, "sha256": None,
                  "reason": None, "final_path": None}
        required = entry["required"]
        try:
            pin = fs.pin_target(project, rel, create_parents=False)
        except fs.PathSafetyError as exc:
            record["reason"] = exc.code
            records.append(record)
            ok = False if required else ok
            continue
        try:
            if not pin.target.is_file():
                record["reason"] = "ARTIFACT_MISSING"
            else:
                expected_sha = entry.get("sha256") or known.get(rel)
                if expected_sha:
                    proof = fs.assert_written(pin, expected_sha, sha256_file)
                    record.update({"present": True, "verified": True,
                                   "hash_verified": True,
                                   "sha256": proof["sha256"],
                                   "final_path": proof["final_path"]})
                else:
                    record.update({"present": True, "verified": True,
                                  "hash_verified": False,
                                  "sha256": sha256_file(pin.target),
                                  "final_path": fs.display(pin.target)})
        except fs.PathSafetyError as exc:
            record["reason"] = exc.code
        finally:
            pin.close()
        if not record["verified"] and required:
            ok = False
        records.append(record)
    reasons = [item["reason"] for item in records if item.get("reason")]
    return {"schema": VERIFY_SCHEMA, "ok": ok,
            "reason_code": "OK" if ok else (reasons[0] if reasons else "ARTIFACT_VERIFY_FAILED"),
            "security_version": SECURITY_VERSION, "artifacts": records}


def write_receipt(path: Path, document: dict) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path
