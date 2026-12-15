"""Goal-only repair on a registered TEST_ONLY project, never importing project code."""
import hashlib
import subprocess
import sys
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
        patch = items["accept/changes.patch"]
        self.assertEqual(hashlib.sha256(patch.read_bytes()).hexdigest(), proof["patch_sha256"])
        # Execute only this test's fixed, byte-compared fixture in an isolated interpreter.
        work = self.root / "replay"
        work.mkdir()
        for name, data in before.items():
            (work / name).write_bytes(data)
        script = ("import sys;sys.path.insert(0,'.');"
                  "import test_prices,test_tax;test_prices.test_totals()")
        def run_fixture():
            return subprocess.run([sys.executable, "-I", "-S", "-B", "-c", script],
                                  cwd=work, capture_output=True, timeout=10)
        baseline = run_fixture()
        self.assertNotEqual(baseline.returncode, 0)
        self.assertIn(b"AssertionError", baseline.stderr)
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--check", str(patch)], cwd=work, check=True)
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", str(patch)], cwd=work, check=True)
        with ZipFile(items["accept/candidate.zip"]) as z:
            for name in before:
                self.assertEqual((work / name).read_bytes(), z.read(name))
        final = run_fixture()
        self.assertEqual(final.returncode, 0, final.stderr)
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

    def test_parallel_single_and_double_edit_mixed_newlines(self):
        job = self.fixture()
        (self.files / "tax.py").write_bytes(b"def tax(n):\n    return n % 10")
        service = self.service()
        key = service.submit(dict(job, goal="fix failing Python tests"))["job_id"]
        self.assertEqual(self.supervisor().returncode, 0)
        items = {a["name"]: Path(a["path"]) for a in service.collect(key)["artifacts"]}
        report = json.loads(items["accept/review.json"].read_bytes())
        self.assertEqual(report["changed"], ["prices.py", "tax.py"])
        self.assertEqual(report["reworked"], ["prices.py"])
        self.assertEqual(report["failed_before"], 5)
        work = self.root / "patched"
        work.mkdir()
        for p in self.files.glob("*.py"):
            (work / p.name).write_bytes(p.read_bytes())
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply",
                        str(items["accept/changes.patch"])], cwd=work, check=True)
        with ZipFile(items["accept/candidate.zip"]) as z:
            self.assertEqual(z.read("tax.py"), b"def tax(n):\n    return n // 10")
            self.assertEqual({p.name: p.read_bytes() for p in work.iterdir()},
                             {name: z.read(name) for name in z.namelist()})

    def test_ambiguous_one_edit_is_not_selected(self):
        job = self.fixture()
        (self.files / "tax.py").write_bytes(b"def tax(n):\n    return n * 0\n")
        (self.files / "test_tax.py").write_bytes(
            b"from tax import tax\nassert tax(25) == 25\nassert tax(100) == 100\n")
        service = self.service()
        key = service.submit(job)["job_id"]
        self.supervisor()
        view = service.status(key)
        self.assertEqual(view["state"], "FAILED")
        proposal = next(u for u in view["units"] if u["unit_id"] == "propose")
        self.assertIn("ambiguous repair", proposal["orchestration"]["ext"]["repair_rejection"])

    def test_new_input_requires_new_approval(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        job = self.fixture()
        service = self.service()
        key = service.submit(job)["job_id"]
        with (self.files / "test_tax.py").open("ab") as test:
            test.write(b"assert tax(32) == 3\n")
        with self.assertRaises(AsyncJobError):
            service.submit(job)
        self.supervisor()
        self.assertNotEqual(service.status(key)["state"], "COMPLETED")


class RepairReviewTests(unittest.TestCase):
    def test_reviewer_rejects_wrong_but_in_scope_candidate(self):
        from engine.repair_goal import execute
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inputs").mkdir()
            files = {"tax.py": b"def tax(n):\n    return n + 10\n",
                     "test_tax.py": b"from tax import tax\nassert tax(25) == 2\nassert tax(100) == 10\n"}
            for name, data in files.items():
                (root / "inputs" / name).write_bytes(data)
            spec = dict(inputs=[dict(path=n, sha256=hashlib.sha256(d).hexdigest())
                                for n, d in files.items()], dependencies=[])
            for role in ("diagnose", "propose", "refine"):
                result = execute(dict(spec, mode="repair_" + role), root)
                for name, data in result.items():
                    path = root / "dependencies" / role / name
                    path.parent.mkdir(parents=True)
                    path.write_bytes(data)
            self.assertIn("changes.patch", execute(dict(spec, mode="repair_accept"), root))
            bad = json.dumps({"tax.py": "def tax(n):\n    return n % 10\n"})
            for name in ("propose/proposal.json", "refine/candidate.json"):
                (root / "dependencies" / name).write_text(bad)
            with self.assertRaisesRegex(ValueError, "regression"):
                execute(dict(spec, mode="repair_accept"), root)

    def test_reject_unsupported_assertions_and_expressions(self):
        from engine.repair_goal import outcomes
        source = b"def tax(n):\n    return n // 10\n"
        tests = b"from tax import tax\nassert tax(25) == 2\nassert tax(100) == 10\n"
        for bad_source, bad_tests in (
            (source + b"print(42)\n", tests),
            (source.replace(b"n // 10", b"abs(n)"), tests),
            (source, tests + b"assert tax(25) > 0\n"),
            (source, tests + b"print('ignored')\n"),
            (source, tests + b"assert tax(True) == 1\n"),
        ):
            with self.subTest(source=bad_source, tests=bad_tests), self.assertRaises(ValueError):
                outcomes(bad_source, bad_tests, "tax")
