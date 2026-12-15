"""Append-only L01 task execution history and verifiable SHA-256 export."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import bootstrap

_bootstrap = bootstrap.install()

from agenthub_workers.storage import atomic_write_json, path_lock, read_json, sha256_file, utc_now  # noqa: E402

HISTORY_SCHEMA = "agenthub.l01.task-history-entry/1"
EXPORT_SCHEMA = "agenthub.l01.task-export/1"
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


class HistoryIdentityError(ValueError):
    """Raised when a history/export path or document does not match its task id."""


def _validate_task_id(task_id: str) -> str:
    raw = str(task_id or "")
    if not raw or "\x00" in raw:
        raise HistoryIdentityError("task_id must be non-empty and NUL-free")
    return raw


def _task_id_digest(task_id: str) -> str:
    return hashlib.sha256(_validate_task_id(task_id).encode("utf-8")).hexdigest()


def _storage_key(task_id: str) -> str:
    """Collision-resistant file stem derived from the complete original task id."""
    raw = _validate_task_id(task_id)
    cleaned = _SAFE_ID_RE.sub("_", raw.strip()).strip("._-")[:48] or "task"
    return f"{cleaned}--{_task_id_digest(raw)}"


def _legacy_storage_key(task_id: str) -> str:
    """Historical file stem; readable only when identity is unambiguous."""
    cleaned = _SAFE_ID_RE.sub("_", str(task_id or "").strip()).strip("._-")
    return cleaned[:120] if cleaned else ""


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def history_path(project: Path, task_id: str) -> Path:
    project_dir = Path(project).resolve()
    return project_dir / ".agenthub_personal" / "l01" / "history" / f"{_storage_key(task_id)}.jsonl"


def export_path(project: Path, task_id: str) -> Path:
    project_dir = Path(project).resolve()
    return project_dir / ".agenthub_personal" / "l01" / "exports" / f"{_storage_key(task_id)}.json"


def _legacy_history_path(project: Path, task_id: str) -> Path | None:
    stem = _legacy_storage_key(task_id)
    if not stem:
        return None
    return (Path(project).resolve() / ".agenthub_personal" / "l01" / "history" /
            f"{stem}.jsonl")


def _legacy_export_path(project: Path, task_id: str) -> Path | None:
    stem = _legacy_storage_key(task_id)
    if not stem:
        return None
    return (Path(project).resolve() / ".agenthub_personal" / "l01" / "exports" /
            f"{stem}.json")


def _legacy_candidates(project: Path, task_id: str, suffix: str) -> list[Path]:
    """Return the single legacy file name that could belong to ``task_id``.

    Older runtimes folded every non-safe character to ``_`` and truncated to
    120 chars.  The exact old stem is therefore deterministic; ambiguity is
    resolved by the mandatory original ``task_id`` guard on every entry and on
    the export document, not by guessing between different file names.
    """
    legacy = _legacy_history_path(project, task_id) if suffix == ".jsonl" else _legacy_export_path(project, task_id)
    if legacy is None or not legacy.is_file():
        return []
    return [legacy]


def _unique_existing_legacy(candidates: list[Path]) -> Path | None:
    unique = list(dict.fromkeys(candidates))
    if len(unique) > 1:
        raise HistoryIdentityError("ambiguous legacy history files")
    return unique[0] if len(unique) == 1 and unique[0].is_file() else None


def append_history(project: Path, result: dict[str, Any]) -> Path:
    """Append one L01 execution record to the task's JSONL history."""
    project_dir = Path(project).resolve()
    task_id = _validate_task_id(result.get("task_id"))
    target = history_path(project_dir, task_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "schema": HISTORY_SCHEMA,
        "task_id": task_id,
        "plan_id": result.get("plan_id"),
        "step_id": result.get("step_id"),
        "run_id": result.get("run_id"),
        "attempt_id": result.get("attempt_id"),
        "client_id": result.get("client_id"),
        "status": result.get("status"),
        "reason_code": result.get("reason_code"),
        "requested_model": result.get("requested_model") or "UNKNOWN",
        "reported_model": result.get("reported_model") or "UNKNOWN",
        "model_source": result.get("model_source") or "unreported",
        "model_match": result.get("model_match"),
        "session_id": result.get("session_id"),
        "usage": result.get("usage"),
        "quota_reservation_id": result.get("quota_reservation_id"),
        "artifacts": list(result.get("artifacts") or []),
        "evidence_dir": result.get("evidence_dir"),
        "result_sha256": _canonical_sha256(result),
        "host_broker_proof": result.get("host_broker_proof"),
        "test_only": bool(result.get("test_only", True)),
        "real_model_request": (result.get("real_model_request")
                               if type(result.get("real_model_request")) is bool else None),
        "recorded_at": result.get("result_at") or utc_now(),
    }
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
    with path_lock(target):
        with target.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(line)
    return target


