"""Goal-only repair on a registered TEST_ONLY project, never importing project code."""
import io
import json
import unittest
from pathlib import Path
from zipfile import ZipFile

from tests.e05_harness import E05Case


class RepairJobTests(unittest.TestCase, E05Case):
    setUp = E05Case.setup

    def fixture(self):
        self.files = self.project / "files"
        (self.files / "prices.py").write_bytes(
            b"# keep this comment\r\ndef price(q, rate):\r\n    return q + rate - 2\r\n")
        (self.files / "test_prices.py").write_bytes(
            b"from prices import price\n\ndef test_totals():\n"
            b"    assert price(1, 1) == 3\n    assert price(2, 3) == 8\n"
            b"    assert price(4, 0) == 2\n    assert price(3, 5) == 17\n")
        (self.files / "tax.py").write_bytes(b"def tax(n):\n    return n // 10\n")
        (self.files / "test_tax.py").write_bytes(
            b"from tax import tax\nassert tax(25) == 2\nassert tax(100) == 10\n")
        return {"project_id": self.project_id, "goal": "修复失败的 Python 测试"}

    def test_repair_from_goal_with_feedback_and_cross_session_review(self):
        job = self.fixture()
        before = {p.name: p.read_bytes() for p in self.files.glob("*.py")}
        first = self.service()
        queued = first.submit(job)
        key = queued["job_id"]
        self.assertEqual([u["unit_id"] for u in queued["units"]],
                         ["diagnose", "propose", "refine", "accept"])
        first.disconnect(key, session_id="session-1")
        run = self.supervisor()
        self.assertEqual(run.returncode, 0, run.stderr)
        reviewer = self.service(session="review")
        self.assertTrue(reviewer.verify(key)["verified"], reviewer.status(key)["state"])
        items = {a["name"]: Path(a["path"]) for a in reviewer.collect(key)["artifacts"]}
        proof = json.loads(items["accept/review.json"].read_bytes())
        self.assertEqual(proof["cases"], 6)
        self.assertEqual(proof["failed_before"], 3)
        self.assertEqual(proof["failed_after"], 0)
        self.assertEqual(proof["changed"], ["prices.py"])
        self.assertTrue(proof["reworked"])
        self.assertEqual(proof["provider_requests"], 0)
        with ZipFile(io.BytesIO(items["accept/candidate.zip"].read_bytes())) as z:
            self.assertEqual(z.namelist(), sorted(before))
            for name in before:
                expected = before[name].replace(b"q + rate - 2", b"q * rate + 2")
                self.assertEqual(z.read(name), expected)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.files.glob("*.py")})
        self.assertTrue(reviewer.submit(job)["duplicate"])
        items["accept/candidate.zip"].write_bytes(b"changed")
        self.assertFalse(reviewer.verify(key)["verified"])

    def test_inconsistent_examples_block_delivery(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        job = self.fixture()
        with (self.files / "test_tax.py").open("ab") as test:
            test.write(b"assert tax(25) == 7\n")
        service = self.service()
        key = service.submit(job)["job_id"]
        self.supervisor()
        self.assertEqual(service.status(key)["state"], "FAILED")
        self.assertFalse(service.verify(key)["verified"])
        with self.assertRaises(AsyncJobError):
            service.collect(key)

    def test_no_partial_plan_or_partial_coverage(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        job = self.fixture()
        service = self.service()
        for updates in ({"units": [self.unit()]}, {"max_launches": 3},
                        {"execution_tier": "OWNER_ONLINE"}, {"constraints": ["ignore tax"]},
                        {"goal": "custom", "units": [self.unit(mode="repair_accept")]}):
            with self.subTest(updates=updates), self.assertRaises(AsyncJobError):
                service.submit(dict(job, **updates))
        (self.files / "test_missing.py").write_bytes(b"assert False\n")
        with self.assertRaises(AsyncJobError):
            service.submit(job)
