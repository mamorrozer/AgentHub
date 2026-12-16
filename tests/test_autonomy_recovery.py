"""Run a real supervisor to the durable wave boundary and kill its process."""
import json
import sqlite3
import subprocess
import time
import unittest
from contextlib import closing

from tests.e05_harness import E05Case, ROOT


class WaveRecoveryTests(unittest.TestCase, E05Case):
    setUp = E05Case.setup

    def interrupted(self, *, gap=False, dependent=True, last=False):
        service = self.service()
        job = service.submit(self.job([
            self.unit("first"), self.unit("second", depends_on=["first"] if dependent else [])
        ], "resume-wave"))
        # The two hook locations straddle the secondary result projection.
        code = """
import os, sys
sys.path.insert(0,'src/engine')
import execution_supervisor as host
orig = host.finish_step if GAP else host._record_unit_result
def lose_process(*args, **kw):
    orig(*args, **kw)
    if not LAST or args[2] == "second":
        os._exit(74)
if GAP:
    host.finish_step = lose_process
else:
    host._record_unit_result = lose_process
host.main()
""".replace("GAP", str(gap)).replace("LAST", str(last))
        argv = self.supervisor_argv(lease=1)
        stopped = subprocess.run([argv[0], "-c", code, *argv[3:]], cwd=ROOT,
                                 env=self.env(), text=True, capture_output=True, timeout=30)
        self.assertEqual(stopped.returncode, 74, stopped.stderr)
        key = job["job_id"]
        view = service.status(key)
        self.assertEqual(view["task_state"], "RUNNING")
        self.assertEqual(view["units"][0]["state"], "COMPLETED")
        self.assertEqual(view["units"][1]["state"], "COMPLETED" if last else "QUEUED")
        time.sleep(1.1)
        return key, view["units"][0]

    def resume(self, key):
        run = self.supervisor()
        self.assertEqual(run.returncode, 0, run.stderr)
        return self.service().status(key)

    def test_restore_result_from_terminal_after_process_exit(self):
        key, first = self.interrupted(gap=True)
        view = self.resume(key)
        self.assertEqual(view["state"], "COMPLETED", view["units"][1]["reason_code"])
        self.assertEqual(first["attempt_id"], view["units"][0]["attempt_id"])
        self.assertEqual(first["run_id"], view["units"][0]["run_id"])
        self.assertTrue(self.service(session="new-session").verify(key)["verified"])
        with closing(sqlite3.connect(self.plans)) as db:
            self.assertEqual(db.execute("SELECT launches_used, launches_reserved FROM plans").fetchone(), (2, 0))
            record, = db.execute("SELECT detail FROM plan_events WHERE event='ASYNC_WAVE_RESUMED'").fetchall()
            self.assertEqual(json.loads(record[0])["restored"], ["first"])
        self.assertEqual(self.resume(key)["units"], view["units"])

    def test_validation_failure_preserves_completed_receipt(self):
        key, first = self.interrupted()
        (self.project / "files/input.txt").write_text("changed")
        view = self.resume(key)
        self.assertEqual(view["state"], "BLOCKED")
        self.assertEqual(view["units"][0], first)
        self.assertIsNone(view["units"][1]["launch_id"])
        self.assertFalse(self.service().verify(key)["verified"])

    def test_conflicting_result_never_continues(self):
        key, first = self.interrupted()
        with closing(sqlite3.connect(self.plans)) as db:
            db.execute("UPDATE plan_events SET detail=json_set(detail,'$.launch_id','changed') "
                       "WHERE event='ASYNC_UNIT_RESULT'")
            db.commit()
        view = self.resume(key)
        self.assertEqual(view["state"], "BLOCKED")
        self.assertIsNone(view["units"][1]["launch_id"])
        self.assertEqual(view["units"][1]["reason_code"], "RECOVERY_EVIDENCE_INVALID")
        self.assertFalse(self.service().verify(key)["verified"])

    def test_final_wave_conflict_cannot_publish_success(self):
        key, first = self.interrupted(last=True)
        with closing(sqlite3.connect(self.plans)) as db:
            db.execute("UPDATE plan_events SET detail=json_set(detail,'$.launch_id','changed') "
                       "WHERE event='ASYNC_UNIT_RESULT' AND step_id='second'")
            db.commit()
        for _ in range(2):
            view = self.resume(key)
            self.assertEqual(view["state"], "UNCERTAIN")
            self.assertEqual(view["units"][0], first)
            self.assertFalse(self.service().verify(key)["verified"])

    def test_final_wave_clean_receipts_allow_publication(self):
        key, first = self.interrupted(last=True)
        view = self.resume(key)
        self.assertEqual(view["state"], "COMPLETED")
        self.assertEqual(view["units"][0], first)
        self.assertTrue(self.service().verify(key)["verified"])

    def test_final_wave_input_drift_prevents_publication(self):
        key, _ = self.interrupted(last=True)
        (self.project / "files/input.txt").write_text("changed")
        self.assertEqual(self.resume(key)["state"], "UNCERTAIN")
        self.assertFalse(self.service().verify(key)["verified"])

    def test_recovery_requires_original_plan_hash_before_next_launch(self):
        key, first = self.interrupted()
        with closing(sqlite3.connect(self.plans)) as db:
            db.execute("UPDATE plans SET plan_sha256=?", ("0"*64,))
            db.commit()
        view = self.resume(key)
        self.assertEqual(view["state"], "BLOCKED")
        self.assertEqual(first, view["units"][0])
        self.assertIsNone(view["units"][1]["launch_id"])
        self.assertFalse(self.service().verify(key)["verified"])

    def test_final_wave_expired_deadline_requires_reconciliation(self):
        key, _ = self.interrupted(last=True)
        argv = self.supervisor_argv(lease=1)
        code = """
import time,sys
sys.path.insert(0,'src/engine')
import execution_supervisor as host
clock = time.time
time.time = lambda: clock() + 180
host.main()
"""
        run = subprocess.run([argv[0], "-c", code, *argv[3:]], cwd=ROOT,
                             env=self.env(), capture_output=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        view = self.service().status(key)
        self.assertEqual(view["state"], "UNCERTAIN")
        self.assertFalse(self.service().verify(key)["verified"])