def _entries_from_jsonl(target: Path, task_id: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        entry = json.loads(line)
        if not isinstance(entry, dict):
            raise HistoryIdentityError(f"history entry is not an object: {target}")
        entry_task = str(entry.get("task_id") or "")
        if entry_task != task_id:
            raise HistoryIdentityError(
                f"history task_id mismatch in {target.name}: "
                f"expected {task_id!r}, found {entry_task!r}")
        entries.append(entry)
    return entries


def read_history(project: Path, task_id: str) -> list[dict[str, Any]]:
    """Read-only JSONL history loader for ``task_id``.

    New hashed files are authoritative.  A legacy readable file is accepted only
    when exactly one candidate exists and every entry names this same task_id;
    ambiguous or foreign legacy files are rejected rather than merged.
    """
    raw_id = _validate_task_id(task_id)
    target = history_path(project, raw_id)
    if target.is_file():
        return _entries_from_jsonl(target, raw_id)
    legacy = _unique_existing_legacy(_legacy_candidates(project, raw_id, ".jsonl"))
    if legacy is None:
        return []
    return _entries_from_jsonl(legacy, raw_id)


def _verify_project_artifacts(project_dir: Path, artifacts: list[dict[str, Any]]) -> tuple[bool, list[dict[str, Any]]]:
    checks: list[dict[str, Any]] = []
    all_ok = True
    for item in artifacts or []:
        rel = str((item or {}).get("path") or "")
        expected = str((item or {}).get("sha256") or "")
        target = (project_dir / rel).resolve() if rel else None
        in_project = False
        if target is not None:
            try:
                target.relative_to(project_dir)
                in_project = True
            except ValueError:
                in_project = False
        actual = sha256_file(target) if (in_project and target is not None and target.is_file()) else ""
        matched = bool(expected and actual and expected.lower() == actual.lower())
        if not matched:
            all_ok = False
        checks.append({
            "path": rel,
            "expected_sha256": expected or None,
            "actual_sha256": actual or None,
            "exists": bool(in_project and target is not None and target.is_file()),
            "verified": matched,
        })
    if not checks:
        all_ok = False
    return all_ok, checks


def export_task(project: Path, task_id: str, out_path: Path | None = None) -> dict[str, Any]:
    """Export task history and re-verify project artifacts with ``export_sha256``."""
    project_dir = Path(project).resolve()
    raw_id = _validate_task_id(task_id)
    attempts = read_history(project_dir, raw_id)
    latest = attempts[-1] if attempts else None
    latest_artifacts = list((latest or {}).get("artifacts") or [])
    if latest and latest.get("status") == "RESULT_READY":
        artifacts_ok, artifact_checks = _verify_project_artifacts(project_dir, latest_artifacts)
    else:
        artifacts_ok, artifact_checks = (False, [])
    body: dict[str, Any] = {
        "schema": EXPORT_SCHEMA,
        "task_id": raw_id,
        "attempt_count": len(attempts),
        "latest_status": (latest or {}).get("status") or "NOT_FOUND",
        "latest_attempt": latest,
        "attempts": attempts,
        "artifacts_verified": artifacts_ok,
        "artifact_checks": artifact_checks,
        "exported_at": utc_now(),
    }
    body["export_sha256"] = _canonical_sha256(body)
    target = Path(out_path).resolve() if out_path else export_path(project_dir, raw_id)
    if target.is_file():
        existing = read_json(target)
        existing_task = str(existing.get("task_id") or "") if isinstance(existing, dict) else ""
        if existing_task and existing_task != raw_id:
            raise HistoryIdentityError(
                f"export target belongs to task {existing_task!r}, not {raw_id!r}: {target}")
    atomic_write_json(target, body)
    body["export_path"] = str(target)
    return body


def verify_export(project: Path, task_id: str, target_export_path: Path | None = None) -> dict[str, Any]:
    """Verify export integrity, history consistency, and on-disk artifact SHA-256."""
    project_dir = Path(project).resolve()
    raw_id = _validate_task_id(task_id)
    target = (Path(target_export_path).resolve() if target_export_path
              else export_path(project_dir, raw_id))
    errors: list[str] = []
    if not target.is_file():
        return {"ok": False, "code": "EXPORT_NOT_FOUND", "errors": [f"missing export: {target}"], "checks": {}}
    doc = read_json(target)
    if not isinstance(doc, dict) or doc.get("schema") != EXPORT_SCHEMA:
        return {"ok": False, "code": "EXPORT_INVALID", "errors": ["invalid export schema"], "checks": {}}

    document_task = str(doc.get("task_id") or "")
    if document_task != raw_id:
        errors.append("EXPORT_TASK_ID_MISMATCH")

    recorded_sha = str(doc.get("export_sha256") or "")
    body_without_hash = {k: v for k, v in doc.items() if k not in {"export_sha256", "export_path"}}
    recomputed_sha = _canonical_sha256(body_without_hash)
    sha_ok = bool(recorded_sha) and recorded_sha.lower() == recomputed_sha.lower()
    if not sha_ok:
        errors.append("EXPORT_SHA256_MISMATCH")

    history_entries = read_history(project_dir, raw_id)
    exported_attempts = doc.get("attempts") or []
    history_match = (
        len(history_entries) == len(exported_attempts)
        and doc.get("attempt_count") == len(history_entries)
        and all(
            h.get("attempt_id") == e.get("attempt_id")
            and h.get("status") == e.get("status")
            and h.get("requested_model") == e.get("requested_model")
            and h.get("reported_model") == e.get("reported_model")
            and h.get("session_id") == e.get("session_id")
            and h.get("artifacts") == e.get("artifacts")
            and h.get("result_sha256") == e.get("result_sha256")
            for h, e in zip(history_entries, exported_attempts)
        )
    )
    if not history_match:
        errors.append("EXPORT_HISTORY_MISMATCH")

    artifacts_ok = True
    artifact_checks: list[dict[str, Any]] = []
    latest = exported_attempts[-1] if exported_attempts else None
    if latest and latest.get("status") == "RESULT_READY":
        artifacts_ok, artifact_checks = _verify_project_artifacts(project_dir, latest.get("artifacts") or [])
        if not artifacts_ok:
            errors.append("EXPORT_ARTIFACT_HASH_MISMATCH")

    checks = {
        "task_id_match": "EXPORT_TASK_ID_MISMATCH" not in errors,
        "export_sha256_match": sha_ok,
        "history_consistent": history_match,
        "artifacts_verified": artifacts_ok,
    }
    return {
        "ok": all(checks.values()),
        "code": "OK" if all(checks.values()) else errors[0],
        "errors": errors,
        "checks": checks,
        "artifact_checks": artifact_checks,
        "export_path": str(target),
    }


__all__ = [
    "EXPORT_SCHEMA",
    "HISTORY_SCHEMA",
    "HistoryIdentityError",
    "append_history",
    "export_path",
    "export_task",
    "history_path",
    "read_history",
    "verify_export",
]
