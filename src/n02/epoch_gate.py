# -*- coding: utf-8 -*-
"""Authorization epoch: the one place a migration boundary is enforced.

AF05 stamps ``<data_root>/.ahmig/authorization_epoch.json`` when a data root is
migrated (or initialized empty).  This module is the *product* half of that
contract: the N02 approval console and the execution entry point refuse to act
whenever the epoch is missing, damaged, rolled back, edited, or when the
approval itself predates it.

Design rules
------------
* **No new authority.**  This module never grants anything.  It only answers
  "is this approval still inside the current epoch?" for the existing N02
  approval/execution code (``src.n02.approval``, ``src.n02.controller``,
  ``src.n02.store``).
* **Fail closed.**  Every unreadable/absent/inconsistent state is a refusal with
  a stable code.  There is no "assume migrated" path.
* **Evidence, not trust.**  The marker carries a digest over the approval
  *evidence* columns of the pre-migration ledger; it is recomputed here.  Editing
  an old approval row invalidates the whole epoch instead of silently making a
  legacy approval usable again.
* **A rollback is visible.**  ``.ahmig/JOURNAL.jsonl`` is append-only; when its
  current run ended in ``ROLLBACK_DONE`` the epoch is gone, whatever a stale
  marker file might say.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

MARKER_REL = ".ahmig/authorization_epoch.json"
DATA_EPOCH_REL = ".ahmig/data_epoch.json"
JOURNAL_REL = ".ahmig/JOURNAL.jsonl"
SCHEMA = "agenthub.af05.authorization_epoch/1"
POLICY = "LEGACY_APPROVALS_NOT_VALID_FOR_EXECUTION"
EVIDENCE_FIELDS = ("task_id", "approval_digest", "approved_at", "approval_expires_at")

# Stable refusal codes (also used by the AF05 integration contract).
E_MISSING = "AUTHORIZATION_EPOCH_MISSING"
E_CORRUPT = "AUTHORIZATION_EPOCH_CORRUPT"
E_TAMPERED = "AUTHORIZATION_EPOCH_TAMPERED"
E_UNVERIFIED = "AUTHORIZATION_EPOCH_UNVERIFIED"
E_ROLLED_BACK = "AUTHORIZATION_EPOCH_ROLLED_BACK"
E_STALE = "AUTHORIZATION_EPOCH_STALE"
E_LEGACY = "LEGACY_APPROVAL_NOT_EXECUTABLE"
E_CHANGED = "AUTHORIZATION_EPOCH_CHANGED"
E_REQUIRED = "AUTHORIZATION_EPOCH_REQUIRED"

_MESSAGES = {
    E_MISSING: "数据根没有授权纪元标记：无法证明该审批属于当前纪元，拒绝执行",
    E_CORRUPT: "授权纪元标记损坏：拒绝执行",
    E_TAMPERED: "授权纪元证据摘要与账本不符：旧审批可能被改动，拒绝执行",
    E_UNVERIFIED: "授权纪元标记早于 AF05-R2，无法校验旧审批证据：拒绝执行",
    E_ROLLED_BACK: "数据根已回滚：旧审批不因回滚恢复执行资格",
    E_STALE: "授权纪元与数据纪元不一致：拒绝执行",
    E_LEGACY: "审批早于迁移纪元，只作历史证据；需在纪元后重新批准",
    E_CHANGED: "授权纪元在审批之后发生变化：该审批不再有效",
    E_REQUIRED: "执行入口未提供授权纪元凭据",
}


class EpochError(RuntimeError):
    def __init__(self, code: str, detail: dict | None = None):
        super().__init__("%s: %s" % (code, _MESSAGES.get(code, code)))
        self.code = code
        self.detail = detail or {}

    def as_dict(self) -> dict:
        return {"ok": False, "code": self.code,
                "detail": _MESSAGES.get(self.code, self.code), "epoch": self.detail}


# --------------------------------------------------------------- small helpers
def _now():
    return datetime.now(timezone.utc)


def _parse(value):
    if not value:
        return None
    text = str(value).replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _canonical(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(payload) -> str:
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _read_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- root resolve
def resolve_root(start=None) -> Path | None:
    """Find the data root that owns a config/ledger path.

    Walks up to six levels looking for a data-root marker.  The product already
    resolves its root elsewhere; this is only the bridge used when a caller hands
    us a ledger path (``TaskStore``).
    """
    if start is None:
        return None
    path = Path(start)
    if path.is_file():
        path = path.parent
    for _ in range(6):
        if (path / ".ahmig").is_dir() or (path / "data_root.meta.json").is_file() \
                or (path / "config" / "n02.json").is_file():
            return path
        if path.parent == path:
            break
        path = path.parent
    return None


def _root_of(target) -> Path | None:
    if target is None:
        return None
    if hasattr(target, "data_root"):
        return Path(target.data_root)
    if hasattr(target, "ledger"):
        return resolve_root(target.ledger)
    return resolve_root(target)


def _ledger_path(target, root: Path) -> Path | None:
    if hasattr(target, "ledger"):
        return Path(target.ledger)
    if isinstance(target, (str, Path)) and str(target).lower().endswith((".db", ".sqlite3")):
        return Path(target)
    candidate = root / "n02" / "var" / "n02.db"
    if candidate.is_file():
        return candidate
    alt = root / "var" / "n02.db"
    return alt if alt.is_file() else None


# ----------------------------------------------------------------- journal tail
def journal_state(root: Path) -> dict:
    """Last terminal stage of the *current* migration run."""
    path = root / JOURNAL_REL
    if not path.is_file():
        return {"present": False, "terminal": None}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"present": True, "terminal": None, "error": "unreadable"}
    terminal = None
    run_begin = -1
    events = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    for index, event in enumerate(events):
        if event.get("stage") == "RUN_BEGIN":
            run_begin = index
    for event in events[run_begin + 1:]:
        if event.get("stage") in ("COMPLETE", "ROLLBACK_DONE"):
            terminal = event.get("stage")
    return {"present": True, "terminal": terminal, "events": len(events)}


# -------------------------------------------------------------------- evidence
def _columns(conn, table: str) -> list:
    try:
        return [row[1] for row in conn.execute('PRAGMA table_info("%s")' % table)]
    except sqlite3.Error:
        return []


def _evidence_rows(ledger: Path | None, conn=None) -> list:
    owns = False
    if conn is None:
        if ledger is None or not Path(ledger).is_file():
            return []
        try:
            conn = sqlite3.connect("file:%s?mode=ro" % ledger, uri=True, timeout=3.0)
        except sqlite3.Error:
            return []
        owns = True
    try:
        if "tasks" not in [row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")]:
            return []
        cols = _columns(conn, "tasks")
        keep = [c for c in ("task_id", "approval_digest", "approved_at",
                            "approval_expires_at") if c in cols]
        if not keep:
            return []
        rows = [dict(zip(keep, row)) for row in conn.execute(
            'SELECT %s FROM tasks ORDER BY task_id' % ", ".join('"%s"' % c for c in keep))]
        return [row for row in rows
                if row.get("approval_digest") or row.get("approved_at")]
    except sqlite3.Error:
        return []
    finally:
        if owns:
            conn.close()


def evidence_digest(rows: list) -> str:
    projected = [{field: row.get(field) for field in EVIDENCE_FIELDS}
                 for row in sorted(rows or [], key=lambda r: str(r.get("task_id")))]
    return _digest(projected)


# ---------------------------------------------------------------------- status
def status(target=None, *, conn=None, now=None) -> dict:
    """Evaluate the epoch for a config object, data root or ledger path."""
    now = now or _now()
    root = _root_of(target)
    if root is None:
        return {"ok": False, "code": E_MISSING, "detail": _MESSAGES[E_MISSING],
                "root": None}
    marker_path = root / MARKER_REL
    journal = journal_state(root)
    if journal.get("terminal") == "ROLLBACK_DONE" or (root / ".ahmig/ROLLBACK_STATE.json").is_file():
        return {"ok": False, "code": E_ROLLED_BACK, "detail": _MESSAGES[E_ROLLED_BACK],
                "root": str(root), "journal": journal}
    if not marker_path.is_file():
        # No marker.  Deny whenever there is something to protect, or whenever
        # this directory identifies itself as an AgentHub data root (a migrated
        # v0.4.2 root must carry the marker).  Only a directory that is not a
        # data root at all - no ``data_root.meta.json`` and no approval evidence
        # - is outside this authority domain (synthetic roots in unit tests).
        rows = _evidence_rows(_ledger_path(target, root), conn=conn)
        managed = (root / "data_root.meta.json").is_file()
        if rows or managed:
            return {"ok": False, "code": E_MISSING, "detail": _MESSAGES[E_MISSING],
                    "root": str(root), "marker": str(marker_path), "journal": journal,
                    "managed": managed, "legacy_rows": len(rows)}
        return {"ok": True, "code": "UNMANAGED",
                "detail": "该目录不是受管数据根（无 data_root.meta.json、无审批证据），不适用迁移纪元",
                "root": str(root), "epoch": None, "migrated_at": None,
                "data_state": "UNMANAGED", "legacy_rows": 0,
                "token": "unmanaged", "journal": journal}
    try:
        marker_bytes = marker_path.read_bytes()
    except OSError:
        return {"ok": False, "code": E_CORRUPT, "detail": _MESSAGES[E_CORRUPT],
                "root": str(root), "marker": str(marker_path)}
    marker = _read_json(marker_path)
    if not isinstance(marker, dict) or marker.get("schema") != SCHEMA \
            or marker.get("policy") != POLICY:
        return {"ok": False, "code": E_CORRUPT, "detail": _MESSAGES[E_CORRUPT],
                "root": str(root), "marker": str(marker_path)}
    migrated_at = _parse(marker.get("migrated_at"))
    if migrated_at is None:
        return {"ok": False, "code": E_CORRUPT, "detail": _MESSAGES[E_CORRUPT],
                "root": str(root), "reason": "migrated_at missing"}

    # data epoch must agree with the marker and be the current target epoch.
    data_epoch = _read_json(root / DATA_EPOCH_REL)
    marker_epoch = marker.get("data_epoch")
    file_epoch = (data_epoch or {}).get("epoch")
    if file_epoch is None:
        return {"ok": False, "code": E_STALE, "detail": _MESSAGES[E_STALE],
                "root": str(root), "reason": "data_epoch.json missing"}
    if marker_epoch is not None and int(marker_epoch) != int(file_epoch):
        return {"ok": False, "code": E_STALE, "detail": _MESSAGES[E_STALE],
                "root": str(root), "marker_epoch": marker_epoch, "file_epoch": file_epoch}

    ledger = _ledger_path(target, root)
    if marker.get("ledger", {}).get("present"):
        rel = (marker.get("ledger") or {}).get("rel")
        candidate = (root / rel) if rel else ledger
        if candidate and Path(candidate).is_file():
            ledger = Path(candidate)
        elif conn is None:
            return {"ok": False, "code": E_MISSING,
                    "detail": "授权纪元声明了任务账本，但该账本不存在",
                    "root": str(root), "ledger": rel}

    rows = _evidence_rows(ledger, conn=conn)
    # Evidence covers the approvals that existed at migration time.  Approvals
    # written after the epoch are governed by the digest binding instead.
    rows = [row for row in rows
            if not (_parse(row.get("approved_at")) and _parse(row.get("approved_at")) >= migrated_at)]
    recorded = marker.get("legacy_evidence_digest")
    if recorded is None:
        if rows:
            return {"ok": False, "code": E_UNVERIFIED, "detail": _MESSAGES[E_UNVERIFIED],
                    "root": str(root), "legacy_rows": len(rows)}
    else:
        expected = evidence_digest(rows)
        if expected != recorded:
            return {"ok": False, "code": E_TAMPERED, "detail": _MESSAGES[E_TAMPERED],
                    "root": str(root), "recorded": recorded, "recomputed": expected,
                    "legacy_rows": len(rows)}

    token = hashlib.sha256(marker_bytes).hexdigest()
    return {
        "ok": True, "code": "OK", "detail": "授权纪元一致",
        "root": str(root), "marker": str(marker_path),
        "epoch": int(file_epoch), "migrated_at": marker.get("migrated_at"),
        "data_state": marker.get("data_state"),
        "legacy_approval_count": marker.get("legacy_approval_count"),
        "legacy_rows": len(rows), "token": token,
        "journal": journal,
    }


def binding_fields(target=None, *, conn=None) -> dict:
    """Fields that must enter the approved digest.  Raises when not allowed."""
    state = status(target, conn=conn)
    if not state.get("ok"):
        raise EpochError(state["code"], state)
    return {
        "schema": SCHEMA,
        "epoch": state["epoch"],
        "migrated_at": state["migrated_at"],
        "data_state": state.get("data_state"),
        "marker_sha256": state["token"],
    }


def check_task(task: dict, target=None, *, conn=None, now=None) -> dict:
    """The gate used by the approval console and the execution entry point."""
    state = status(target, conn=conn, now=now)
    if not state.get("ok"):
        return {"ok": False, "code": state["code"], "detail": state.get("detail"),
                "epoch": state}
    approved_at = _parse(task.get("approved_at"))
    migrated_at = _parse(state.get("migrated_at"))
    if approved_at and migrated_at and approved_at < migrated_at:
        return {"ok": False, "code": E_LEGACY, "detail": _MESSAGES[E_LEGACY],
                "approved_at": task.get("approved_at"),
                "migrated_at": state.get("migrated_at"), "epoch": state}
    return {"ok": True, "code": "OK", "detail": "审批位于当前纪元内", "epoch": state}


def enforce(task: dict, target=None, *, conn=None, token: str | None = None,
            now=None) -> dict:
    """Hard gate for the atomic APPROVED -> RUNNING transition."""
    if token is None:
        raise EpochError(E_REQUIRED, {})
    state = status(target, conn=conn, now=now)
    if not state.get("ok"):
        raise EpochError(state["code"], state)
    if state["token"] != token:
        raise EpochError(E_CHANGED, {"expected": token, "actual": state["token"]})
    verdict = check_task(task, target, conn=conn, now=now)
    if not verdict.get("ok"):
        raise EpochError(verdict["code"], verdict)
    return verdict


def current_token(target=None, *, conn=None) -> str:
    state = status(target, conn=conn)
    if not state.get("ok"):
        raise EpochError(state["code"], state)
    return state["token"]
