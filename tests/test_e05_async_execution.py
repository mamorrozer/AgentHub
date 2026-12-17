# -*- coding: utf-8 -*-
"""R17-E05: durable asynchronous multi-agent execution, real processes."""
from __future__ import annotations

import json
import os
import subprocess
import time
import unittest
from contextlib import closing
from pathlib import Path

from tests.e05_harness import E05Case, ROOT, task_rows


class AsyncExecutionTests(unittest.TestCase, E05Case):
    setUp = E05Case.setup

    def test_submit_idempotent_cross_session_collect_verify(self):
        service = self.service()
        job = self.job([self.unit("u1")], "idem-1")
        first = service.submit(job)
        self.assertEqual(first["state"], "QUEUED")
        second = service.submit(job)
        self.assertEqual(second["job_id"], first["job_id"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["task_state"], "APPROVED")
        retry = dict(job)
        retry["expires_at"] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 7200))
        third = service.submit(retry)
        self.assertEqual(third["job_id"], first["job_id"])
        self.assertTrue(third["duplicate"])

        result = self.supervisor()
        self.assertEqual(result.returncode, 0, result.stderr)
        view = self.wait(first["job_id"], {"COMPLETED"})
        self.assertEqual(view["plan_state"], "COMPLETED")
        self.assertEqual([u["state"] for u in view["units"]], ["COMPLETED"])
        self.assertTrue(view["terminal_evidence"]["all_trees_empty"])

        fresh = self.service(session="session-2", caller="leader-2")
        same = fresh.status(first["job_id"])
        self.assertEqual(same["state"], "COMPLETED")
        collected = fresh.collect(first["job_id"])
        self.assertEqual(collected["verification"], "REHASHED")
        self.assertEqual(len(collected["artifacts"]), 1)
        self.assertTrue(fresh.verify(first["job_id"])["verified"])
        self.assertEqual(task_rows(self.root)[0]["state"], "SUCCEEDED")
        repeat = service.submit(job)
        self.assertTrue(repeat["duplicate"])
        self.assertEqual(repeat["state"], "COMPLETED")

    def test_two_producers_feed_only_verified_bytes_to_consumer(self):
        service = self.service()
        units = [self.unit("alpha", artifacts=("one.json",)),
                 self.unit("beta", artifacts=("two.json",)),
                 self.unit("consumer", inputs=(), artifacts=("joined.json",),
                           depends_on=["alpha", "beta"])]
        key = service.submit(self.job(units, "join-units"))["job_id"]
        result = self.supervisor()
        self.assertEqual(result.returncode, 0, result.stderr)
        artifacts = {a["name"]: a for a in service.collect(key)["artifacts"]}
        joined = json.loads(Path(artifacts["consumer/joined.json"]["path"]).read_bytes())
        self.assertEqual({v["name"]: v["sha256"] for v in joined["dependencies"]},
                         {k: artifacts[k]["sha256"] for k in ("alpha/one.json", "beta/two.json")})
        self.assertTrue(service.verify(key)["verified"])

    def test_terminal_bytes_must_match_both_ledgers(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        from n02 import protocol
        service = self.service()
        key = service.submit(self.job([self.unit()], "terminal-proof"))["job_id"]
        self.assertEqual(self.supervisor().returncode, 0)
        self.assertTrue(service.verify(key)["verified"])
        task = self.store.task(key)
        path = self.root / task["result_rel_path"]
        self.assertEqual(protocol.sha256_file(path), task["result_sha256"])
        path.write_bytes(b"{}")
        self.assertFalse(service.verify(key)["verified"])
        with self.assertRaises(AsyncJobError):
            service.collect(key)

    def test_terminal_publication_failure_held_across_restart(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        service = self.service()
        key = service.submit(self.job([self.unit()], "publish-gap"))["job_id"]
        argv = self.supervisor_argv()
        code = ("import runpy; from unittest.mock import patch; from n02 import store; "
                "patch.object(store.TaskStore, 'finish', side_effect=OSError('publication fault')).start(); "
                "runpy.run_module('engine.execution_supervisor', run_name='__main__')")
        failure = subprocess.run([argv[0], "-c", code, *argv[3:]], cwd=ROOT,
                                 capture_output=True, text=True, env=self.env(), timeout=45)
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("publication fault", failure.stderr)
        before = service.status(key)
        self.assertEqual(before["state"], "UNCERTAIN")
        self.assertFalse(service.verify(key)["verified"])
        self.assertEqual(self.supervisor().returncode, 0)
        service.reconcile(key)
        after = self.service(session="restart").status(key)
        self.assertEqual(after["task_state"], "UNCERTAIN")
        self.assertEqual(before["units"], after["units"])
        with self.assertRaises(AsyncJobError):
            service.rework(key, self.job([self.unit()], "no-rework"))

    def test_explicit_expiry_is_bound_but_does_not_change_content(self):
        service = self.service()
        job = self.job([self.unit("u1")], "explicit-expiry")
        job["expires_at"] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 7200))
        submitted = service.submit(job)
        sweep = self.supervisor()
        self.assertEqual(sweep.returncode, 0, sweep.stderr)
        self.wait(submitted["job_id"], {"COMPLETED"})

    def test_dependencies_run_in_order_and_skip_after_failure(self):
        service = self.service()
        queued = service.submit(self.job([
            self.unit("u1"),
            self.unit("u2", depends_on=["u1"]),
        ], "deps-1"))
        sweep = self.supervisor()
        self.assertEqual(sweep.returncode, 0, sweep.stderr)
        view = self.wait(queued["job_id"], {"COMPLETED"})
        self.assertEqual([u["state"] for u in view["units"]],
                         ["COMPLETED", "COMPLETED"])
        failed = service.submit(self.job([
            self.unit("f1", mode="fail"),
            self.unit("f2", depends_on=["f1"]),
        ], "deps-2"))
        sweep = self.supervisor()
        self.assertEqual(sweep.returncode, 0, sweep.stderr)
        view = self.wait(failed["job_id"], {"FAILED"})
        self.assertEqual([u["state"] for u in view["units"]],
                         ["FAILED", "SKIPPED"])
        self.assertEqual(view["units"][1]["reason_code"],
                         "DEPENDENCY_NOT_COMPLETED")

    def test_parallel_units_budget_competition(self):
        service = self.service()
        units = [self.unit("u1", artifacts=("one.txt",)),
                 self.unit("u2", artifacts=("two.txt",))]
        submitted = service.submit(self.job(units, "budget-1", max_launches=1))
        supervisor = self.supervisor()
        self.assertEqual(supervisor.returncode, 0, supervisor.stderr)
        view = self.wait(submitted["job_id"], {"BLOCKED"})
        states = {unit["unit_id"]: unit["state"] for unit in view["units"]}
        self.assertEqual(states, {"u1": "COMPLETED", "u2": "BLOCKED"})
        self.assertEqual(
            [unit["reason_code"] for unit in view["units"] if unit["unit_id"] == "u2"],
            ["PLAN_BUDGET_EXHAUSTED"])
        self.assertTrue(view["terminal_evidence"]["all_trees_empty"])
        self.assertEqual(view["artifacts"][0]["name"], "u1/one.txt")
        with self.assertRaises(Exception) as caught:
            service.collect(submitted["job_id"])
        self.assertEqual(caught.exception.code, "JOB_NOT_COMPLETE")

    def test_independent_units_run_concurrently(self):
        service = self.service()
        submitted = service.submit(self.job([
            self.unit("u1", mode="sleep", timeout=20),
            self.unit("u2", mode="sleep", timeout=20),
        ], "parallel-1"))
        started = time.monotonic()
        sweep = self.supervisor()
        elapsed = time.monotonic() - started
        self.assertEqual(sweep.returncode, 0, sweep.stderr)
        view = self.wait(submitted["job_id"], {"COMPLETED"}, seconds=30)
        self.assertEqual([u["state"] for u in view["units"]],
                         ["COMPLETED", "COMPLETED"])
        # Each synthetic sleep unit holds for five seconds; sequential execution
        # would need at least ten, while two independent units overlap.
        self.assertLess(elapsed, 9.5)

    def test_approval_changed_between_waves_prevents_second_start(self):
        service = self.service()
        job = self.job([self.unit("first", mode="sleep", artifacts=("a.txt",)),
                        self.unit("second", depends_on=["first"])], "live-gate")
        key = service.submit(job)["job_id"]
        proc = self.supervisor(serve=True)
        self.addCleanup(self.stop, proc)
        deadline = time.monotonic() + 30
        while service.status(key)["units"][0]["launch_phase"] != "CONFIRMED":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.05)
        (self.project / "files/input.txt").write_text("changed after approval")
        view = self.wait(key, {"BLOCKED"})
        self.assertEqual([u["state"] for u in view["units"]], ["COMPLETED", "BLOCKED"])
        self.assertIsNone(view["units"][1]["launch_id"])
        self.assertFalse(view["units"][1]["artifacts"])

    def test_model_only_cannot_be_submitted_as_synthetic_worker(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        with self.assertRaises(AsyncJobError) as caught:
            self.service().submit(self.job([self.unit(model="deepseek-flash")], "model-only"))
        self.assertEqual(caught.exception.code, "ASYNC_MODEL_INVALID")
        self.assertIsNone(self.store.find_by_idempotency("model-only"))

    def test_queued_cancel_has_no_process_evidence_claim(self):
        service = self.service()
        submitted = service.submit(self.job([self.unit("u1")], "cancel-queued"))
        cancelled = service.cancel(submitted["job_id"])
        self.assertEqual(cancelled["state"], "CANCELLED")
        self.assertTrue(cancelled["cancel_requested"])
        self.assertEqual(cancelled["terminal"]["replay"], "FORBIDDEN")
        self.assertEqual(cancelled["terminal_evidence"]["started_units"], 0)
        sweep = self.supervisor()
        self.assertEqual(sweep.returncode, 0, sweep.stderr)
        self.assertFalse(json.loads(sweep.stdout)["worked"])

    def test_running_cancel_is_intent_then_termination_evidence(self):
        service = self.service()
        submitted = service.submit(self.job(
            [self.unit("u1", mode="sleep", timeout=30)], "cancel-running"))
        # This test exercises cancellation, not the separate lease-expiry scenario.
        process = self.supervisor(serve=True, lease=15)
        self.addCleanup(self.stop, process)
        running = self.wait(submitted["job_id"], {"RUNNING"})
        self.assertEqual(running["state"], "RUNNING")
        intent = service.cancel(submitted["job_id"])
        self.assertEqual(intent["state"], "RUNNING")
        self.assertTrue(intent["cancel_requested"])
        final = self.wait(submitted["job_id"], {"CANCELLED"}, seconds=30)
        self.assertTrue(final["terminal_evidence"]["all_trees_empty"])
        self.assertEqual(final["terminal"]["status"], "CANCELLED")
        self.assertEqual(final["terminal"]["replay"], "FORBIDDEN")
        self.assertEqual(final["units"][0]["process_exited"], None)

    def test_timeout_is_terminal_and_never_replayed(self):
        service = self.service()
        submitted = service.submit(self.job(
            [self.unit("u1", mode="sleep", timeout=1)], "timeout-1"))
        first = self.supervisor()
        self.assertEqual(first.returncode, 0, first.stderr)
        view = self.wait(submitted["job_id"], {"TIMEOUT"}, seconds=30)
        self.assertEqual(view["terminal"]["status"], "TIMEOUT")
        before = self.service().verify(submitted["job_id"])
        self.assertFalse(before["verified"])
        second = self.supervisor()
        self.assertEqual(second.returncode, 0, second.stderr)
        again = service.status(submitted["job_id"])
        self.assertEqual(again["state"], "TIMEOUT")
        self.assertEqual(again["terminal"]["result_sha256"],
                         view["terminal"]["result_sha256"])
        self.assertEqual(again["units"][0]["attempt_id"],
                         view["units"][0]["attempt_id"])

    def test_job_deadline_bounds_a_long_unit(self):
        service = self.service()
        submitted = service.submit(self.job(
            [self.unit("u1", mode="sleep", timeout=30)], "job-deadline-1",
            deadline_seconds=2))
        result = self.supervisor()
        self.assertEqual(result.returncode, 0, result.stderr)
        view = self.wait(submitted["job_id"], {"TIMEOUT"}, seconds=30)
        self.assertEqual(view["terminal"]["status"], "TIMEOUT")
        self.assertEqual(view["units"][0]["state"], "TIMEOUT")
        self.assertTrue(view["deadline_expired"])
        self.assertEqual(view["terminal"]["replay"], "FORBIDDEN")

    def test_artifact_faults_are_rehashed_and_refused(self):
        service = self.service()
        cases = [
            ("partial", [self.unit("u1", mode="partial",
                                   artifacts=("a.txt", "b.txt"))]),
            ("mismatch", [self.unit("u1", mode="mismatch")]),
            ("fail", [self.unit("u1", mode="fail")]),
            ("crash", [self.unit("u1", mode="crash")]),
        ]
        for index, (mode, units) in enumerate(cases):
            with self.subTest(mode=mode):
                submitted = service.submit(self.job(units, "fault-%d" % index))
                result = self.supervisor()
                self.assertEqual(result.returncode, 0, result.stderr)
                view = self.wait(submitted["job_id"], {"FAILED"})
                self.assertEqual(view["state"], "FAILED")
                self.assertFalse(service.verify(submitted["job_id"])["verified"])
                with self.assertRaises(Exception):
                    service.collect(submitted["job_id"])
                self.assertEqual(view["terminal"]["replay"], "FORBIDDEN")
                self.assertTrue(view["terminal_evidence"]["all_trees_empty"])

    def test_supervisor_crash_recovery_is_uncertain_and_held(self):
        service = self.service()
        submitted = service.submit(self.job(
            [self.unit("u1", mode="sleep", timeout=30)], "crash-supervisor"))
        process = self.supervisor(serve=True, lease=1)
        self.addCleanup(self.stop, process)
        running = self.wait(submitted["job_id"], {"RUNNING"})
        deadline = time.time() + 20
        while time.time() < deadline:
            running = service.status(submitted["job_id"])
            if running["units"][0]["launch_phase"] == "CONFIRMED":
                break
            time.sleep(.1)
        else:
            self.fail("launch was never confirmed: %s" % running)
        self.stop(process)
        time.sleep(2.0)
        recovered = self.supervisor()
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        view = self.wait(submitted["job_id"], {"UNCERTAIN"}, seconds=30)
        self.assertEqual(view["terminal"]["status"], "UNCERTAIN")
        receipt = service.reconcile(submitted["job_id"])
        self.assertEqual(receipt["reconciliation"]["resolution"], "HELD")
        self.assertEqual(receipt["reconciliation"]["replay"], "FORBIDDEN")
        plan_step = view["units"][0]
        self.assertEqual(plan_step["launch_phase"], "CONFIRMED")
        self.supervisor()
        same = service.status(submitted["job_id"])
        self.assertEqual(same["units"][0]["attempt_id"], plan_step["attempt_id"])
        self.assertEqual(same["state"], "UNCERTAIN")
        self.assertFalse(service.verify(submitted["job_id"])["verified"])
        from agenthub_orchestration.async_jobs import AsyncJobError
        with self.assertRaises(AsyncJobError) as caught:
            service.rework(submitted["job_id"], self.job([self.unit()], "no-replay"))
        self.assertEqual(caught.exception.code, "UNCERTAIN_REPLAY_FORBIDDEN")
        self.assertIsNone(self.store.find_by_idempotency("no-replay"))

    def test_worker_recursion_and_parent_binding(self):
        service = self.service()
        parent = service.submit(self.job([self.unit("u1")], "parent-1"))
        self.supervisor()
        self.wait(parent["job_id"], {"COMPLETED"})
        child = self.job([self.unit("c1")], "child-1",
                         parent_job_id=parent["job_id"], depth=1)
        queued = self.service(role="WORKER", session="worker-1",
                              parent=parent["job_id"]).submit(child)
        self.assertEqual(queued["state"], "QUEUED")
        self.assertEqual(queued["parent_job_id"], parent["job_id"])

        multi = self.job([self.unit("c21"), self.unit("c22")], "child-2",
                         parent_job_id=parent["job_id"], depth=1)
        with self.assertRaises(Exception) as caught:
            self.service(role="WORKER", session="worker-1",
                         parent=parent["job_id"]).submit(multi)
        self.assertEqual(caught.exception.code, "WORKER_RECURSION_FORBIDDEN")

        deep = self.job([self.unit("d1")], "child-3",
                        parent_job_id=queued["job_id"], depth=1)
        with self.assertRaises(Exception) as caught:
            self.service(role="WORKER", session="worker-1",
                         parent=queued["job_id"]).submit(deep)
        self.assertEqual(caught.exception.code, "JOB_DEPTH_EXCEEDED")

        root_worker = self.job([self.unit("r1")], "child-4")
        with self.assertRaises(Exception) as caught:
            self.service(role="WORKER", session="worker-1").submit(root_worker)
        self.assertEqual(caught.exception.code, "WORKER_RECURSION_FORBIDDEN")

        with self.assertRaises(Exception) as caught:
            self.service(role="WORKER", session="worker-1",
                         parent="N02-ASYNC-OTHER").submit(child)
        self.assertEqual(caught.exception.code, "PARENT_BINDING_MISMATCH")

    def test_online_execution_is_blocked_with_six_blockers(self):
        service = self.service()
        with self.assertRaises(Exception) as caught:
            service.submit(self.job(
                [self.unit("u1", worker="codex", model="gpt-5")], "online-1",
                execution_tier="OWNER_ONLINE"))
        error = caught.exception
        self.assertEqual(error.code, "ONLINE_EXECUTION_BLOCKED")
        self.assertEqual(error.status, "BLOCKED")
        self.assertEqual(len(error.blockers), 6)
        self.assertIsNone(self.store.find_by_idempotency("online-1"))

    def test_rework_creates_new_job_never_reuses_old_artifacts(self):
        service = self.service()
        bad = service.submit(self.job([self.unit("u1", mode="fail")], "rework-old"))
        self.supervisor()
        old = self.wait(bad["job_id"], {"FAILED"})
        new = service.rework(bad["job_id"], self.job(
            [self.unit("u1", artifacts=("rewritten.txt",))], "rework-new"))
        self.assertNotEqual(new["job_id"], bad["job_id"])
        self.assertEqual(new["rework_of"], bad["job_id"])
        self.assertEqual(new["state"], "QUEUED")
        self.assertEqual(service.status(bad["job_id"])["state"], old["state"])

    def test_disconnect_keeps_execution_and_is_queryable(self):
        service = self.service()
        submitted = service.submit(self.job([self.unit("u1")], "detach-1"))
        detached = service.disconnect(submitted["job_id"], session_id="session-1")
        self.assertTrue(detached["detached"])
        self.assertTrue(detached["continues"])
        self.assertFalse(detached["replay_allowed"])
        self.supervisor()
        final = self.service(session="session-2").status(submitted["job_id"])
        self.assertEqual(final["state"], "COMPLETED")

    def test_workspace_isolation_and_relative_artifacts(self):
        service = self.service()
        first = service.submit(self.job(
            [self.unit("u1", artifacts=("same.txt",))], "space-1"))
        second = service.submit(self.job(
            [self.unit("u1", artifacts=("same.txt",), prompt="second job")], "space-2"))
        self.supervisor()
        self.wait(first["job_id"], {"COMPLETED"})
        self.supervisor()
        self.wait(second["job_id"], {"COMPLETED"})
        one = service.collect(first["job_id"])["artifacts"][0]
        two = service.collect(second["job_id"])["artifacts"][0]
        self.assertNotEqual(one["path"], two["path"])
        self.assertIn(first["job_id"], one["rel_path"])
        self.assertIn(second["job_id"], two["rel_path"])
        root = self.root.resolve()
        for path in (Path(one["path"]), Path(two["path"])):
            self.assertTrue(path.resolve().is_relative_to(root))
            self.assertFalse(path.is_symlink())
            self.assertEqual(path.read_text(encoding="utf-8").count("test_only=true"), 1)
        snapshot = self.root / "async_jobs" / first["job_id"] / "inputs" / "u1" / "input.txt"
        self.assertTrue(snapshot.is_file())

    def test_two_supervisors_compete_for_one_job(self):
        service = self.service()
        submitted = service.submit(self.job([self.unit("u1")], "race-1"))
        argv = self.supervisor_argv("async-once", lease=3)
        first = subprocess.Popen(argv, cwd=str(ROOT), env=self.env(),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True)
        second = subprocess.Popen(argv, cwd=str(ROOT), env=self.env(),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True)
        self.addCleanup(self.stop, first)
        self.addCleanup(self.stop, second)
        out1, err1 = first.communicate(timeout=60)
        out2, err2 = second.communicate(timeout=60)
        self.assertEqual(first.returncode, 0, err1)
        self.assertEqual(second.returncode, 0, err2)
        worked = [json.loads(out1)["worked"], json.loads(out2)["worked"]]
        self.assertEqual(worked.count(True), 1, worked)
        view = self.wait(submitted["job_id"], {"COMPLETED"})
        self.assertEqual(view["state"], "COMPLETED")
        self.assertEqual(len({unit["attempt_id"] for unit in view["units"]}), 1)

    def test_concurrent_idempotent_submit_uses_one_ledger_row(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        from n02 import store
        from agenthub_orchestration.async_jobs import AsyncJobService

        job = self.job([self.unit("u1")], "concurrent-idem")
        barrier = Barrier(2, timeout=15)

        def submit():
            with closing(store.TaskStore(self.config.ledger)) as db:
                service = AsyncJobService(self.config, db, "leader-race",
                                          role="LEADER", session_id="race")
                barrier.wait()
                return service.submit(job)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [future.result() for future in
                       [pool.submit(submit), pool.submit(submit)]]
        self.assertEqual(len({item["job_id"] for item in results}), 1)
        self.assertEqual(sum(1 for item in results if item["duplicate"]), 1)
        self.assertEqual(len(task_rows(self.root)), 1)

    def test_adapter_entry_parity_for_submit_and_status(self):
        from agenthub_orchestration import mcp_jobs
        from personal.controller import jobs

        os.environ.pop("AGENTHUB_JOB_ROLE", None)
        os.environ["AGENTHUB_JOB_DATA_ROOT"] = str(self.root)
        job = self.job([self.unit("u1")], "adapter-parity")
        governed = jobs.call("agenthub_job_submit", {"job": job})
        self.assertTrue(governed["ok"], governed)
        lightweight = mcp_jobs.call("ah_job_submit", {"job": job},
                                    prefix="ah_job_", default_role="LEADER",
                                    allow_legacy=False)
        self.assertTrue(lightweight["ok"], lightweight)
        self.assertEqual(lightweight["job_id"], governed["job_id"])
        self.assertTrue(lightweight["duplicate"])
        self.supervisor()
        self.wait(governed["job_id"], {"COMPLETED"})
        left = jobs.call("agenthub_job_status", {"job_id": governed["job_id"]})
        right = mcp_jobs.call("ah_job_status", {"job_id": governed["job_id"]},
                              prefix="ah_job_", default_role="LEADER",
                              allow_legacy=False)
        for key in ("state", "plan_id", "terminal_evidence", "usage"):
            self.assertEqual(left[key], right[key], key)
        self.assertEqual([u["state"] for u in left["units"]],
                         [u["state"] for u in right["units"]])

    def test_worker_mcp_stdio_and_controller_status_parity(self):
        job = self.job([self.unit("u1")], "mcp-1")
        worker = self.mcp_process("agenthub_workers.agenthub_mcp")
        self.addCleanup(self.stop, worker)
        self.rpc(worker, "initialize", {"protocolVersion": "2025-06-18"})
        tools = self.rpc(worker, "tools/list", {}, req_id=2)["result"]["tools"]
        names = {tool["name"] for tool in tools}
        for name in ("ah_job_submit", "ah_job_status", "ah_job_list",
                     "ah_job_collect", "ah_job_verify", "ah_job_cancel",
                     "ah_job_reconcile", "ah_job_rework", "ah_job_disconnect"):
            self.assertIn(name, names)
        submitted = self.rpc(worker, "tools/call", {
            "name": "ah_job_submit", "arguments": {"job": job}}, req_id=3)
        payload = submitted["result"]["structuredContent"]
        self.assertTrue(payload["ok"], payload)
        job_id = payload["job_id"]
        self.assertEqual(payload["state"], "QUEUED")
        self.supervisor()
        status = self.rpc(worker, "tools/call", {
            "name": "ah_job_status", "arguments": {"job_id": job_id}}, req_id=4)
        worker_view = status["result"]["structuredContent"]
        self.assertEqual(worker_view["state"], "COMPLETED")

        # Keep both MCP entries on the same isolated test data root: the
        # wizard config of an installed copy makes a bare AGENTHUB_DATA_DIR
        # declaration conflict by design.
        env = self.env()
        controller = self.mcp_process("personal.controller.mcp_server", env=env)
        self.addCleanup(self.stop, controller)
        self.rpc(controller, "initialize", {"protocolVersion": "2025-06-18"})
        tools = self.rpc(controller, "tools/list", {}, req_id=2)["result"]["tools"]
        names = {tool["name"] for tool in tools}
        self.assertIn("agenthub_job_status", names)
        self.assertIn("agenthub_job_submit", names)
        status = self.rpc(controller, "tools/call", {
            "name": "agenthub_job_status", "arguments": {"job_id": job_id}},
            req_id=3)
        controller_view = status["result"]["structuredContent"]
        self.assertEqual(controller_view["state"], worker_view["state"])
        self.assertEqual(controller_view["plan_id"], worker_view["plan_id"])
        self.assertEqual([u["state"] for u in controller_view["units"]],
                         [u["state"] for u in worker_view["units"]])


if __name__ == "__main__":
    unittest.main()