# -*- coding: utf-8 -*-
"""Per-task / per-client / per-project launch limits over existing records.

N05 is forbidden to add a second production scheduler or a second online
ledger, so this counter is a *view*, not a new database.  It derives launches
from records that already exist:

* ``state.json`` steps (``attempt`` counts a relaunch);
* ``events.jsonl`` (L04 quota/orchestration reservation events);
* ``client_sessions.json`` (one receipt per worker identity);
* ``workers/.../launch_fact.json`` (OS-level start facts, when supplied).

The check is an advisory preflight.  Admission still belongs to the existing
``QuotaGate`` / ``ControllerBudget``; this module only refuses a launch that
would exceed the configured shape.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import buckets

SCHEMA = "agenthub.cost_mode.launch-limits/1"


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return default


def _parse_ts(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _inside(ts, window_start, now) -> bool:
    return bool(ts) and window_start <= ts <= now


def _task_matches(candidate, task_id) -> bool:
    if not task_id:
        return True
    left = str(candidate or "")
    return left == task_id or left.endswith("." + task_id) or task_id.endswith("." + left)


def collect(project, *, launch_root=None, policy=None) -> dict:
    """Return labelled launch counts from existing records."""
    project = Path(project).resolve()
    personal = project / ".agenthub_personal"
    state_doc = _read_json(personal / "state.json", {}) or {}
    sessions_doc = _read_json(personal / "sessions" / "client_sessions.json", {}) or {}
    events = []
    events_path = personal / "events.jsonl"
    if events_path.is_file():
        for line in events_path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except ValueError:
                continue

    records = []

    for step in state_doc.get("steps") or []:
        if not isinstance(step, dict):
            continue
        if str(step.get("execution_mode") or "") != "CLI_ARTIFACT_WORKER":
            continue
        attempts = max(0, int(step.get("attempt") or 0))
        if attempts == 0 and str(step.get("status") or "") in ("COMPLETED", "FAILED"):
            attempts = 1
        stamp = _parse_ts(step.get("finished_at") or step.get("started_at"))
        records.append({
            "source": "state.steps", "task_id": step.get("step_id"),
            "client": str(step.get("agent") or "").lower(),
            "count": attempts, "ts": stamp,
            "basis": "RECORDED_ATTEMPT",
        })

    for event in events:
        kind = str(event.get("kind") or "")
        if kind == "L04_QUOTA_RESERVED":
            records.append({"source": "events.jsonl", "task_id": event.get("step_id"),
                            "client": str(event.get("client") or "").lower(),
                            "count": 1, "ts": _parse_ts(event.get("ts") or event.get("at")),
                            "basis": "RECORDED_RESERVATION"})
        elif kind == "L04_ORCH_BUDGET_SETTLED" and event.get("launched"):
            records.append({"source": "events.jsonl", "task_id": event.get("step_id"),
                            "client": "", "count": 1,
                            "ts": _parse_ts(event.get("ts") or event.get("at")),
                            "basis": "RECORDED_LAUNCH"})

    for entry in sessions_doc.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("status") or "").upper() in ("PREPARED", "PENDING"):
            continue
        if not entry.get("session_id"):
            continue
        records.append({"source": "client_sessions.json",
                        "task_id": entry.get("task_id") or entry.get("step_id"),
                        "client": str(entry.get("client_id") or "").lower(),
                        "count": 1, "ts": _parse_ts(entry.get("updated_at")),
                        "basis": "RECORDED_SESSION"})

    fact_count = 0
    if launch_root:
        root = Path(launch_root)
        for fact_path in sorted(root.rglob("launch_fact.json")):
            fact = _read_json(fact_path, {}) or {}
            if not fact.get("started"):
                continue
            fact_count += 1
            records.append({"source": "launch_fact.json",
                            "task_id": fact.get("task_id"),
                            "client": str(fact.get("client") or "").lower(),
                            "count": 1,
                            "ts": _parse_ts(fact.get("started_at")),
                            "basis": "OS_LAUNCH_FACT"})

    # A session receipt and a state attempt describe the same launch; keep the
    # strongest evidence per (task, client) instead of summing every source.
    strongest = {}
    for item in records:
        key = (str(item["task_id"] or ""), str(item["client"] or ""))
        current = strongest.get(key)
        rank = {"OS_LAUNCH_FACT": 3, "RECORDED_ATTEMPT": 2,
                "RECORDED_SESSION": 1, "RECORDED_RESERVATION": 0,
                "RECORDED_LAUNCH": 0}.get(item["basis"], 0)
        if current is None or rank > current["rank"]:
            strongest[key] = {"record": item, "rank": rank}
        else:
            strongest[key]["record"]["count"] = max(
                strongest[key]["record"]["count"], int(item["count"]))

    effective = [value["record"] for value in strongest.values()]
    by_client, by_task = {}, {}
    for item in effective:
        client = buckets.bucket_for(item["client"], policy) or "unknown"
        by_client[client] = by_client.get(client, 0) + int(item["count"])
        task = str(item["task_id"] or "unknown")
        by_task[task] = by_task.get(task, 0) + int(item["count"])

    return {
        "schema": SCHEMA + ".collect",
        "project": str(project),
        "sources": sorted({item["source"] for item in effective}),
        "records": len(effective),
        "raw_records": len(records),
        "launch_facts": fact_count,
        "by_client": by_client,
        "by_task": by_task,
        "records_detail": effective,
        "basis": "HISTORICAL_RECOMPUTE",
        "note": ("counts are derived from existing records; the strongest evidence "
                 "wins so one launch is not counted once per source"),
    }


def check(project, *, task_id=None, client=None, policy=None,
          launch_root=None, now=None, requested=1) -> dict:
    """Refuse a launch shape that exceeds the configured limits."""
    limits = (policy or {}).get("limits") or {}
    counts = collect(project, launch_root=launch_root, policy=policy)
    now_dt = now or datetime.now(timezone.utc)
    if isinstance(now_dt, str):
        now_dt = _parse_ts(now_dt) or datetime.now(timezone.utc)
    window_start = now_dt - timedelta(hours=1)

    reasons, code = [], None
    per_task = int(limits.get("per_task_launches") or 2)
    per_client = int(limits.get("per_client_launches_per_task") or 1)
    per_project = int(limits.get("per_project_launches_per_hour") or 20)
    hard_cap = int(limits.get("hard_cap_per_request") or 4)

    task_count = 0
    for key, value in counts["by_task"].items():
        if _task_matches(key, task_id):
            task_count += int(value)
    if task_id and task_count + requested > per_task:
        code = "COST_MODE_TASK_LAUNCH_LIMIT"
        reasons.append("task %s already used %d of %d launches"
                       % (task_id, task_count, per_task))

    client_count = 0
    canonical = buckets.bucket_for(client, policy) if client else None
    for item in counts["records_detail"]:
        if not _task_matches(item.get("task_id"), task_id):
            continue
        if canonical and buckets.bucket_for(item.get("client"), policy) != canonical:
            continue
        client_count += int(item.get("count") or 0)
    if canonical and client_count + requested > per_client:
        code = code or "COST_MODE_CLIENT_LAUNCH_LIMIT"
        reasons.append("client %s already used %d of %d launches for this task"
                       % (canonical, client_count, per_client))

    hour_count = 0
    for item in counts["records_detail"]:
        if _inside(_parse_ts(item.get("ts")), window_start, now_dt):
            hour_count += int(item.get("count") or 0)
    if hour_count + requested > per_project:
        code = code or "COST_MODE_PROJECT_RATE_LIMIT"
        reasons.append("project used %d of %d launches in the last hour"
                       % (hour_count, per_project))

    if requested > hard_cap:
        code = code or "COST_MODE_HARD_CAP"
        reasons.append("one request asks for %d launches; hard cap is %d"
                       % (requested, hard_cap))

    return {
        "schema": SCHEMA + ".check",
        "decision": "BLOCKED" if code else "ALLOW",
        "code": code or "COST_MODE_LIMIT_OK",
        "reasons": reasons,
        "requested": int(requested),
        "observed": {"task": task_count, "client": client_count,
                     "project_last_hour": hour_count},
        "limits": {"per_task": per_task, "per_client_per_task": per_client,
                   "per_project_per_hour": per_project, "hard_cap": hard_cap},
        "counts": counts,
        "authority": ("advisory preflight over existing records; admission stays "
                      "with QuotaGate/ControllerBudget"),
        "note": "a block never falls back to a cheaper client automatically",
    }


def report(project, *, launch_root=None, policy=None) -> dict:
    counts = collect(project, launch_root=launch_root, policy=policy)
    limits = (policy or {}).get("limits") or {}
    return {
        "schema": SCHEMA + ".report",
        "observed": {"by_client": counts["by_client"], "by_task": counts["by_task"],
                     "records": counts["records"], "launch_facts": counts["launch_facts"]},
        "limits": {key: limits.get(key) for key in
                   ("per_task_launches", "per_client_launches_per_task",
                    "per_project_launches_per_hour", "hard_cap_per_request")},
        "sources": counts["sources"],
        "basis": counts["basis"],
    }
