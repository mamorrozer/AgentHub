"""Opt-in Controller job reservations. N02 owns execution and attempt history."""
from contextlib import closing
from pathlib import Path

from agenthub_task_center import n02_history
from agenthub_workers.ids import require_id
from src.n02 import approval, controller, epoch_gate
from . import OrchestrationRouter, SharedControlPlane
from .local import N02LocalExecutor


class Runtime:
    def __init__(self, config, store, owner):
        require_id(owner, "owner")
        if not store.history_enabled or Path(config.ledger).resolve() != store.db_path.resolve():
            raise ValueError("managed N02 ledger required")
        self.cfg, self.store, self.owner = config, store, owner
        self.db = store.db

    def _job(self, key):
        require_id(key, "job_id")
        job = self.db.execute("SELECT * FROM controller_jobs WHERE task_id=? AND owner=?",
                              (key, self.owner)).fetchone()
        task = self.store.task(key)
        if not job or job["digest"] != task["approval_digest"]:
            raise ValueError("job binding mismatch")
        return job, task

    def submit(self, key, *, inline=False):
        require_id(key, "task_id")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            task = self.store.task(key)
            check = approval.check_executable(self.cfg, self.store, key)
            if not check["ok"]:
                return {"ok": False, "code": check["code"]}
            if (not epoch_gate.status(self.cfg, conn=self.db).get("epoch")
                    or task["mode"] != "L0" or task.get("workflow") or task.get("handoff")
                    or task["preferred_worker"] != "local"
                    or task["budget"]["max_model_launches"] != 0):
                return {"ok": False, "code": "LOCAL_ONLY"}
            self.db.execute("""CREATE TABLE IF NOT EXISTS controller_jobs(
                task_id TEXT PRIMARY KEY REFERENCES tasks(task_id), owner TEXT NOT NULL,
                digest TEXT NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0)""")
            added = self.db.execute("INSERT INTO controller_jobs(task_id,owner,digest) "
                                    "VALUES(?,?,?) ON CONFLICT(task_id) DO NOTHING",
                                    (key, self.owner, task["approval_digest"]))
            if not added.rowcount:
                return {"ok": False, "code": "DUPLICATE_JOB"}
            self.store.event(key, "job_submit", actor=self.owner, state="APPROVED",
                             detail={"digest": task["approval_digest"], "budget": task["budget"]})
        return self.run_once(key) if inline else self.operation("status", key)

    def run_once(self, key):
        """Trusted supervisor hook, never exported as an MCP tool."""
        job, task = self._job(key)
        if job["cancelled"] or task["state"] != "APPROVED":
            return {"ok": False, "code": "NO_SAFE_REPLAY"}
        self.store.job_binding = (key, self.owner)
        try:
            router = OrchestrationRouter(SharedControlPlane(executor=N02LocalExecutor(self.cfg, self.store)))
            result = router.execute(key, caller_id=self.owner)
        finally:
            del self.store.job_binding
        return {**self.operation("status", key), "execution": result["status"],
                "reason_code": result["reason_code"]}

    def operation(self, op, key):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE" if op in ("cancel", "reconcile") else "BEGIN")
            job, task = self._job(key)
            state = task["state"]
            if op == "cancel":
                if state not in ("APPROVED", "RUNNING") or job["cancelled"]:
                    return {"ok": False, "code": "CANCEL_REFUSED"}
                self.db.execute("UPDATE controller_jobs SET cancelled=1 WHERE task_id=?", (key,))
                if state == "APPROVED":
                    self.store.reject(key, reason="job cancelled", actor=self.owner)
                else:
                    self.store.event(key, "cancel_requested", actor=self.owner, state=state,
                                     attempt_id=task["current_attempt_id"])
                return self.operation("status", key)
            if op == "reconcile":
                if state != "UNCERTAIN":
                    return {"ok": False, "code": "UNCERTAIN_REQUIRED"}
                evidence = self._recover(task)
                self.store.event(key, "job_reconcile", actor=self.owner, state=state,
                                 attempt_id=task["current_attempt_id"], detail=evidence)
                return {**self.operation("status", key), "reconciliation": evidence}
            view = n02_history.current_state(self.cfg, key)
            if not view["ok"] or view["open_mode"] == "immutable":
                raise ValueError("ledger unavailable")
            current = view["current"]
            if any(current[k] != task[k] for k in ("state", "current_attempt_id", "approval_digest")):
                raise ValueError("projection changed")
            projected = current["job"]
            if projected["cancel_requested"] != bool(job["cancelled"]):
                raise ValueError("cancellation changed")
            response = dict(ok=True, **projected,
                            controller_status=current["controller_status"], plan_id=task["plan_id"],
                            attempt_id=current["current_attempt_id"], budget=task["budget"])
            if op in ("collect", "verify"):
                verified = state == "SUCCEEDED" and controller.verify_export(
                    self.cfg, key, self.store).get("ok") is True
                response.update(ok=verified, verified=verified)
                if verified and op == "collect":
                    response.update(artifacts=self.store.artifacts(key),
                                    export={"path": task["export_rel_path"], "sha256": task["export_sha256"]})
            return response

    def _recover(self, task):
        evidence = {"resolution": "HELD", "fenced_steps": 0, "model_launches": 0}
        plan = task["plan_id"]
        workspace = controller.workspace_for(self.cfg, task)
        path = workspace / "state/plans/plan_state.sqlite3"
        if not plan or not path.is_file():
            return evidence
        if plan != controller.plan_id_for(task["task_id"]) or path.resolve() != path.absolute():
            raise ValueError("unexpected Engine store")
        controller._engine_import(self.cfg)
        import plan_store
        from _orphan_recovery import quarantine_expired
        with closing(plan_store.connect(str(path))) as conn:
            row = plan_store.get_plan(conn, plan)
            if not row or row["plan_sha256"] != task["plan_sha256"]:
                raise ValueError("unexpected Engine plan")
            recovered = quarantine_expired(conn, plan, row["lease_epoch"])
            evidence.update(fenced_steps=len(recovered), engine_state=plan_store.get_plan(conn, plan)["status"])
        return evidence
