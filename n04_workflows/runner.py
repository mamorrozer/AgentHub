# -*- coding: utf-8 -*-
"""Batch runner: reuse the L04 Controller for every task.

There is no second scheduler here.  Each task workspace is handed to
``l04_collab.orchestrator.Orchestrator``, which executes the plan through
``engine.plan_scheduler.BoundedDagExecutor`` and writes task truth into
``personal.core``'s ``state.json``.

Responsibilities added by N04 are strictly around the Controller:

* independent workspace seeding + file ownership preflight;
* one-assignment ledger (no duplicate task assignment);
* reuse of a completed task (zero new launches);
* RESULT.json / short report with run id, source digest and re-computed hashes.
"""
from __future__ import annotations

import json
from pathlib import Path

from n04_workflows import (batch, hashing, ownership, result, runtime, store,
                           workspace as workspace_mod)


class RunnerError(RuntimeError):
    pass


def _bootstrap():
    return runtime.bootstrap()


def _source_for(task: dict, draft_doc: dict, root: Path) -> Path:
    if task.get("depends_on"):
        dep = str(task["depends_on"][0])
        path = root / "tasks" / dep
        if not (path / "VERSION").is_file() and not (path / "src").is_dir():
            raise RunnerError("upstream workspace for %s is missing: %s"
                              % (dep, path))
        return path
    return Path(draft_doc["source"])


def _baseline_digest(ws: Path, source: Path) -> str:
    manifest = hashing.read_json(ws / "inputs" / "baseline_manifest.json", {})
    if manifest.get("digest"):
        return manifest["digest"]
    return hashing.tree_digest(source)["digest"]


def _existing_result(ws: Path) -> dict:
    return hashing.read_json(ws / "RESULT.json", {})


def _get_run_id(ws: Path, batch_id: str, task_id: str) -> dict:
    path = ws / "results" / "run.json"
    doc = hashing.read_json(path, {})
    if not doc.get("run_id"):
        doc = {"schema": "n04.task-run/1", "run_id": hashing.new_run_id(batch_id, task_id),
               "started_at": hashing.now()}
        hashing.write_json(path, doc)
    return doc


def _l04_plan_present(ws: Path) -> bool:
    state = hashing.read_json(ws / ".agenthub_personal" / "state.json", {})
    return bool(((state.get("config") or {}).get("l04_plan")))


def _orchestrator(ws: Path, workflow: dict):
    _bootstrap()
    from l04_collab import orchestrator, registry  # noqa: WPS433
    registry.validate(workflow)
    return orchestrator.Orchestrator


