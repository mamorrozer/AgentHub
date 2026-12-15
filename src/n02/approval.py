# -*- coding: utf-8 -*-
"""N02 local approval: one console, one content hash, one expiry.

Approval is a local CLI action performed by the Windows account that owns this
installation.  It binds, in a single digest:

  draft content, project identity, allowed files (each with its sha256),
  budget, client/channel, approver, expiry, the Controller contract version
  **and the migration authorization epoch**.

    A remote submitter cannot approve, cannot extend the budget and cannot change
    the file list: any change after approval makes the digest differ and the
    execution is refused (``APPROVAL_INVALIDATED``).

AF05-R2: the epoch is part of the digest, and ``check_executable`` consults
``epoch_gate`` *before* anything else.  An approval created before the migration
epoch therefore cannot become an execution right by replaying the old console
command: its ``approved_at`` is older than the marker, and its digest predates
the epoch fields.
"""

from __future__ import annotations

import getpass
import socket
from datetime import datetime, timedelta, timezone

from . import epoch_gate, intake, protocol
from .config import Config
from .store import (APPROVED, INVALIDATED, RECEIVED, REJECTED, RUNNING, UNCERTAIN,
                    StoreError, TaskStore)

MAX_HORIZON = timedelta(days=7)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def approver_identity() -> str:
    import os
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        size = wintypes.DWORD(257)
        buf = ctypes.create_unicode_buffer(size.value)
        if not ctypes.windll.advapi32.GetUserNameW(buf, ctypes.byref(size)):
            raise OSError("cannot determine OS approval identity")
        user = buf.value
    else:
        import pwd
        user = pwd.getpwuid(os.getuid()).pw_name
    return "%s@%s" % (user, socket.gethostname())


def binding(task: dict, *, approved_by: str, expires_at: str, client: str,
            epoch: dict | None = None) -> dict:
    document = {
        "schema": protocol.APPROVAL_SCHEMA,
        "task_id": task["task_id"],
        "content_sha256": task["content_sha256"],
        "file_sha256": task["file_sha256"],
        "project_id": task["project_id"],
        "project_identity": task["project_identity"],
        "allowed_files": task["allowed_files"],
        "budget": task["budget"],
        "required_capabilities": task["required_capabilities"],
        "preferred_worker": task["preferred_worker"],
        "client": client,
        "approved_by": approved_by,
        "approval_expires_at": expires_at,
        "controller_contract": protocol.CONTROLLER_CONTRACT,
    }
    # AF05-R2: the migration epoch is bound into the same digest.  A marker that
    # is re-stamped, tampered with or rolled back changes this field and the
    # approval stops matching.
    if epoch is not None:
        document["authorization_epoch"] = epoch
    if task.get("draft_schema") == protocol.SCHEMA_V2:
        document.update({
            "bridge_schema": "agenthub.taskbridge.contract/1",
            "mode": task["mode"],
            "workflow": task["workflow"],
            "template": task["template"],
            "engineering_id": task["engineering_id"],
            "input_digest": task["input_digest"],
            "policy_digest": task["policy_digest"],
            "task_key": task["task_key"],
        })
    if task.get("draft_schema") == protocol.SCHEMA_V3:
        # The declaration is part of the approved digest: project, files, model,
        # client, content hash, budget and expiry cannot change after approval.
        document.update({"handoff": task["handoff"]})
    if task.get("draft_schema") == protocol.SCHEMA_V4:
        # The whole multi-unit declaration is bound, including each unit's
        # inputs (path + sha256), expected artifacts, timeout and dependency.
        document.update({"async": task["async"]})
    return document


def digest_of(binding_doc: dict) -> str:
    return protocol.sha256_text(protocol.canonical_json(binding_doc))


def confirmation_phrase(task: dict) -> str:
    phrase = "APPROVE %s %s" % (task["task_id"], task["content_sha256"][:10])
    if task.get("mode") == "WORKFLOW":
        phrase += " %s" % task.get("template")
    return phrase


