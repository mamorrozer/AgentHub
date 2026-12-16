"""Repository-driven repair with independent approval, diagnosis and review."""
import json
from pathlib import Path
import unittest
from zipfile import ZipFile

from tests.e05_harness import E05Case


class AutonomyTests(unittest.TestCase, E05Case):
    setUp = E05Case.setup

    def repo(self, two=True):
        root = self.project / "files"
        (root / "src/shop").mkdir(parents=True)
        (root / "tests").mkdir()
        (root / "src/shop/price.py").write_bytes(
            b"def price(q, rate):\n    return q + rate - 2\n")
        (root / "tests/test_price.py").write_bytes(
            b"from shop.price import price\nassert price(1, 1) == 3\n"
            b"assert price(2, 3) == 8\nassert price(4, 0) == 2\nassert price(3, 5) == 17\n")
        if two:
            (root / "src/shop/access.py").write_bytes(
                b"def eligible(n):\n    return n > 18\n")
            (root / "tests/test_access.py").write_bytes(
                b"from shop.access import eligible\nassert eligible(17) == False\n"
                b"assert eligible(18) == True\nassert eligible(19) == True\n")
        return dict(project_id=self.project_id, goal="修复仓库中失败的测试，保留原有接口")

    def test_goal_to_parallel_repair_and_reassignment(self):
        job = self.repo()
        service = self.service()
        view = service.submit(job)
        key = view["job_id"]
        self.assertEqual([u["unit_id"] for u in view["units"]],
                         ["probe1", "probe2", "replan", "certify"])
        service.disconnect(key, session_id="session-1")
        run = self.supervisor()
        self.assertEqual(run.returncode, 0, run.stderr)
        reader = self.service(session="later")
        final = reader.status(key)
        self.assertEqual(final["state"], "COMPLETED", [(u["unit_id"], u["reason_code"]) for u in final["units"]])
        self.assertTrue(reader.verify(key)["verified"])
        self.assertEqual(len(set(u["launch_id"] for u in final["units"])), 4)
        items = {i["name"]: Path(i["path"]) for i in reader.collect(key)["artifacts"]}
        review = json.loads(items["certify/review.json"].read_bytes())
        self.assertEqual(review["cases"], 7)
        self.assertEqual(review["failed_after"], 0)
        self.assertEqual(review["reassigned"], ["src/shop/price.py"])
        self.assertEqual(review["changed"], ["src/shop/access.py", "src/shop/price.py"])
        self.assertEqual(review["plan"]["waves"], [["probe1", "probe2"], ["replan"], ["certify"]])
        self.assertNotEqual(review["assignments"]["src/shop/price.py"]["initial"], "replan")
        self.assertEqual(review["assignments"]["src/shop/price.py"]["owner"], "replan")
        with ZipFile(items["certify/candidate.zip"]) as z:
            self.assertEqual(z.read("src/shop/price.py"), b"def price(q, rate):\n    return q * rate + 2\n")
            self.assertEqual(z.read("src/shop/access.py"), b"def eligible(n):\n    return n >= 18\n")
            for path in ("tests/test_price.py", "tests/test_access.py"):
                self.assertEqual(z.read(path), (self.project / "files" / path).read_bytes())
        self.assertIn(b"q + rate", (self.project / "files/src/shop/price.py").read_bytes())
        self.assertEqual(reader.submit(job)["job_id"], key)
        self.assertEqual(reader.status(key)["units"], final["units"])
        items["probe1/attempt.json"].write_bytes(b"{}")
        self.assertFalse(reader.verify(key)["verified"])

    def test_small_job_does_not_reserve_unused_parallel_slot(self):
        job = self.repo(False)
        view = self.service().submit(dict(job, goal="Please fix the failing tests for price"))
        self.assertEqual([u["unit_id"] for u in view["units"]], ["probe1", "replan", "certify"])

    def test_refuse_mismatched_test_contract(self):
        job = self.repo(False)
        with (self.project / "files/tests/test_price.py").open("ab") as f:
            f.write(b"assert price(2, 3) == 100\n")
        service = self.service()
        key = service.submit(job)["job_id"]
        run = self.supervisor()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(service.status(key)["state"], "FAILED")
        self.assertFalse(service.verify(key)["verified"])

    def test_long_window_requires_host_registration(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        job = self.repo(False)
        service = self.service()
        with self.assertRaises(AsyncJobError):
            service.submit(dict(job, deadline_seconds=14400))
        self.config.raw["projects"][self.project_id]["synthetic_deadline_seconds"] = 14400
        self.config_path.write_text(json.dumps(self.config.raw))
        view = service.submit(job)
        self.assertEqual(self.store.task(view["job_id"])["async"]["deadline_seconds"], 14400)
        with self.assertRaises(AsyncJobError):
            service.submit(dict(job, deadline_seconds=14401))
        self.config.raw["projects"][self.project_id].pop("synthetic_deadline_seconds")
        self.config_path.write_text(json.dumps(self.config.raw))
        self.assertEqual(self.supervisor().returncode, 0)
        final = service.status(view["job_id"])
        self.assertNotEqual(final["state"], "COMPLETED")
        self.assertFalse(any(u["launch_id"] for u in final["units"]))

    def interrupt(self):
        import subprocess
        self.config.raw["projects"][self.project_id]["synthetic_deadline_seconds"] = 14400
        self.config_path.write_text(json.dumps(self.config.raw))
        service = self.service()
        key = service.submit(self.repo(False))["job_id"]
        argv = self.supervisor_argv(lease=1)
        code = """
import os,sys
sys.path.insert(0, 'src/engine')
import execution_supervisor as host
finish = host.finish_step
def stop(*a,**kw):
    finish(*a,**kw)
    os._exit(75)
host.finish_step=stop
host.main()
"""
        from tests.e05_harness import ROOT
        crash = subprocess.run([argv[0], "-c", code, *argv[3:]], cwd=ROOT, env=self.env(),
                               capture_output=True, text=True, timeout=30)
        self.assertEqual(crash.returncode, 75, crash.stderr)
        view = service.status(key)
        self.assertEqual(view["task_state"], "RUNNING")
        self.assertEqual([u["state"] for u in view["units"]], ["COMPLETED", "QUEUED", "QUEUED"])
        service.disconnect(key, session_id="session-1")
        return view

    def later(self, before, hours):
        import subprocess
        from tests.e05_harness import ROOT
        argv = self.supervisor_argv(lease=2)
        # Shift only the new supervisor's wall clock and N02 UTC checks.
        # Real process lifetimes and monotonic waits retain normal semantics.
        code = f"""
import time,sys,datetime
sys.path.insert(0, 'src/engine')
from n02 import protocol
import execution_supervisor as host
clock = time.time
utc = protocol.now_utc
time.time = lambda: clock() + {hours} * 3600
protocol.now_utc = lambda: utc() + datetime.timedelta(hours={hours})
host.main()
"""
        run = subprocess.run([argv[0], "-c", code, *argv[3:]], cwd=ROOT, env=self.env(),
                             capture_output=True, text=True, timeout=45)
        self.assertEqual(run.returncode, 0, run.stderr)
        key = before["job_id"]
        view = self.service(session="later").status(key)
        self.assertEqual(view["deadline_epoch"], before["deadline_epoch"])
        for field in ("attempt_id", "run_id"):
            self.assertTrue(before["units"][0][field])
            self.assertEqual(view["units"][0][field], before["units"][0][field])
        return view

    def test_replan_after_two_simulated_hours_no_relaunch(self):
        import sqlite3
        from contextlib import closing
        before = self.interrupt()
        view = self.later(before, 2)
        self.assertEqual(view["state"], "COMPLETED", [u["reason_code"] for u in view["units"]])
        self.assertTrue(self.service(session="new").verify(view["job_id"])["verified"])
        with closing(sqlite3.connect(self.plans)) as db:
            self.assertEqual(db.execute("SELECT launches_used,launches_reserved FROM plans").fetchone(), (3, 0))
            row, = db.execute("SELECT detail FROM plan_events WHERE event='ASYNC_WAVE_RESUMED'").fetchall()
            self.assertEqual(json.loads(row[0])["restored"], ["probe1"])

    def test_expired_after_five_simulated_hours_cannot_continue(self):
        view = self.later(self.interrupt(), 5)
        self.assertEqual(view["state"], "TIMEOUT")
        self.assertFalse(any(u["launch_id"] for u in view["units"][1:]))
        self.assertFalse(self.service().verify(view["job_id"])["verified"])

    def test_named_missing_target_is_not_global_repair(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        job = self.repo()
        with self.assertRaises(AsyncJobError):
            self.service().submit(dict(job, goal="fix failing tests for invoices"))

    def test_nested_project_via_goal_cli_after_disconnect(self):
        import subprocess
        import sys
        job = self.repo()
        out = self.root / "delivered.zip"

        def cli(*args):
            run = subprocess.run([sys.executable, "-B", "-m", "agenthub_orchestration.goal",
                                  "--project", job["project_id"], "--out", out, *args],
                                 env=self.env(), capture_output=True, text=True, timeout=30)
            self.assertTrue(run.stdout, run.stderr)
            return run.returncode, json.loads(run.stdout)

        rc, queued = cli("fix failing Python tests", "--wait", "0")
        self.assertEqual(rc, 2, queued)
        plan = queued["repository_plan"]
        self.assertEqual(plan["complexity"], "medium")
        self.assertIn("pass tests/test_access.py", plan["acceptance"])
        self.assertFalse(out.exists())
        self.assertEqual(self.supervisor().returncode, 0)
        rc, result = cli("--resume", queued["job_id"])
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["repository_plan"], plan)
        with ZipFile(out) as bundle:
            proof = json.loads(bundle.read("artifacts/certify/review.json"))
            self.assertEqual(proof["plan"], plan)
            self.assertEqual(proof["failed_after"], 0)

    def test_declared_units_cannot_impersonate_repository_stages(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        job = self.repo()
        for mode in ("repair_repo_probe", "repair_repo_certify"):
            with self.assertRaises(AsyncJobError):
                self.service().submit(dict(job, units=[self.unit(mode=mode)]))

    def test_new_tests_after_admission_invalidate_approval(self):
        service = self.service()
        key = service.submit(self.repo(False))["job_id"]
        (self.project/"files/tests/test_late.py").write_bytes(
            b"from shop.price import price\nassert price(3, 5) == 0\n")
        self.assertEqual(self.supervisor().returncode, 0)
        view = service.status(key)
        self.assertEqual(view["state"], "BLOCKED")
        self.assertFalse(any(u["launch_id"] for u in view["units"]))
