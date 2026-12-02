"""Task lifecycle: open a task, collect facts, close it -> memory update.

One call at the end of a task does everything:
  refresh the index incrementally -> detect changed files -> hash them ->
  merge the task into memory -> snapshot a new revision -> append the task log.

The task log is append-only and is the evidence source of truth; memory is a
derived, human-readable view that can be rebuilt from the log + index.
"""
from __future__ import annotations

import time
from typing import Any

from . import config as C
from . import model
from .util import now_iso, truncate


class TaskBuilder:
    """Collect facts during a task, then close it once."""

    def __init__(self, project: "Any", title: str, kind: str = "develop", model_name: str = "UNKNOWN",
                 session: str = "", task_id: str | None = None, phase: str | None = None,
                 percent: int | None = None):
        self.project = project
        self.record: dict[str, Any] = {
            "schema": C.SCHEMA_TASK,
            "task_id": task_id or "",
            "title": truncate(title, 200),
            "kind": kind,
            "status": "RUNNING",
            "model": model_name or "UNKNOWN",
            "session": session or "",
            "phase": phase or "",
            "percent": percent if isinstance(percent, (int, float)) else None,
            "started_at": now_iso(),
            "finished_at": "",
            "summary": "",
            "files_changed": [],
            "decisions": [],
            "issues_opened": [],
            "issues_resolved": [],
            "next_steps": [],
            "close_steps": [],
            "requirement": {},
            "tests": {},
            "evidence": [],
            "tokens": C.TOKEN_UNKNOWN,
            "redaction_rules": {},
        }
        self._t0 = time.monotonic()
        self.result: dict | None = None

    # ------------------------------------------------------------------ collect
    def changed(self, rel_path: str) -> "TaskBuilder":
        path = str(rel_path).replace("\\", "/")
        if path not in self.record["files_changed"]:
            self.record["files_changed"].append(path)
        return self

    def decide(self, title: str, rationale: str = "", alternatives: list[str] | None = None,
               supersedes: str = "") -> "TaskBuilder":
        self.record["decisions"].append({
            "title": title, "rationale": rationale,
            "alternatives": alternatives or [], "supersedes": supersedes,
        })
        return self

    def open_issue(self, title: str, detail: str = "", severity: str = "medium") -> "TaskBuilder":
        self.record["issues_opened"].append({"title": title, "detail": detail, "severity": severity})
        return self

    def resolve_issue(self, issue_id: str = "", title: str = "", resolution: str = "") -> "TaskBuilder":
        self.record["issues_resolved"].append({"issue_id": issue_id, "title": title, "resolution": resolution})
        return self

    def next_step(self, text: str, priority: str = "P1", done_when: str = "", kind: str = "",
                  close: list[str] | None = None) -> "TaskBuilder":
        self.record["next_steps"].append({
            "text": text, "priority": priority, "done_when": done_when,
            "kind": kind or self.record["kind"],
        })
        if close:
            self.record["close_steps"].extend(close)
        return self

    def require(self, text: str, summary: str = "", reason: str = "") -> "TaskBuilder":
        self.record["requirement"] = {"text": text, "summary": summary, "reason": reason}
        return self

    def test(self, command: str, passed: int = 0, failed: int = 0, note: str = "") -> "TaskBuilder":
        self.record["tests"] = {"command": command, "passed": passed, "failed": failed, "note": note}
        return self

    def summary(self, text: str) -> "TaskBuilder":
        self.record["summary"] = truncate(text, 600)
        return self

    def note_progress(self, percent: int, phase: str = "", note: str = "") -> "TaskBuilder":
        self.record["percent"] = max(0, min(100, int(percent)))
        if phase:
            self.record["phase"] = phase
        if note:
            self.record["progress_note"] = note
        return self

    # ------------------------------------------------------------------ close
    def finish(self, status: str = "COMPLETED") -> dict:
        if self.result:
            return self.result
        self.record["status"] = status
        self.record["finished_at"] = now_iso()
        self.record["duration_seconds"] = round(time.monotonic() - self._t0, 3)
        self.result = complete_task(self.project, self.record)
        return self.result

    def __enter__(self) -> "TaskBuilder":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is not None:
            self.record["error"] = f"{exc_type.__name__}: {exc}"
            self.finish(status="FAILED")
            return False
        if not self.result:
            self.finish()
        return False


def complete_task(project: Any, record: dict) -> dict:
    """Refresh index, resolve file hashes, merge memory, version + append the task."""
    index_result = project.refresh_index()
    index = project.index

    auto_files = [p for p in (index_result.get("changed") or []) + (index_result.get("added") or [])]
    files = [p for p in (record.get("files_changed") or []) if p]
    for path in auto_files:
        if path not in files:
            files.append(path)
    record["files_changed"] = files

    # Evidence is always re-resolved against the current index: a hash taken
    # from a source record is kept only as `source_sha256` for provenance.
    claimed: dict[str, dict] = {}
    for ev in record.get("evidence") or []:
        if ev.get("path"):
            claimed[str(ev["path"]).replace("\\", "/").lower()] = ev
    seen: dict[str, dict] = {}
    for path in files:
        entry = project.lookup(path)
        if not entry:
            continue
        prior = claimed.get(path.lower()) or {}
        item = {
            "path": entry["path"],
            "sha256": entry["sha256"],
            "note": truncate(prior.get("note") or record.get("summary", ""), 80),
        }
        if prior.get("sha256") and prior["sha256"] != entry["sha256"]:
            item["source_sha256"] = prior["sha256"]
        seen[path.lower()] = item
    for key, ev in claimed.items():
        if key in seen or not ev.get("path"):
            continue
        entry = project.lookup(ev["path"])
        if entry:
            item = {"path": entry["path"], "sha256": entry["sha256"],
                    "note": truncate(ev.get("note", ""), 80)}
            if ev.get("sha256") and ev["sha256"] != entry["sha256"]:
                item["source_sha256"] = ev["sha256"]
            seen[key] = item
        else:
            seen[key] = {"path": ev["path"], "sha256": ev.get("sha256", ""), "note": "not indexed"}
    record["evidence"] = list(seen.values())[:40]

    if not record.get("task_id"):
        record["task_id"] = f"TASK-{project.store.next_task_seq():04d}"
    record["tokens"] = record.get("tokens") or C.TOKEN_UNKNOWN
    record["redaction_rules"] = (index_result.get("redaction") or {}).get("rules") or {}

    memory = model.merge_task(project.memory, record, project.lookup)
    project.memory = memory
    saved = project.store.save_memory(memory, author=record.get("model") or "task", reason=f"{record['task_id']} {record['title']}")

    project.store.append_task(record)
    project.store.append_event({"event": "task_complete", "task_id": record["task_id"],
                                "status": record["status"], "revision": saved.get("revision"),
                                "files": record["files_changed"][:20]})

    return {
        "task_id": record["task_id"],
        "status": record["status"],
        "memory_revision": saved.get("revision"),
        "files_changed": record["files_changed"],
        "evidence": record["evidence"],
        "index": {
            "revision": index_result.get("revision"),
            "added": len(index_result.get("added") or []),
            "changed": len(index_result.get("changed") or []),
            "removed": len(index_result.get("removed") or []),
            "counters": index_result.get("counters"),
        },
        "open_issues": [i["id"] for i in memory.get("issues_open") or []],
        "next_steps": [s["id"] for s in memory.get("next_steps") or []],
    }