def _expiry(config: Config, task: dict, moment, expires_seconds: int | None,
            expires_at: str | None) -> str:
    """Resolve the approval expiry that will be shown and then bound."""
    draft_expires = protocol.parse_iso(task["expires_at"])
    if expires_at is not None:
        parsed = protocol.parse_iso(expires_at)
        if parsed <= moment:
            raise StoreError("APPROVAL_EXPIRY", "approval expiry must be in the future")
        if parsed > moment + timedelta(seconds=config.max_expiry):
            raise StoreError("APPROVAL_EXPIRY",
                             "approval expiry may be at most %d seconds ahead" % config.max_expiry)
        if parsed > draft_expires:
            raise StoreError("APPROVAL_EXPIRY",
                             "approval expiry may not outlive the draft (%s)" % task["expires_at"])
        return _iso(parsed)
    seconds = int(expires_seconds if expires_seconds is not None else config.default_expiry)
    if not 60 <= seconds <= config.max_expiry:
        raise StoreError("APPROVAL_EXPIRY",
                         "approval expiry must be 60-%d seconds" % config.max_expiry)
    return _iso(min(moment + timedelta(seconds=seconds), draft_expires))


def require_epoch(config: Config) -> dict:
    """The epoch fields a *new* approval must be bound to.

    Refuses (fail closed) when the root has no usable epoch: an approval that
    cannot be tied to an epoch would be indistinguishable from a legacy one.
    """
    try:
        return epoch_gate.binding_fields(config)
    except epoch_gate.EpochError as exc:
        raise StoreError(exc.code, exc.detail.get("detail") or exc.code)


def preview(config: Config, store: TaskStore, task_id: str, *,
            approved_by: str | None = None, expires_seconds: int | None = None,
            expires_at: str | None = None) -> dict:
    """Build the exact document shown in the console before any approval is written.

    This is read-only.  The returned digest/expiry are the values the console
    displays and the values ``approve`` must bind; nothing is truncated for
    display.
    """
    task = store.task(task_id)
    if task["state"] != RECEIVED:
        raise StoreError("STATE", "only a RECEIVED draft can be approved (current: %s)"
                         % task["state"])
    moment = protocol.now_utc()
    draft_expires = protocol.parse_iso(task["expires_at"])
    if draft_expires <= moment:
        raise StoreError("DRAFT_EXPIRED", "the draft expired at %s" % task["expires_at"])
    expires = _expiry(config, task, moment, expires_seconds, expires_at)
    stable = intake.read_rescan(config, store, task_id)
    if not stable.get("ok"):
        raise StoreError(stable.get("code") or "BINDING_UNSTABLE", stable.get("detail") or "")
    approved_by = approved_by or approver_identity()
    epoch = require_epoch(config)
    document = binding(task, approved_by=approved_by, expires_at=expires,
                       client=config.submitter, epoch=epoch)
    return {"task": task, "binding": document,
            "approval_digest": digest_of(document),
            "expires_at": expires,
            "confirmation_phrase": confirmation_phrase(task),
            "approved_by": approved_by,
            "client": config.submitter,
            "authorization_epoch": epoch,
            "controller_contract": protocol.CONTROLLER_CONTRACT}


