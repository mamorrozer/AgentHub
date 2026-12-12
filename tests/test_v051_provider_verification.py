"""No login, live budget, trust provisioning, approval or dispatch in these tests."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from agenthub_workers import provider_cli as cli, provider_verification as checks


class OneShotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve() / "test project"
        self.args = SimpleNamespace(work=str(self.work), provider="antigravity-cli",
                                    model="test-model", effort="low")
        self.plan = cli.cmd_verify_plan(self.args)
        self.request = dict(task_id="task", run_id="run", attempt_id="attempt",
                            model=self.args.model, client_id="antigravity")

    def test_no_overwrite(self):
        path = self.work / checks.SOURCE
        path.write_text("owned")
        with self.assertRaisesRegex(ValueError, "WORK_NOT_EMPTY"):
            cli.cmd_verify_plan(self.args)
        self.assertEqual(path.read_text(), "owned")

    def test_check_requires_canonical_binding_and_fresh_output(self):
        def error(**kw):
            return checks.binding_error(self.work, dict(self.plan, **kw),
                                        self.args.provider, self.args.model)
        self.assertIsNone(error())
        for field, value in (("max_launches", True), ("provider", "codex"),
                             ("work_dir", str(self.work.parent)), ("model", "wrong"),
                             ("worker_profile_path", str(self.work / "other.json"))):
            self.assertEqual(error(**{field: value}), "VERIFICATION_PLAN_MISMATCH")
        path = self.work / checks.OUTPUT
        path.parent.mkdir()
        path.write_text("OK")
        self.assertEqual(error(), "VERIFICATION_OUTPUT_NOT_FRESH")
        (self.work / checks.SOURCE).write_text("modified")
        self.assertEqual(error(), "VERIFICATION_INPUT_CHANGED")

    def test_preflight_does_not_run_or_seed_quota(self):
        def snapshot():
            return {p: p.read_bytes() for p in self.work.rglob("*") if p.is_file()}
        before = snapshot()
        with patch("l01.bridge.execute_step", side_effect=AssertionError), patch(
                "agenthub_workers.host_trust.verify_host_trust",
                return_value={"ok": False, "code": "HOST_TRUST_NOT_PROVISIONED"}), patch(
                "agenthub_workers.provider_config.get_provider_override", return_value={}):
            report = checks.inspect(self.work, self.args.provider, self.args.model, "low")
        self.assertEqual(report["model_requests"], 0)
        self.assertFalse(report["execution_authorized"])
        self.assertIn("ONE_LAUNCH_BUDGET_REQUIRED", report["blockers"])
        self.assertIn("USER_BUDGET_REQUIRED", report["blockers"])
        self.assertIn("RUNTIME_UNVERIFIED", report["blockers"])
        self.assertNotEqual(report["policy_code"], "UNKNOWN_ENTRYPOINT")
        self.assertEqual(snapshot(), before)

    def test_concurrent_attempt_claim_and_restart(self):
        def attempt(_):
            try:
                checks.claim(self.work, self.request)
            except FileExistsError:
                return False
            return True
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(attempt, range(20))), 1)
        self.assertFalse(attempt(None))
        self.assertEqual(checks.binding_error(self.work, self.plan,
                         self.args.provider, self.args.model), "VERIFICATION_ATTEMPT_EXISTS")

    def test_read_only_quota_alias(self):
        state = self.work / ".agenthub_personal/state"
        state.mkdir()
        conn = sqlite3.connect(state / "quota.sqlite3")
        try:
            conn.execute('create table quota_buckets(client, role, "limit", reserved, spent)')
            conn.execute("insert into quota_buckets values ('codex','execute',3,1,1)")
            conn.commit()
            self.assertEqual(checks.budget(self.work, "codex-deep")["remaining"], 1)
        finally:
            conn.close()

    def test_real_run_refuses_synthetic_context(self):
        with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test"}):
            with self.assertRaisesRegex(PermissionError, "FORBIDDEN_IN_TEST_MODE"):
                cli.cmd_verify_run(self.args)

    def test_worker_result_alone_is_insufficient(self):
        path = self.work / checks.OUTPUT
        path.parent.mkdir()
        path.write_bytes(b"OK\n")
        record = dict(verified=True, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                      path=checks.OUTPUT)
        block = dict(ok=True, artifacts=[record])
        result = dict(self.request, status="RESULT_READY", test_only=False,
                      execution_tier=checks.TIER, launch_started=True,
                      launch={"data": {"launch": {"host_fact_verified": True}}},
                      reported_model=self.args.model, model_match=True,
                      quota_settlement={"settled": True, "action": "consume"},
                      publish=block, verify=block)
        def check(**kw):
            return checks.verify_result(self.work, self.request, dict(result, **kw))
        self.assertIsNone(check())
        for field, value in (("test_only", True), ("attempt_id", "other"), ("launch", {}),
                             ("reported_model", "UNKNOWN"), ("quota_settlement", {}),
                             ("verify", {}), ("publish", {})):
            self.assertIsNotNone(check(**{field: value}))
        path.write_bytes(b"OK")
        self.assertEqual(check(), "VERIFICATION_ARTIFACT_MISMATCH")
        path.write_bytes(b"NO")
        self.assertEqual(check(), "VERIFICATION_ARTIFACT_INVALID")

    def test_settlement_requires_exact_debit(self):
        before = dict(state="OBSERVED", bucket="codex", limit=2, reserved=0, spent=1, remaining=1)
        after = dict(before, spent=2, remaining=0)
        self.assertTrue(checks.one_charge(before, after))
        for bad in (before, {}, dict(after, reserved=1), dict(after, bucket="other")):
            self.assertFalse(checks.one_charge(before, bad))

    def test_invalid_timeout_never_launches(self):
        from l01 import bridge
        result = bridge.execute_step(dict(self.request, project=str(self.work),
                                          expected_artifacts=[checks.OUTPUT], timeout_seconds=-1))
        self.assertEqual(result["reason_code"], "INVALID_TIMEOUT")
