"""One-class integration surface for AgentHub V1.4.

`MemoryHook` is what a host (personal/core.py, the CLI, or any runner) calls at
four points.  It performs no model calls and never raises on a missing index:

    hook = MemoryHook(project_root)
    hook.start_session(model="claude")            -> resume text (session restart)
    hook.context_for("develop", "实现导出")        -> minimal context text
    hook.finish_task(...)                         -> memory + index update
    hook.switch_model("gpt", "claude", out_dir)   -> HANDOFF.md + verification
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from . import config as C
from .api import ProjectMemory


class MemoryHook:
    def __init__(self, project_root: str | Path, store_root: str | Path | None = None,
                 name: str | None = None, goal: str | None = None):
        self.pm = ProjectMemory.open(project_root, name=name, store_root=store_root, goal=goal)
        self.last_pack: dict | None = None

    # ------------------------------------------------------------------ session
    def start_session(self, model: str = "UNKNOWN", budget_chars: int = 3000) -> dict:
        pack = self.pm.resume(model_name=model, budget_chars=budget_chars)
        self.last_pack = pack
        return {
            "text": pack["text"],
            "pack_id": pack["pack_id"],
            "interrupted": pack["resume"]["interrupted"],
            "verification": pack["verification"],
            "tokens": pack["tokens"],
            "sizes": pack["sizes"],
        }

    # ------------------------------------------------------------------ before task
    def context_for(self, kind: str = "develop", task_text: str = "", question: str = "",
                    budget_chars: int = C.DEFAULT_BUDGET_CHARS, focus_paths: Iterable[str] | None = None,
                    include_file_snippets: int = 0) -> dict:
        pack = self.pm.context(kind=kind, question=question, task_text=task_text,
                               budget_chars=budget_chars, focus_paths=list(focus_paths or []),
                               include_file_snippets=include_file_snippets)
        self.last_pack = pack
        return {
            "text": pack["text"],
            "pack_id": pack["pack_id"],
            "sizes": pack["sizes"],
            "tokens": pack["tokens"],
            "dropped": pack["dropped"],
        }

    # ------------------------------------------------------------------ after task
    def finish_task(self, title: str, kind: str = "develop", model: str = "UNKNOWN",
                    status: str = "COMPLETED", summary: str = "", files: Iterable[str] | None = None,
                    decisions: Iterable[dict] | None = None, issues_opened: Iterable[dict] | None = None,
                    issues_resolved: Iterable[dict] | None = None, next_steps: Iterable[dict] | None = None,
                    requirement: str | None = None, tests: dict | None = None,
                    percent: int | None = None, phase: str | None = None) -> dict:
        record: dict[str, Any] = {
            "title": title,
            "kind": kind,
            "model": model,
            "status": status,
            "summary": summary,
            "files_changed": list(files or []),
            "decisions": list(decisions or []),
            "issues_opened": list(issues_opened or []),
            "issues_resolved": list(issues_resolved or []),
            "next_steps": list(next_steps or []),
            "tests": dict(tests or {}),
            "phase": phase or "",
            "percent": percent,
        }
        if requirement:
            record["requirement"] = {"text": requirement, "summary": requirement}
        return self.pm.record_task(record)

    # ------------------------------------------------------------------ model switch
    def switch_model(self, to_model: str, from_model: str = "UNKNOWN",
                     out_dir: str | Path | None = None, budget_chars: int = C.DEFAULT_BUDGET_CHARS) -> dict:
        pack = self.pm.handoff(to_model=to_model, from_model=from_model,
                               budget_chars=budget_chars, write_dir=out_dir)
        return {
            "text": pack["text"],
            "pack_id": pack["pack_id"],
            "verification": pack["verification"],
            "key_files": pack["key_files"],
            "sizes": pack["sizes"],
            "tokens": pack["tokens"],
            "written": pack.get("written"),
        }

    # ------------------------------------------------------------------ passthroughs
    def search(self, query: str, limit: int = 10) -> list[dict]:
        return self.pm.search(query, limit=limit)

    def edit(self, ops: list[dict], author: str = "operator", reason: str = "manual edit") -> dict:
        return self.pm.edit(ops, author=author, reason=reason)

    def stats(self) -> dict:
        return self.pm.stats()
