# -*- coding: utf-8 -*-
"""Repair only the failed step, never replay completed work.

The heavy lifting stays in ``l04_collab.orchestrator.repair``: it only accepts
FAILED/BLOCKED/REJECTED rows, patches the plan when explicit actions are given,
and the next ``run`` resumes every COMPLETED step from durable state.
"""
from __future__ import annotations

from pathlib import Path

from n04_workflows import hashing, ownership, result, runtime, store
from n04_workflows import runner as runner_mod
from n04_workflows import workspace as workspace_mod


class RepairError(RuntimeError):
    pass


def _failed_steps(ws: Path) -> list[dict]:
    state = hashing.read_json(ws / ".agenthub_personal" / "state.json", {})
    rows = [step for step in state.get("steps") or []
            if step.get("status") in ("FAILED", "REJECTED", "BLOCKED",
                                      "BLOCKED_BY_DEPENDENCY")]
    failures = [step for step in rows if step.get("status") in ("FAILED", "REJECTED")]
    return failures or rows


def repair_task(root, draft_doc: dict, task: dict, *, step_id: str = "",
                actions: list | None = None, reason: str = "") -> dict:
    root = Path(root).resolve()
    ws = workspace_mod.workspace_path(root, task["task_id"])
    if not (ws / ".agenthub_personal" / "state.json").is_file():
        raise RepairError("task has no state to repair: %s" % ws)
    source = runner_mod._source_for(task, draft_doc, root)
    baseline_digest = runner_mod._baseline_digest(ws, source)
    key = task.get("task_key") or store.task_key(
        baseline_digest, task["template"], task["goal"], task["owned_files"],
        policy=task.get("policy_digest"))

    selected = step_id
    if not selected:
        failed = _failed_steps(ws)
        if not failed:
            raise RepairError("no failed step to repair in %s" % task["task_id"])
        selected = failed[0]["step_id"]
    if not reason:
        reason = "N04 explicit repair of failed step %s" % selected

    patch_actions = actions
    if patch_actions is None:
        repair_cfg = task.get("repair") or {}
        if str(repair_cfg.get("step_id") or "") == selected:
            patch_actions = list(repair_cfg.get("actions") or [])
    if patch_actions is not None:
        workflow = hashing.read_json(ws / "workflow.json", {})
        probe = dict(task)
        ownership.validate_task(probe, {"actions": patch_actions})

    runtime.bootstrap()
    from l04_collab import orchestrator  # noqa: WPS433
    engine = orchestrator.Orchestrator(ws)
    engine.load()
    repaired = engine.repair(selected, reason=reason, actions=patch_actions)
    l04_report = engine.run(resume=True)
    run_doc = runner_mod._get_run_id(ws, draft_doc["batch_id"], task["task_id"])
    baseline = hashing.read_json(ws / "inputs" / "baseline_manifest.json", {})
    payload = result.collect(ws, task, baseline, {
        "run_id": run_doc["run_id"],
        "l04_report": l04_report,
        "ownership": {"schema": "n04.repair/1", "repaired_step": selected},
    })
    written = result.write(ws, payload)
    status = "COMPLETED" if payload["status"] == "COMPLETED" else payload["status"]
    store.mark_status(root, key, status, run_id=run_doc["run_id"],
                      workspace=str(ws), result_path=written["result"],
                      task_id=task["task_id"], repaired_step=selected)
    return {"task_id": task["task_id"], "status": status,
            "task_key": key, "repaired_step": selected,
            "repair": repaired, "run_id": run_doc["run_id"],
            "result": payload,
            "executor": l04_report.get("executor"),
            "l04_status": l04_report.get("status")}
