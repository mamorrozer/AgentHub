# -*- coding: utf-8 -*-
"""Regression tests for the bounded evidence settle window.

The settle window tolerates a Windows redirect-file visibility race, but it
must never turn a real mismatch into a success.  These tests use only local
fixtures -- no model request, no Broker process, no credentials.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from client_integration.broker_bridge import Task27HostBrokerBridge  # noqa: E402


class TestVerifiedEvidence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.stdout = self.dir / "stdout.log"
        self.stderr = self.dir / "stderr.log"
        self.stdout.write_bytes(b"hello\n")
        self.stderr.write_bytes(b"warn\n")
        self.bridge = Task27HostBrokerBridge.__new__(Task27HostBrokerBridge)
        self.record = {
            "broker_stdout_path": str(self.stdout),
            "stdout_path": str(self.dir / "stdout_copy.log"),
            "broker_stderr_path": str(self.stderr),
            "stderr_path": str(self.dir / "stderr_copy.log"),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def _fake_outcome(self, stdout_sha, stderr_sha):
        return {"stdout_sha256": stdout_sha, "stderr_sha256": stderr_sha}

    def test_all_match_after_one_refresh(self):
        import hashlib
        out = hashlib.sha256(b"hello\n").hexdigest()
        err = hashlib.sha256(b"warn\n").hexdigest()
        checks = self.bridge._verified_evidence(
            self.record, self._fake_outcome(out, err), retries=3)
        self.assertTrue(all(item["match"] for item in checks.values()))
        for key in ("stdout", "stderr"):
            self.assertEqual(checks[key]["sha256"], out if key == "stdout" else err)

    def test_mismatch_stays_unknown_after_bounded_retries(self):
        # Wrong hashes can never become true by re-copying the same stable file.
        checks = self.bridge._verified_evidence(
            self.record, self._fake_outcome("0" * 64, "1" * 64), retries=4)
        self.assertTrue(checks)
        self.assertEqual(set(checks), {"stdout", "stderr"})
        self.assertTrue(all(item["match"] is False for item in checks.values()))
        for key in ("stdout", "stderr"):
            self.assertNotEqual(checks[key]["sha256"], "0" * 64 if key == "stdout" else "1" * 64)

    def test_zero_retries_still_refreshes_once(self):
        import hashlib
        out = hashlib.sha256(b"hello\n").hexdigest()
        err = hashlib.sha256(b"warn\n").hexdigest()
        checks = self.bridge._verified_evidence(
            self.record, self._fake_outcome(out, err), retries=0)
        self.assertTrue(all(item["match"] for item in checks.values()))
        self.assertTrue((self.dir / "stdout_copy.log").is_file())


if __name__ == "__main__":
    unittest.main()
