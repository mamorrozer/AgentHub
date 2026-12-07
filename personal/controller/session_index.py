# -*- coding: utf-8 -*-
"""Per-client Session Resume Index for AgentHub Leader Controller.

Tracks resumable and terminal session pointers per client (Antigravity native
CLI/sub-session, AgentHub V1.4 conversation session, Doubao, OpenCode,
WorkBuddy, Local, and TASK46 external adapters) without duplicating state.json.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from personal import core, runtime as _runtime

SCHEMA = "agenthub.controller.session-index/1"
STATE_NAME = ".agenthub_personal"
WORKSPACE = Path(__file__).resolve().parents[2]
DEFAULT_GLOBAL_INDEX = _runtime.panel_state() / "session_index.json"
_INDEX_LOCK = threading.RLock()

_NON_RESUMABLE_STATUSES = frozenset({
    "UNCERTAIN",
    "UNKNOWN",
    "QUOTA_BLOCKED",
    "FORBIDDEN_POLICY",
    "MANUAL_REQUIRED",
})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(str(tmp), str(path))
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05)


def project_index_path(project: str | Path) -> Path:
    return Path(project).resolve() / STATE_NAME / "sessions" / "client_sessions.json"


def _is_resumable(client_id: str, status: str, session_id: str,
                  meta: dict | None = None) -> bool:
    st = str(status or "").upper()
    if st in _NON_RESUMABLE_STATUSES:
        return False
    if not str(session_id or "").strip():
        return False
    meta = meta or {}
    if meta.get("resumable") is True:
        return st in ("ACTIVE", "PAUSED", "CANCELLED", "COMPLETED", "PENDING",
                      "OPEN", "FAILED", "RESULT_READY")
    if client_id in ("opencode", "workbuddy"):
        return False
    if client_id == "codex":
        return bool(meta.get("native_session"))
    return st in ("ACTIVE", "PAUSED", "CANCELLED", "COMPLETED", "PENDING", "OPEN", "FAILED")


def _resume_hint(client_id: str, status: str, session_id: str, step_id: str) -> str:
    st = str(status or "").upper()
    if st == "UNCERTAIN":
        return f"UNCERTAIN step {step_id}: must reconcile manually before any new launch; never auto-replay."
    if st == "UNKNOWN":
        return f"UNKNOWN outcome on {step_id}: inspect logs/artifacts first; never auto-replay."
    if client_id == "antigravity" and session_id:
        return f"agy.exe --conversation {session_id} (or set step session_from={step_id})"
    if client_id == "agenthub_v14" and session_id:
        return f"personal.cli chat --session {session_id} / controller.resume"
    if client_id == "codex-deep" and session_id:
        return f"codex exec resume {session_id} (native thread preserved)"
    if client_id == "deepseek" and session_id:
        return f"claude --resume {session_id} (K01 native CLI session)"
    if client_id == "workbuddy":
        return "MANUAL_REQUIRED: follow human handoff in results/ or TASK46 adapter."
    if client_id == "opencode":
        return "QUOTA_BLOCKED: do not retry OpenCode; switch worker to antigravity/doubao."
    return f"Session {session_id} recorded ({st})."


def upsert_client_session(
    project: str | Path,
    *,
    client_id: str,
    session_id: str,
    step_id: str = "",
    task_id: str = "",
    model: str = "UNKNOWN",
    status: str = "ACTIVE",
    artifact_refs: list[dict[str, Any]] | None = None,
    checkpoint_sha256: str = "",
    meta: dict[str, Any] | None = None,
    native_session_id: str = "",
    global_index_path: Path | None = None,
) -> dict[str, Any]:
    """Insert or update a per-client session pointer in both project and global indexes."""
    proj = Path(project).resolve()
    cid = str(client_id or "unknown").strip().lower()
    sid = str(session_id or "").strip()
    if not sid:
        raise ValueError("session_id is required")

    meta = dict(meta or {})
    if native_session_id:
        meta.setdefault("native_session", native_session_id)
    resumable = _is_resumable(cid, status, sid, meta)
    entry = {
        "client_id": cid,
        "session_id": sid,
        "project": str(proj),
        "project_name": proj.name,
        "step_id": str(step_id or ""),
        "task_id": str(task_id or ""),
        "model": str(model or "UNKNOWN"),
        "status": str(status or "UNKNOWN").upper(),
        "resumable": resumable,
        "requires_manual_reconcile": str(status or "").upper() in ("UNCERTAIN", "UNKNOWN"),
        "artifact_refs": list(artifact_refs or []),
        "checkpoint_sha256": str(checkpoint_sha256 or ""),
        "resume_hint": _resume_hint(cid, status, sid, step_id),
        "meta": meta,
        "updated_at": _now(),
    }

    with _INDEX_LOCK:
        p_path = project_index_path(proj)
        p_doc = _read_json(p_path, {"schema": SCHEMA, "project": str(proj), "entries": []})
        entries = [e for e in (p_doc.get("entries") or [])
                   if not (e.get("client_id") == cid and e.get("session_id") == sid)]
        entries.append(entry)
        entries.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
        p_doc["entries"] = entries[:200]
        p_doc["updated_at"] = _now()
        _write_json(p_path, p_doc)

        g_path = global_index_path or DEFAULT_GLOBAL_INDEX
        g_doc = _read_json(g_path, {"schema": SCHEMA, "entries": []})
        g_entries = [e for e in (g_doc.get("entries") or [])
                     if not (e.get("project") == str(proj) and e.get("client_id") == cid and e.get("session_id") == sid)]
        g_entries.append(entry)
        g_entries.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
        g_doc["entries"] = g_entries[:500]
        g_doc["updated_at"] = _now()
        _write_json(g_path, g_doc)
    return entry


def sync_from_project_state(
    project: str | Path,
    *,
    global_index_path: Path | None = None,
) -> dict[str, Any]:
    """Synchronize client session index directly from state.json and v14 sessions."""
    proj = Path(project).resolve()
    synced: list[dict[str, Any]] = []
    if (proj / STATE_NAME / "state.json").is_file():
        state = core.load_state(proj)
        for step in state.get("steps") or []:
            agent = str(step.get("agent") or "local").lower()
            sid = str(step.get("client_session_id")
                      or step.get("antigravity_session_id")
                      or step.get("run_id") or "").strip()
            if not sid:
                continue
            model = str(step.get("model_observed") or step.get("model") or "UNKNOWN")
            art_refs = [
                {"path": a.get("path"), "sha256": a.get("sha256")}
                for a in (step.get("artifacts") or [])
                if a.get("path")
            ]
            ckpt = art_refs[0]["sha256"] if art_refs and art_refs[0].get("sha256") else ""
            synced.append(upsert_client_session(
                proj,
                client_id=agent,
                session_id=sid,
                step_id=str(step.get("step_id") or ""),
                task_id=f"{proj.name}.{step.get('step_id')}",
                model=model,
                status=str(step.get("status") or "UNKNOWN"),
                artifact_refs=art_refs,
                checkpoint_sha256=ckpt,
                meta={"attempt": step.get("attempt"), "reason_code": step.get("reason_code"),
                      "native_session": step.get("client_session_id"),
                      "transport": step.get("client_transport")},
                global_index_path=global_index_path,
            ))

    v14_sess_dir = proj / STATE_NAME / "sessions"
    if v14_sess_dir.is_dir():
        for sf in sorted(v14_sess_dir.glob("SES-*.json")):
            doc = _read_json(sf, {})
            if doc.get("id"):
                synced.append(upsert_client_session(
                    proj,
                    client_id="agenthub_v14",
                    session_id=str(doc["id"]),
                    task_id=str(doc.get("draft_id") or ""),
                    model="leader_session",
                    status=str(doc.get("status") or "OPEN"),
                    meta={"title": doc.get("title"), "mode": doc.get("mode")},
                    global_index_path=global_index_path,
                ))
    return {"schema": SCHEMA, "project": str(proj), "synced_count": len(synced), "entries": synced}


def list_client_sessions(
    project: str | Path | None = None,
    *,
    client_id: str | None = None,
    only_resumable: bool = False,
    global_index_path: Path | None = None,
) -> dict[str, Any]:
    """Query indexed sessions for one project or across all indexed projects."""
    if project is not None:
        doc = _read_json(project_index_path(project), {"schema": SCHEMA, "entries": []})
    else:
        doc = _read_json(global_index_path or DEFAULT_GLOBAL_INDEX, {"schema": SCHEMA, "entries": []})

    entries = list(doc.get("entries") or [])
    if client_id:
        cid = client_id.strip().lower()
        entries = [e for e in entries if e.get("client_id") == cid]
    if only_resumable:
        entries = [e for e in entries if e.get("resumable")]
    return {
        "schema": SCHEMA,
        "project": str(Path(project).resolve()) if project is not None else None,
        "count": len(entries),
        "entries": entries,
    }


def get_resume_plan(
    project: str | Path,
    *,
    global_index_path: Path | None = None,
    sync: bool = False,
) -> dict[str, Any]:
    """Build a safe resume recommendation across clients without auto-replaying UNCERTAIN.

    AG02-R2: the plan is a *read*.  ``sync_from_project_state`` writes
    ``client_sessions.json`` and the global index, so it is no longer implied:
    a caller that wants the index refreshed passes ``sync=True``.  With the
    default the query leaves the project untouched (READ_ONLY_PROOF.json).
    """
    proj = Path(project).resolve()
    if sync:
        sync_from_project_state(proj, global_index_path=global_index_path)
    all_entries = list_client_sessions(proj, global_index_path=global_index_path)["entries"]
    blocked_reconcile = [e for e in all_entries if e.get("requires_manual_reconcile")]
    resumable = [e for e in all_entries if e.get("resumable")]
    by_client: dict[str, list[dict[str, Any]]] = {}
    for e in all_entries:
        by_client.setdefault(e["client_id"], []).append(e)

    return {
        "schema": "agenthub.controller.resume-plan/1",
        "project": str(proj),
        "can_auto_resume": len(blocked_reconcile) == 0 and len(resumable) > 0,
        "requires_manual_reconcile": blocked_reconcile,
        "resumable_sessions": resumable,
        "by_client": {cid: items[:5] for cid, items in by_client.items()},
        "policy_note": "UNCERTAIN/UNKNOWN sessions are never replayed automatically; reconcile explicitly first.",
    }
