# -*- coding: utf-8 -*-
"""Bridge exposing TASK41 ProjectMemory to AgentHub V1.4 personal.v14.memory."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_PARALLEL_ROOT = Path(__file__).resolve().parent.parent
if str(_PARALLEL_ROOT) not in sys.path:
    sys.path.insert(0, str(_PARALLEL_ROOT))

from memory.api import ProjectMemory  # noqa: E402


def _store_root(project: str | Path) -> Path:
    return Path(project).resolve() / ".agenthub_personal" / "memory_store"


def open_project_memory(project: str | Path, goal: str | None = None) -> ProjectMemory:
    root = Path(project).resolve()
    pm = ProjectMemory.open(root, name=root.name, store_root=_store_root(root), goal=goal)
    return pm


def remember(record: dict[str, Any], project: str | Path) -> dict[str, Any]:
    """Mirror a V1.4 memory record into TASK41 ProjectMemory (project-isolated)."""
    pm = open_project_memory(project)
    kind = str(record.get("kind") or "note").lower()
    text = str(record.get("text") or "").strip()
    meta = dict(record.get("meta") or {})
    if not text:
        return {"ok": False, "reason": "empty text"}

    ops: list[dict[str, Any]] = []
    if kind == "goal":
        ops.append({"op": "set_goal", "text": text})
    elif kind == "constraint":
        ops.append({"op": "add_constraint", "text": text})
    elif kind == "decision":
        ops.append({"op": "add_decision", "title": text[:80], "rationale": text})
    elif kind in ("error", "lesson"):
        ops.append({"op": "add_issue", "title": text[:80], "detail": text, "severity": "medium"})
    else:
        ops.append({"op": "add_next_step", "text": text[:200], "priority": "P2"})

    res = pm.edit(ops, author=str(record.get("source") or "v14"), reason=f"mirror:{kind}")
    return {"ok": True, "revision": res.get("revision"), "project_key": pm.key, "meta": meta}


def recall(query: str, project: str | Path, limit: int = 20) -> list[dict[str, Any]]:
    """Query TASK41 ProjectMemory + incremental file index."""
    pm = open_project_memory(project)
    return pm.search(query or "", limit=limit)


def build_handoff(
    project: str | Path,
    *,
    to_model: str = "worker",
    from_model: str = "leader",
    budget_chars: int = 3600,
) -> dict[str, Any]:
    """Build and verify a compact TASK41 handoff pack (no full history dump)."""
    pm = open_project_memory(project)
    pm.refresh_index()
    return pm.handoff(to_model=to_model, from_model=from_model, budget_chars=budget_chars)
