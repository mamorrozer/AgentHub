"""The adaptive execution loop: diagnose -> bounded repair -> affected tests ->
regression, with dynamic node insertion, rollback and stop conditions.

Everything persisted goes through the reused plan state (steps, attempts,
launch budget, events).  This module decides *what* to do next; it never
invents a status and never marks a step successful without objective evidence.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from . import classify, paths, prompt as prompt_builder, state as state_mod
from .broker import LaunchBroker, reconcile_launch
from .executors import (LocalRunner, apply_scripted_operations, finish_agy,
                        parse_agy_stdout, spawn_agy, spawn_sleeper)
from .integrity import compare_snapshots, snapshot_test_suite
from .policy import RepairPolicy, BudgetView, evaluate
from .restore import RestorePoint, snapshot_hashes, diff_hashes

paths.bootstrap()
from plan_scheduler import BoundedDagExecutor  # noqa: E402
import plan_store  # noqa: E402


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _write_json(path: Path, payload) -> str:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str),
                          encoding="utf-8")
    return str(path)


def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return default


class AdaptiveOrchestrator:
    def __init__(self, project: Path, plan_id: str, *, policy: RepairPolicy | None = None,
                 repair_mode: str = "scripted", repair_script: dict | None = None,
                 model: str | None = None, python_exe: str | None = None,
                 state_root: Path | None = None, governor=None, label: str = "",
                 objective: str | None = None):
        self.project = Path(project).resolve()
        self.plan_id = plan_id
        self.policy = policy or RepairPolicy()
        self.repair_mode = repair_mode
        self.repair_script = repair_script or {}
        self.python = python_exe or paths.python_executable()
        self.state_root = Path(state_root).resolve() if state_root else (self.project / ".adaptive")
        self.evidence_dir = self.state_root / "evidence" / plan_id
        self.restore_dir = self.project / ".adaptive" / "restore"
        self.governor = governor
        self.label = label or self.project.name
        self.objective = objective or (
            "对本地项目执行自适应修复：解析失败、生成修复任务、运行受影响测试与回归，"
            "并在预算与次数上限内停止。")
        self.store = state_mod.PlanStateStore(
            self.state_root, plan_id,
            total_launches=self.policy.max_model_launches,
            objective=self.objective)
        self.model = model or self._default_model()
        self.baseline_tests: dict = _read_json(
            self.evidence_dir / "baseline_tests.json", {}) or {}
        self.rounds: list = []
        self.node_round: dict = {}
        self._started = None
        self._kill_after = float(self.repair_script.get("kill_after_seconds", 2.0))
        self._kill_rounds = {int(round_no) for round_no in
                             (self.repair_script.get("kill_rounds") or [1])}
        self._quality_failure = None

    # ------------------------------------------------------------- helpers
    def _default_model(self) -> str:
        try:
            from personal.routing import recommend_kind
            rec = recommend_kind("test_repair")
            if rec.get("model_availability") == "OBSERVED_AVAILABLE":
                return rec["model"]
        except Exception:
            pass
        return "gemini-4-hydrogen-medium"

    def _row_step(self, step_id: str) -> dict:
        row = self.store.step(step_id)
        if row is None:
            raise state_mod.StateError("unknown step %s" % step_id)
        contract = json.loads(row["contract_json"] or "{}")
        timeout = int(contract.get("budget_timeout_seconds") or
                      (self.policy.repair_timeout_seconds
                       if row["execution_mode"] == state_mod.CLI
                       else self.policy.test_timeout_seconds))
        contract.update({"step_id": row["step_id"], "seq": int(row["seq"]),
                         "execution_mode": row["execution_mode"],
                         "route_level": row["route_level"],
                         "task_type": row["task_type"],
                         "budget": {"max_launches": int(row["launches_cap"]),
                                    "timeout_seconds": timeout}})
        return contract

    def _node_spec(self, task_type: str, *, execution_mode: str, objective: str,
                   handler: str | None = None, dependencies=None,
                   max_launches: int = 0, timeout_seconds: int | None = None) -> dict:
        seq = self.store.next_seq()
        step_id = "STEP-%02d" % seq
        return {
            "step_id": step_id, "seq": seq, "plan_id": self.plan_id,
            "task_type": task_type, "execution_mode": execution_mode,
            "objective": objective, "handler": handler,
            "dependencies": list(dependencies or []),
            "max_launches": int(max_launches),
            "timeout_seconds": int(timeout_seconds or (
                self.policy.repair_timeout_seconds if execution_mode == state_mod.CLI
                else self.policy.test_timeout_seconds)),
        }

    # ------------------------------------------------------------- prepare
    def prepare(self) -> dict:
        build = state_mod.build_step(
            "STEP-01", 1, plan_id=self.plan_id, task_type=state_mod.TASK_BUILD,
            execution_mode=state_mod.LOCAL,
            objective="编译检查：src 与 tests 必须可编译", handler="compile_check",
            dependencies=[], timeout_seconds=self.policy.test_timeout_seconds)
        test = state_mod.build_step(
            "STEP-02", 2, plan_id=self.plan_id, task_type=state_mod.TASK_TEST,
            execution_mode=state_mod.LOCAL,
            objective="真实运行现有单元测试作为基线", handler="test_run",
            dependencies=["STEP-01"], timeout_seconds=self.policy.test_timeout_seconds)
        plan = self.store.register([build, test])
        self.baseline_tests = snapshot_test_suite(self.project)
        _write_json(self.evidence_dir / "baseline_tests.json", self.baseline_tests)
        _write_json(self.evidence_dir / "baseline_fingerprint.json",
                    {"release": paths.bootstrap()["release_root"],
                     "files": paths.baseline_fingerprint(),
                     "policy": self.policy.to_dict()})
        return plan

    # ----------------------------------------------------------------- run
    def run(self, *, lease_seconds: int = 180) -> dict:
        self._started = time.monotonic()
        if not self.store.steps():
            self.prepare()
        self._recover_orphans()
        self.store.acquire(lease_seconds)
        try:
            self.store.set_plan_status("RUNNING", {"label": self.label,
                                                   "mode": self.repair_mode})
            self._rehydrate()
            self._record_reconciliations()
            return self._loop()
        finally:
            try:
                self.store.release()
            except Exception:
                pass

    def _rehydrate(self) -> None:
        self.rounds = []
        self.node_round = {}
        for event in self.store.events():
            if event["event"] != "ADAPTIVE_ROUND_OPENED":
                continue
            detail = json.loads(event["detail"] or "{}")
            record = {
                "round": detail.get("round"), "signature": detail.get("signature"),
                "kind": detail.get("kind"), "source_step": detail.get("source_step"),
                "nodes": detail.get("nodes") or {},
                "restore_point": detail.get("restore_point"),
                "opened_at": event["ts"], "tasks": detail.get("tasks") or [],
                "signal": detail.get("signal") or {},
                "node_tasks": {},
            }
            for task in record["tasks"]:
                node = record["nodes"].get(task.get("kind"))
                if node:
                    record["node_tasks"][node] = task
            self.rounds.append(record)
            for node in record["nodes"].values():
                self.node_round[node] = record["round"]

    def _record_reconciliations(self) -> None:
        """Persist an operator's UNCERTAIN disposition into the plan event log."""
        folder = self.evidence_dir / "reconcile"
        if not folder.is_dir():
            return
        known = set()
        for event in self.store.events():
            if event["event"] != "ADAPTIVE_UNCERTAIN_DISPOSITION":
                continue
            known.add(json.loads(event["detail"] or "{}").get("step_id"))
        for path in sorted(folder.glob("*.json")):
            payload = _read_json(path, {}) or {}
            step_id = payload.get("step_id")
            if not step_id or step_id in known:
                continue
            try:
                self.store.event(step_id, "ADAPTIVE_UNCERTAIN_DISPOSITION", {
                    "mode": payload.get("mode"), "by": payload.get("by"),
                    "reason": payload.get("reason"),
                    "evidence": payload.get("evidence"),
                    "replay": False})
            except Exception:
                pass

    def _recover_orphans(self) -> None:
        """A RUNNING row left by a dead scheduler becomes UNCERTAIN, never replayed."""
        for row in self.store.steps():
            if row["status"] != "RUNNING":
                continue
            try:
                self.store.recover_orphan(
                    row["step_id"], by="adaptive-supervisor",
                    reason="scheduler process ended while this step was RUNNING; "
                           "no automatic replay")
            except Exception:
                pass

    # ------------------------------------------------------------ scheduler
    def _heartbeat(self) -> None:
        self.store.renew()

    def _run_nodes(self, nodes: list) -> dict:
        spec = SimpleNamespace(steps=nodes, plan_id=self.plan_id, version="1.0.0")
        executor = BoundedDagExecutor(
            spec,
            max_concurrency=self.policy.project_concurrency,
            l1_parallel=False,
            read_status=lambda sid: self.store.status(sid),
            run_step=self._execute_step,
            mark_blocked=lambda sid, blockers: self.store.block(sid, blockers),
            heartbeat=self._heartbeat,
        )
        executor.set_heartbeat_interval(30)
        return executor.run()

    def _baseline_nodes(self) -> list:
        return [self._row_step(sid) for sid in ("STEP-01", "STEP-02")]

    # --------------------------------------------------------- step dispatch
    def _execute_step(self, step: dict):
        step_id = step["step_id"]
        try:
            _row, attempt_id = self.store.claim(step_id)
        except Exception as exc:
            self._write_step_evidence(step_id, {
                "phase": "claim", "status": "FAILED",
                "error": "%s: %s" % (type(exc).__name__, exc)})
            return "FAILED"
        if step["execution_mode"] == state_mod.CLI:
            return self._execute_model(step, attempt_id)
        return self._execute_local(step, attempt_id)

    # ------------------------------------------------------------- local
    def _execute_local(self, step: dict, attempt_id: str):
        step_id = step["step_id"]
        handler = step.get("handler") or "test_run"
        timeout = int((step.get("budget") or {}).get("timeout_seconds")
                      or self.policy.test_timeout_seconds)
        runner = LocalRunner(self.project, python_exe=self.python, timeout_seconds=timeout)

        if handler in ("affected_test_run", "regression_run"):
            current = snapshot_test_suite(self.project)
            violations = compare_snapshots(self.baseline_tests, current)
            if violations:
                signal = classify.integrity_failure(violations)
                self._write_step_evidence(step_id, {
                    "phase": "integrity", "status": "FAILED",
                    "signal": signal.to_dict(), "violations": violations})
                return self._finish(step_id, attempt_id, "FAILED",
                                    error_code="TEST_INTEGRITY_VIOLATION",
                                    error_summary=signal.summary,
                                    verdict="INTEGRITY_FAILED",
                                    checks_json={"violations": violations},
                                    review_status="NOT_APPLICABLE")

        if handler == "compile_check":
            result = runner.compile_all()
            compile_only = True
        elif handler == "affected_test_run":
            result = runner.run_test_ids(self._verify_targets(step_id))
            compile_only = False
        else:
            result = runner.run_tests()
            compile_only = False

        if result.timed_out:
            self._write_step_evidence(step_id, {"phase": "run", "status": "UNCERTAIN",
                                                "handler": handler,
                                                "command": result.to_dict()})
            return self._finish(step_id, attempt_id, "UNCERTAIN",
                                error_code="TEST_RUN_TIMEOUT",
                                error_summary="local test run timed out",
                                verdict="UNCERTAIN", review_status="NOT_APPLICABLE")

        signal = classify.classify_test_run(result.returncode, result.stdout,
                                            result.stderr, compile_only=compile_only)
        self._write_step_evidence(step_id, {
            "phase": "run", "handler": handler,
            "status": "COMPLETED" if signal is None else "FAILED",
            "command": result.to_dict(),
            "signal": signal.to_dict() if signal else None})
        if signal is None:
            return self._finish(step_id, attempt_id, "COMPLETED", verdict="PASSED",
                                checks_json={"exit_code": result.returncode,
                                             "duration_seconds": result.duration_seconds},
                                review_status="NOT_APPLICABLE")
        return self._finish(step_id, attempt_id, "FAILED",
                            error_code=signal.kind, error_summary=signal.summary,
                            verdict="FAILED",
                            checks_json={"exit_code": result.returncode,
                                         "tests_ran": signal.tests_ran},
                            review_status="NOT_APPLICABLE")

    # ------------------------------------------------------------- model
    def _run_scripted(self, broker, step_id: str, attempt_id: str,
                      round_index: int | None, task: dict, brief: str):
        """Apply the declared fixture patch.  Returns (finished, parsed)."""
        broker.release("SCRIPTED_FIXTURE_NO_PROCESS", start_prevented=True)
        try:
            applied = apply_scripted_operations(
                self.project, self._script_ops(round_index, (task or {}).get("kind")))
        except Exception as exc:
            self._write_step_evidence(step_id, {"phase": "scripted", "status": "FAILED",
                                                "error": str(exc), "prompt": brief})
            return self._finish(step_id, attempt_id, "FAILED",
                                error_code="SCRIPTED_PATCH_FAILED",
                                error_summary=str(exc), verdict="FAILED",
                                review_status="NOT_APPLICABLE"), None
        return None, {"status": "SCRIPTED", "applied": applied}

    def _execute_model(self, step: dict, attempt_id: str):
        step_id = step["step_id"]
        run_id = "RUN-" + uuid.uuid4().hex
        broker = LaunchBroker(self.store, step_id, attempt_id, run_id)
        try:
            broker.reserve()
        except plan_store.PlanBudgetExhausted as exc:
            self._write_step_evidence(step_id, {"phase": "budget", "status": "FAILED",
                                                "error": str(exc)})
            return self._finish(step_id, attempt_id, "FAILED",
                                error_code="BUDGET_EXHAUSTED", error_summary=str(exc),
                                verdict="BLOCKED", review_status="NOT_APPLICABLE")
        except Exception as exc:
            self._write_step_evidence(step_id, {"phase": "reserve", "status": "FAILED",
                                                "error": "%s: %s" % (type(exc).__name__, exc)})
            return self._finish(step_id, attempt_id, "FAILED",
                                error_code="LAUNCH_RESERVATION_FAILED",
                                error_summary=str(exc), verdict="FAILED",
                                review_status="NOT_APPLICABLE")

        round_index = self.node_round.get(step_id)
        task = self._task_of(step_id)
        failure = self._round_signal(round_index) or {}
        brief = prompt_builder.build_prompt(task or {}, project=self.project,
                                            failure=failure)
        result = None
        parsed: dict = {}
        denied: list = []
        exit_code = None
        node_before = snapshot_hashes(self.project)

        if self.repair_mode == "scripted" or (
                self.repair_mode == "crash" and (round_index or 1) not in self._kill_rounds):
            finished, parsed = self._run_scripted(
                broker, step_id, attempt_id, round_index, task, brief)
            if finished is not None:
                return finished
            exit_code = 0
        elif self.repair_mode == "agy":
            slot = (self.governor.model_slot(self.label) if self.governor
                    else contextlib.nullcontext())
            with slot:
                broker.intent()
                log_path = self.evidence_dir / "logs" / ("%s.agy.log" % step_id)
                log_path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    handle, argv = spawn_agy(brief, project=self.project, model=self.model,
                                             timeout_seconds=self.policy.repair_timeout_seconds)
                except Exception as exc:
                    broker.release("SPAWN_FAILED", start_prevented=True)
                    self._write_step_evidence(step_id, {
                        "phase": "spawn", "status": "FAILED",
                        "error": "%s: %s" % (type(exc).__name__, exc)})
                    return self._finish(step_id, attempt_id, "FAILED",
                                        error_code="SPAWN_FAILED", error_summary=str(exc),
                                        verdict="FAILED", review_status="NOT_APPLICABLE")
                broker.confirm(handle.pid, source="subprocess_spawn_pid",
                               proof={"argv": argv, "model": self.model})
                result = finish_agy(handle, argv,
                                    timeout_seconds=self.policy.repair_timeout_seconds)
            log_path.write_text((result.stdout or "") + "\n--- stderr ---\n" +
                                (result.stderr or ""), encoding="utf-8")
            parsed = parse_agy_stdout(result.stdout)
            denied = parsed.get("denied_actions") or []
            exit_code = result.returncode
        elif self.repair_mode == "crash":
            broker.intent()
            handle, argv = spawn_sleeper(project=self.project, seconds=30,
                                         python_exe=self.python)
            broker.confirm(handle.pid, source="subprocess_spawn_pid",
                           proof={"argv": argv, "mode": "crash_fixture"})
            time.sleep(self._kill_after)
            handle.kill()
            try:
                handle.communicate(timeout=5)
            except Exception:
                pass
            self._write_step_evidence(step_id, {
                "phase": "process", "status": "UNCERTAIN", "pid": handle.pid,
                "argv": argv, "killed": True, "prompt": brief,
                "note": "process started, terminal state unknown; reservation kept"})
            return self._finish(step_id, attempt_id, "UNCERTAIN",
                                error_code="PROCESS_OUTCOME_UNKNOWN",
                                error_summary="repair process was killed before a terminal outcome",
                                verdict="UNCERTAIN", review_status="NOT_APPLICABLE")
        else:
            broker.release("UNKNOWN_REPAIR_MODE", start_prevented=True)
            return self._finish(step_id, attempt_id, "FAILED",
                                error_code="UNKNOWN_REPAIR_MODE",
                                error_summary=self.repair_mode, verdict="FAILED",
                                review_status="NOT_APPLICABLE")

        diff = diff_hashes(node_before, snapshot_hashes(self.project))
        signal = classify.classify_model_run(
            exit_code=exit_code, stdout=(result.stdout if result else ""),
            stderr=(result.stderr if result else ""),
            timed_out=bool(result and result.timed_out),
            killed=bool(result and result.killed),
            diff_files=[c["path"] for c in diff], denied_actions=denied,
            status=parsed.get("status"))
        self._write_step_evidence(step_id, {
            "phase": "model", "mode": self.repair_mode,
            "status": ("COMPLETED" if signal is None else signal.certainty),
            "executor_model": self.model if self.repair_mode == "agy" else "SCRIPTED_FIXTURE",
            "command": result.to_dict() if result else None,
            "model_result": parsed, "diff": diff, "prompt": brief,
            "task": task, "signal": signal.to_dict() if signal else None})

        if signal is not None:
            status = "UNCERTAIN" if signal.certainty == classify.CERTAINTY_UNCERTAIN else "FAILED"
            return self._finish(step_id, attempt_id, status,
                                error_code=signal.kind, error_summary=signal.summary,
                                verdict=signal.certainty,
                                checks_json={"diff_files": [c["path"] for c in diff]},
                                review_status="NOT_APPLICABLE")
        return self._finish(step_id, attempt_id, "COMPLETED", verdict="SOURCE_CHANGED",
                            checks_json={"diff_files": [c["path"] for c in diff],
                                         "executor": self.model if self.repair_mode == "agy"
                                         else "SCRIPTED_FIXTURE"},
                            review_status="NOT_APPLICABLE")

    # ------------------------------------------------------------ finish
    def _finish(self, step_id: str, attempt_id: str, status: str, **fields):
        try:
            with self.store.bind(attempt_id):
                self.store.finish(step_id, attempt_id, status, **fields)
        except Exception as exc:
            self._write_step_evidence(step_id, {"phase": "finish", "status": status,
                                                "error": "%s: %s" % (type(exc).__name__, exc)})
            return "FAILED"
        return status

    # ------------------------------------------------------------- evidence
    def _write_step_evidence(self, step_id: str, payload: dict) -> None:
        payload = dict(payload)
        payload.setdefault("at", _now())
        payload["step_id"] = step_id
        payload["plan_id"] = self.plan_id
        _write_json(self.evidence_dir / "steps" / ("%s.json" % step_id), payload)

    def _step_evidence(self, step_id: str) -> dict:
        return _read_json(self.evidence_dir / "steps" / ("%s.json" % step_id), {}) or {}

    def _signal_of(self, step_id: str):
        raw = (self._step_evidence(step_id) or {}).get("signal")
        return classify.FailureSignal.from_dict(raw) if raw else None

    # --------------------------------------------------------------- rounds
    def _script_ops(self, round_index: int | None, task_kind: str = "FIX_CODE") -> list:
        entries = self.repair_script.get("rounds") or []
        if not entries:
            return []
        index = max(0, int(round_index or 1) - 1)
        if self.repair_script.get("repeat_last"):
            index = min(index, len(entries) - 1)
        entry = entries[index] if index < len(entries) else {}
        if task_kind == "ADD_REGRESSION_TEST":
            return entry.get("operations_new_test") or []
        return entry.get("operations") or []

    def _task_of(self, step_id: str) -> dict:
        for record in self.rounds:
            for node, task in (record.get("node_tasks") or {}).items():
                if node == step_id:
                    return task
        return {}

    def _round_signal(self, round_index: int | None) -> dict | None:
        record = next((r for r in self.rounds if r["round"] == round_index), None)
        return (record or {}).get("signal")

    def _round_changes(self, round_index: int | None) -> list:
        record = next((r for r in self.rounds if r["round"] == round_index), None)
        if not record or not record.get("restore_point"):
            return []
        point = RestorePoint(self.project, self.restore_dir,
                             Path(record["restore_point"]).name)
        if not point.files_dir.exists():
            return []
        return point.changes()

    def _verify_targets(self, step_id: str) -> list:
        round_index = self.node_round.get(step_id)
        signal = self._round_signal(round_index) or {}
        targets = list(signal.get("failing_tests") or [])
        before = (self.baseline_tests.get("files") or {})
        current = snapshot_test_suite(self.project)
        for rel in (current.get("files") or {}):
            if rel not in before:
                targets.append(rel.replace("/", ".")[:-3])
        return targets

    def _reconciled_steps(self) -> set:
        folder = self.evidence_dir / "reconcile"
        return {p.stem for p in folder.glob("*.json")} if folder.is_dir() else set()

    # ------------------------------------------------------------- loop
    def _latest_signal(self):
        handled_sources = {r.get("source_step") for r in self.rounds}
        reconciled = self._reconciled_steps()
        rows = [r for r in self.store.steps()
                if r["status"] in ("FAILED", "UNCERTAIN")
                and r["step_id"] not in handled_sources
                and r["step_id"] not in reconciled]
        for row in sorted(rows, key=lambda r: -int(r["seq"])):
            signal = self._signal_of(row["step_id"])
            if signal is not None:
                return signal, row["step_id"]
            if row["status"] == "FAILED" and row["task_type"] in (
                    state_mod.TASK_REPAIR, state_mod.TASK_NEWTEST):
                continue  # a failed attempt with no parsed signal is not a source
            return classify.FailureSignal(
                kind=row["error_code"] or classify.KIND_CLIENT,
                certainty=(classify.CERTAINTY_UNCERTAIN if row["status"] == "UNCERTAIN"
                           else classify.CERTAINTY_UNKNOWN),
                summary=row["error_summary"] or "no parsed signal",
                exit_code=None, source="PLAN_STATE"), row["step_id"]
        return None, None

    def _last_round_unresolved(self):
        if not self.rounds:
            return None
        last = self.rounds[-1]
        accepted = any(
            e["event"] == "ADAPTIVE_ROUND_ACCEPTED"
            and json.loads(e["detail"] or "{}").get("round") == last["round"]
            for e in self.store.events())
        if accepted:
            return None
        signal = last.get("signal") or {}
        return classify.FailureSignal.from_dict(signal) if signal else None

    def _loop(self) -> dict:
        if not (self.evidence_dir / "steps" / "STEP-02.json").exists():
            self._run_nodes(self._baseline_nodes())

        while True:
            signal, source_step = self._latest_signal()
            if signal is None:
                fallback = self._last_round_unresolved()
                if fallback is None:
                    return self._finalize("COMPLETED", "SUCCESS", {})
                signal, source_step = fallback, "R%02d-SIGNAL" % len(self.rounds)

            if signal.certainty == classify.CERTAINTY_UNCERTAIN:
                return self._finalize(
                    "PAUSED_RECONCILE", "UNCERTAIN_REQUIRES_RECONCILE",
                    {"step_id": source_step,
                     "note": "process outcome unknown; automatic replay forbidden",
                     "evidence": "steps/%s.json" % source_step,
                     "required_action": "operator reconciles the launch, then resume"})
            if signal.certainty == classify.CERTAINTY_UNKNOWN:
                return self._finalize(
                    "PAUSED_RECONCILE", "UNKNOWN_REQUIRES_RECONCILE",
                    {"step_id": source_step,
                     "note": "no usable launch outcome; automatic replay forbidden",
                     "required_action": "operator confirms whether anything started"})
            if signal.kind == classify.KIND_INTEGRITY:
                return self._finalize("STOPPED_INTEGRITY", "TEST_INTEGRITY_VIOLATION",
                                      {"signal": signal.to_dict()})
            if self._quality_failure:
                return self._finalize("STOPPED_TEST_QUALITY", "NEW_TEST_NOT_RED_ON_BASELINE",
                                      self._quality_failure)

            budget = self._budget_view(signal)
            decision = evaluate(self.policy, budget)
            if decision.stop:
                detail = dict(decision.detail)
                if decision.reason == "PAUSED_REPEATED_FAILURE":
                    detail["root_cause"] = classify.root_cause(
                        signal, [{"signature": r["signature"],
                                  "summary": (r.get("signal") or {}).get("summary", "")}
                                 for r in self.rounds])
                return self._finalize(decision.reason, decision.reason, detail)

            record = self._open_round(signal, source_step)
            self._run_nodes([self._row_step(sid) for sid in record["nodes"].values()])
            self._close_round(record)

    def _budget_view(self, signal) -> BudgetView:
        budget = self.store.budget()
        repeats = sum(1 for r in self.rounds if r["signature"] == signal.signature)
        return BudgetView(
            launches_used=int(budget["used"]), launches_reserved=int(budget["reserved"]),
            launches_total=int(budget["total_launches"]), repairs_used=len(self.rounds),
            wall_seconds=time.monotonic() - self._started,
            signature_repeats=repeats)

    # --------------------------------------------------------- round open
    def _open_round(self, signal, source_step: str) -> dict:
        round_index = len(self.rounds) + 1
        label = "RND-%02d" % round_index
        point = RestorePoint.create(self.project, self.restore_dir, label)
        tasks = classify.to_repair_tasks(
            signal, allow_add_regression_tests=self.policy.allow_add_regression_tests,
            max_new_tests=self.policy.max_new_tests)

        nodes = {}
        node_tasks = {}
        repair_ids = []
        for task in tasks:
            spec = self._node_spec(
                state_mod.TASK_REPAIR if task["kind"] == "FIX_CODE" else state_mod.TASK_NEWTEST,
                execution_mode=state_mod.CLI, objective=task["brief"][:200],
                handler=None, dependencies=[], max_launches=1)
            step = state_mod.build_step(**spec)
            self.store.register_node(step)
            nodes[task["kind"]] = spec["step_id"]
            node_tasks[spec["step_id"]] = task
            repair_ids.append(spec["step_id"])

        verify_spec = self._node_spec(
            state_mod.TASK_VERIFY, execution_mode=state_mod.LOCAL,
            objective="运行受影响测试（含本轮新增回归）", handler="affected_test_run",
            dependencies=repair_ids, max_launches=0)
        self.store.register_node(state_mod.build_step(**verify_spec))
        nodes["VERIFY"] = verify_spec["step_id"]

        if self.policy.require_regression:
            regression_spec = self._node_spec(
                state_mod.TASK_REGRESSION, execution_mode=state_mod.LOCAL,
                objective="全量回归：全部测试通过且测试集未被削弱",
                handler="regression_run", dependencies=[verify_spec["step_id"]],
                max_launches=0)
            self.store.register_node(state_mod.build_step(**regression_spec))
            nodes["REGRESSION"] = regression_spec["step_id"]

        record = {
            "round": round_index, "signature": signal.signature, "kind": signal.kind,
            "signal": signal.to_dict(), "source_step": source_step,
            "nodes": nodes, "node_tasks": node_tasks,
            "restore_point": str(point.root / point.label),
            "tasks": tasks, "opened_at": _now(),
        }
        for node in nodes.values():
            self.node_round[node] = round_index
        self.rounds.append(record)
        _write_json(self.evidence_dir / "rounds" / label / "failure.json", {
            "round": round_index, "source_step": source_step,
            "signal": signal.to_dict(), "restore_point": record["restore_point"],
            "tasks": tasks, "nodes": nodes})
        self.store.event(None, "ADAPTIVE_ROUND_OPENED", {
            "round": round_index, "signature": signal.signature, "kind": signal.kind,
            "source_step": source_step, "nodes": nodes, "tasks": tasks,
            "signal": signal.to_dict(), "restore_point": record["restore_point"]})
        return record

    def _close_round(self, record: dict) -> None:
        round_index = record["round"]
        nodes = record["nodes"]
        statuses = {node: self.store.status(node) for node in nodes.values()}
        regression = statuses.get(nodes.get("REGRESSION"))
        verify = statuses.get(nodes.get("VERIFY"))
        ok = (regression == "COMPLETED") if "REGRESSION" in nodes else (verify == "COMPLETED")

        red_check = {"skipped": True}
        if ok and self.policy.require_new_test_red_on_baseline:
            red_check = self._check_new_tests_red_on_baseline(record)
            if red_check.get("red") is False:
                self._quality_failure = {
                    "round": round_index, "check": red_check,
                    "note": "the added regression test also passes on the unfixed baseline, "
                            "so it does not pin the defect"}
                ok = False

        changes = self._round_changes(round_index)
        folder = self.evidence_dir / "rounds" / ("RND-%02d" % round_index)
        folder.mkdir(parents=True, exist_ok=True)
        point = RestorePoint(self.project, self.restore_dir,
                             Path(record["restore_point"]).name)
        (folder / "diff.patch").write_text(point.diff_text(), encoding="utf-8")
        _write_json(folder / "result.json", {
            "round": round_index, "statuses": statuses, "ok": ok, "changes": changes,
            "new_test_red_on_baseline": red_check})

        if not ok:
            restored = point.restore()
            self.store.event(None, "ADAPTIVE_ROLLBACK", {
                "round": round_index, "restore_point": record["restore_point"],
                "verified": restored["verified"],
                "restored_files": restored["restored_files"],
                "deleted_added_files": restored["deleted_added_files"],
                "changes_captured": changes,
                "diff": "rounds/RND-%02d/diff.patch" % round_index})
        else:
            self.store.event(None, "ADAPTIVE_ROUND_ACCEPTED", {
                "round": round_index, "changes": changes,
                "new_test_red_on_baseline": red_check})

    def _check_new_tests_red_on_baseline(self, record: dict) -> dict:
        point = RestorePoint(self.project, self.restore_dir,
                             Path(record["restore_point"]).name)
        if not point.files_dir.exists():
            return {"skipped": True, "reason": "restore point missing"}
        before = self.baseline_tests.get("files") or {}
        after = snapshot_test_suite(self.project).get("files") or {}
        new_files = [rel for rel in after if rel not in before]
        if not new_files:
            return {"skipped": True, "reason": "no new test file added"}
        sandbox = self.evidence_dir / "rounds" / ("RND-%02d" % record["round"]) / "redcheck"
        if sandbox.exists():
            shutil.rmtree(sandbox)
        shutil.copytree(point.files_dir, sandbox)
        for rel in new_files:
            target = sandbox / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.project / rel, target)
        runner = LocalRunner(sandbox, python_exe=self.python,
                             timeout_seconds=self.policy.test_timeout_seconds)
        modules = [rel.replace("/", ".")[:-3] for rel in new_files]
        result = runner.run(["-m", "unittest"] + modules)
        shutil.rmtree(sandbox, ignore_errors=True)
        return {"files": new_files, "returncode": result.returncode,
                "red": result.returncode not in (0, None), "command": result.argv}

    # ------------------------------------------------------------ finalize
    def _finalize(self, status: str, reason: str, detail: dict) -> dict:
        budget = self.store.budget()
        try:
            self.store.event(None, "ADAPTIVE_FINALIZED", {
                "status": status, "reason": reason, "rounds": len(self.rounds),
                "launches_used": int(budget["used"])})
            self.store.set_plan_status(status, {"reason": reason, "rounds": len(self.rounds)})
        except Exception:
            pass
        plan = self.store.plan()
        report = {
            "schema": "ah-adaptive-report/1",
            "plan_id": self.plan_id,
            "label": self.label,
            "project": str(self.project),
            "policy": self.policy.to_dict(),
            "repair_mode": self.repair_mode,
            "model": self.model if self.repair_mode == "agy" else "SCRIPTED_FIXTURE",
            "final_status": status,
            "stop_reason": reason,
            "detail": detail,
            "rounds": [{"round": r["round"], "kind": r["kind"],
                        "signature": r["signature"], "source_step": r["source_step"],
                        "nodes": r["nodes"], "restore_point": r["restore_point"],
                        "tasks": [t["kind"] for t in r["tasks"]]} for r in self.rounds],
            "steps": [{"step_id": row["step_id"], "status": row["status"],
                       "seq": row["seq"], "task_type": row["task_type"],
                       "attempt_count": row["attempt_count"],
                       "launches_used": row["launches_used"],
                       "error_code": row["error_code"]} for row in self.store.steps()],
            "budget": budget,
            "budget_invariants": self.store.budget_invariants(),
            "plan_status": plan["status"] if plan else None,
            "evidence_dir": str(self.evidence_dir),
            "finished_at": _now(),
        }
        _write_json(self.evidence_dir / "report.json", report)
        _write_json(self.evidence_dir / "status.json", {
            "plan_id": self.plan_id, "final_status": status, "stop_reason": reason,
            "rounds": len(self.rounds), "budget": budget, "finished_at": report["finished_at"]})
        return report


