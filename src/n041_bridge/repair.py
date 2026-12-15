# -*- coding: utf-8 -*-
"""Targeted repair of one failed N04 step from an N02 task.

The only mutation allowed is N04's existing ``Orchestrator.repair`` on a
FAILED/BLOCKED step.  Completed steps are never replayed.  ``restore-payload``
only re-applies copy actions that already live under the template's
``inputs/payloads/`` directory; no remote-supplied action is accepted.
"""
from __future__ import annotations

from pathlib import Path

from n04_workflows import aggregate, batch, hashing, repair as repair_mod, runtime
from n04_workflows import workspace as workspace_mod

from . import export as export_mod, index as index_mod


class RepairBridgeError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _batch_id(task_id: str) -> str:
    return "B_%s" % task_id


def _safe_payload_actions(workspace: Path, step_id: str) -> list:
    runtime.bootstrap()
    from l04_collab import orchestrator  # noqa: WPS433
    engine = orchestrator.Orchestrator(workspace)
    engine.load()
    step = next((item for item in (engine.plan or {}).get("steps") or []
                 if item.get("step_id") == step_id), None)
    if step is None:
        raise RepairBridgeError("REPAIR_STEP_NOT_FOUND",
                                "no plan step %s in %s" % (step_id, workspace))
    actions = []
    for action in step.get("actions") or []:
        if str(action.get("type") or "") != "copy":
            continue
        source = str(action.get("from") or "").replace("\\", "/")
        if not source.startswith("inputs/payloads/"):
            continue
        actions.append(dict(action))
    if not actions:
        raise RepairBridgeError("REPAIR_NO_SAFE_ACTIONS",
                                "step %s has no fixed payload copy to restore" % step_id)
    return actions


def repair(config, store, task_id: str, *, step_id: str, policy: str,
           reason: str) -> dict:
    task = store.task(task_id)
    if not getattr(config, "workflow_enabled", False):
        raise RepairBridgeError("WORKFLOW_DISABLED", "workflow bridge is disabled")
    if task.get("state") == "FAILED":
        # A repair is a local, explicit retry of one failed step under the
        # original approval.  It changes no budget and grants no new run.
        store.reopen_for_repair(task_id, step_id=step_id, actor="local-user")
    elif task.get("state") != "RUNNING":
        raise RepairBridgeError("REPAIR_NOT_FAILED",
                                "task state is %s; repair requires FAILED" % task.get("state"))
    root = Path(config.workflow_root)
    batch_id = _batch_id(task_id)
    try:
        draft_doc = batch.load(root, batch_id)
        n04_task = batch.task_by_id(draft_doc, task_id)
        workspace = workspace_mod.workspace_path(root, task_id)
        if not (workspace / ".agenthub_personal" / "state.json").is_file():
            raise RepairBridgeError("REPAIR_NO_STATE", "task has no N04 state to repair")

        actions = None
        if policy == "restore-payload":
            actions = _safe_payload_actions(workspace, step_id)
        elif policy != "retry":
            raise RepairBridgeError("REPAIR_POLICY", "unknown repair policy %r" % policy)

        repaired = repair_mod.repair_task(root, draft_doc, n04_task, step_id=step_id,
                                         actions=actions, reason=reason)
        result_path = workspace_mod.workspace_path(root, task_id) / "RESULT.json"
        n04_result = hashing.read_json(result_path, {})
        aggregate_doc = aggregate.collect(root, [batch_id])
        report = aggregate.write(root, aggregate_doc, name="PROJECT_REPORT")
        outcome = {"status": repaired.get("status"), "reused": False,
                   "result_path": str(result_path), "repaired_step": step_id}
        task = store.task(task_id)
        bundle = export_mod.export(
            config, store, task, n04_result=n04_result,
            workspace=workspace, report_json=Path(report["index"]),
            report_md=Path(report["report"]), workflow_path=workspace / "workflow.json",
            outcome=outcome)
        for item in bundle["artifacts"]:
            store.add_artifact(task_id, name=item["name"], step_id=item["step_id"],
                               sha256=item["sha256"], size=item["size"],
                               rel_path=item["rel_path"])
        state = "SUCCEEDED" if bundle["status"] == "SUCCEEDED" else "FAILED"
        store.finish(task_id, state=state, controller_status=bundle["controller_status"],
                     result=bundle)
        index_mod.write(config, store)
        return bundle
    except RepairBridgeError:
        raise
    except Exception as exc:  # noqa: BLE001 - a failed repair must become terminal
        if store.task(task_id).get("state") == "RUNNING":
            bundle = export_mod.failure(config, task, "REPAIR_ERROR",
                                        "%s: %s" % (type(exc).__name__, exc),
                                        controller_status="REPAIR_FAILED")
            store.finish(task_id, state="FAILED", controller_status="REPAIR_FAILED",
                         result=bundle)
            index_mod.write(config, store)
        raise RepairBridgeError("REPAIR_ERROR", "%s: %s" % (type(exc).__name__, exc)) from exc
