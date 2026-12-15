"""Host-side A01 boundary for already registered deterministic local work."""

from pathlib import Path

from agenthub_workers.ids import require_id
from src.n02 import controller, epoch_gate, history
from src.n02.config import Config
from src.n02.store import StoreError, TaskStore

from .contracts import ContractValidationError, ORCHESTRATION_LAYERS, make_result_contract


class N02LocalExecutor:
    """Both layers use N02's atomic approval claim, Controller and export.

    The host supplies the configuration and store. caller_id is correlation
    metadata only. Never take a plan, payload, grant or epoch from the caller.
    """

    def __init__(self, config: Config, store: TaskStore):
        if Path(config.ledger).resolve() != Path(store.db_path).resolve():
            raise ValueError("N02_LEDGER_MISMATCH")
        self.config = config
        self.store = store

    def execute(self, task_id: str, *, caller_id: str, layer: str = "FULL_GOVERNANCE") -> dict:
        if layer not in ORCHESTRATION_LAYERS:
            raise ContractValidationError("INPUT_INVALID", "unsupported layer")
        require_id(caller_id, "caller_id")
        require_id(task_id, "task_id")
        try:
            task = self.store.task(task_id)
        except StoreError as exc:
            raise ContractValidationError("PERMISSION_DENIED", "no registered local task") from exc

        def result(status, reason, *, code=None, evidence=None):
            attempt = history.current_attempt(self.store.db, task_id) or {}
            attempt_id = attempt.get("attempt_id") or "UNKNOWN"
            return make_result_contract(
                layer=layer, operation="start", status=status, reason_code=reason,
                adapter_id="n02-local", test_only=True,
                identity={"leader_task_id": task_id, "task_id": task_id, "client_id": "local",
                          "plan_id": task.get("plan_id") or controller.plan_id_for(task_id),
                          "step_id": "L0", "attempt_id": attempt_id, "run_id": attempt_id},
                budget=task["budget"], evidence=evidence,
                data={"caller_id": caller_id, "n02_state": task["state"],
                      "controller_status": task.get("controller_status"), "n02_code": code,
                      "execution_scope": "LOCAL_DETERMINISTIC"})

        if task["state"] == "UNCERTAIN":
            return result("UNCERTAIN", "UNCERTAIN_REPLAY_FORBIDDEN")
        if task["state"] != "APPROVED":
            return result("BLOCKED", "NO_SAFE_REPLAY" if task.get("execution_started_at")
                          else "PERMISSION_DENIED")
        if (task.get("mode") != "L0" or task.get("handoff") or task.get("workflow")
                or task.get("preferred_worker") != "local"
                or task["budget"].get("max_model_launches") != 0):
            return result("BLOCKED", "INPUT_INVALID", code="N02_LOCAL_ONLY")
        epoch = epoch_gate.status(self.config, conn=self.store.db)
        if not epoch.get("ok") or epoch.get("epoch") is None:
            return result("BLOCKED", "APPROVAL_EPOCH_REQUIRED", code=epoch.get("code"))

        # Only Controller checks the bound digest and calls begin_execution.
        # A failure after its claim may leave RUNNING. Never retry or finish
        # another caller's attempt on the basis of an exception.
        try:
            bundle = controller.execute(self.config, self.store, task_id)
        except Exception as exc:
            task = self.store.task(task_id)
            code = getattr(exc, "code", type(exc).__name__)
            if task["state"] in ("RUNNING", "UNCERTAIN"):
                return result("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE", code=code)
            if task["state"] == "FAILED":
                return result("FAILED", "CLIENT_ERROR_EVENT", code=code)
            return result("BLOCKED", "PERMISSION_DENIED", code=code)

        task = self.store.task(task_id)
        if bundle["status"] != task["state"] or task["state"] not in ("SUCCEEDED", "FAILED"):
            return result("UNCERTAIN", "UNKNOWN_REQUIRES_RECONCILE")
        if task["state"] == "FAILED":
            return result("FAILED", "CLIENT_ERROR_EVENT")
        try:
            verified = controller.verify_export(self.config, task_id, self.store).get("ok") is True
        except (ValueError, OSError, controller.ControllerError):
            verified = False
        if not verified:
            return result("FAILED", "ARTIFACT_HASH_MISMATCH")
        return result("RESULT_READY", "OK", evidence=[
            {"path": task["export_rel_path"], "sha256": task["export_sha256"]},
            *self.store.artifacts(task_id),
        ])
