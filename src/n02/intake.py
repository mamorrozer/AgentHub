# -*- coding: utf-8 -*-
"""N02 intake: validate drafts dropped in the inbound folder.

The inbound folder is the ONLY thing a remote client may write to.  This module
reads it, validates every draft against the fixed structure / project identity /
path boundary / content hash rules, and records one ledger row.  It never
approves, never queues for a worker, and never starts the Controller.

A file that fails validation is not deleted and not modified: a rejection
sidecar is written next to it so the outcome is auditable by the submitter.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import protocol
from .config import Config, ConfigError
from .store import StoreError, TaskStore, write_json

MAX_DRAFT_BYTES = 262144


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def describe_destinations(config: Config) -> dict:
    """Exact directory contract for the remote desktop file exchange."""
    return {
        "draft_inbox": str(config.inbox),
        "draft_inbox_write_only": True,
        "reject_sidecars": str(config.reject_dir),
        "result_outbox": str(config.outbox),
        "result_outbox_read_only": True,
        "rule": ("Remote Desktop Commander read access is a file capability only. "
                 "It is not an AgentHub MCP tool grant, produces no approval and "
                 "starts no execution."),
    }


def scan(config: Config, store: TaskStore) -> dict:
    created, duplicates, rejected, unchanged = [], [], [], []
    files = sorted([p for p in config.inbox.iterdir()
                    if p.is_file() and p.suffix.lower() == ".json" and not p.name.startswith(".")],
                   key=lambda p: (p.stat().st_mtime, p.name))

    for path in files:
        try:
            size = path.stat().st_size
            if size > MAX_DRAFT_BYTES:
                raise protocol.DraftError("DRAFT_TOO_LARGE",
                                          "draft is %d bytes (limit %d)" % (size, MAX_DRAFT_BYTES))
            data = path.read_bytes()
            file_sha = protocol.sha256_bytes(data)

            previous = store.db.execute(
                "SELECT task_id, state FROM tasks WHERE file_sha256 = ?", (file_sha,)).fetchone()
            if previous is not None:
                unchanged.append({"file": path.name, "file_sha256": file_sha,
                                  "task_id": previous["task_id"], "state": previous["state"]})
                continue

            raw = protocol.draft_from_bytes(data)
            project_id = raw.get("project_id") if isinstance(raw, dict) else None
            if not isinstance(project_id, str):
                raise protocol.DraftError("PROJECT_ID_MISSING", "draft has no project_id")
            root = config.project_root(project_id)
            marker = protocol.project_marker(root)
            payload = protocol.normalize_draft(raw, project_root=root, project=marker)

            outcome = store.receive(payload, draft_path=str(path), file_sha256=file_sha,
                                    submitted_by=config.submitter, actor="n02-intake")
            entry = {"file": path.name, "task_id": outcome["task"]["task_id"],
                     "state": outcome["task"]["state"], "content_sha256": payload["content_sha256"],
                     "file_sha256": file_sha}
            if outcome["result"] == "duplicate":
                entry["duplicate_of"] = outcome.get("duplicate_of")
                duplicates.append(entry)
            else:
                created.append(entry)
        except protocol.DraftError as exc:
            rejected.append(_reject(config, store, path, exc.code, exc.message))
        except ConfigError as exc:
            rejected.append(_reject(config, store, path, exc.code, exc.message))
        except StoreError as exc:
            rejected.append(_reject(config, store, path, exc.code, exc.message))
        except OSError as exc:
            rejected.append(_reject(config, store, path, "DRAFT_READ_ERROR", str(exc)))

    return {
        "scanned": len(files), "created": created, "duplicates": duplicates,
        "rejected": rejected, "unchanged": unchanged,
        "mutates": ["ledger:tasks", "ledger:rejects", "inbox/rejected sidecars"],
        "pure_read_only": False,
        "note": ("Drafts are recorded only. Nothing is approved, queued or executed by this scan. "
                 "This command does write ledger state (RECEIVED/reject rows) and rejection sidecars."),
        "destinations": describe_destinations(config),
    }


def _reject(config: Config, store: TaskStore, path: Path, code: str, detail: str) -> dict:
    try:
        file_sha = protocol.sha256_file(path)
    except OSError:
        file_sha = "0" * 64
    store.record_reject(file_sha256=file_sha, file_name=path.name, code=code, detail=detail)
    store.event(None, "draft_rejected", actor="n02-intake", state=None,
                detail={"file": path.name, "code": code, "detail": detail[:400]})
    sidecar = config.reject_dir / ("%s.%s.json" % (path.stem, code))
    write_json(sidecar, {
        "schema": "agenthub.n02.reject/1",
        "at": _now_iso(),
        "file": path.name,
        "file_sha256": file_sha,
        "code": code,
        "detail": detail,
        "original_left_in_place": True,
        "no_execution": True,
    })
    return {"file": path.name, "code": code, "detail": detail, "sidecar": str(sidecar)}


def read_rescan(config: Config, store: TaskStore, task_id: str) -> dict:
    """Re-read a task's bound draft file and recompute every bound digest."""
    row = store.task(task_id)  # parsed view: allowed_files/budget are real objects
    draft_path = Path(row["draft_path"])
    if not draft_path.is_file():
        return {"ok": False, "code": "DRAFT_FILE_MISSING", "detail": str(draft_path)}
    data = draft_path.read_bytes()
    file_sha = protocol.sha256_bytes(data)
    if file_sha != row["file_sha256"]:
        return {"ok": False, "code": "DRAFT_FILE_CHANGED",
                "detail": "draft bytes changed since intake", "bound": row["file_sha256"],
                "actual": file_sha}
    try:
        root = config.project_root(row["project_id"])
        marker = protocol.project_marker(root)
    except ConfigError as exc:
        return {"ok": False, "code": exc.code, "detail": exc.message}
    except protocol.DraftError as exc:
        return {"ok": False, "code": exc.code, "detail": exc.message}
    if marker["identity"] != row["project_identity"]:
        return {"ok": False, "code": "PROJECT_IDENTITY_CHANGED",
                "detail": "project identity marker changed since approval"}
    for item in row["allowed_files"] if isinstance(row["allowed_files"], list) else []:
        candidate = protocol.resolve_file(root / marker["content_root"], item["path"])
        if not candidate.is_file():
            return {"ok": False, "code": "INPUT_MISSING", "detail": item["path"]}
        if protocol.sha256_file(candidate) != item["sha256"]:
            return {"ok": False, "code": "INPUT_CHANGED",
                    "detail": "declared input bytes changed: %s" % item["path"]}
    try:
        raw = protocol.draft_from_bytes(data)
        if raw.get("schema") == protocol.SCHEMA_V4 and any(
                u.get("runner_mode") == "host_team" for u in (row.get("async") or {}).get("units", [])):
            from agenthub_orchestration import engineering_team
            team = engineering_team.load(config, row["project_id"], row["goal"],
                                         rework_of=row["async"].get("rework_of"))
            marker = dict(marker, host_units=team.units)
        if any(u["runner_mode"].startswith("repair_repo_")
               for u in (row.get("async") or {}).get("units", [])):
            from agenthub_orchestration.repo_execution import deadline_policy
            marker = deadline_policy(config, row["project_id"], marker)
        moment = protocol.parse_iso(row["received_at"])
        payload = protocol.normalize_draft(raw, project_root=root, project=marker, moment=moment)
    except protocol.DraftError as exc:
        return {"ok": False, "code": exc.code, "detail": exc.message}
    if payload["content_sha256"] != row["content_sha256"]:
        return {"ok": False, "code": "CONTENT_CHANGED", "detail": "content digest differs",
                "bound": row["content_sha256"], "actual": payload["content_sha256"]}
    return {"ok": True, "code": "BINDING_STABLE", "file_sha256": file_sha,
            "content_sha256": row["content_sha256"]}
