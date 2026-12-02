"""Project memory model: goal, progress, decisions, issues, key paths, next steps.

The memory is a small, human-readable JSON document (< ~15 KB in normal use).
It is *derived* from the append-only task log plus the content index, so it can
always be rebuilt; manual edits are versioned like automatic ones.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from . import config as C
from .util import now_iso, path_key, short_sha, slug, truncate

Lookup = Callable[[str], dict | None]


def _norm(text: str) -> str:
    return re.sub(r"[\s_\-]+", " ", (text or "").strip().lower())


def _next_id(items: list[dict], prefix: str) -> str:
    best = 0
    for item in items:
        ident = str(item.get("id", ""))
        m = re.match(rf"{prefix}-(\d+)$", ident)
        if m:
            best = max(best, int(m.group(1)))
    return f"{prefix}-{best + 1:03d}"


def new_memory(project: dict) -> dict:
    return {
        "schema": C.SCHEMA_MEMORY,
        "revision": 0,
        "updated_at": now_iso(),
        "project": {
            "key": project.get("key", ""),
            "name": project.get("name", ""),
            "root": project.get("root", ""),
        },
        "goal": {
            "text": project.get("goal") or "",
            "version": 1,
            "changed_at": now_iso(),
            "history": [],
        },
        "progress": {
            "phase": "START",
            "percent": 0,
            "tasks_completed": 0,
            "tasks_failed": 0,
            "last_task_id": "",
            "note": "",
        },
        "decisions": [],
        "issues_open": [],
        "issues_resolved": [],
        "key_paths": [],
        "next_steps": [],
        "next_steps_retired": [],
        "verify_commands": [],
        "constraints": [
            {"id": "CON-001", "text": "不得修改冻结发布目录；只在指定开发目录内改动", "source": "baseline"},
            {"id": "CON-002", "text": "不把访问令牌、Cookie、API Key、私钥或个人信息写入模型上下文", "source": "baseline"},
        ],
        "tasks_recent": [],
        "requirement_changes": [],
        "accounting": {
            "tasks": 0,
            "context_builds": 0,
            "chars_raw_total": 0,
            "chars_packed_total": 0,
            "tokens": C.TOKEN_UNKNOWN,
            "tokens_note": C.TOKEN_NOTE,
        },
        "redactions": {"count": 0, "rules": {}},
    }


def ensure_memory(memory: dict | None, project: dict) -> dict:
    """Migrate/repair a memory document in place and return it."""
    if not memory:
        return new_memory(project)
    if memory.get("schema") != C.SCHEMA_MEMORY:
        raise ValueError(f"unsupported memory schema: {memory.get('schema')}")
    base = new_memory(project)
    for key, value in base.items():
        memory.setdefault(key, value)
    memory["project"] = {**base["project"], **(memory.get("project") or {})}
    for key in ("goal", "progress", "accounting", "redactions"):
        if not isinstance(memory.get(key), dict):
            memory[key] = base[key]
    for key in ("decisions", "issues_open", "issues_resolved", "key_paths", "next_steps",
                "next_steps_retired", "constraints", "tasks_recent", "requirement_changes",
                "verify_commands"):
        if not isinstance(memory.get(key), list):
            memory[key] = []
    return memory


# --------------------------------------------------------------------------- goal
def _apply_requirement(memory: dict, task: dict) -> bool:
    req = task.get("requirement") or {}
    text = (req.get("text") or "").strip()
    if not text:
        return False
    goal = memory["goal"]
    if _norm(text) == _norm(goal.get("text", "")):
        return False
    history = goal.setdefault("history", [])
    history.append({
        "version": goal.get("version", 1),
        "text": goal.get("text", ""),
        "changed_at": goal.get("changed_at"),
        "superseded_by_task": task["task_id"],
    })
    goal["history"] = history[-12:]
    goal["version"] = int(goal.get("version", 1)) + 1
    goal["text"] = truncate(text, 1200)
    goal["changed_at"] = now_iso()
    memory["requirement_changes"].append({
        "at": goal["changed_at"],
        "task_id": task["task_id"],
        "from_version": goal["version"] - 1,
        "to_version": goal["version"],
        "summary": truncate(req.get("summary") or text, 300),
        "reason": truncate(req.get("reason", ""), 200),
    })
    memory["requirement_changes"] = memory["requirement_changes"][-20:]
    return True


# --------------------------------------------------------------------------- decisions
def _apply_decisions(memory: dict, task: dict) -> None:
    existing = {_norm(d.get("title", "")): d for d in memory["decisions"]}
    for item in task.get("decisions", []):
        title = truncate(item.get("title", ""), 120)
        if not title:
            continue
        norm = _norm(title)
        if norm in existing:
            existing[norm]["updated_at"] = now_iso()
            existing[norm]["last_task_id"] = task["task_id"]
            if item.get("rationale"):
                existing[norm]["rationale"] = truncate(item["rationale"], 600)
            continue
        record = {
            "id": _next_id(memory["decisions"], "DEC"),
            "title": title,
            "rationale": truncate(item.get("rationale", ""), 600),
            "alternatives": [truncate(a, 200) for a in (item.get("alternatives") or [])][:4],
            "status": "ACTIVE",
            "task_id": task["task_id"],
            "created_at": now_iso(),
            "updated_at": now_iso(),
        }
        memory["decisions"].append(record)
        existing[norm] = record
        target = item.get("supersedes")
        if target:
            for old in memory["decisions"]:
                if old.get("id") == target:
                    old["status"] = "SUPERSEDED"
                    old["superseded_by"] = record["id"]
    memory["decisions"] = memory["decisions"][-60:]


# --------------------------------------------------------------------------- issues
def _apply_issues(memory: dict, task: dict) -> None:
    opened = memory["issues_open"]
    for item in task.get("issues_opened", []):
        title = truncate(item.get("title", ""), 160)
        if not title:
            continue
        if any(_norm(i.get("title", "")) == _norm(title) for i in opened):
            continue
        opened.append({
            "id": _next_id(memory["issues_open"] + memory["issues_resolved"], "ISSUE"),
            "title": title,
            "detail": truncate(item.get("detail", ""), 600),
            "severity": item.get("severity", "medium"),
            "status": "OPEN",
            "task_id": task["task_id"],
            "evidence": [e.get("path", "") for e in task.get("evidence", []) if e.get("path")][:5],
            "opened_at": now_iso(),
            "updated_at": now_iso(),
        })

    resolutions = task.get("issues_resolved", [])
    for item in resolutions:
        target_id = item.get("issue_id") or ""
        target_title = _norm(item.get("title", ""))
        match = None
        for issue in opened:
            if target_id and issue.get("id") == target_id:
                match = issue
                break
            if target_title and _norm(issue.get("title", "")) == target_title:
                match = issue
                break
            if target_title and target_title in _norm(issue.get("title", "")):
                match = issue
                break
        if not match:
            match = {
                "id": _next_id(memory["issues_open"] + memory["issues_resolved"], "ISSUE"),
                "title": truncate(item.get("title") or item.get("issue_id") or "已解决问题", 160),
                "detail": "",
                "severity": "medium",
                "status": "OPEN",
                "task_id": task["task_id"],
                "evidence": [],
                "opened_at": now_iso(),
                "updated_at": now_iso(),
            }
            opened.append(match)
        match["status"] = "RESOLVED"
        match["resolution"] = truncate(item.get("resolution", ""), 600)
        match["resolved_by_task"] = task["task_id"]
        match["resolved_at"] = now_iso()
        match["updated_at"] = now_iso()
        opened.remove(match)
        memory["issues_resolved"].append(match)

    memory["issues_resolved"] = memory["issues_resolved"][-60:]
    memory["issues_open"] = opened[-40:]


# --------------------------------------------------------------------------- key paths
def _apply_key_paths(memory: dict, task: dict, lookup: Lookup) -> None:
    candidates: list[str] = []
    candidates.extend(task.get("files_changed") or [])
    candidates.extend([e.get("path") for e in task.get("evidence", []) if e.get("path")])
    if not candidates:
        return
    table = {path_key(p.get("path", "")): p for p in memory["key_paths"]}
    for rel in candidates:
        entry = lookup(rel)
        if not entry or not entry.get("sha256"):
            existing = table.get(path_key(rel))
            if existing:
                existing["note"] = truncate(task.get("summary", ""), 200)
                existing["updated_at"] = now_iso()
            continue
        key = path_key(rel)
        record = table.get(key) or {
            "id": _next_id(memory["key_paths"], "KEY"),
            "path": entry["path"],
            "kind": entry["kind"],
            "created_at": now_iso(),
        }
        record.update({
            "path": entry["path"],
            "kind": entry["kind"],
            "sha256": entry["sha256"],
            "short": short_sha(entry["sha256"]),
            "size": entry.get("size", 0),
            "note": truncate(task.get("summary", ""), 220) if task.get("summary") else record.get("note", ""),
            "task_id": task["task_id"],
            "updated_at": now_iso(),
        })
        table[key] = record
        if record not in memory["key_paths"]:
            memory["key_paths"].append(record)

    ordered = sorted(
        memory["key_paths"],
        key=lambda p: (C.PATH_KIND_ORDER.get(p.get("kind", "other"), 9), p.get("path", "")),
    )
    keep_src_test = [p for p in ordered if p.get("kind") in ("src", "test", "requirement")]
    rest = [p for p in ordered if p not in keep_src_test]
    budget = max(0, C.MAX_KEY_PATHS - len(keep_src_test))
    memory["key_paths"] = (keep_src_test + rest[:budget])[:C.MAX_KEY_PATHS]


# --------------------------------------------------------------------------- next steps
PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def _apply_next_steps(memory: dict, task: dict) -> None:
    retired_ids = {str(x) for x in (task.get("close_steps") or [])}
    incoming = task.get("next_steps") or []
    if not incoming and not retired_ids:
        return

    kept: list[dict] = []
    for step in memory["next_steps"]:
        if step.get("id") in retired_ids:
            memory["next_steps_retired"].append({**step, "retired_reason": f"closed by {task['task_id']}"})
            continue
        kept.append(step)

    existing = {_norm(s.get("text", "")): s for s in kept}
    if incoming:
        # A completed task's plan supersedes the previous pending plan; retain it
        # in the retired list so traceability is never lost.
        for step in kept:
            memory["next_steps_retired"].append({**step, "retired_reason": f"superseded by {task['task_id']}"})
        kept = []
        existing = {}
        for item in incoming:
            text = truncate(item.get("text", ""), 240)
            if not text:
                continue
            norm = _norm(text)
            if norm in existing:
                existing[norm]["last_task_id"] = task["task_id"]
                continue
            kept.append({
                "id": _next_id(memory["next_steps"] + memory["next_steps_retired"], "NEXT"),
                "text": text,
                "priority": item.get("priority", "P1"),
                "kind": item.get("kind", task.get("kind", "develop")),
                "done_when": truncate(item.get("done_when", ""), 200),
                "task_id": task["task_id"],
                "created_at": now_iso(),
            })
            existing[norm] = kept[-1]

    kept.sort(key=lambda s: (PRIORITY_RANK.get(s.get("priority", "P2"), 9), s.get("id", "")))
    memory["next_steps"] = kept[:12]
    memory["next_steps_retired"] = memory["next_steps_retired"][-40:]


# --------------------------------------------------------------------------- merge
def _apply_verify(memory: dict, task: dict) -> None:
    command = ((task.get("tests") or {}).get("command") or "").strip()
    if not command:
        return
    commands = memory.setdefault("verify_commands", [])
    if command not in commands:
        commands.append(command)
    memory["verify_commands"] = commands[-8:]


def merge_task(memory: dict, task: dict, lookup: Lookup) -> dict:
    """Apply one completed task record to the memory document (in place)."""
    memory = ensure_memory(memory, {"key": memory.get("project", {}).get("key", "")})
    goal_changed = _apply_requirement(memory, task)

    progress = memory["progress"]
    if task.get("status") == "COMPLETED":
        progress["tasks_completed"] = int(progress.get("tasks_completed", 0)) + 1
    elif task.get("status") == "FAILED":
        progress["tasks_failed"] = int(progress.get("tasks_failed", 0)) + 1
    progress["last_task_id"] = task["task_id"]
    progress["phase"] = task.get("phase") or progress.get("phase", "START")
    if isinstance(task.get("percent"), (int, float)):
        progress["percent"] = max(0, min(100, int(task["percent"])))
    if task.get("progress_note"):
        progress["note"] = truncate(task["progress_note"], 300)

    _apply_decisions(memory, task)
    _apply_issues(memory, task)
    _apply_key_paths(memory, task, lookup)
    _apply_next_steps(memory, task)
    _apply_verify(memory, task)

    memory["tasks_recent"].append({
        "task_id": task["task_id"],
        "title": truncate(task.get("title", ""), 120),
        "kind": task.get("kind", "develop"),
        "status": task.get("status", "COMPLETED"),
        "model": task.get("model", "UNKNOWN"),
        "finished_at": task.get("finished_at", now_iso()),
        "summary": truncate(task.get("summary", ""), 220),
        "files_changed": (task.get("files_changed") or [])[:10],
    })
    memory["tasks_recent"] = memory["tasks_recent"][-C.MAX_RECENT_TASKS:]

    accounting = memory["accounting"]
    accounting["tasks"] = int(accounting.get("tasks", 0)) + 1
    if task.get("tokens") not in (None, "", C.TOKEN_UNKNOWN):
        accounting["tokens"] = task["tokens"]

    from . import redact as _redact

    _redact.merge_counts(memory["redactions"].setdefault("rules", {}), task.get("redaction_rules") or {})
    memory["redactions"]["count"] = int(sum(memory["redactions"]["rules"].values()))

    memory["last_task"] = {
        "task_id": task["task_id"],
        "title": truncate(task.get("title", ""), 120),
        "status": task.get("status", "COMPLETED"),
        "goal_changed": goal_changed,
    }
    return memory


def public_view(memory: dict) -> dict:
    """Compact status used by CLI `show` and by the evaluator."""
    return {
        "project": memory.get("project", {}).get("name"),
        "root": memory.get("project", {}).get("root"),
        "revision": memory.get("revision"),
        "goal": memory.get("goal", {}).get("text"),
        "goal_version": memory.get("goal", {}).get("version"),
        "phase": memory.get("progress", {}).get("phase"),
        "percent": memory.get("progress", {}).get("percent"),
        "tasks_completed": memory.get("progress", {}).get("tasks_completed"),
        "open_issues": [f"{i['id']} {i['title']}" for i in memory.get("issues_open", [])],
        "next_steps": [f"{s['id']} [{s.get('priority')}] {s['text']}" for s in memory.get("next_steps", [])],
        "key_paths": len(memory.get("key_paths", [])),
        "last_task": memory.get("last_task"),
    }
