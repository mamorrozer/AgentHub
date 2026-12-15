"""Synthetic supervisor operating the same ledger as Controller MCP."""
from contextlib import closing
from unittest.mock import patch
import unittest

from agenthub_orchestration.jobs import Runtime
from src.n02 import controller, store
from tests import test_r17_b01_local as fixture

TASK = fixture.TASK


class RuntimeTests(unittest.TestCase):
    approve_fixture = fixture.LocalTests.approve_fixture
    tearDown = fixture.LocalTests.tearDown

    def setUp(self):
        fixture.LocalTests.setUp(self)
        self.approve_fixture()
        self.runtime = Runtime(self.config, self.store, "host")
        self.assertEqual(self.runtime.submit(TASK)["state"], "QUEUED")

    def test_restart_and_legacy_start_fence(self):
        self.assertFalse(self.runtime.submit(TASK)["ok"])
        self.assertEqual(self.executor.execute(TASK, caller_id="other")["status"], "BLOCKED")
        with closing(store.open_store(self.config.ledger)) as fresh:
            host = Runtime(self.config, fresh, "host")
            self.assertEqual(host.run_once(TASK)["execution"], "RESULT_READY")
            self.assertFalse(host.run_once(TASK)["ok"])
        self.assertTrue(self.runtime.operation("verify", TASK)["verified"])
        self.assertFalse(self.runtime.operation("cancel", TASK)["ok"])

    def test_timeout_and_expired_lease(self):
        def timeout(config, workspace, command, seconds):
            import plan_store
            path = workspace / "state/plans/plan_state.sqlite3"
            path.parent.mkdir(exist_ok=True, parents=True)
            task = self.store.task(TASK)
            with closing(plan_store.connect(plan_store.init_plan_db(str(path)))) as db:
                with db:
                    db.execute("""INSERT INTO plans
                        (plan_id,plan_version,plan_sha256,plan_md_sha256,total_launches,status)
                        VALUES (?,'1',?,'fake',0,'RUNNING')""", (task["plan_id"], task["plan_sha256"]))
            with closing(store.open_store(config.ledger)) as other:
                cancel = Runtime(config, other, "host").operation("cancel", TASK)
                self.assertTrue(cancel["cancel_requested"])
                self.assertEqual(cancel["state"], "RUNNING")
            raise controller.ControllerError("CONTROLLER_TIMEOUT", "fixture deadline")

        with patch.object(controller, "run_controller", side_effect=timeout) as launch:
            result = self.runtime.run_once(TASK)
            self.assertEqual(result["state"], "UNCERTAIN", result)
            self.assertEqual(result["controller_status"], "TIMEOUT_UNCERTAIN")
            for _ in range(2):
                view = self.runtime.operation("reconcile", TASK)
                self.assertEqual(view["reconciliation"]["engine_state"], "RECOVERY_REQUIRED")
                self.assertEqual(view["state"], "UNCERTAIN")
            self.assertFalse(self.runtime.operation("collect", TASK)["ok"])
            self.assertFalse(self.runtime.run_once(TASK)["ok"])
            self.assertFalse(self.runtime.submit(TASK)["ok"])
            launch.assert_called_once()
        self.assertEqual(self.store.events(TASK)[0]["action"], "job_reconcile")

    def test_cancel_during_staging(self):
        authorize = controller.authorize

        def request_cancel(*args):
            with closing(store.open_store(self.config.ledger)) as other:
                self.assertTrue(Runtime(self.config, other, "host").operation("cancel", TASK)["ok"])
            return authorize(*args)

        with patch.object(controller, "authorize", side_effect=request_cancel), \
                patch.object(controller, "run_controller") as launch:
            result = self.runtime.run_once(TASK)
            self.assertEqual(result["state"], "CANCELLED", result)
            launch.assert_not_called()

    def test_changed_inputs_are_not_started(self):
        source = self.config.project_root("b01-local") / "files/requirements.md"
        source.write_text("changed after admission")
        with patch.object(controller, "run_controller") as launch:
            self.assertEqual(self.runtime.run_once(TASK)["state"], "INVALIDATED")
            launch.assert_not_called()

    def test_two_supervisors_share_one_claim(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        barrier = Barrier(2, timeout=15)

        def start():
            with closing(store.open_store(self.config.ledger)) as other:
                host = Runtime(self.config, other, "host")
                barrier.wait()
                return host.run_once(TASK)

        with patch.object(controller, "authorize", return_value={"allowed": True}), \
                patch.object(controller, "run_controller", side_effect=controller.ControllerError("CONTROLLER_TIMEOUT", "fixture")) as launch:
            with ThreadPoolExecutor(max_workers=2) as pool:
                pending = [pool.submit(start) for _ in range(2)]
                results = [job.result() for job in pending]
            launch.assert_called_once()
        self.assertEqual(self.store.task(TASK)["attempt_count"], 1, results)
        self.assertEqual(self.runtime.operation("status", TASK)["state"], "UNCERTAIN")
