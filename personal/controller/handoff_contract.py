# -*- coding: utf-8 -*-
"""Compact Worker Handoff Contract builder (no full conversation history duplication).

Delivers to each worker ONLY:
  * task_id / step_id / run_id
  * contract_ref (inputs/contract.md path + sha256)
  * relevant file_refs (with sha256)
  * compact summary (memory decisions/constraints + immediate upstream summaries)
  * anti-recursion directive (planning_depth=1, allow_sub_planning=False)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from personal import core
from personal.v14 import memory as v14_memory

SCHEMA = "agenthub.controller.worker-handoff/1"
SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", ".agenthub_personal", "runs"}


def _measure_full_history_chars(project: Path) -> int:
    """Measure baseline full-history payload size for honest compression comparison."""
    total = 0
    ah_dir = project / ".agenthub_personal"
    for rel in ("state.json", "events.jsonl"):
        p = ah_dir / rel
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    sessions_dir = ah_dir / "sessions"
    if sessions_dir.is_dir():
        for sf in sessions_dir.glob("*.json"):
            try:
                total += sf.stat().st_size
            except OSError:
                pass
    runs_dir = project / "runs"
    if runs_dir.is_dir():
        for root, _, names in os.walk(runs_dir):
            for name in names:
                try:
                    total += (Path(root) / name).stat().st_size
                except OSError:
                    pass
    for root, dirs, names in os.walk(project):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            p = Path(root) / name
            if p.suffix.lower() in {".py", ".md", ".json", ".txt", ".yaml", ".yml", ".toml"}:
                try:
                    total += min(p.stat().st_size, 65536)
                except OSError:
                    pass
    return total


def build_worker_handoff(
    project: str | Path,
    step: dict[str, Any],
    *,
    max_chars: int = 2400,
    planning_depth: int = 1,
) -> dict[str, Any]:
    """Create a minimal, SHA-referenced contract for one worker step."""
    proj = Path(project).resolve()
    state = core.load_state(proj) if (proj / ".agenthub_personal" / "state.json").is_file() else {}
    goal = str(state.get("goal") or "")

    contract_path = proj / "inputs" / "contract.md"
    contract_ref = None
    if contract_path.is_file():
        contract_ref = {
            "path": "inputs/contract.md",
            "sha256": core.sha256_file(contract_path),
            "bytes": contract_path.stat().st_size,
        }

    # Gather ONLY files referenced by upstream dependencies or step inputs
    dep_ids = set(step.get("depends_on") or [])
    upstream_summaries: list[dict[str, Any]] = []
    file_refs: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for s in state.get("steps") or []:
        if s.get("step_id") in dep_ids:
            upstream_summaries.append({
                "step_id": s.get("step_id"),
                "status": s.get("status"),
                "artifacts": [a.get("path") for a in (s.get("artifacts") or []) if a.get("path")],
            })
            for a in s.get("artifacts") or []:
                rel = str(a.get("path") or "")
                if rel and rel not in seen_paths and (proj / rel).is_file():
                    seen_paths.add(rel)
                    file_refs.append({
                        "path": rel,
                        "sha256": a.get("sha256") or core.sha256_file(proj / rel),
                        "source_step": s.get("step_id"),
                    })

    for rel in step.get("inputs") or []:
        rel_s = str(rel).strip()
        if rel_s and rel_s not in seen_paths and (proj / rel_s).is_file():
            seen_paths.add(rel_s)
            file_refs.append({
                "path": rel_s,
                "sha256": core.sha256_file(proj / rel_s),
                "source_step": "declared_input",
            })

    # Pull only top constraints/decisions/lessons from project memory
    mem_constraints = v14_memory.recall(proj, "", kinds=["constraint", "decision"], limit=5).get("records") or []
    mem_lessons = v14_memory.recall(proj, step.get("title") or "", kinds=["lesson", "error"], limit=3).get("records") or []

    compact_summary = {
        "goal": goal[:300],
        "step_goal": str(step.get("custom_prompt") or step.get("prompt") or step.get("title") or "")[:600],
        "constraints_decisions": [str(r.get("text") or "")[:160] for r in mem_constraints],
        "relevant_lessons": [str(r.get("text") or "")[:160] for r in mem_lessons],
        "upstream": upstream_summaries,
    }

    payload: dict[str, Any] = {
        "schema": SCHEMA,
        "task_id": f"{proj.name}.{step.get('step_id')}",
        "step_id": step.get("step_id"),
        "role": step.get("role"),
        "agent": step.get("agent"),
        "model": step.get("model") or "UNKNOWN",
        "contract_ref": contract_ref,
        "file_refs": file_refs[:12],
        "expected_artifacts": list(step.get("expected_artifacts") or []),
        "compact_summary": compact_summary,
        "anti_recursion": {
            "planning_depth": planning_depth,
            "allow_sub_planning": False,
            "rule": "Execute leaf task directly; do not invoke nested multi-layer planners.",
        },
    }

    serialized = json.dumps(payload, ensure_ascii=False)
    if len(serialized) > max_chars:
        # Trim lessons and upstream detail deterministically to stay within budget
        compact_summary["relevant_lessons"] = compact_summary["relevant_lessons"][:1]
        compact_summary["constraints_decisions"] = compact_summary["constraints_decisions"][:3]
        compact_summary["step_goal"] = compact_summary["step_goal"][:320]
        serialized = json.dumps(payload, ensure_ascii=False)
        if len(serialized) > max_chars:
            serialized = serialized[:max_chars]

    full_chars = _measure_full_history_chars(proj)
    handoff_chars = len(serialized)
    ratio = round(handoff_chars / max(1, full_chars), 4) if full_chars else 1.0
    payload["metrics"] = {
        "handoff_chars": handoff_chars,
        "full_history_chars": full_chars,
        "compression_ratio": ratio,
        "history_duplicated": False,
    }
    return payload


def format_worker_prompt(handoff: dict[str, Any]) -> str:
    """Render a minimal prompt referencing contract/file hashes instead of raw chat history."""
    summary = handoff["compact_summary"]
    refs = ", ".join(f"{r['path']}#{str(r.get('sha256') or '')[:8]}" for r in handoff.get("file_refs") or [])
    c_ref = handoff.get("contract_ref")
    contract_line = (
        f"Contract: {c_ref['path']} (sha256:{str(c_ref['sha256'])[:12]})"
        if c_ref else "Contract: none"
    )
    parts = [
        f"TaskID: {handoff['task_id']} | Step: {handoff['step_id']} | Role: {handoff['role']}",
        f"Goal: {summary['goal']}",
        f"StepInstruction: {summary['step_goal']}",
        contract_line,
        f"FileRefs: {refs or '(none)'}",
        f"ExpectedArtifacts: {', '.join(handoff.get('expected_artifacts') or [])}",
    ]
    if summary.get("constraints_decisions"):
        parts.append("Constraints/Decisions: " + " | ".join(summary["constraints_decisions"]))
    if summary.get("relevant_lessons"):
        parts.append("Lessons: " + " | ".join(summary["relevant_lessons"]))
    parts.append("ExecutionRule: Leaf worker (allow_sub_planning=false). Write ONLY expected artifacts; do not invent results.")
    return "\n".join(parts)