def resume(project: Path, plan_id: str, *, disposition: dict,
           policy: RepairPolicy | None = None, repair_mode: str = "scripted",
           repair_script: dict | None = None, model: str | None = None,
           python_exe: str | None = None, state_root: Path | None = None,
           by: str = "operator", reason: str = "reconcile uncertain launch",
           evidence: str | None = None) -> dict:
    """Settle an UNCERTAIN launch (no replay), then continue with a NEW round."""
    project = Path(project).resolve()
    root = Path(state_root).resolve() if state_root else (project / ".adaptive")
    orchestration = AdaptiveOrchestrator(
        project, plan_id, policy=policy, repair_mode=repair_mode,
        repair_script=repair_script, model=model, python_exe=python_exe,
        state_root=root)
    step_id = disposition["step_id"]
    row = orchestration.store.step(step_id)
    if row is None:
        raise state_mod.StateError("unknown step %s" % step_id)
    if int(row["launches_reserved"]) > 0:
        result = reconcile_launch(
            orchestration.store.db_path, plan_id, step_id,
            attempt_id=disposition["attempt_id"], run_id=disposition["run_id"],
            started=bool(disposition["started"]), by=by, reason=reason,
            evidence=evidence or disposition.get("evidence") or "operator attestation",
            pid=disposition.get("pid"))
        mode = "BUDGET_SETTLED_BY_OPERATOR"
    else:
        # The launch was already confirmed at spawn time: the spend is
        # committed, only the business outcome was unknown.  Nothing is
        # replayed and nothing is refunded; the disposition is recorded as
        # operator attestation against the same attempt.
        result = orchestration.store.budget()
        mode = "LAUNCH_ALREADY_CONFIRMED_BUSINESS_UNCERTAIN"
    _write_json(orchestration.evidence_dir / "reconcile" / ("%s.json" % step_id), {
        "step_id": step_id, "mode": mode, "disposition": disposition, "by": by,
        "reason": reason, "evidence": evidence, "budget": result, "at": _now()})
    report = orchestration.run()
    report["reconcile"] = {"step_id": step_id, "mode": mode,
                           "disposition": disposition, "budget_after": result}
    _write_json(orchestration.evidence_dir / "report.json", report)
    return report


