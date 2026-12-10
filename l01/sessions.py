"""Write native worker sessions into the existing AgentHub Session Index.

Codex keeps a thread object in its own SQLite store; DeepSeek keeps a CLI
session id; K03 clients do not expose a resumable native session.  The index
remains the single place the Controller reads, so a resumed task gets one
identity even when the transport changes.
"""

from __future__ import annotations

from pathlib import Path

from agenthub_workers.storage import atomic_write_json


def _meta(client: str, session_id: str, task: dict, *, transport: str,
          model: str, native_store: str | None, resumable: bool,
          reported_model: str | None = None) -> dict:
    return {
        "native_session": session_id,
        "native_store": native_store,
        "transport": transport,
        "model": model,
        "requested_model": model,
        "reported_model": reported_model or "UNKNOWN",
        "task_id": task.get("task_id"),
        "attempt_id": task.get("attempt_id"),
        "resumable": bool(resumable),
        "client": client,
    }


def record(project: Path, *, client: str, session_id: str, task: dict, status: str,
           transport: str, model: str, native_store: str | None = None,
           evidence: dict | None = None, reported_model: str | None = None) -> dict | None:
    if not session_id:
        return None
    from personal.controller import session_index

    resumable = client in {"deepseek", "codex-deep", "antigravity-cli"} and status in {
        "ACTIVE", "RESULT_READY", "CANCELLED"}
    meta = _meta(client, session_id, task, transport=transport, model=model,
                 native_store=native_store, resumable=resumable,
                 reported_model=reported_model)
    if evidence:
        meta["evidence"] = evidence
    return session_index.upsert_client_session(
        project, client_id=client, session_id=session_id, status=status, meta=meta,
        native_session_id=session_id,
    )


def attach_codex_thread(project: Path, *, thread_id: str, task: dict, model: str,
                        store_path: str | None = None) -> dict | None:
    return record(project, client="codex-deep", session_id=thread_id, task=task,
                  status="RESULT_READY", transport="cli-jsonl", model=model,
                  native_store=store_path)


def write_native_map(project: Path, client: str, payload: dict) -> Path:
    path = (Path(project).resolve() / ".agenthub_personal" / "l01" /
            "sessions" / ("%s.json" % client))
    atomic_write_json(path, payload)
    return path
