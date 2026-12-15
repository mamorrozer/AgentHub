"""Human editing of project memory, versioned like every automatic update.

Edits are explicit operations, not free-form rewrites: an operator can change
the goal, add/close an issue, add a decision, rewrite next steps or fix progress.
Each edit produces a new revision with author and reason, so automatic task
updates and manual corrections share one audit trail.
"""
from __future__ import annotations

import copy
from typing import Any

from . import config as C
from . import model
from .util import now_iso, truncate


class EditError(ValueError):
    pass


def _req(op: dict, field: str) -> str:
    value = str(op.get(field, "") or "").strip()
    if not value:
        raise EditError(f"op {op.get('op')}: missing required field '{field}'")
    return value


def apply(store: Any, ops: list[dict], author: str = "operator", reason: str = "manual edit") -> dict:
    memory = store.load_memory()
    if not memory:
        raise EditError("project memory does not exist; open the project first")
    before = model.public_view(memory)
    work = copy.deepcopy(memory)
    applied: list[str] = []

    for op in ops or []:
        name = (op.get("op") or "").strip()
        if name == "set_goal":
            text = _req(op, "text")
            goal = work["goal"]
            goal.setdefault("history", []).append({
                "version": goal.get("version", 1),
                "text": goal.get("text", ""),
                "changed_at": goal.get("changed_at"),
                "superseded_by_task": f"MANUAL/{author}",
            })
            goal["history"] = goal["history"][-12:]
            goal["version"] = int(goal.get("version", 1)) + 1
            goal["text"] = truncate(text, 1200)
            goal["changed_at"] = now_iso()
            applied.append(f"set_goal v{goal['version']}")

        elif name == "add_decision":
            title = _req(op, "title")
            if any(model._norm(d.get("title", "")) == model._norm(title) for d in work["decisions"]):
                raise EditError(f"decision already exists: {title}")
            work["decisions"].append({
                "id": model._next_id(work["decisions"], "DEC"),
                "title": truncate(title, 120),
                "rationale": truncate(op.get("rationale", ""), 600),
                "alternatives": [truncate(a, 200) for a in (op.get("alternatives") or [])][:4],
                "status": "ACTIVE",
                "task_id": f"MANUAL/{author}",
                "created_at": now_iso(),
                "updated_at": now_iso(),
            })
            applied.append(f"add_decision {work['decisions'][-1]['id']}")

        elif name == "open_issue":
            title = _req(op, "title")
            work["issues_open"].append({
                "id": model._next_id(work["issues_open"] + work["issues_resolved"], "ISSUE"),
                "title": truncate(title, 160),
                "detail": truncate(op.get("detail", ""), 600),
                "severity": op.get("severity", "medium"),
                "status": "OPEN",
                "task_id": f"MANUAL/{author}",
                "evidence": [],
                "opened_at": now_iso(),
                "updated_at": now_iso(),
            })
            applied.append(f"open_issue {work['issues_open'][-1]['id']}")

        elif name == "resolve_issue":
            issue_id = _req(op, "issue_id")
            match = next((i for i in work["issues_open"] if i.get("id") == issue_id), None)
            if not match:
                raise EditError(f"open issue not found: {issue_id}")
            work["issues_open"].remove(match)
            match.update({
                "status": "RESOLVED",
                "resolution": truncate(op.get("resolution", ""), 600),
                "resolved_by_task": f"MANUAL/{author}",
                "resolved_at": now_iso(),
                "updated_at": now_iso(),
            })
            work["issues_resolved"].append(match)
            applied.append(f"resolve_issue {issue_id}")

        elif name == "add_next_step":
            text = _req(op, "text")
            step = {
                "id": model._next_id(work["next_steps"] + work["next_steps_retired"], "NEXT"),
                "text": truncate(text, 240),
                "priority": op.get("priority", "P1"),
                "kind": op.get("kind", "develop"),
                "done_when": truncate(op.get("done_when", ""), 200),
                "task_id": f"MANUAL/{author}",
                "created_at": now_iso(),
            }
            work["next_steps"].append(step)
            work["next_steps"].sort(key=lambda s: (model.PRIORITY_RANK.get(s.get("priority", "P2"), 9), s.get("id", "")))
            applied.append(f"add_next_step {step['id']}")

        elif name == "remove_next_step":
            step_id = _req(op, "id")
            match = next((s for s in work["next_steps"] if s.get("id") == step_id), None)
            if not match:
                raise EditError(f"next step not found: {step_id}")
            work["next_steps"].remove(match)
            work["next_steps_retired"].append({**match, "retired_reason": f"manual/{author}"})
            applied.append(f"remove_next_step {step_id}")

        elif name == "set_progress":
            progress = work["progress"]
            if op.get("phase"):
                progress["phase"] = truncate(op["phase"], 40)
            if isinstance(op.get("percent"), (int, float)):
                progress["percent"] = max(0, min(100, int(op["percent"])))
            if op.get("note"):
                progress["note"] = truncate(op["note"], 300)
            applied.append("set_progress")

        elif name == "add_constraint":
            text = _req(op, "text")
            work["constraints"].append({
                "id": model._next_id(work["constraints"], "CON"),
                "text": truncate(text, 240),
                "source": f"manual/{author}",
            })
            applied.append("add_constraint")

        elif name == "remove_constraint":
            con_id = _req(op, "id")
            work["constraints"] = [c for c in work["constraints"] if c.get("id") != con_id]
            applied.append(f"remove_constraint {con_id}")

        elif name == "supersede_decision":
            dec_id = _req(op, "id")
            match = next((d for d in work["decisions"] if d.get("id") == dec_id), None)
            if not match:
                raise EditError(f"decision not found: {dec_id}")
            match["status"] = "SUPERSEDED"
            match["superseded_reason"] = truncate(op.get("reason", ""), 200)
            applied.append(f"supersede_decision {dec_id}")

        else:
            raise EditError(f"unsupported op: {name!r}; allowed: {sorted(ALLOWED)}")

    saved = store.save_memory(work, author=author, reason=reason)
    after = model.public_view(saved)
    return {
        "revision": saved.get("revision"),
        "applied": applied,
        "author": author,
        "reason": reason,
        "before": {"goal_version": before.get("goal_version"), "open_issues": len(before.get("open_issues", [])),
                   "next_steps": len(before.get("next_steps", []))},
        "after": {"goal_version": after.get("goal_version"), "open_issues": len(after.get("open_issues", [])),
                  "next_steps": len(after.get("next_steps", []))},
    }


ALLOWED = {
    "set_goal", "add_decision", "open_issue", "resolve_issue", "add_next_step",
    "remove_next_step", "set_progress", "add_constraint", "remove_constraint",
    "supersede_decision",
}


def version_diff(old: dict, new: dict) -> list[str]:
    """Cheap structural diff between two memory revisions."""
    out = []
    for key in ("goal", "progress"):
        a, b = old.get(key) or {}, new.get(key) or {}
        for field in set(a) | set(b):
            if a.get(field) != b.get(field) and field != "history":
                out.append(f"{key}.{field}: {truncate(str(a.get(field)), 80)} → {truncate(str(b.get(field)), 80)}")
    for key in ("issues_open", "issues_resolved", "decisions", "next_steps", "key_paths", "constraints"):
        a = {json_key(x): x for x in (old.get(key) or [])}
        b = {json_key(x): x for x in (new.get(key) or [])}
        for ident in set(b) - set(a):
            out.append(f"+{key}: {ident}")
        for ident in set(a) - set(b):
            out.append(f"-{key}: {ident}")
    return out


def json_key(item: dict) -> str:
    return str(item.get("id") or item.get("path") or item.get("title") or "")
