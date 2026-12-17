# -*- coding: utf-8 -*-
"""L04 orchestration on top of the production Controller and BoundedDagExecutor.

The Controller (``personal.core``) remains the only task-state writer; the DAG
scheduler (``engine.plan_scheduler.BoundedDagExecutor``) remains the only
scheduler.  L04 adds the collaboration policy the production tree lacked:

* route first (Local / one worker / parallel DAG) -- a simple task never pays
  for a Leader step;
* idempotent dispatch through a cross-process ledger, before any reservation;
* exactly one ledger per launch (quota for billable, ControllerBudget otherwise);
* verified independent review (identity + artifact binding), not a label;
* UNCERTAIN is never replayed; crash recovery marks orphans, never relaunches;
* context delta, plan reuse, session continuation and a minimal handoff.
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from l04_collab import (budget, context, ledger, paths, planning, registry,
                        review_identity, routing, state, transports)
from l04_collab.k08base import ownership

paths.bootstrap()

from personal import core  # noqa: E402
from engine.plan_scheduler import BoundedDagExecutor, MAX_CONCURRENCY  # noqa: E402


class OrchestrationError(RuntimeError):
    pass


def load_workflow(source) -> dict:
    if isinstance(source, dict):
        return source
    path = Path(source)
    return json.loads(path.read_text(encoding="utf-8-sig"))


class Orchestrator:
    def __init__(self, project, workflow=None, *, max_concurrency=None):
        self.project = Path(project).resolve()
        self.workflow = registry.validate(load_workflow(workflow))["workflow"] if workflow else None
        self.specs = {s["client"]: s for s in (self.workflow or {}).get("clients", [])}
        self.max_concurrency = int(max_concurrency) if max_concurrency is not None else None
        if self.max_concurrency is not None and not 1 <= self.max_concurrency <= MAX_CONCURRENCY:
            raise OrchestrationError("max_concurrency must be 1..%d" % MAX_CONCURRENCY)
        self.plan = None
        self.run_stats = {}
        state.harden_core_writes()

    def _concurrency(self, plan=None) -> int:
        if self.max_concurrency is not None:
            return self.max_concurrency
        declared = int((self.workflow or {}).get("max_concurrency") or 0)
        if declared:
            return max(1, min(MAX_CONCURRENCY, declared))
        tracks = 0
        for step in (plan or self.plan or {}).get("steps") or []:
            if step.get("parallel_group") == "tracks":
                tracks += 1
        return max(1, min(MAX_CONCURRENCY, tracks or 1))

    # ------------------------------------------------------------------ setup
    def prepare(self, *, replace=False, reuse=True) -> dict:
        if self.workflow is None:
            raise OrchestrationError("workflow is required to prepare a plan")
        state.ensure_l04_dir(self.project)
        initialized_here = not core.state_path(self.project).is_file()
        if initialized_here:
            core.project_init(self.project, self.workflow.get("goal") or "")
        existing = core.load_state(self.project)
        active = [] if initialized_here else [
            s for s in existing.get("steps") or []
            if s.get("status") in ("RUNNING", "PENDING", "BLOCKED", "FAILED",
                                   "UNCERTAIN", "REJECTED")]
        reuse_info = None
        if reuse:
            reuse_info = planning.reuse_candidate(self.project, self.workflow)
            if reuse_info.get("reusable"):
                self.plan = dict(reuse_info["plan"], reused_from=reuse_info["fingerprint"])
                terminal = all(s.get("status") == "COMPLETED"
                               for s in existing.get("steps") or [])
                if terminal and [s["step_id"] for s in existing["steps"]] == [
                        s["step_id"] for s in self.plan["steps"]]:
                    self._write_snapshot(reuse_info=False, planning_calls=0)
                    return {"ok": True, "status": "REUSE_TERMINAL",
                            "plan_id": self.plan["plan_id"],
                            "route": self.plan["route"],
                            "planning_calls": 0,
                            "steps": [s["step_id"] for s in self.plan["steps"]]}
        if active and not replace:
            raise OrchestrationError(
                "project has %d active step(s); pass replace=True to replan" % len(active))
        planning_calls = 0
        if self.plan is None:
            self.plan = planning.compile_plan(self.project, self.workflow)
            planning_calls = 0  # deterministic compile; routing is not a planning call
        self.plan["reused_from"] = (reuse_info or {}).get("fingerprint") if reuse_info else None
        if self.plan.get("review", {}).get("required"):
            self.plan["review"]["targets"] = self._review_targets(self.plan)
        self.plan["vendors"] = {s["client"]: routing.vendor_of(s) for s in self.specs.values()}
        state.write_json_atomic(planning.plan_path(self.project, self.plan["fingerprint"]),
                                self.plan)
        install = planning.install(self.project,
                                   self.plan,
                                   replace=replace or initialized_here or bool(active),
                                   launch_budget=self.workflow.get("launch_budget"))
        self._write_snapshot(reuse_info=bool(reuse_info and reuse_info.get("reusable")),
                             planning_calls=planning_calls)
        return {"ok": True, "status": "PLANNED", "plan_id": self.plan["plan_id"],
                "route": self.plan["route"], "model_calls": self.plan["model_calls"],
                "planning_calls": planning_calls,
                "reused_plan": bool(reuse_info and reuse_info.get("reusable")),
                "steps": install["steps"], "review_required":
                bool(self.plan.get("review", {}).get("required"))}

    def _write_snapshot(self, *, reuse_info=False, planning_calls=0):
        if not self.plan:
            return
        doc = state.l04_dir(self.project) / "plans" / "current.json"
        state.write_json_atomic(doc, {
            "schema": "l04.plan.snapshot/1",
            "plan": self.plan,
            "workflow": self.workflow,
            "planning_calls": planning_calls,
            "reused_plan": bool(reuse_info),
            "written_at": state.now(),
        })

    def _review_targets(self, plan) -> list:
        configured = list((plan.get("review") or {}).get("targets") or [])
        if configured:
            return configured
        targets = []
        for step in plan["steps"]:
            if step["role"] == "review":
                continue
            if step["execution_mode"] == "LOCAL_DETERMINISTIC":
                continue
            targets.extend(step.get("expected_artifacts") or [])
        return targets

    def load(self) -> dict:
        if self.plan:
            return self.plan
        doc = core.load_state(self.project)
        info = (doc.get("config") or {}).get("l04_plan") or {}
        self.plan = planning.load_plan(self.project, plan_id=info.get("plan_id"),
                                       fingerprint_value=info.get("fingerprint"))
        if self.workflow is None:
            snapshot = state.read_json(state.l04_dir(self.project) / "plans" / "current.json", {})
            if snapshot.get("workflow"):
                self.workflow = snapshot["workflow"]
                self.specs = {s["client"]: s for s in self.workflow["clients"]}
        return self.plan

    # -------------------------------------------------------------------- run
    def run(self, *, resume=True) -> dict:
        self.load()
        if resume:
            self._recover()
        if self.workflow is None:
            raise OrchestrationError("workflow snapshot missing; cannot execute")
        doc = core.load_state(self.project)
        info = (doc.get("config") or {}).get("l04_plan") or {}
        if info.get("route") == "reuse_plan" and all(
                s.get("status") == "COMPLETED" for s in doc.get("steps") or []):
            return self.report(extra={"status": "REUSE_TERMINAL", "executed": 0})
        steps = {s["step_id"]: s for s in self.plan["steps"]}
        spec = SimpleNamespace(steps=[{
            "step_id": s["step_id"], "dependencies": list(s["depends_on"]),
            "seq": s["seq"], "execution_mode": s["execution_mode"],
            "parallel_group": s.get("parallel_group"),
        } for s in self.plan["steps"]])

        executor = BoundedDagExecutor(
            spec,
            max_concurrency=self._concurrency(self.plan),
            l1_parallel=self._l1_parallel(),
            read_status=lambda sid: self._status(sid),
            run_step=lambda row: self._execute(row["step_id"], steps[row["step_id"]]),
            mark_blocked=self._mark_blocked,
            on_skip=lambda sid, status: state.append_event(
                self.project, {"kind": "L04_SKIP_BY_STATE", "step_id": sid,
                               "status": status}),
            on_no_retry=lambda sid, status: state.append_event(
                self.project, {"kind": "L04_NO_RETRY", "step_id": sid,
                               "status": status}),
        )
        self.run_stats = executor.run()
        return self.report()

    def _l1_parallel(self) -> bool:
        """Model steps overlap only when every model client allows it."""
        for spec in self.specs.values():
            cls = budget.billing_class(spec)
            if cls == "none":
                continue  # Local steps are LOCAL_DETERMINISTIC, never CLI slots
            if cls == "virtual":
                continue  # a simulated worker has no client-side rate limit
            if not bool(spec.get("parallel_capable")):
                return False
        return True

    def _recover(self) -> dict:
        lost = []

        def mutate(doc):
            for row in doc.get("steps") or []:
                if row.get("status") == "RUNNING":
                    row["status"] = "UNCERTAIN"
                    row["reason_code"] = "CONTROLLER_RUN_LOST"
                    row["error"] = "previous controller process did not finish this step"
                    lost.append(row["step_id"])

        state.mutate_state(self.project, mutate)
        report = ledger.recover_orphans(self.project)
        try:
            from personal import quota  # noqa: WPS433
            stale = quota.reconcile_stale(self.project, release=False)
        except Exception as exc:  # noqa: BLE001 - diagnostics only
            stale = {"error": "%s: %s" % (type(exc).__name__, exc)}
        if lost:
            core.append_event(self.project, {"kind": "L04_RUN_RECOVERED",
                                             "uncertain_steps": lost})
        return {"run_steps": lost, "ledger": report, "quota_stale": stale}

    def _status(self, step_id) -> str:
        doc = core.load_state(self.project)
        step = state.find_step(doc, step_id)
        return str((step or {}).get("status") or "PENDING")

    def _mark_blocked(self, step_id, blockers) -> bool:
        changed = []

        def mutate(doc):
            row = state.find_step(doc, step_id)
            if row is None or row.get("status") not in ("PENDING", "BLOCKED_BY_DEPENDENCY"):
                return
            row["status"] = "BLOCKED_BY_DEPENDENCY"
            row["reason_code"] = "DEPENDENCY_NOT_SATISFIED"
            row["error"] = "; ".join(blockers)
            changed.append(True)

        state.mutate_state(self.project, mutate)
        if not changed:
            return False
        core.append_event(self.project, {"kind": "L04_DEPENDENCY_BLOCKED",
                                         "step_id": step_id, "blockers": blockers})
        return True

    # ------------------------------------------------------------- one step
    def _execute(self, step_id: str, plan_step: dict) -> str:
        doc = core.load_state(self.project)
        step = state.find_step(doc, step_id)
        if step is None:
            return "FAILED"
        if step.get("status") in ("COMPLETED", "CANCELLED"):
            return step["status"]

        attempt = int(step.get("attempt") or 0) + 1
        run_id = "run-%s-%02d-%s" % (step_id, attempt, uuid.uuid4().hex[:8])

        def mark_running(doc):
            row = state.find_step(doc, step_id)
            if row is None:
                return ("MISSING", "")
            if row.get("status") == "RUNNING":
                # Another Controller may own this step.  A live owner is in
                # flight (never steal, never launch a second attempt); a dead
                # owner leaves an UNCERTAIN launch (never auto-replay).
                previous = ledger.dispatch_key(step_id, row.get("attempt") or 1)
                owner = ledger.owner_state(self.project, previous)
                if owner == "ALIVE":
                    return ("IN_FLIGHT", previous)
                row["status"] = "UNCERTAIN"
                row["reason_code"] = "DISPATCH_OWNER_DEAD"
                row["error"] = ("previous Controller process died while this step "
                                "was running; reconcile before retrying")
                return ("UNCERTAIN", previous)
            row["attempt"] = attempt
            row["status"] = "RUNNING"
            row["run_id"] = run_id
            row["started_at"] = state.now()
            row["finished_at"] = ""
            row["error"] = ""
            row["reason_code"] = ""
            return ("STARTED", "")

        outcome, previous = state.mutate_state(self.project, mark_running)
        if outcome == "MISSING":
            return "FAILED"
        if outcome == "IN_FLIGHT":
            core.append_event(self.project, {"kind": "L04_DISPATCH_IN_FLIGHT",
                                             "step_id": step_id, "ledger_key": previous})
            return "IN_FLIGHT"
        if outcome == "UNCERTAIN":
            core.append_event(self.project, {"kind": "L04_OWNER_DIED_NO_REPLAY",
                                             "step_id": step_id, "ledger_key": previous})
            return "UNCERTAIN"
        step = state.find_step(state.read_state(self.project), step_id) or step
        core.append_event(self.project, {"kind": "L04_STEP_START", "step_id": step_id,
                                         "attempt": attempt, "run_id": run_id,
                                         "agent": step.get("agent"),
                                         "role": step.get("role")})
        key = ledger.dispatch_key(step_id, attempt)
        claim = ledger.begin(self.project, key, step_id=step_id, attempt=attempt,
                             client=step.get("agent"), run_id=run_id)
        if claim["action"] != "START":
            code = claim["code"]
            status = "UNCERTAIN" if claim["action"] == "NO_AUTO_REPLAY" else "BLOCKED"
            result = {"status": status, "reason_code": code,
                      "detail": "dispatch ledger: %s" % claim["action"],
                      "launch_started": False, "artifacts": []}
            return self._finalize(step_id, result, ledger_owner=False,
                                  budget_ledger=budget.NONE, key=key, run_id=run_id,
                                  plan_step=plan_step)

        spec = self.specs.get(str(step.get("agent") or "").lower()) or {}
        transport = None
        try:
            transport = transports.build(spec, self.workflow)
        except transports.TransportError as exc:
            return self._finalize(step_id,
                                  {"status": "BLOCKED", "reason_code": "NO_TRANSPORT",
                                   "detail": str(exc), "launch_started": False,
                                   "artifacts": []},
                                  budget_ledger=budget.NONE, key=key, run_id=run_id,
                                  plan_step=plan_step)

        preflight = self._preflight(spec, step, plan_step)
        if not preflight.get("ok"):
            return self._finalize(step_id,
                                  {"status": "BLOCKED",
                                   "reason_code": preflight["code"],
                                   "detail": preflight.get("detail") or "",
                                   "launch_started": False, "artifacts": []},
                                  budget_ledger=budget.NONE, key=key, run_id=run_id,
                                  plan_step=plan_step)

        ledger_name = budget.ledger_for(spec, mode=self.plan.get("mode") or "balanced",
                                        counts_as_launch=transport.launch_model)
        try:
            admission = self._admit(spec, step_id, step, plan_step, ledger_name)
        except Exception as exc:  # noqa: BLE001 - a ledger conflict must not leak
            return self._finalize(step_id,
                                  {"status": "BLOCKED", "reason_code": "ADMISSION_ERROR",
                                   "detail": "%s: %s" % (type(exc).__name__, exc),
                                   "launch_started": False, "artifacts": []},
                                  budget_ledger=budget.NONE, key=key, run_id=run_id,
                                  plan_step=plan_step)
        if not admission.get("ok"):
            code = admission.get("code") or "ADMISSION_DENIED"
            status = "BLOCKED"
            if code in ("QUOTA_DENIED", "CLIENT_UNAUTHORIZED", "CLIENT_DISABLED"):
                status = "BLOCKED"
            return self._finalize(step_id,
                                  {"status": status, "reason_code": code,
                                   "detail": admission.get("detail") or "",
                                   "launch_started": False, "artifacts": []},
                                  budget_ledger=ledger_name, key=key, run_id=run_id,
                                  plan_step=plan_step, admission=admission)

        owned = list(plan_step.get("owns") or [])
        try:
            claim = ownership.claim(self.project, step_id, owned, attempt=attempt)
            if claim.get("ok") is not True:
                raise ownership.OwnershipError("file already claimed")
        except ownership.OwnershipError as exc:
            self._release_admission(step_id, ledger_name,
                                   launched=False, code="OWNERSHIP_CONFLICT")
            return self._finalize(step_id,
                                  {"status": "BLOCKED", "reason_code": "OWNERSHIP_CONFLICT",
                                   "detail": str(exc), "launch_started": False,
                                   "artifacts": []},
                                  budget_ledger=ledger_name, key=key, run_id=run_id,
                                  plan_step=plan_step, admission=admission)

        try:
            request = self._request(step, plan_step, run_id)
        except Exception as exc:
            ownership.release(self.project, step_id)
            return self._finalize(step_id,
                                  {"status": "BLOCKED", "reason_code": "REQUEST_BUILD_FAILED",
                                   "detail": type(exc).__name__, "launch_started": False,
                                   "artifacts": []},
                                  budget_ledger=ledger_name, key=key, run_id=run_id,
                                  plan_step=plan_step, admission=admission)
        result = None
        launch_attempted = False
        try:
            launch_attempted = True
            result = transport.execute(request)
            if not isinstance(result, dict):
                result = {"status": "UNCERTAIN", "reason_code": "TRANSPORT_BAD_RESULT",
                          "detail": "transport returned %r" % type(result).__name__,
                          "launch_started": True, "artifacts": []}
        except Exception as exc:  # noqa: BLE001 - an unknown failure is UNCERTAIN
            result = {"status": "UNCERTAIN", "reason_code": "TRANSPORT_RAISED",
                      "detail": "%s: %s" % (type(exc).__name__, exc),
                      "launch_started": launch_attempted, "artifacts": []}
        finally:
            ownership.release(self.project, step_id)
        return self._finalize(step_id, result, budget_ledger=ledger_name, key=key,
                              run_id=run_id, plan_step=plan_step,
                              admission=admission)

    def _preflight(self, spec, step, plan_step) -> dict:
        cls = budget.billing_class(spec)
        role = str(step.get("role") or "implement")
        if cls == "billable":
            gate = budget.QuotaGate(self.project)
            decision = gate.preflight(client=spec["client"], role=role,
                                      model=step.get("model"),
                                      capabilities=routing.required_capabilities(role))
            if not decision.get("allowed"):
                return {"ok": False, "code": decision.get("code") or "CLIENT_UNAUTHORIZED",
                        "detail": decision.get("reason") or ""}
            return {"ok": True, "authorization": decision}
        if cls == "fixture":
            if spec.get("fixture") is not True or self.workflow.get("fixture") is not True:
                return {"ok": False, "code": "FIXTURE_NOT_DECLARED",
                        "detail": "fixture transport requires fixture=true on client and workflow"}
            return {"ok": True, "authorization": {"code": "FIXTURE_LOCAL_ONLY",
                                                  "allowed": True}}
        if cls == "virtual":
            if str(self.workflow.get("execution") or "lab") == "production":
                return {"ok": False, "code": "VIRTUAL_IN_PRODUCTION",
                        "detail": "virtual worker is lab-only"}
            return {"ok": True, "authorization": {"code": "VIRTUAL_LAB_ONLY",
                                                  "allowed": True}}
        from personal import authority  # noqa: WPS433
        decision = authority.evaluate(project=self.project, client=spec["client"],
                                      entrypoint="controller", role=role,
                                      model=None, explicit_local=True,
                                      required_capabilities=routing.required_capabilities(role))
        if not decision.get("allowed"):
            return {"ok": False, "code": decision.get("code") or "CLIENT_UNAUTHORIZED",
                    "detail": decision.get("reason") or ""}
        return {"ok": True, "authorization": decision}

    def _admit(self, spec, step_id, step, plan_step, ledger_name) -> dict:
        if ledger_name == budget.QUOTA:
            gate = budget.QuotaGate(self.project)
            return gate.reserve(step_id=step_id, client=spec["client"],
                                role=str(step.get("role") or "execute"),
                                model=step.get("model"),
                                capabilities=routing.required_capabilities(
                                    step.get("role") or "execute"))
        if ledger_name == budget.CONTROLLER:
            return budget.ControllerBudget(self.project).try_reserve(
                step_id, client_spec=spec, counts_as_launch=True,
                reason="plan step %s" % plan_step.get("step_id"))
        return {"ok": True, "ledger": budget.NONE, "code": "ZERO_RESERVATION"}

    def _release_admission(self, step_id, ledger_name, *, launched, code):
        if ledger_name == budget.QUOTA:
            budget.QuotaGate(self.project).abort_prelaunch(step_id, code)
        elif ledger_name == budget.CONTROLLER:
            budget.ControllerBudget(self.project).settle(
                step_id, launched=launched, final_status="BLOCKED", reason_code=code)

    def _request(self, step, plan_step, run_id) -> dict:
        owns = list(plan_step.get("owns") or [])
        handoff = context.minimal_context(self.project, step, plan_step)
        session = context.session_decision(self.project, str(step.get("agent") or ""))
        actions = [dict(a) for a in plan_step.get("actions") or []]
        if step.get("role") == "review":
            targets = self._review_targets(self.plan)
            for action in actions:
                if str(action.get("op")) == "review_evidence" and not action.get("targets"):
                    action["targets"] = targets
        state.write_json_atomic(
            state.l04_dir(self.project) / "context" / ("%s.request.json" % step["step_id"]),
            {"run_id": run_id, "step_id": step["step_id"],
             "handoff": handoff, "session": session,
             "actions": actions, "command": plan_step.get("command"),
             "checks": plan_step.get("checks"),
             "requested_at": state.now()})
        command = [str(part) for part in (plan_step.get("command") or [])]
        if command and command[0] in ("@PYTHON@", "python"):
            # Never bake a developer interpreter path into a workflow: the
            # executing interpreter is the one running this Controller.
            command[0] = sys.executable
        return {
            "schema": "l04.step.request/1",
            "run_id": run_id,
            "step_id": step["step_id"],
            "role": step.get("role"),
            "client": step.get("agent"),
            "model": step.get("model"),
            "project": str(self.project),
            "goal": str(core.load_state(self.project).get("goal") or "")[:240],
            "cwd": str(self.project),
            "timeout": plan_step.get("timeout") or 120,
            "command": command,
            "checks": list(plan_step.get("checks") or []),
            "actions": actions,
            "expected_artifacts": list(plan_step.get("expected_artifacts") or []),
            "owns": owns,
            "handoff": handoff,
            "context": {"chars": handoff.get("chars"),
                        "session_choice": session.get("choice"),
                        "session_reason": session.get("reason_code"),
                        "history_duplicated": False},
            "simulated": budget.billing_class(self.specs.get(str(step.get("agent")), {})) in
                         ("virtual", "fixture"),
        }

    # --------------------------------------------------------------- finalize
    def _finalize(self, step_id, result, **kwargs) -> str:
        # One state transaction per step finish: step status, review verdict,
        # ledger settle and the production state writer cannot interleave with
        # another step's booking.
        with state.state_lock(self.project):
            return self._finalize_inner(step_id, result, **kwargs)

    def _finalize_inner(self, step_id, result, *, ledger_owner=True,
                        budget_ledger=budget.NONE, key=None, run_id="",
                        plan_step=None, admission=None) -> str:
        doc = core.load_state(self.project)
        step = state.find_step(doc, step_id)
        if step is None:
            return "FAILED"
        raw_status = str(result.get("status") or "FAILED").upper()
        launched = bool(result.get("launch_started") or result.get("launch_fact")
                        or result.get("launch_evidence"))
        review_result = None

        if str(step.get("role")) == "review" and raw_status in ("RESULT_READY", "REJECTED", "COMPLETED"):
            evidence = self.project / "results" / "review.json"
            try:
                review_result = review_identity.verify_and_apply(
                    self.project, step_id, evidence, self.plan)
                if review_result["decision"] == "REJECTED":
                    raw_status = "REJECTED"
            except review_identity.ReviewIdentityError as exc:
                raw_status = "FAILED"
                result = dict(result, reason_code=exc.code, detail=exc.detail,
                              status="FAILED")
                doc = core.load_state(self.project)
                doc.setdefault("review", {})["status"] = "REVIEW_INVALID"
                doc["review"]["independent_conclusion"] = ""
                core.save_state(self.project, doc)
                core.append_event(self.project, {"kind": "REVIEW_IDENTITY_REJECTED",
                                                 "step_id": step_id,
                                                 "code": exc.code,
                                                 "detail": exc.detail})

        settled = {"outcome": "none"}
        if budget_ledger == budget.QUOTA:
            reason = str(result.get("reason_code") or "")
            if not launched and raw_status in ("BLOCKED", "FAILED", "CANCELLED"):
                # An explicit pre-launch failure is the only case where H02
                # allows a release; anything else stays reserved for a human.
                reason = "PRELAUNCH_" + (reason or "BLOCKED")
            settled = budget.QuotaGate(self.project).settle(
                step_id, result_status=("COMPLETED"
                                        if raw_status in ("RESULT_READY", "COMPLETED")
                                        else raw_status),
                reason_code=reason,
                launched=launched,
                evidence=str(result.get("detail") or "no launch evidence"))
            result["quota_reservation_id"] = (
                state.find_step(core.load_state(self.project), step_id) or {}
            ).get("l04_quota_reservation_id")
        elif budget_ledger == budget.CONTROLLER:
            settled = budget.ControllerBudget(self.project).settle(
                step_id, launched=launched,
                final_status=("UNCERTAIN" if raw_status == "UNCERTAIN" else
                              ("COMPLETED" if raw_status in ("RESULT_READY", "COMPLETED")
                               else "FAILED")),
                reason_code=str(result.get("reason_code") or ""))

        if ledger_owner and key:
            ledger_status = ("RESULT_READY" if raw_status in ("RESULT_READY", "COMPLETED")
                             else raw_status if raw_status in ledger.TERMINAL + ledger.UNPLAYABLE
                             else "FAILED")
            ledger.finish(self.project, key, ledger_status,
                          reason_code=str(result.get("reason_code") or ""),
                          result_status=raw_status,
                          artifact_paths=[a.get("path") for a in result.get("artifacts") or []
                                          if a.get("path")],
                          run_id=run_id)

        # The production state writer is reused for status/artifacts only.
        # ``reserved=False`` is deliberate: ControllerBudget.settle above is the
        # single place that moves ``state.budget`` (settle-then-apply with
        # reserved=True counted the same launch twice).  A quota step must never
        # touch the orchestration counter either.
        core._apply_result(self.project, step, result, reserved=False)

        doc = core.load_state(self.project)
        final = state.find_step(doc, step_id) or {}
        context.register_session(
            self.project, client=str(final.get("agent") or "unknown"),
            session_id=run_id, step_id=step_id, status=str(final.get("status")),
            model=str(final.get("model") or "UNKNOWN"),
            artifacts=[{"path": a.get("path"), "sha256": a.get("sha256")}
                       for a in final.get("artifacts") or [] if a.get("path")])
        state.append_event(self.project, {
            "kind": "L04_STEP_FINISHED", "step_id": step_id,
            "status": final.get("status"), "reason_code": final.get("reason_code"),
            "ledger": budget_ledger, "ledger_key": key,
            "launched": launched, "settled": settled.get("outcome"),
            "review": (review_result or {}).get("decision"),
            "run_id": run_id})
        self._dispatch_quota_failover(step_id, final, result)
        return str(final.get("status") or "FAILED")

    def _dispatch_quota_failover(self, step_id, final, result):
        """Record, do not act: a denied client is reported for the next plan."""
        if str(final.get("reason_code") or "") == "QUOTA_DENIED":
            state.append_event(self.project, {
                "kind": "L04_ROUTE_EXCLUDED_BY_QUOTA", "step_id": step_id,
                "detail": "the cost ranking cannot override a quota denial"})

    # --------------------------------------------------------------- control
    def repair(self, step_id, *, reason="", agent=None, actions=None,
               command=None, checks=None) -> dict:
        self.load()
        if actions is not None or command is not None or checks is not None:
            planning.mutate_plan_step(self.project, self.plan, step_id,
                                      actions=actions, command=command, checks=checks)
        info = {}

        def mutate(doc):
            row = state.find_step(doc, step_id)
            if row is None:
                info["error"] = "unknown step %r" % step_id
                return
            if row.get("status") not in ("FAILED", "BLOCKED", "REJECTED"):
                info["error"] = "only FAILED/BLOCKED/REJECTED steps can be repaired"
                return
            row["status"] = "PENDING"
            row["reason_code"] = "MANUAL_REPAIR"
            row["error"] = str(reason or "")[:400]
            if agent:
                row["agent"] = str(agent).lower()
            info.update(attempt=row.get("attempt"), agent=row.get("agent"))

        state.mutate_state(self.project, mutate)
        if info.get("error"):
            raise OrchestrationError(info["error"])
        core.append_event(self.project, {"kind": "L04_STEP_REPAIRED", "step_id": step_id,
                                         "reason": reason, "agent": info.get("agent"),
                                         "plan_patched": actions is not None})
        return {"ok": True, "step_id": step_id, "status": "PENDING",
                "attempt": info.get("attempt"),
                "plan_patched": actions is not None}

    def rerun(self, step_id, *, reason="") -> dict:
        """Explicitly re-execute a COMPLETED step (stale upstream artifact)."""
        if not str(reason).strip():
            raise OrchestrationError("reason is required for an explicit rerun")
        info = {}

        def mutate(doc):
            row = state.find_step(doc, step_id)
            if row is None:
                info["error"] = "unknown step %r" % step_id
                return
            if row.get("status") != "COMPLETED":
                info["error"] = "only COMPLETED steps can be explicitly rerun"
                return
            row["status"] = "PENDING"
            row["reason_code"] = "EXPLICIT_RERUN"
            row["error"] = str(reason)[:400]
            info["attempt"] = row.get("attempt")

        state.mutate_state(self.project, mutate)
        if info.get("error"):
            raise OrchestrationError(info["error"])
        core.append_event(self.project, {"kind": "L04_STEP_RERUN", "step_id": step_id,
                                         "reason": reason})
        return {"ok": True, "step_id": step_id, "status": "PENDING",
                "attempt": info.get("attempt")}

    def reconcile(self, step_id, *, by, reason, launch_evidence=False) -> dict:
        with state.state_lock(self.project):
            return self._reconcile_inner(step_id, by=by, reason=reason,
                                         launch_evidence=launch_evidence)

    def _reconcile_inner(self, step_id, *, by, reason, launch_evidence=False) -> dict:
        """Split reconciliation: quota rows settle in quota, launches in budget."""
        doc = core.load_state(self.project)
        step = state.find_step(doc, step_id)
        if step is None:
            raise OrchestrationError("unknown step %r" % step_id)
        if step.get("status") != "UNCERTAIN":
            raise OrchestrationError("only UNCERTAIN steps can be reconciled")
        if not str(by).strip() or not str(reason).strip():
            raise OrchestrationError("by and reason are required")
        settlement = {"status": "NO_RESERVATION"}
        ledger_name = str(step.get("l04_ledger") or "")
        if ledger_name == budget.QUOTA:
            rid = step.get("l04_quota_reservation_id")
            if rid is not None:
                from personal import quota  # noqa: WPS433
                settlement = quota.reconcile(
                    {"reservation_id": rid, "model": step.get("model")},
                    project=self.project, launch_evidence=bool(launch_evidence))
            step["l04_quota_settled"] = True
            step["l04_quota_outcome"] = ("manual_committed" if launch_evidence
                                         else "manual_released")
        elif ledger_name == budget.CONTROLLER:
            if step.get("l04_budget_reserved"):
                book = doc.setdefault("budget", {"reserved": 0, "used": 0, "max": 8})
                book["reserved"] = max(0, int(book.get("reserved") or 0) - 1)
                if launch_evidence:
                    book["used"] = int(book.get("used") or 0) + 1
                settlement = {"status": "SETTLED", "launched": bool(launch_evidence)}
            step["l04_budget_reserved"] = False
        step["status"] = "PENDING"
        step["reason_code"] = "MANUALLY_RECONCILED"
        step["error"] = "%s: %s" % (by, reason)
        core.save_state(self.project, doc)
        core.append_event(self.project, {"kind": "L04_MANUAL_RECONCILE",
                                         "step_id": step_id, "by": by,
                                         "reason": reason,
                                         "launch_evidence": bool(launch_evidence),
                                         "settlement": settlement})
        return {"ok": True, "step_id": step_id, "settlement": settlement,
                "quota_touched": ledger_name == budget.QUOTA,
                "orchestration_budget_touched": ledger_name == budget.CONTROLLER}

    # ---------------------------------------------------------------- report
    def report(self, extra=None) -> dict:
        doc = core.load_state(self.project)
        counts = {}
        for step in doc.get("steps") or []:
            counts[step["status"]] = counts.get(step["status"], 0) + 1
        review = doc.get("review") or {}
        if counts.get("UNCERTAIN"):
            status = "UNCERTAIN"
        elif review.get("status") == "REJECTED":
            status = "REVIEW_REJECTED"
        elif review.get("status") == "REVIEW_INVALID":
            status = "REVIEW_INVALID"
        elif counts.get("COMPLETED") == len(doc.get("steps") or []):
            status = ("COMPLETED" if review.get("status") in
                      ("ACCEPTED", "REJECTED", "NOT_REQUIRED") else
                      "COMPLETED_REVIEW_REQUIRED")
        elif counts.get("BLOCKED") or counts.get("BLOCKED_BY_DEPENDENCY"):
            status = "BLOCKED"
        elif counts.get("FAILED") or counts.get("REJECTED"):
            status = "FAILED"
        else:
            status = "PARTIAL"
        info = (doc.get("config") or {}).get("l04_plan") or {}
        try:
            from personal import quota  # noqa: WPS433
            quota_view = quota.snapshot(self.project)
        except Exception as exc:  # noqa: BLE001
            quota_view = {"error": "%s: %s" % (type(exc).__name__, exc)}
        payload = {
            "schema": "l04.run-report/1",
            "status": status,
            "project": str(self.project),
            "plan": {"plan_id": info.get("plan_id"), "route": info.get("route"),
                     "mode": info.get("mode"), "model_calls": info.get("model_calls"),
                     "reused": (self.plan or {}).get("reused_from")},
            "step_counts": counts,
            "review": {"status": review.get("status"),
                       "independent_conclusion": review.get("independent_conclusion"),
                       "evidence": review.get("evidence")},
            "orchestration_budget": budget.ControllerBudget(self.project).view(),
            "quota": {
                "buckets": quota_view.get("buckets") if isinstance(quota_view, dict) else None,
                "reservations": len(quota_view.get("reservations") or [])
                if isinstance(quota_view, dict) else None,
            },
            "dispatch_ledger": {
                "records": len((ledger.snapshot(self.project).get("records") or {})),
                "states": _ledger_states(ledger.snapshot(self.project)),
                "cross_process": True,
            },
            "executor": self.run_stats,
            "measured_at": state.now(),
        }
        payload.update(extra or {})
        state.write_json_atomic(self.project / "results" / "l04_run_report.json", payload)
        return payload

    def delta(self, cursor=0, mode="delta") -> dict:
        return context.status_delta(self.project, cursor, mode=mode)


def _ledger_states(snapshot) -> dict:
    counts = {}
    for record in (snapshot.get("records") or {}).values():
        counts[record.get("status")] = counts.get(record.get("status"), 0) + 1
    return counts


def demo(project, workflow, *, replace=True, repair_reason=None, **kwargs) -> dict:
    """Small convenience used by the CLI and the scenario runner."""
    engine = Orchestrator(project, workflow, max_concurrency=kwargs.get("max_concurrency"))
    prepared = engine.prepare(replace=replace)
    result = engine.run()
    result["prepare"] = prepared
    return result
