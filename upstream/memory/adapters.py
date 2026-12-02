"""Adapters that turn existing AgentHub artefacts into memory tasks.

`ingest_personal_state` reads a V1.3 `projects/<name>/.agenthub_personal/state.json`
(and optionally a test result file) and records each finished step as a task.
Reading is strictly one-way and read-only: the frozen release directory is never
written to, and imported text passes through the same redaction pipeline.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .util import read_json, truncate

ROLE_KIND = {
    "requirements": "docs",
    "contract": "docs",
    "plan": "plan",
    "implement": "develop",
    "implementation": "develop",
    "code": "develop",
    "test": "test",
    "tests": "test",
    "review": "review",
    "fix": "fix",
    "docs": "docs",
}


def load_state(project_dir: str | Path) -> dict:
    state = Path(project_dir) / ".agenthub_personal" / "state.json"
    return read_json(state, {}) or {}


def _kind(role: str) -> str:
    for word, kind in ROLE_KIND.items():
        if word in (role or "").lower():
            return kind
    return "develop"


def ingest_personal_state(pm: Any, project_dir: str | Path | None = None,
                          model_name: str = "UNKNOWN") -> dict:
    project_dir = project_dir or getattr(pm, "root", None)
    if not project_dir:
        raise ValueError("project_dir is required")
    state = load_state(project_dir)
    if not state:
        return {"imported": 0, "skipped": 0, "note": "no state.json"}
    existing = {str(t.get("task_id")) for t in pm.store.tasks()}
    imported = 0
    skipped = 0
    for step in state.get("steps") or []:
        run_id = str(step.get("run_id") or "")
        if not run_id:
            skipped += 1
            continue
        task_id = f"IMPORT-{run_id}"
        if task_id in existing:
            skipped += 1
            continue
        if step.get("status") != "COMPLETED":
            skipped += 1
            continue
        artifacts = step.get("artifacts") or []
        record = {
            "schema": "agenthub.memory.task/1",
            "task_id": task_id,
            "title": truncate(str(step.get("role") or step.get("custom_prompt") or "imported step"), 120),
            "kind": _kind(str(step.get("role", ""))),
            "status": "COMPLETED",
            "model": (step.get("metrics") or {}).get("model_requested") or model_name,
            "session": run_id,
            "started_at": step.get("started_at", ""),
            "finished_at": step.get("finished_at", ""),
            "summary": truncate(str(step.get("custom_prompt") or step.get("role") or ""), 300),
            "files_changed": [a.get("path") for a in artifacts if a.get("path")][:10],
            "evidence": [{"path": a.get("path"), "sha256": a.get("sha256", "")} for a in artifacts if a.get("path")],
            "decisions": [],
            "issues_opened": [],
            "issues_resolved": [],
            "next_steps": [],
            "tokens": (step.get("metrics") or {}).get("tokens") or "UNKNOWN",
            "source": "agenthub.personal.state/1",
        }
        pm.record_task(record)
        existing.add(task_id)
        imported += 1
    return {
        "imported": imported,
        "skipped": skipped,
        "project": state.get("project"),
        "goal": state.get("goal"),
        "steps_total": len(state.get("steps") or []),
    }
