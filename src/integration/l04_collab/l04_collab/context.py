# -*- coding: utf-8 -*-
"""Context delta, plan reuse and minimal handoff -- the cheap path, kept.

The Controller is polled; re-reading the whole event log on every poll is the
expensive default.  L04 keeps the existing mechanisms instead of inventing new
ones:

* **context delta**: ``tools/engineering_ops/incremental`` (A04) returns only
  events after a cursor, with the cursor durable across a disconnect;
* **plan reuse**: a compiled plan is keyed by the callgraph fingerprint of
  ``(goal, constraints, inputs)``; a match re-installs the same steps with zero
  planning calls, and a fully terminal match returns the recorded outcome;
* **session continuation**: ``personal.controller.session_index`` plus
  Token-Saver's ``session_cost`` decide resume vs fresh under a character
  proxy, and never resume UNCERTAIN/UNKNOWN sessions;
* **minimal handoff**: a leaf gets the goal, its owned paths, direct upstream
  hashes, failed checks and the next action -- capped, and never the history.
"""
from __future__ import annotations

import json
from pathlib import Path

from l04_collab import state
from l04_collab.k08base import handoff as handoff_base

MAX_HANDOFF_CHARS = 1200


def _ops():
    from l04_collab.vendor.k09_efficiency import bridge  # noqa: WPS433
    return bridge


def _events(project) -> list:
    incremental = _ops().ops("incremental")
    path = Path(project).resolve() / ".agenthub_personal" / "events.jsonl"
    if not path.is_file():
        return []
    return incremental.events_from_lines(path.read_text(encoding="utf-8").splitlines())


def status_delta(project, cursor: int = 0, *, mode: str = "delta") -> dict:
    incremental = _ops().ops("incremental")
    events = _events(project)
    delta = incremental.query(events, int(cursor), mode=mode)
    full_bytes = len("\n".join(event.raw for event in events)) if events else 0
    delta["full_log_bytes"] = full_bytes
    delta["saved_ratio"] = (round(1.0 - (float(delta.get("bytes") or 0) / full_bytes), 4)
                            if full_bytes else 1.0)
    delta["basis"] = "MEASURED_BYTES_ON_THIS_PROJECT"
    return delta


def session_decision(project, client_id: str = "") -> dict:
    """Resume vs fresh, using the existing index and Token-Saver's proxy."""
    from personal.controller import session_index  # noqa: WPS433
    session_cost = _ops().session_cost()
    project = Path(project).resolve()
    index_path = state.l04_dir(project) / "session_index.json"
    listed = session_index.list_client_sessions(
        project, client_id=client_id or None, only_resumable=False,
        global_index_path=index_path)
    decision = session_cost.choose_session_strategy(
        project, agent=client_id or None, entries=listed["entries"])
    decision["index_entries"] = len(listed["entries"])
    decision["note_policy"] = ("UNCERTAIN and UNKNOWN sessions are excluded by "
                               "session_cost; this only chooses a context shape, "
                               "it never replays a dispatch")
    return decision


def register_session(project, *, client, session_id, step_id, status, model,
                     artifacts=None) -> dict:
    from personal.controller import session_index  # noqa: WPS433
    return session_index.upsert_client_session(
        Path(project).resolve(), client_id=client, session_id=session_id,
        step_id=step_id, task_id="%s.%s" % (Path(project).resolve().name, step_id),
        model=model, status=status, artifact_refs=artifacts or [],
        global_index_path=state.l04_dir(project) / "session_index.json")


def _direct_upstream(project, step) -> list:
    doc = state.read_state(project)
    refs = []
    for dep in step.get("depends_on") or []:
        parent = state.find_step(doc, dep)
        if not parent:
            continue
        for artifact in parent.get("artifacts") or []:
            if artifact.get("path") and artifact.get("sha256"):
                refs.append({"step_id": dep, "path": artifact["path"],
                             "sha256": artifact["sha256"]})
    return refs[:6]


def minimal_context(project, step, plan_step=None, *, next_action="") -> dict:
    project = Path(project).resolve()
    doc = state.read_state(project)
    contract = project / "inputs" / "contract.md"
    contract_text = ""
    if contract.is_file():
        contract_text = contract.read_text(encoding="utf-8")[:600]
    owners = list((plan_step or {}).get("expected_artifacts") or
                  step.get("expected_artifacts") or [])
    payload = {
        "schema": "l04.handoff/1",
        "step_id": step.get("step_id"),
        "role": step.get("role"),
        "client": step.get("agent"),
        "goal": str(doc.get("goal") or "")[:240],
        "contract_excerpt": contract_text,
        "owned_paths": owners,
        "upstream_artifacts": _direct_upstream(project, step),
        "failed_checks": [str(step.get("reason_code") or ""),
                          str(step.get("error") or "")][:2] if step.get("attempt") else [],
        "next_action": str(next_action or "execute this step only; do not replan")[:200],
        "rules": ["leaf task only", "write only owned paths",
                  "no history replay", "no sub-planning"],
        "history_duplicated": False,
    }
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text) > MAX_HANDOFF_CHARS:
        payload["upstream_artifacts"] = payload["upstream_artifacts"][:3]
        payload["contract_excerpt"] = payload["contract_excerpt"][:300]
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))[:MAX_HANDOFF_CHARS]
        payload["truncated"] = True
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))[:MAX_HANDOFF_CHARS]
    payload["text"] = text
    payload["chars"] = len(text)
    state.write_json_atomic(state.l04_dir(project) / "context" /
                            ("%s.json" % step.get("step_id")),
                            {k: v for k, v in payload.items() if k != "text"})
    return payload
