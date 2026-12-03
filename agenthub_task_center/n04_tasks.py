# -*- coding: utf-8 -*-
"""Read-only access to the N04 engineering workspace.

The layout is the one N04 already writes (``var/engineering`` by default):

    drafts/        batch manifests
    manifests/     per-task N02 batch manifests
    tasks/<id>/    task.json, workflow.json, RESULT.json, results/, .agenthub_personal/

Nothing here writes; a missing file is reported as ``None`` so the caller can
show "plan only" instead of inventing a status.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import paths


def _read(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def task_ids(engineering_root: Path) -> list:
    root = Path(engineering_root) / "tasks"
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir())


def record(engineering_root: Path, task_id: str) -> dict | None:
    """Everything the centre needs about one engineering task, or None."""
    root = Path(engineering_root)
    workspace = root / "tasks" / task_id
    if not workspace.is_dir():
        return None
    task = _read(workspace / "task.json") or {}
    workflow = _read(workspace / "workflow.json") or {}
    result = _read(workspace / "RESULT.json")
    run_report = _read(workspace / "results" / "l04_run_report.json")
    clients = workflow.get("clients") or []
    steps = []
    if isinstance(result, dict):
        for step in result.get("steps") or []:
            steps.append({
                "step_id": step.get("step_id"),
                "role": step.get("role"),
                "agent": step.get("agent"),
                "status": step.get("status"),
                "attempt": step.get("attempt"),
                "reason_code": step.get("reason_code") or "",
                "run_id": step.get("run_id"),
                "artifacts": [item.get("path") for item in step.get("artifacts") or []],
            })
    artifacts = []
    if isinstance(result, dict):
        for item in result.get("artifacts") or []:
            artifacts.append({
                "rel_path": item.get("path"),
                "sha256": item.get("sha256"),
                "exists": bool(item.get("exists")),
                "bytes": _size(workspace, item.get("path")),
            })
    return {
        "task_id": task_id,
        "workspace": paths.as_posix(workspace),
        "workspace_rel": "tasks/%s" % task_id,
        "task": task,
        "workflow": {
            "name": workflow.get("name"),
            "goal": workflow.get("goal"),
            "mode": workflow.get("mode"),
            "execution": workflow.get("execution"),
            "max_concurrency": workflow.get("max_concurrency"),
            "launch_budget": workflow.get("launch_budget"),
            "clients": clients,
        },
        "result": result,
        "run_report": run_report,
        "steps": steps,
        "artifacts": artifacts,
        "tests": (result or {}).get("tests") if isinstance(result, dict) else None,
        "review": (result or {}).get("review") if isinstance(result, dict) else None,
        "model_calls": (result or {}).get("model_calls") if isinstance(result, dict) else None,
        "status": (result or {}).get("status") if isinstance(result, dict) else
                  (task.get("status") if isinstance(task, dict) else None),
        "modified_files": (result or {}).get("modified_files") or [],
        "has_workflow": bool(workflow),
        "has_result": isinstance(result, dict),
        "files": _file_list(workspace),
    }


def _size(workspace: Path, rel: str | None) -> int | None:
    if not rel:
        return None
    target = workspace / str(rel).replace("\\", "/")
    try:
        return target.stat().st_size
    except OSError:
        return None


def _file_list(workspace: Path, limit: int = 200) -> list:
    out = []
    for path in sorted(workspace.rglob("*")):
        if not path.is_file():
            continue
        if ".agenthub_personal" in path.parts:
            continue
        out.append({"rel": path.relative_to(workspace).as_posix(),
                    "bytes": path.stat().st_size})
        if len(out) >= limit:
            break
    return out


def batches(engineering_root: Path) -> list:
    root = Path(engineering_root) / "drafts"
    out = []
    if not root.is_dir():
        return out
    for path in sorted(root.glob("*.json")):
        doc = _read(path) or {}
        out.append({
            "batch_id": doc.get("batch_id") or path.stem,
            "name": doc.get("name"),
            "created_at": doc.get("created_at"),
            "tasks": [{"task_id": t.get("task_id"),
                       "template": t.get("template"),
                       "status": t.get("status"),
                       "depends_on": t.get("depends_on") or []}
                      for t in doc.get("tasks") or []],
            "counts": doc.get("counts") or {},
            "file": path.name,
        })
    return out


def client_model_map(workflow: dict) -> dict:
    """client key -> (model, kind, billing) from a stored workflow."""
    out = {}
    for item in workflow.get("clients") or []:
        key = str(item.get("client") or "")
        out[key] = {"model": item.get("model"), "kind": item.get("kind"),
                    "billing": item.get("billing"), "vendor": item.get("vendor")}
    return out
