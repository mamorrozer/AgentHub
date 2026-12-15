"""R17-C01 recovery quarantine correctness. Synthetic plans only, no provider.

Run with CPython 3.12.10:
    python -B -m unittest tests.test_c01_recovery_quarantine -v
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src" / "engine"), str(ROOT)]
try:
    import plan_store as store
    from _orphan_recovery import quarantine_expired, clear_quarantine
    from plan_scheduler import BoundedDagExecutor
finally:
    del sys.path[:2]


def spec():
    from types import SimpleNamespace
    budget = {"total_launches": 2}
    return SimpleNamespace(
        plan_id="p", version="1", fingerprint="fake", md_sha256="fake",
        md_semantic_sha256="fake", raw={"budget": budget}, budget=budget,
        steps=[dict(step_id=s, task_id=s, seq=i, route_level="L0",
                    execution_mode="LOCAL_DETERMINISTIC", task_type="fixture",
                    dependencies=[], budget={"max_launches": 1})
               for i, s in enumerate("ab")])


class QuarantineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = str(Path(tmp.name) / "plan.sqlite")
        self.c = store.connect(store.init_plan_db(self.db))
        self.addCleanup(self.c.close)
        self._seed()

    def _seed(self, plan_status="RUNNING"):
        with self.c:
            self.c.execute(
                """INSERT OR REPLACE INTO plans
                   (plan_id,plan_version,plan_sha256,plan_md_sha256,total_launches,
                    status,owner_token,lease_expires_at,lease_epoch)
                   VALUES ('p','1','fake','fake',2,?,'old',?,'1')""",
                (plan_status, time.time() + 1000))
            self.c.execute("DELETE FROM plan_steps WHERE plan_id='p'")
            for i, sid in enumerate("ab"):
                self.c.execute(
                    """INSERT INTO plan_steps
                       (plan_id,step_id,seq,route_level,execution_mode,task_type,
                        contract_json,status,launches_cap)
                       VALUES ('p',?,?,'L0','LOCAL_DETERMINISTIC','fixture',
                               '{"dependencies":[]}','PENDING',1)""", (sid, i))

    def _expire(self):
        with self.c:
            self.c.execute("UPDATE plans SET lease_expires_at=1")

    def _statuses(self):
        return {r["step_id"]: r["status"] for r in store.all_steps(self.c, "p")}

    def test_quarantine_fences_unstarted_and_running_steps(self):
        store.try_start_step(self.c, "p", "a", "old", epoch=1, attempt_id="att-a")
        self._expire()
        quarantined = quarantine_expired(self.c, "p", 1)
        self.assertEqual(quarantined, ["a"])
        self.assertEqual(self._statuses(), {"a": "UNCERTAIN", "b": "BLOCKED"})
        self.assertEqual(store.get_plan(self.c, "p")["status"],
                         store.QUARANTINED_PLAN_STATUS)
        self.assertEqual(store.get_step(self.c, "p", "b")["error_code"],
                         store.QUARANTINE_UNSTARTED_ERROR)

    def test_new_lease_cannot_start_any_quarantined_step(self):
        store.try_start_step(self.c, "p", "a", "old", epoch=1, attempt_id="att-a")
        self.expired = None
        self._expire()
        quarantine_expired(self.c, "p", 1)
        lease = store.acquire_plan_lease(self.c, "p", "new", 60)
        for sid in "ab":
            with self.assertRaises(store.StepCasConflict):
                store.try_start_step(self.c, "p", sid, "new",
                                     epoch=lease["epoch"], attempt_id="att-" + sid)
        self.assertEqual([r["status"] for r in store.all_steps(self.c, "p")],
                         ["UNCERTAIN", "BLOCKED"])

    def test_scheduler_cannot_overwrite_quarantine_to_running(self):
        self._expire()
        lease = store.acquire_plan_lease(self.c, "p", "fresh", 60)
        with self.c:
            self.c.execute("UPDATE plans SET status=?",
                           (store.QUARANTINED_PLAN_STATUS,))
        fence = dict(owner_token="fresh", epoch=lease["epoch"])
        with self.assertRaises(store.PlanQuarantined):
            store.set_plan_status(self.c, "p", "RUNNING", fence=fence)
        with self.assertRaises(store.PlanQuarantined):
            store.begin_running(self.c, "p", fence=fence)
        self.assertEqual(store.get_plan(self.c, "p")["status"],
                         store.QUARANTINED_PLAN_STATUS)

    def test_concurrent_reapers_place_one_quarantine(self):
        store.try_start_step(self.c, "p", "a", "old", epoch=1, attempt_id="att-a")
        self._expire()
        results = []
        # Two independent connections race on the same generation.
        def reap(path):
            with closing(store.connect(path)) as other:
                try:
                    return quarantine_expired(other, "p", 1)
                except store.PlanStateError:
                    return "refused"
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(reap, self.db) for _ in range(2)]
            results = [f.result() for f in futures]
        # One reaper wins and fences step a; the loser is idempotent ([]) and
        # must never place a second quarantine or bump the epoch twice.
        self.assertEqual(sorted((len(r) if isinstance(r, list) else r)
                                for r in results), [0, 1])
        self.assertEqual(store.get_plan(self.c, "p")["lease_epoch"], 2)
        self.assertEqual(self._statuses(), {"a": "UNCERTAIN", "b": "BLOCKED"})
        self.assertEqual(len([e for e in store.events(self.c, "p")
                              if e["event"] == "PLAN_QUARANTINED_UNSTARTED"
                              or e["event"] == "STEP_QUARANTINED_UNSTARTED"]), 1)

    def test_manual_clear_restores_only_unstarted_steps(self):
        store.try_start_step(self.c, "p", "a", "old", epoch=1, attempt_id="att-a")
        self._expire()
        quarantine_expired(self.c, "p", 1)
        with self.assertRaises(store.PlanStateError):
            clear_quarantine(self.c, "p", by="", reason="x")
        restored = clear_quarantine(self.c, "p", by="op", reason="synthetic check")
        self.assertEqual(restored, ["b"])
        self.assertEqual(self._statuses(), {"a": "UNCERTAIN", "b": "PENDING"})
        self.assertEqual(store.get_plan(self.c, "p")["status"], "VALIDATED")
        lease = store.acquire_plan_lease(self.c, "p", "new", 60)
        row = store.try_start_step(self.c, "p", "b", "new",
                                   epoch=lease["epoch"], attempt_id="att-b")
        self.assertEqual(row["status"], "RUNNING")

    def test_clear_refused_while_unsettled_budget_remains(self):
        f = dict(owner_token="old", epoch=1, attempt_id="att-a")
        store.try_start_step(self.c, "p", "a", **f)
        store.reserve_launch(self.c, "p", "a", f, run_id="run-a")
        self._expire()
        quarantine_expired(self.c, "p", 1)
        with self.assertRaisesRegex(store.PlanStateError, "unsettled"):
            clear_quarantine(self.c, "p", by="op", reason="synthetic")
        store.reconcile_launch_budget(
            self.c, "p", "a", attempt_id="att-a", run_id="run-a",
            started=False, by="op", reason="synthetic", evidence="not started")
        self.assertEqual(clear_quarantine(self.c, "p", by="op", reason="done"), ["b"])

    def test_quarantine_is_atomic_across_crash_injection(self):
        # A crash inside the recovery transaction must leave the plan either
        # untouched (no fence) or fully fenced -- never a half state with a
        # RUNNING step quarantined but a PENDING step left runnable.
        store.try_start_step(self.c, "p", "a", "old", epoch=1, attempt_id="att-a")
        self._expire()
        with patch.object(store, "_event", side_effect=RuntimeError("injected crash")):
            with self.assertRaisesRegex(RuntimeError, "injected crash"):
                quarantine_expired(self.c, "p", 1)
        # Rollback left the generation intact and nothing fenced.
        self.assertEqual(store.get_plan(self.c, "p")["status"], "RUNNING")
        self.assertEqual(self._statuses(), {"a": "RUNNING", "b": "PENDING"})
        # A clean retry fences everything atomically.
        quarantine_expired(self.c, "p", 1)
        self.assertEqual(self._statuses(), {"a": "UNCERTAIN", "b": "BLOCKED"})

    def test_cancel_does_not_revive_quarantined_steps(self):
        # A late cancel intent (as B06 produces) must not restore a quarantined
        # PENDING step.  The plan stays fenced until an operator clears it.
        store.try_start_step(self.c, "p", "a", "old", epoch=1, attempt_id="att-a")
        self._expire()
        quarantine_expired(self.c, "p", 1)
        with self.c:
            self.c.execute(
                "INSERT INTO plan_events(plan_id,step_id,event,detail,ts) "
                "VALUES('p','b','CANCEL_REQUESTED','{}','now')")
        self.assertEqual(self._statuses(), {"a": "UNCERTAIN", "b": "BLOCKED"})
        lease = store.acquire_plan_lease(self.c, "p", "after-cancel", 60)
        with self.assertRaises(store.StepCasConflict):
            store.try_start_step(self.c, "p", "b", "after-cancel",
                                 epoch=lease["epoch"], attempt_id="att-after")

    def test_executor_runs_nothing_after_quarantine(self):
        store.try_start_step(self.c, "p", "a", "old", epoch=1, attempt_id="att-a")
        self._expire()
        quarantine_expired(self.c, "p", 1)
        executed = []
        executor = BoundedDagExecutor(
            spec(), max_concurrency=1,
            read_status=lambda sid: store.get_step(self.c, "p", sid)["status"],
            run_step=lambda st: executed.append(st["step_id"]) or "COMPLETED",
            mark_blocked=lambda *a: None)
        report = executor.run()
        self.assertEqual(executed, [])
        self.assertEqual(report["steps_executed"], 0)


if __name__ == "__main__":
    unittest.main()
