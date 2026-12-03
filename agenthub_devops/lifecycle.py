# -*- coding: utf-8 -*-
"""Task lifecycle: cancellation, stage freeze and the single-writer rule.

* **cancel** keeps the workspace for audit; it stops new patch registration for
  the task and never deletes evidence;
* **freeze** locks a stage (``split`` / ``development`` / ``merge`` / ``release``)
  so no write command may cross it until an explicit unfreeze;
* **single writer** is enforced on the release directory: the first integrator
  to claim it owns it, and a second writer is refused instead of racing.
"""
from __future__ import annotations

import uuid
from pathlib import Path

from agenthub_devops import compat, patches, util

STAGES = ("split", "development", "merge", "release")
SCHEMA_FREEZE = "s09.stage-freeze/1"
SCHEMA_WRITER = "s09.release-writer/1"


class LifecycleError(RuntimeError):
    pass


class FrozenError(LifecycleError):
    pass


class WriterConflict(LifecycleError):
    pass


def _freeze_path(root) -> Path:
    return Path(root) / "state" / "freeze.json"


def load_freeze(root) -> dict:
    doc = util.read_json(_freeze_path(root), {})
    if not doc:
        doc = {"schema": SCHEMA_FREEZE, "stages": {}, "history": []}
    doc.setdefault("stages", {})
    doc.setdefault("history", [])
    return doc


def freeze(root, stage: str, *, reason: str = "", actor: str = "operator") -> dict:
    stage = str(stage or "").strip().lower()
    if stage not in STAGES:
        raise LifecycleError("unknown stage %r; expected one of %s"
                             % (stage, ", ".join(STAGES)))
    doc = load_freeze(root)
    if stage in doc["stages"]:
        return {"ok": True, "stage": stage, "already": True,
                "freeze": doc["stages"][stage]}
    doc["stages"][stage] = {"stage": stage, "frozen_at": util.now(),
                            "actor": actor, "reason": reason or "manual freeze"}
    doc["history"].append({"action": "freeze", "stage": stage, "at": util.now(),
                           "actor": actor})
    util.write_json(_freeze_path(root), doc)
    return {"ok": True, "stage": stage, "already": False,
            "freeze": doc["stages"][stage]}


def unfreeze(root, stage: str, *, actor: str = "operator") -> dict:
    stage = str(stage or "").strip().lower()
    doc = load_freeze(root)
    if stage not in doc["stages"]:
        return {"ok": True, "stage": stage, "already": True}
    removed = doc["stages"].pop(stage)
    doc["history"].append({"action": "unfreeze", "stage": stage, "at": util.now(),
                           "actor": actor})
    util.write_json(_freeze_path(root), doc)
    return {"ok": True, "stage": stage, "already": False, "removed": removed}


def is_frozen(root, stage: str) -> bool:
    return str(stage) in (load_freeze(root).get("stages") or {})


def assert_not_frozen(root, stage: str, action: str) -> None:
    doc = load_freeze(root)
    row = (doc.get("stages") or {}).get(stage)
    if row:
        raise FrozenError("%s rejected: stage %r is frozen since %s (%s)"
                          % (action, stage, row.get("frozen_at"), row.get("reason")))


def cancel(root, draft: dict, task: dict, *, reason: str = "",
           actor: str = "operator") -> dict:
    root = Path(root).resolve()
    entry = compat.get_entry(root, task["assignment_key"]) or {}
    if entry.get("status") == "COMPLETED" and entry.get("merged"):
        raise LifecycleError("%s is already merged; cancellation refused"
                             % task["task_id"])
    cancelled_patches = []
    for row in patches.list_patches(root, task_id=task["task_id"]):
        if row.get("status") in ("CANDIDATE", "APPROVED", "TESTING", "TESTED_PASS"):
            patches.set_status(root, row["patch_id"], "CANCELLED",
                               cancelled_reason=reason or "task cancelled")
            cancelled_patches.append(row["patch_id"])
    ws = Path(root) / task["workspace"]
    record = {"schema": "s09.cancelled-task/1", "task_id": task["task_id"],
              "module_id": task["module_id"], "reason": reason,
              "actor": actor, "cancelled_at": util.now(),
              "cancelled_patches": cancelled_patches,
              "workspace": task["workspace"],
              "note": "workspace is kept for audit; no files were deleted"}
    util.write_json(ws / ".devops" / "cancelled.json", record)
    compat.mark(root, task["assignment_key"], "CANCELLED",
                cancelled_at=record["cancelled_at"], reason=reason)
    return {"ok": True, **record}


def writer_path(root, release_dir: str) -> Path:
    return Path(root) / release_dir / ".writer.json"


def load_writer(root, release_dir: str) -> dict:
    return util.read_json(writer_path(root, release_dir), {})


def claim_release_writer(root, release_dir: str, writer: str, plan_id: str) -> dict:
    if not str(writer or "").strip():
        raise WriterConflict("integrator id is required to write the release dir")
    path = writer_path(root, release_dir)
    doc = load_writer(root, release_dir)
    if doc:
        if doc.get("writer") != writer and doc.get("writes"):
            raise WriterConflict(
                "release dir %r is owned by %r; %r must not write it"
                % (release_dir, doc.get("writer"), writer))
        if doc.get("writer") != writer:
            raise WriterConflict(
                "release dir %r has a claim by %r without writes; resolve "
                "explicitly before switching writer" % (release_dir, doc.get("writer")))
        return doc
    doc = {"schema": SCHEMA_WRITER, "release_dir": release_dir,
           "writer": writer, "claim_id": "w-" + uuid.uuid4().hex[:10],
           "claimed_at": util.now(), "plan_id": plan_id, "writes": []}
    util.write_json(path, doc)
    return doc


def assert_writer(root, release_dir: str, writer: str) -> dict:
    doc = load_writer(root, release_dir)
    if not doc:
        raise WriterConflict("release dir %r has no writer claim" % release_dir)
    if doc.get("writer") != writer:
        raise WriterConflict("release dir %r is owned by %r, not %r"
                             % (release_dir, doc.get("writer"), writer))
    return doc


def record_write(root, release_dir: str, writer: str, plan_id: str,
                 digest: str) -> dict:
    doc = assert_writer(root, release_dir, writer)
    doc.setdefault("writes", []).append({"plan_id": plan_id, "at": util.now(),
                                         "digest": digest})
    util.write_json(writer_path(root, release_dir), doc)
    return doc


def status(root, draft: dict) -> dict:
    root = Path(root).resolve()
    freeze_doc = load_freeze(root)
    writer = load_writer(root, draft["release"]["dir"])
    rows = []
    for task in draft["tasks"]:
        entry = compat.get_entry(root, task["assignment_key"]) or {}
        live = patches.latest_for_task(root, task["task_id"])
        rows.append({
            "task_id": task["task_id"], "module_id": task["module_id"],
            "owner": task["owner"], "stage": task["stage"],
            "assignment_status": entry.get("status") or "DRAFT",
            "workspace": task["workspace"],
            "workspace_exists": (root / task["workspace"]).is_dir(),
            "patch_id": live.get("patch_id"),
            "patch_status": live.get("status") or "NONE",
            "test": (live.get("test") or {}).get("status"),
        })
    return {"schema": "s09.status/1", "goal_id": draft["goal_id"],
            "frozen": sorted(freeze_doc.get("stages") or {}),
            "release_writer": writer.get("writer") or "",
            "tasks": rows, "checked_at": util.now()}