def approve(config: Config, store: TaskStore, task_id: str, *,
            approved_by: str | None = None, expires_seconds: int | None = None,
            expires_at: str | None = None, expected_digest: str | None = None,
            console: str) -> dict:
    task = store.task(task_id)
    if task["state"] != RECEIVED:
        raise StoreError("STATE", "only a RECEIVED draft can be approved (current: %s)"
                         % task["state"])

    moment = protocol.now_utc()
    draft_expires = protocol.parse_iso(task["expires_at"])
    if draft_expires <= moment:
        store.event(task_id, "approval_refused", actor="local-user",
                    detail={"code": "DRAFT_EXPIRED"})
        raise StoreError("DRAFT_EXPIRED", "the draft expired at %s" % task["expires_at"])

    expires = _expiry(config, task, moment, expires_seconds, expires_at)

    stable = intake.read_rescan(config, store, task_id)
    if not stable.get("ok"):
        store.invalidate(task_id, reason="binding check failed: %s" % stable.get("code"),
                         actor="local-user")
        raise StoreError(stable.get("code") or "BINDING_UNSTABLE", stable.get("detail") or "")

    approved_by = approved_by or approver_identity()
    try:
        epoch = require_epoch(config)
    except StoreError as exc:
        store.event(task_id, "approval_refused", actor="local-user",
                    detail={"code": exc.code})
        raise
    document = binding(task, approved_by=approved_by, expires_at=expires,
                       client=config.submitter, epoch=epoch)
    approval_digest = digest_of(document)
    if expected_digest and approval_digest != expected_digest:
        raise StoreError("APPROVAL_PREVIEW_CHANGED",
                         "the console preview no longer matches the task; nothing was approved")
    row = store.approve(task_id, approved_by=approved_by, digest=approval_digest,
                        expires_at=expires, console=console)
    return {"task": store.view(row), "binding": document, "approval_digest": approval_digest,
            "expires_at": expires, "authorization_epoch": epoch}


def reject(config: Config, store: TaskStore, task_id: str, *, reason: str,
           actor: str | None = None) -> dict:
    row = store.reject(task_id, reason=reason, actor=actor or approver_identity())
    return {"task": store.view(row), "reason": reason}


def check_executable(config: Config, store: TaskStore, task_id: str) -> dict:
    """Everything that must still hold at execution time. Never mutates state."""
    task = store.task(task_id)
    # AF05-R2: the epoch is the *first* condition, before state, content or
    # expiry.  A missing/damaged/rolled-back epoch denies every task.
    gate = epoch_gate.check_task(task, config, conn=store.db)
    if not gate.get("ok"):
        return {"ok": False, "code": gate.get("code"), "detail": gate.get("detail"),
                "authorization_epoch": gate.get("epoch")}
    if task["state"] != APPROVED:
        code = "STATE_NOT_APPROVED"
        detail = "task state is %s; execution requires APPROVED" % task["state"]
        if task["state"] == RECEIVED:
            code = "APPROVAL_REQUIRED"
        elif task["state"] == REJECTED:
            code = "TASK_REJECTED"
        elif task["state"] == RUNNING:
            started = task.get("execution_started_at")
            try:
                started_at = protocol.parse_iso(started) if started else None
            except (protocol.DraftError, ValueError):
                started_at = None
            budget = task.get("budget") or {}
            window = int(budget.get("max_runtime_seconds") or 0) + config.timeout_grace + 30
            if started_at is None or protocol.now_utc() > started_at + timedelta(seconds=window):
                code = "RUNNING_ORPHANED"
                detail = ("run started at %s and has no terminal record; it is never replayed. "
                          "Inspect the Controller workspace, then run the local task-reconcile "
                          "command to close it as UNCERTAIN." % (started or "unknown"))
            else:
                code = "EXECUTION_IN_PROGRESS_NO_REPLAY"
                detail = ("run started at %s and is still inside its runtime window; "
                          "no automatic replay" % started)
        elif task["state"] in ("SUCCEEDED", "FAILED"):
            code = "ALREADY_EXECUTED"
        elif task["state"] == UNCERTAIN:
            code = "UNCERTAIN_NO_REPLAY"
            detail = ("task is UNCERTAIN (%s); no automatic replay is allowed; "
                      "a new task_id and a new approval are required"
                      % (task.get("controller_status") or "unknown"))
        elif task["state"] == INVALIDATED:
            code = "APPROVAL_INVALIDATED"
        return {"ok": False, "code": code, "detail": detail}

    return _check_bound_content(config, store, task_id, task)


def check_running_unit(config, store, task_id):
    """Recheck the running N02 approval without permitting another begin."""
    task = store.task(task_id)
    if task["state"] != RUNNING or not task.get("async"):
        return {"ok": False, "code": "ASYNC_JOB_NOT_RUNNING"}
    gate = epoch_gate.check_task(task, config, conn=store.db)
    if not gate.get("ok"):
        return gate
    return _check_bound_content(config, store, task_id, task)


