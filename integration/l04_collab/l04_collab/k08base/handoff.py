# -*- coding: utf-8 -*-
"""Compact cross-client handoff and session index reuse.

A handoff carries the goal, the owned paths, artifact hashes, failed checks and
the next action.  It never carries the full event log or chat history.
"""
from __future__ import annotations

import json
from pathlib import Path

from l04_collab.paths import bootstrap

bootstrap()

from personal.controller import handoff_contract, session_index  # noqa: E402
from l04_collab.state import k08_dir, read_state, write_json_atomic  # noqa: E402

MAX_HANDOFF_CHARS = 1200


def _index_path(project) -> Path:
    return k08_dir(project) / "session_index.json"


def compact_handoff(project, *, from_client: str, to_client: str, step: dict,
                    artifacts: list[dict], next_action: str,
                    failures: list[str] | None = None) -> dict:
    state = read_state(project)
    payload = {
        "schema": "agenthub.k08.handoff/1",
        "from_client": from_client,
        "to_client": to_client,
        "step_id": step.get("step_id"),
        "role": step.get("role"),
        "goal": str(state.get("goal") or "")[:240],
        "owned_paths": list((step.get("k08") or {}).get("owns") or step.get("owns") or []),
        "artifact_hashes": [{"path": a.get("path"), "sha256": a.get("sha256")}
                            for a in artifacts if a.get("path")],
        "failed_checks": list(failures or []),
        "next_action": next_action,
        "rules": ["leaf task only", "no sub-planning", "write only owned paths"],
    }
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text) > MAX_HANDOFF_CHARS:
        payload["artifact_hashes"] = payload["artifact_hashes"][:6]
        payload["failed_checks"] = payload["failed_checks"][:4]
        payload["next_action"] = payload["next_action"][:200]
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))[:MAX_HANDOFF_CHARS]
        payload["truncated"] = True
    payload["chars"] = len(text)
    payload["text"] = text
    payload["history_duplicated"] = False
    write_json_atomic(k08_dir(project) / "handoffs" / ("%s.json" % step.get("step_id")),
                      {k: v for k, v in payload.items() if k != "text"})
    return payload


def worker_handoff(project, step: dict) -> dict:
    """Reuse the existing TASK41 compact worker handoff contract."""
    try:
        pack = handoff_contract.build_worker_handoff(Path(project).resolve(), step)
        return {"source": "TASK41", "pack": pack, "metrics": pack.get("metrics")}
    except Exception as exc:  # noqa: BLE001 - fall back to the K08 compact form
        return {"source": "K08_FALLBACK", "error": "%s: %s" % (type(exc).__name__, exc)}


def index_session(project, *, client: str, session_id: str, step_id: str,
                  status: str, model: str = "deterministic-fake",
                  artifacts: list[dict] | None = None) -> dict:
    return session_index.upsert_client_session(
        Path(project).resolve(), client_id=client, session_id=session_id,
        step_id=step_id, task_id="%s.%s" % (Path(project).resolve().name, step_id),
        model=model, status=status, artifact_refs=artifacts or [],
        global_index_path=_index_path(project))


def resume_plan(project) -> dict:
    return session_index.get_resume_plan(Path(project).resolve(),
                                         global_index_path=_index_path(project))

