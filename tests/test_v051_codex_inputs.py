"""Synthetic Codex input projection tests. No external client is started."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agenthub_codex.adapter import CodexDeepAdapter
from l01.bridge import _project_inputs


class FakeBroker:
    is_host_broker = True
    test_only = True

    def __init__(self):
        self.requests = []

    def doctor(self):
        return {"status": "SUPPORTED_TEST_ONLY"}

    def prepare(self, request):
        self.requests.append(request)
        return {"state": "PREPARED", "prepared_id": "fixture", "host_authorized": True}

    def start(self, prepared):
        raise AssertionError("unexpected client start")


class CodexInputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.project = root / "sample"
        self.source = self.project / "src" / "sample_math.py"
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b"def add(a, b): return a + b\n")
        self.digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.source.with_name("notes.txt").write_bytes(b"not an input")
        binary = root / "fixture.exe"
        binary.write_bytes(b"not a real program")
        self.broker = FakeBroker()
        self.adapter = CodexDeepAdapter({
            "project": str(self.project), "model": "fixture", "reasoning_effort": "low",
            "executable": str(binary), "auth_mode": "chatgpt_oauth",
            "login_verified": True, "subscription_status": "available",
            "test_only": True, "enabled": True, "preflight_approved": True,
        }, self.broker, root / "state")
        self.task = {
            "project": str(self.project), "task_id": "TEST-1", "plan_id": "plan",
            "step_id": "step", "run_id": "run", "attempt_id": "attempt",
            "client_id": "codex-deep", "prompt": "Read inputs/sample_math.py.",
            "inputs": _project_inputs(self.project, ["src/sample_math.py"]),
            "expected_artifacts": ["outputs/verify_note.txt"],
        }
        self.work = self.adapter._run_root(self.task) / "work"

    def prepare(self):
        with patch.dict(os.environ, {}, clear=True):
            return self.adapter.prepare(self.task)

    def test_l01_string_projects_only_declared_bytes(self):
        doc = self.prepare()
        self.assertEqual(doc["status"], "PREPARED", doc)
        self.assertEqual(Path(self.broker.requests[0]["cwd"]), self.work)
        self.assertEqual(list(self.work.rglob("*.py")), [self.work / "inputs" / self.source.name])
        self.assertEqual([p.name for p in self.work.rglob("*") if p.is_file()], [self.source.name])
        self.assertEqual((self.work / "inputs" / self.source.name).read_bytes(), self.source.read_bytes())
        self.assertEqual(self.adapter._context_payload["inputs"], [{
            "path": "inputs/sample_math.py", "bytes": self.source.stat().st_size, "sha256": self.digest}])
        self.assertEqual(self.prepare()["reason_code"], "IDEMPOTENT_REPLAY")
        self.assertEqual(len(self.broker.requests), 1)

    def test_l01_digest_and_size_preserved(self):
        self.task["inputs"] = _project_inputs(self.project, [
            {"path": "src/sample_math.py", "sha256": self.digest, "bytes": self.source.stat().st_size}])
        self.assertEqual(self.prepare()["status"], "PREPARED")
        self.assertEqual(self.adapter._context_payload["input_bytes"], self.source.stat().st_size)

    def test_hash_mismatch_stops_before_prepare(self):
        self.task["inputs"] = [{"path": str(self.source), "sha256": "0" * 64}]
        self.assertEqual(self.prepare()["reason_code"], "INPUT_HASH_MISMATCH")
        self.assertFalse(self.broker.requests)

    def test_context_limit_applies_to_strings(self):
        self.adapter.config["context_limits"] = {"max_input_bytes": 1}
        self.assertEqual(self.prepare()["reason_code"], "CONTEXT_INPUT_BYTES_EXCEEDED")
        self.assertFalse(self.broker.requests)

    def test_rejects_external_sensitive_duplicate_and_malformed_inputs(self):
        outside = self.project.parent / "outside.py"
        outside.write_bytes(b"outside")
        duplicate = self.project / self.source.name.upper()
        duplicate.write_bytes(b"second")
        secret = self.project / ".env"
        secret.write_bytes(b"synthetic")
        for inputs in ([str(outside)], ["../outside.py"], [str(self.source), str(duplicate)],
                       [str(secret)], [{"path": str(self.source), "bytes": 0}], [{}]):
            with self.subTest(inputs=inputs):
                self.task["inputs"] = inputs
                self.assertEqual(self.prepare()["status"], "REJECTED")
                self.assertFalse(self.broker.requests)

    def test_existing_workspace_input_not_overwritten(self):
        dest = self.work / "inputs" / self.source.name
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b"pre-existing")
        self.assertEqual(self.prepare()["status"], "REJECTED")
        self.assertEqual(dest.read_bytes(), b"pre-existing")
        self.assertFalse(self.broker.requests)

    def test_recheck_blocks_tampered_projection(self):
        self.assertEqual(self.prepare()["status"], "PREPARED")
        (self.work / "inputs" / self.source.name).write_bytes(b"changed")
        self.assertEqual(self.adapter.start(self.task)["status"], "BLOCKED")

    def test_recheck_blocks_added_input(self):
        self.assertEqual(self.prepare()["status"], "PREPARED")
        (self.work / "inputs" / "extra.py").write_bytes(b"undeclared")
        self.assertEqual(self.adapter.start(self.task)["status"], "BLOCKED")

    def test_recheck_blocks_added_workspace_file(self):
        self.assertEqual(self.prepare()["status"], "PREPARED")
        (self.work / "extra.py").write_bytes(b"undeclared")
        self.assertEqual(self.adapter.start(self.task)["status"], "BLOCKED")

    def test_hardlink_refused(self):
        (self.project / "second.py").hardlink_to(self.source)
        self.assertEqual(self.prepare()["status"], "REJECTED")
        self.assertFalse(self.broker.requests)
