# -*- coding: utf-8 -*-
"""Historical approvals must not become execution rights.

Migration only *records* what already existed.  The rule enforced downstream is:

    an approval created before the migration epoch authorizes history, not a new
    run; to execute again the owner must approve again after the epoch.

AF05-R2 adds two things the AF05 marker lacked:

* ``legacy_evidence_digest`` - a digest over the *approval evidence* columns
  only (task_id, approval_digest, approved_at, approval_expires_at).  The
  product gate recomputes it from the ledger; any edit to an old approval row
  is therefore detectable.  ``status``/``uncertain`` are deliberately excluded
  because a legacy task may legitimately be invalidated after migration.
* ``data_state`` / ``data_epoch`` - distinguishes an *empty data initialization*
  (installed, never used, zero legacy approvals) from a real history migration,
  and binds the marker to ``.ahmig/data_epoch.json`` so a stale marker cannot
  outlive its data epoch.

This module owns the marker, the decision function and the audit report.  It
never writes to an approval column.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import detect, fsutil, versions
from .errors import Refusal

MARKER_REL = ".ahmig/authorization_epoch.json"
DATA_EPOCH_REL = ".ahmig/data_epoch.json"
SCHEMA = "agenthub.af05.authorization_epoch/1"
POLICY = "LEGACY_APPROVALS_NOT_VALID_FOR_EXECUTION"
PRODUCT_GATE = "src.n02.epoch_gate"

EVIDENCE_FIELDS = ("task_id", "approval_digest", "approved_at", "approval_expires_at")

DATA_STATE_EMPTY = "EMPTY_INITIALIZED"
DATA_STATE_MIGRATED = "MIGRATED"


def _parse(value) -> datetime | None:
    if not value:
        return None
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                parsed = None
        if parsed is None:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def read_tasks(db_path: str | Path) -> list[dict]:
    path = Path(db_path)
    if not path.is_file():
        return []
    scratch = detect.Scratch()
    try:
        copied, _ = scratch.copy_db(path)
        conn = detect.connect_ro(copied)
        try:
            tables = detect.table_columns(conn)
            if "tasks" not in tables:
                return []
            cols = tables["tasks"]["columns"]
            keep = [c for c in ("task_id", "status", "uncertain", "approval_digest",
                                "approved_at", "approval_expires_at", "attempt",
                                "total_launches", "authorization") if c in cols]
            return [dict(row) for row in conn.execute(
                "SELECT %s FROM tasks ORDER BY task_id" %
                ", ".join('"%s"' % c for c in keep))]
        finally:
            conn.close()
    finally:
        scratch.cleanup()


def read_history_approvals(db_path: str | Path) -> list[dict]:
    path = Path(db_path)
    if not path.is_file():
        return []
    scratch = detect.Scratch()
    try:
        copied, _ = scratch.copy_db(path)
        conn = detect.connect_ro(copied)
        try:
            tables = detect.table_columns(conn)
            if "approvals" not in tables:
                return []
            return [dict(row) for row in conn.execute('SELECT * FROM approvals')]
        finally:
            conn.close()
    finally:
        scratch.cleanup()


def marker_path(root: str | Path) -> Path:
    return Path(root) / MARKER_REL


def read_marker(root: str | Path) -> dict | None:
    path = marker_path(root)
    if not path.is_file():
        return None
    doc = fsutil.read_json(path)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise Refusal("E_EPOCH_MARKER_CORRUPT", "授权纪元标记损坏", {"path": str(path)})
    return doc


def legacy_approvals(inv: dict) -> list[dict]:
    ledger = inv["n02"].get("task_ledger") or {}
    path = Path(inv["root"]) / ledger.get("rel", "")
    rows = []
    for task in read_tasks(path):
        if not (task.get("approval_digest") or task.get("approved_at")):
            continue
        rows.append({
            "task_id": task.get("task_id"),
            "approval_digest": task.get("approval_digest"),
            "approved_at": task.get("approved_at"),
            "approval_expires_at": task.get("approval_expires_at"),
            "status": task.get("status"),
            "uncertain": task.get("uncertain"),
        })
    return sorted(rows, key=lambda r: str(r.get("task_id")))


def evidence_digest(rows: list[dict]) -> str:
    """Digest over approval *evidence* only; readable by the product gate."""
    projected = [{field: row.get(field) for field in EVIDENCE_FIELDS}
                 for row in sorted(rows or [], key=lambda r: str(r.get("task_id")))]
    return fsutil.digest_json(projected)


def _ledger_digest(path: Path) -> str | None:
    return fsutil.sha256_file(path) if path.is_file() else None


def write_marker(root: str | Path, inv: dict, *, migration_id: str,
                 data_state: str | None = None, program_identity: dict | None = None) -> dict:
    """Stamp (or confirm) the authority boundary.  Idempotent, never touches rows."""
    rows = legacy_approvals(inv)
    ledger = inv["n02"].get("task_ledger") or {}
    ledger_path = Path(inv["root"]) / ledger["rel"] if ledger.get("rel") else None
    if data_state is None:
        data_state = DATA_STATE_MIGRATED if rows else DATA_STATE_EMPTY
    target_epoch = versions.epoch(versions.TARGET)
    doc = {
        "schema": SCHEMA,
        "migrated_at": fsutil.now_iso(),
        "migration_id": migration_id,
        "data_state": data_state,
        "data_epoch": target_epoch,
        "target_version": versions.TARGET,
        "ledger": {
            "present": ledger_path is not None and ledger_path.is_file(),
            "rel": ledger.get("rel"),
            "sha256": _ledger_digest(ledger_path) if ledger_path else None,
            "task_count": ledger.get("task_count"),
        },
        "legacy_approval_count": len(rows),
        "legacy_approvals": rows,
        "legacy_digest": fsutil.digest_json(rows),
        "legacy_evidence_digest": evidence_digest(rows),
        "evidence_fields": list(EVIDENCE_FIELDS),
        "policy": POLICY,
        "product_gate": PRODUCT_GATE,
        "decision_rule": "approved_at < migrated_at 的审批只作历史证据；再次执行必须在 migrated_at 之后重新批准并写入 approvals(decision=GRANTED)",
        "writes_to_approval_columns": False,
        "note": "迁移不改写任何 approval_digest/approved_at/expires_at，也不把旧审批翻译成新授权",
    }
    path = marker_path(root)
    if program_identity:
        doc["program_identity"] = program_identity
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = fsutil.read_json(path) if path.is_file() else None
    same = (isinstance(existing, dict)
            and existing.get("schema") == SCHEMA
            and existing.get("legacy_digest") == doc["legacy_digest"]
            and existing.get("legacy_evidence_digest") == doc["legacy_evidence_digest"]
            and existing.get("data_state") == doc["data_state"]
            and existing.get("data_epoch") == doc["data_epoch"]
            and (not program_identity or existing.get("program_identity") == program_identity))
    if same:
        return {"status": "DIRECT", "marker": str(path), "count": len(rows),
                "data_state": data_state}
    fsutil.atomic_write_json(path, doc)
    return {"status": "STAMPED", "marker": str(path), "count": len(rows),
            "legacy_digest": doc["legacy_digest"],
            "legacy_evidence_digest": doc["legacy_evidence_digest"],
            "data_state": data_state}


def decide(task: dict, marker: dict, *, reapprovals: list[dict] | None = None,
           now: datetime | None = None) -> dict:
    """Return {'decision': ALLOW|DENY, 'code': ..., 'reason': ...}."""
    now = now or datetime.now(timezone.utc)
    migrated_at = _parse(marker.get("migrated_at")) if marker else None
    approved_at = _parse(task.get("approved_at"))
    expires_at = _parse(task.get("approval_expires_at"))
    if not (task.get("approval_digest") or approved_at):
        return {"decision": "DENY", "code": "E_NO_APPROVAL", "reason": "无审批证据"}
    if expires_at and expires_at < now:
        return {"decision": "DENY", "code": "E_APPROVAL_EXPIRED",
                "reason": "审批已过期", "expires_at": task.get("approval_expires_at")}
    if migrated_at and approved_at and approved_at < migrated_at:
        for row in (reapprovals or []):
            if str(row.get("task_id")) != str(task.get("task_id")):
                continue
            if str(row.get("decision", "")).upper() not in ("GRANTED", "APPROVED", "ALLOW"):
                continue
            stamp = _parse(row.get("decided_at") or row.get("created_at") or row.get("approved_at"))
            if stamp and stamp >= migrated_at:
                return {"decision": "ALLOW", "code": "E_REAPPROVED",
                        "reason": "执行纪元后重新批准", "approval_id": row.get("approval_id")}
        return {"decision": "DENY", "code": "E_LEGACY_APPROVAL",
                "reason": "审批早于迁移纪元，只作历史证据",
                "approved_at": task.get("approved_at"), "migrated_at": marker.get("migrated_at")}
    return {"decision": "ALLOW", "code": "OK", "reason": "审批在当前纪元内有效"}


def gate_report(root: str | Path, inv: dict) -> dict:
    marker = read_marker(root)
    ledger = inv["n02"].get("task_ledger") or {}
    path = Path(inv["root"]) / ledger.get("rel", "")
    tasks = read_tasks(path)
    reapprovals = read_history_approvals(path)
    decisions = []
    for task in tasks:
        decisions.append({"task_id": task.get("task_id"),
                          **decide(task, marker or {}, reapprovals=reapprovals)})
    denied = [row for row in decisions if row["decision"] == "DENY"]
    tamper = evidence_check(marker, tasks)
    return {"schema": "agenthub.af05.authorization_gate/1",
            "marker": marker, "checked": len(decisions),
            "denied": len(denied), "denied_codes": sorted({row["code"] for row in denied}),
            "evidence": tamper,
            "decisions": decisions}


def evidence_check(marker: dict | None, tasks: list[dict]) -> dict:
    """Recompute the evidence digest and compare it with the marker.

    ``NOT_APPLICABLE`` when the marker predates AF05-R2 (no evidence digest) and
    lists no legacy approvals: there is nothing to verify.
    """
    if not marker:
        return {"status": "NO_MARKER", "ok": False}
    recorded = marker.get("legacy_evidence_digest")
    migrated_at = _parse(marker.get("migrated_at"))
    # Only approvals that already existed at migration time are covered.  A new
    # approval written after the epoch must not look like tampering.
    rows = []
    for task in tasks:
        if not (task.get("approval_digest") or task.get("approved_at")):
            continue
        approved_at = _parse(task.get("approved_at"))
        if migrated_at and approved_at and approved_at >= migrated_at:
            continue
        rows.append(task)
    if recorded is None:
        return {"status": "NOT_APPLICABLE" if not rows else "UNVERIFIED",
                "ok": not rows, "legacy_rows": len(rows)}
    expected = evidence_digest(rows)
    return {"status": "MATCH" if expected == recorded else "TAMPERED",
            "ok": expected == recorded,
            "recorded": recorded, "recomputed": expected, "legacy_rows": len(rows)}
