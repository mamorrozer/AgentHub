"""Offline regression for settlement racing live sibling launches."""
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.engineering_ops.quota_state import QuotaState


class Settlement(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "quota.db"
        self.q = QuotaState(self.path)
        self.addCleanup(self.q.close)
        self.q.seed_budget("fake", "execute", 4)

    def reserve(self, key):
        return self.q.reserve(client="fake", role="execute", entrypoint="test",
                              project="tmp", operation_kind="model_call", request_key=key)

    def test_only_uncertain_in_bulk(self):
        pending, launching, started, lost = [
            self.reserve(str(i))["reservation_id"] for i in range(4)]
        for rid in (launching, started, lost):
            self.assertTrue(self.q.begin_launch(rid)["ok"])
        self.assertTrue(self.q.confirm_started(started)["ok"])
        self.assertTrue(self.q.uncertain(lost)["ok"])
        with QuotaState(self.path) as operator:
            result = operator.reconcile_uncertain_reservations(evidence="fixture no send")
            self.assertEqual([lost], result["reservation_ids"])
            for rid in (launching, started):
                for outcome in ("released", "consumed"):
                    self.assertEqual([], operator.reconcile_uncertain_reservations(
                        reservation_id=rid, outcome=outcome, evidence="fixture")["reservation_ids"])
        self.assertTrue(self.q.commit(started)["ok"])
        self.assertTrue(self.q.confirm_started(launching)["ok"])
        self.assertTrue(self.q.commit(launching)["ok"])
        self.assertTrue(self.q.release(pending, "never sent")["ok"])
        self.assertEqual(2, self.q.snapshot()["buckets"][0]["spent"])

    def test_duplicate_settlement_after_process_exit(self):
        rid = self.reserve("same")["reservation_id"]
        self.assertTrue(self.q.begin_launch(rid)["ok"])
        self.assertTrue(self.q.confirm_started(rid)["ok"])
        self.assertTrue(self.q.uncertain(rid)["ok"])
        # Independent connections, no inherited in-memory locks or cache.
        cmd = [sys.executable, "-B", "-c", """
import os, sys
from tools.engineering_ops.quota_state import QuotaState
q = QuotaState(sys.argv[1])
out = q.commit(int(sys.argv[2]), usage={"input_tokens": 7})
os._exit(74 if out["ok"] else 1)
""", str(self.path), str(rid)]
        workers = [subprocess.Popen(cmd, cwd=Path(__file__).resolve().parents[1])
                   for _ in range(3)]
        self.assertEqual([worker.wait(timeout=20) for worker in workers], [74] * 3)
        self.assertEqual(self.reserve("same")["code"], "DUPLICATE_REQUEST")
        self.assertFalse(self.q.release(rid, "late")["ok"])
        bucket = self.q.snapshot()["buckets"][0]
        self.assertEqual((bucket["spent"], bucket["reserved"]), (1, 0))
        conn = sqlite3.connect(self.path)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM usage_records").fetchone()[0], 1)

    def test_counter_mismatch_rolls_back(self):
        rid = self.reserve("a")["reservation_id"]
        conn = sqlite3.connect(self.path)
        self.addCleanup(conn.close)
        with conn:
            conn.execute("UPDATE quota_buckets SET reserved=0")
        for action in (lambda: self.q.commit(rid), lambda: self.q.release(rid, "abort"),
                       lambda: self.q.reconcile_uncertain_reservations(
                           reservation_id=rid, evidence="test")):
            with self.assertRaisesRegex(RuntimeError, "INCONSISTENT"):
                action()
        self.assertEqual(("RESERVED",), conn.execute("SELECT state FROM reservations").fetchone())
        self.assertEqual([], conn.execute("SELECT * FROM usage_records").fetchall())
