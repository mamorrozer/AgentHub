# -*- coding: utf-8 -*-
"""One approved N02 workflow draft -> one existing N04 Controller run.

There is no second scheduler in this module.  N04's batch draft, assignment
ledger, ``Orchestrator`` and ``BoundedDagExecutor`` do all of the work.  The
bridge only:

1. re-validates the locally approved template and materializes its inputs;
2. writes the one-task N04 manifest and asserts the unified task key;
3. calls the existing authorization gate without acquiring a quota reservation;
4. hands the workspace to N04 and returns its RESULT.json/PROJECT_REPORT.json;
5. projects those files into the N02 outbox and refreshes the read-only index.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from n04_workflows import aggregate, batch, hashing, runner, runtime

from . import contract, export as export_mod, guard, staging


class AdapterError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _log(config, task_id: str, name: str, payload) -> Path:
    path = Path(config.logs) / task_id / name
    path.parent.mkdir(parents=True, exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(
        payload, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _batch_id(task_id: str) -> str:
    return "B_%s" % task_id


def ensure_engineering_root(config) -> Path:
    """Shared N04 root: ledger, tasks, staging and per-task batches."""
    runtime.bootstrap()
    root = Path(config.workflow_root)
    for name in ("source", "manifests", "drafts", "tasks", "state"):
        (root / name).mkdir(parents=True, exist_ok=True)
    source_root = runtime.N04_ROOT
    source_assets = source_root / "config" / "n04"
    if not source_assets.is_dir():
        source_assets = source_root
    tools = root / "task_tools"
    if not tools.is_dir():
        shutil.copytree(source_assets / "task_tools", tools)
    payloads = root / "payloads"
    if not payloads.is_dir():
        shutil.copytree(source_assets / "payloads", payloads)
    return root


def build_manifest(config, task: dict, staged: dict) -> Path:
    root = ensure_engineering_root(config)
    workflow = task.get("workflow") or {}
    template = workflow.get("template")
    batch_id = _batch_id(task["task_id"])
    manifest = {
        "schema": "n04.batch/1",
        "batch_id": batch_id,
        "name": "N02 bridge %s" % task["task_id"],
        "source": staged["root"],
        "notes": "one approved N02 draft; no scheduler and no worker queue",
        "tasks": [{
            "task_id": task["task_id"],
            "requirement_id": workflow.get("requirement_id") or "",
            "template": template,
            "goal": task["goal"],
            "kind": workflow.get("kind") or "build",
            "risk": workflow.get("risk") or "low",
            "owned_files": list(workflow.get("owned_files") or []),
            "depends_on": [],
            "interface": workflow.get("interface") or "",
            "engineering_id": task.get("engineering_id"),
            "n02_task_id": task["task_id"],
            "known_limitations": [
                "N02 bridge: fixed A/B/C/D template; virtual workers only",
            ],
        }],
    }
    path = root / "manifests" / ("%s.json" % task["task_key"])
    hashing.write_json(path, manifest)
    return path


def prepare(config, task: dict) -> dict:
    staged = staging.materialize(config, task)
    manifest_path = build_manifest(config, task, staged)
    root = ensure_engineering_root(config)
    batch.draft(root, manifest_path)
    draft_doc = batch.load(root, _batch_id(task["task_id"]))
    n04_task = batch.task_by_id(draft_doc, task["task_id"])
    if draft_doc.get("source_digest") != task["input_digest"]:
        raise AdapterError("SOURCE_DIGEST_MISMATCH",
                           "N04 source digest %s != approved %s"
                           % (draft_doc.get("source_digest"), task["input_digest"]))
    if n04_task.get("identity_key") != task["task_key"]:
        raise AdapterError("TASK_KEY_MISMATCH",
                           "N04 identity %s != approved %s"
                           % (n04_task.get("identity_key"), task["task_key"]))
    return {"root": root, "manifest": manifest_path, "draft": draft_doc,
            "task": n04_task, "staged": staged}


def _authorize(config, task: dict) -> dict:
    """Existing policy gate; no quota reservation and no budget mutation."""
    for path in (str(config.tree), str(config.engine)):
        if path not in sys.path:
            sys.path.insert(0, path)
    from personal import authorization  # noqa: E402

    decision = authorization.evaluate(
        project=str(config.workflow_root), client="local", entrypoint="controller",
        role="execute", explicit_local=True,
        required_capabilities=task.get("required_capabilities") or [])
    return decision


def _outcome_status(status: str) -> str:
    return str(status or "UNKNOWN").upper()


def _record_failure(config, store, task_id: str, code: str, reason: str,
                    controller_status: str = "NOT_STARTED") -> None:
    """Finish a RUNNING task once, without replaying or overwriting a decision."""
    try:
        task = store.task(task_id)
        if task.get("state") != "RUNNING":
            return
        bundle = export_mod.failure(config, task, code, reason, controller_status)
        store.finish(task_id, state="FAILED", controller_status=controller_status,
                     result=bundle)
        from . import index as index_mod  # noqa: WPS433
        index_mod.write(config, store)
    except Exception:  # noqa: BLE001 - failure recording must not hide the original
        pass


def run(config, store, task_id: str, *, epoch_token=None) -> dict:
    try:
        return _run(config, store, task_id, epoch_token=epoch_token)
    except AdapterError as exc:
        _record_failure(config, store, task_id, exc.code, exc.message)
        raise
    except Exception as exc:  # noqa: BLE001 - turn a crash into a terminal result
        _record_failure(config, store, task_id, "ADAPTER_ERROR",
                        "%s: %s" % (type(exc).__name__, exc))
        raise AdapterError("ADAPTER_ERROR", "%s: %s" % (type(exc).__name__, exc)) from exc


def _run(config, store, task_id: str, *, epoch_token=None) -> dict:
    runtime.bootstrap()
    task = store.task(task_id)
    checked = guard.validate(task, project_root=config.project_root(task["project_id"]))
    store.begin_execution(task_id, approval_digest=task["approval_digest"], epoch_token=epoch_token)
    prepared = prepare(config, task)
    _log(config, task_id, "workflow-plan.json", {
        "task_key": task["task_key"],
        "input_digest": task["input_digest"],
        "policy_digest": task["policy_digest"],
        "template": checked["template"],
        "manifest": str(prepared["manifest"]),
        "n04_identity": prepared["task"]["identity_key"],
    })

    decision = _authorize(config, task)
    _log(config, task_id, "workflow-authorization.json", decision)
    if not decision.get("allowed"):
        store.attach_plan(task_id, plan_id="W04-DENIED",
                          plan_sha256=task.get("policy_digest") or "",
                          authorization={k: decision.get(k) for k in
                                         ("allowed", "code", "reason", "client")})
        bundle = export_mod.authorization_failure(config, task, decision)
        store.finish(task_id, state="FAILED", controller_status="NOT_STARTED",
                     result=bundle)
        from . import index as index_mod  # noqa: WPS433
        index_mod.write(config, store)
        raise AdapterError(decision.get("code") or "AUTHORIZATION_DENIED",
                           decision.get("reason") or "authorization denied")

    store.attach_plan(task_id, plan_id="W04-%s" % str(task["task_key"])[:12],
                      plan_sha256=task.get("policy_digest") or "",
                      authorization={k: decision.get(k) for k in
                                     ("allowed", "code", "reason", "client")})
    task = store.task(task_id)

    root = Path(prepared["root"])
    batch_id = _batch_id(task_id)
    summary = runner.run_batch(root, batch_id, only=[task_id])
    outcomes = summary.get("outcomes") or []
    if not outcomes:
        raise AdapterError("NO_OUTCOME", "N04 returned no outcome for %s" % task_id)
    outcome = dict(outcomes[0])
    outcome["authorization"] = {k: decision.get(k) for k in
                                ("allowed", "code", "reason", "client")}
    n04_status = _outcome_status(outcome.get("status"))
    _log(config, task_id, "workflow-run.json", summary)

    result_path = Path(str(outcome.get("result_path")
                           or (root / "tasks" / task_id / "RESULT.json")))
    if not result_path.is_file():
        bundle = export_mod.authorization_failure(
            config, task, {"allowed": False, "code": "RESULT_MISSING",
                           "reason": "N04 did not write RESULT.json (%s)" % n04_status})
        store.finish(task_id, state="FAILED", controller_status=n04_status,
                     result=bundle)
        from . import index as index_mod  # noqa: WPS433
        index_mod.write(config, store)
        raise AdapterError("RESULT_MISSING", str(result_path))
    n04_result = hashing.read_json(result_path, {})
    workspace = Path((n04_result.get("delivery_paths") or {}).get("workspace")
                     or (root / "tasks" / task_id))
    aggregate_doc = aggregate.collect(root, [batch_id])
    report = aggregate.write(root, aggregate_doc, name="PROJECT_REPORT")

    bundle = export_mod.export(
        config, store, task, n04_result=n04_result, workspace=workspace,
        report_json=Path(report["index"]), report_md=Path(report["report"]),
        workflow_path=workspace / "workflow.json", outcome=outcome)
    for item in bundle["artifacts"]:
        store.add_artifact(task_id, name=item["name"], step_id=item["step_id"],
                           sha256=item["sha256"], size=item["size"],
                           rel_path=item["rel_path"])
    state = "SUCCEEDED" if bundle["status"] == "SUCCEEDED" else "FAILED"
    store.finish(task_id, state=state, controller_status=bundle["controller_status"],
                 result=bundle)
    from . import index as index_mod  # noqa: WPS433
    index_mod.write(config, store)
    return bundle