def run_task(root, draft_doc: dict, task: dict, *, upstream_results: dict,
             force: bool = False, dry_run: bool = False) -> dict:
    root = Path(root).resolve()
    ws = workspace_mod.workspace_path(root, task["task_id"])
    source = _source_for(task, draft_doc, root)
    baseline_digest = _baseline_digest(ws, source)
    key = task.get("task_key") or store.task_key(
        baseline_digest, task["template"], task["goal"], task["owned_files"],
        policy=task.get("policy_digest"))

    entry = store.get(root, key)
    result_path = ws / "RESULT.json"
    if (entry.get("status") in ("COMPLETED", "REUSED") and result_path.is_file()
            and not force):
        prior = hashing.read_json(result_path, {})
        if prior.get("status") == "COMPLETED":
            return {"task_id": task["task_id"], "status": "REUSED",
                    "task_key": key, "run_id": prior.get("run_id"),
                    "reused": True, "result": prior,
                    "result_path": str(result_path)}

    if entry.get("status") == "RUNNING" and entry.get("workspace") and not force:
        return {"task_id": task["task_id"], "status": "BUSY",
                "task_key": key,
                "detail": "another runner holds this task; not reassigned",
                "workspace": entry.get("workspace")}

    if dry_run:
        workflow = hashing.read_json(ws / "workflow.json", {})
        if not workflow:
            from n04_workflows import catalog  # noqa: WPS433
            workflow = catalog.build(task["template"], task["goal"])
        return {"task_id": task["task_id"], "status": "DRY_RUN",
                "task_key": key, "workspace": str(ws),
                "baseline_digest": baseline_digest,
                "ownership": ownership.validate_task(task, workflow),
                "planned": {"source": str(source), "depends_on": task.get("depends_on"),
                            "workflow": str(workflow.get("name"))}}

    claim = store.claim(root, key, task_id=task["task_id"],
                        batch_id=draft_doc["batch_id"], workspace=str(ws))
    if not claim.get("claimed"):
        if claim.get("code") == "ALREADY_ASSIGNED":
            return {"task_id": task["task_id"], "status": "BUSY",
                    "task_key": key, "detail": claim}
        if claim.get("code") == "UNCERTAIN_NOT_REPLAYABLE":
            return {"task_id": task["task_id"], "status": "UNCERTAIN_NO_REPLAY",
                    "task_key": key, "detail": claim}
        raise RunnerError("task claim failed: %s" % claim)

    workflow = hashing.read_json(ws / "workflow.json", {})
    if not workflow:
        from n04_workflows import catalog  # noqa: WPS433
        workflow = catalog.build(task["template"], task["goal"])

    prep = workspace_mod.prepare(
        root, task, workflow,
        source_root=draft_doc["source"],
        upstream_workspace=source if task.get("depends_on") else None,
        upstream_results=upstream_results)
    ownership_report = ownership.validate_task(task, workflow)

    Orchestrator = _orchestrator(ws, workflow)
    if not _l04_plan_present(ws):
        engine = Orchestrator(ws, workflow)
        engine.prepare(replace=False, reuse=True)
    else:
        engine = Orchestrator(ws, max_concurrency=None)
        engine.load()
    l04_report = engine.run(resume=True)
    run_doc = _get_run_id(ws, draft_doc["batch_id"], task["task_id"])

    baseline = hashing.read_json(ws / "inputs" / "baseline_manifest.json", {})
    payload = result.collect(ws, task, baseline, {
        "run_id": run_doc["run_id"],
        "l04_report": l04_report,
        "ownership": ownership_report,
    })
    written = result.write(ws, payload)
    status = "COMPLETED" if payload["status"] == "COMPLETED" else payload["status"]
    store.mark_status(root, key, status, run_id=run_doc["run_id"],
                      workspace=str(ws), result_path=written["result"],
                      task_id=task["task_id"])
    return {"task_id": task["task_id"], "status": status, "task_key": key,
            "run_id": run_doc["run_id"], "reused": False, "result": payload,
            "result_path": written["result"],
            "l04_status": l04_report.get("status"),
            "executor": l04_report.get("executor")}


def _upstream_result(root: Path, task_id: str, seen: dict) -> dict:
    if task_id in seen:
        return seen[task_id]
    return hashing.read_json(root / "tasks" / task_id / "RESULT.json", {})


def run_batch(root, batch_id: str, *, only: list | None = None,
              force: bool = False, dry_run: bool = False) -> dict:
    root = Path(root).resolve()
    draft_doc = batch.load(root, batch_id)
    order = list(draft_doc.get("order") or [])
    upstream_results = {}
    outcomes = []
    for task_id in order:
        if only and task_id not in only:
            continue
        task = batch.task_by_id(draft_doc, task_id)
        missing = []
        for dep in task.get("depends_on") or []:
            prior = _upstream_result(root, dep, upstream_results)
            if prior.get("status") != "COMPLETED":
                missing.append("%s=%s" % (dep, prior.get("status") or "NOT_RUN"))
        if missing:
            outcomes.append({"task_id": task_id, "status": "BLOCKED_UPSTREAM",
                             "detail": "; ".join(missing)})
            continue
        outcome = run_task(root, draft_doc, task,
                           upstream_results=upstream_results, force=force,
                           dry_run=dry_run)
        outcomes.append(outcome)
        if outcome.get("status") in ("COMPLETED", "REUSED"):
            upstream_results[task_id] = outcome.get("result") or {}
    summary = {
        "schema": "n04.batch-run/1",
        "batch_id": batch_id,
        "source_digest": draft_doc.get("source_digest"),
        "outcomes": [{key: value for key, value in outcome.items()
                      if key != "result"} for outcome in outcomes],
        "completed": sum(1 for o in outcomes if o.get("status") in ("COMPLETED", "REUSED")),
        "task_count": len([t for t in draft_doc["tasks"]
                           if not only or t["task_id"] in only]),
        "finished_at": hashing.now(),
    }
    hashing.write_json(root / "drafts" / ("%s.run.json" % batch_id), summary)
    return summary
