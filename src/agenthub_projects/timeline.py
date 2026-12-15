# -*- coding: utf-8 -*-
"""Read-only project timeline: tasks, artifacts, memory, history.

All values come from the existing project state and Controller views.  This
module only shapes them for the S03 UI; it never writes task state.
"""
from __future__ import annotations

from pathlib import Path

from .util import now_iso


def _safe(call, default=None):
    try:
        return call()
    except Exception as exc:  # noqa: BLE001 - a broken project must not kill the page
        return {"error": "%s: %s" % (type(exc).__name__, exc)} if default is None else default


def _short(text, limit: int = 240) -> str:
    value = str(text or "").replace("\r", "")
    return value if len(value) <= limit else value[:limit - 3] + "..."


def build(profile: dict) -> dict:
    target = Path((profile.get("target") or {}).get("path") or "")
    base = {
        "schema": "agenthub.s03.timeline/1",
        "project_id": profile.get("project_id"),
        "generated_at": now_iso(),
        "target": str(target),
        "status": profile.get("status"),
    }
    if profile.get("status") != "active" or not target.is_dir():
        base.update({"state": "exited" if profile.get("status") == "exited" else "missing",
                     "note": "项目已退出登记或目录不可用；只保留登记与授权历史。",
                     "tasks": [], "artifacts": {"count": 0, "items": []},
                     "memory": {"count": 0, "items": []},
                     "history": {"events": [], "handoffs": []}})
        return base
    try:
        from personal import workbench  # type: ignore
    except Exception as exc:  # noqa: BLE001
        base.update({"state": "unavailable", "error": str(exc)})
        return base
    view = _safe(lambda: workbench.view(target), {})
    if isinstance(view, dict) and view.get("error"):
        base.update({"state": "error", "error": view["error"]})
        return base
    steps = []
    for step in (view.get("steps") or [])[:40]:
        steps.append({
            "step_id": step.get("step_id"), "title": step.get("title"),
            "status": step.get("status"), "agent": step.get("agent"),
            "role": step.get("role"), "attempt": step.get("attempt"),
            "started_at": step.get("started_at"), "finished_at": step.get("finished_at"),
            "reason_code": step.get("reason_code"),
            "error": _short(step.get("error"), 160),
            "artifacts": len(step.get("artifacts") or []),
        })
    artifacts = (view.get("artifacts") or {}).get("items") or []
    base.update({
        "state": "active",
        "display_name": view.get("display_name"),
        "goal": _short(view.get("goal"), 500),
        "counts": view.get("counts") or {},
        "budget": view.get("budget") or {},
        "review": view.get("review") or {},
        "process": view.get("process") or {},
        "tasks": steps,
        "artifacts": {"count": len(artifacts),
                      "items": [{**item, "path": _short(item.get("path"), 200)}
                                for item in artifacts[:12]]},
        "history": {"events": [_event(item) for item in (view.get("last_events") or [])[:12]],
                    "handoffs": (view.get("handoffs") or [])[:8]},
    })
    memory = _memory(target)
    base["memory"] = memory
    controller = _controller_tasks(target)
    base["controller"] = controller
    base["test_results"] = _safe(lambda: workbench.test_results(target), {})
    return base


def _event(item: dict) -> dict:
    return {"kind": item.get("kind"), "at": item.get("at"),
            "step_id": item.get("step_id"),
            "detail": _short(item.get("detail") or item.get("reason") or "", 200)}


def _memory(target: Path) -> dict:
    try:
        from personal.v14 import memory  # type: ignore
    except Exception as exc:  # noqa: BLE001
        return {"count": 0, "items": [], "error": str(exc)}
    summary = _safe(lambda: memory.summary(target), {})
    recall = _safe(lambda: memory.recall(target, "", limit=10), {})
    records = recall.get("records") if isinstance(recall, dict) else []
    items = []
    for record in (records or [])[:10]:
        items.append({"kind": record.get("kind"), "at": record.get("at"),
                      "text": _short(record.get("text"), 300)})
    count = summary.get("count") if isinstance(summary, dict) else None
    if count is None and isinstance(summary, dict):
        count = summary.get("total")
    return {"count": count if count is not None else len(items),
            "items": items,
            "store": ".agenthub_personal/memory/records.jsonl",
            "note": "项目级记忆；没有跨项目共享单例"}


def _controller_tasks(target: Path) -> dict:
    try:
        from personal.panel import task_store  # type: ignore
        doc = task_store.get_tasks(target)
        return {"schema": doc.get("schema"), "tasks": (doc.get("tasks") or [])[:20],
                "note": "来自既有 Controller task_store，只读"}
    except Exception as exc:  # noqa: BLE001
        return {"tasks": [], "error": "%s: %s" % (type(exc).__name__, exc)}