def _check_bound_content(config, store, task_id, task):
    stable = intake.read_rescan(config, store, task_id)
    if not stable.get("ok"):
        return {"ok": False, "code": "APPROVAL_INVALIDATED",
                "detail": "bound content changed after approval: %s (%s)"
                          % (stable.get("code"), stable.get("detail"))}

    if not task["approval_digest"] or not task["approval_expires_at"]:
        return {"ok": False, "code": "APPROVAL_UNBOUND", "detail": "approval has no binding"}

    try:
        epoch = epoch_gate.binding_fields(config, conn=store.db)
    except epoch_gate.EpochError as exc:
        return {"ok": False, "code": exc.code, "detail": exc.detail.get("detail") or exc.code}
    expected_binding = binding(task, approved_by=task["approved_by"],
                               expires_at=task["approval_expires_at"],
                               client=config.submitter, epoch=epoch)
    if digest_of(expected_binding) != task["approval_digest"]:
        return {"ok": False, "code": "APPROVAL_BINDING_MISMATCH",
                "detail": "stored fields no longer match the approved digest "
                          "(including the authorization epoch)"}

    moment = protocol.now_utc()
    if protocol.parse_iso(task["approval_expires_at"]) <= moment:
        return {"ok": False, "code": "APPROVAL_EXPIRED",
                "detail": "approval expired at %s" % task["approval_expires_at"]}
    if protocol.parse_iso(task["expires_at"]) <= moment:
        return {"ok": False, "code": "DRAFT_EXPIRED",
                "detail": "draft expired at %s" % task["expires_at"]}
    return {"ok": True, "code": "APPROVED_AND_STABLE", "binding": expected_binding,
            "authorization_epoch": epoch}


def check_repair(config: Config, store: TaskStore, task_id: str) -> dict:
    """Re-check the original approval for one local targeted repair.

    A repair is not a new approval and cannot extend expiry or budget.  Only a
    FAILED workflow task with a still-valid approval may be reopened.
    """
    task = store.task(task_id)
    if task.get("mode") != "WORKFLOW":
        return {"ok": False, "code": "REPAIR_NOT_WORKFLOW",
                "detail": "targeted repair applies to workflow tasks only"}
    if task["state"] != "FAILED":
        return {"ok": False, "code": "REPAIR_NOT_FAILED",
                "detail": "task state is %s; repair requires FAILED" % task["state"]}
    gate = epoch_gate.check_task(task, config, conn=store.db)
    if not gate.get("ok"):
        return {"ok": False, "code": gate.get("code"), "detail": gate.get("detail")}
    stable = intake.read_rescan(config, store, task_id)
    if not stable.get("ok"):
        return {"ok": False, "code": "APPROVAL_INVALIDATED",
                "detail": "bound content changed after approval: %s" % stable.get("code")}
    if not task["approval_digest"] or not task["approval_expires_at"]:
        return {"ok": False, "code": "APPROVAL_UNBOUND", "detail": "approval has no binding"}
    try:
        epoch = epoch_gate.binding_fields(config, conn=store.db)
    except epoch_gate.EpochError as exc:
        return {"ok": False, "code": exc.code, "detail": exc.detail.get("detail") or exc.code}
    expected = binding(task, approved_by=task["approved_by"],
                       expires_at=task["approval_expires_at"], client=config.submitter,
                       epoch=epoch)
    if digest_of(expected) != task["approval_digest"]:
        return {"ok": False, "code": "APPROVAL_BINDING_MISMATCH",
                "detail": "stored fields no longer match the approved digest"}
    moment = protocol.now_utc()
    if protocol.parse_iso(task["approval_expires_at"]) <= moment:
        return {"ok": False, "code": "APPROVAL_EXPIRED",
                "detail": "approval expired at %s; submit a new draft" % task["approval_expires_at"]}
    if protocol.parse_iso(task["expires_at"]) <= moment:
        return {"ok": False, "code": "DRAFT_EXPIRED",
                "detail": "draft expired at %s; submit a new draft" % task["expires_at"]}
    return {"ok": True, "code": "REPAIR_ALLOWED", "binding": expected}
