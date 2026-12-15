"""Offline trust-root debit tests using a real locked ledger and synthetic bridge."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from agenthub_workers import provider_cli, trust_policy as policy


class DailyAdmissionTests(unittest.TestCase):
    def setUp(self):
        from l01 import bridge
        self.bridge = bridge
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.params = dict(project=self.root, provider="antigravity-cli",
                           model="gemini-4-hydrogen-medium", operation_kind="coding")
        self.root_record = dict(root_id="r", daily_auto_limit=1,
                                allowed_providers=[self.params["provider"]],
                                auto_allow_models=[self.params["model"]])
        for target, name, value in (
            (policy, "daily_budget_path", self.root / "budget.json"),
            (policy, "audit_log_path", self.root / "audit.jsonl"),
            (policy, "match_trust_root", (self.root_record, None)),
            (policy.owner_lease, "verify_active_lease", None),
            (provider_cli.verification, "budget", {}),
        ):
            mock = patch.object(target, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def launch(self):
        return provider_cli._execute_single_run(
            **self.params, client_key="agy", effort=None, prompt_text="test",
            input_relpaths=[], expected_artifacts=["a.py"], timeout=10)

    def test_two_workers_race_for_last_slot(self):
        barrier = Barrier(2)
        consume = policy.consume_daily_budget

        def race(*args, **kwargs):
            barrier.wait(5)
            return consume(*args, **kwargs)

        def simulate(request):
            self.assertTrue(policy.evaluate_tiered_authorization(**self.params)["auto_allowed"])
            broker = dict(cwd=str(self.root / "work"), client_id=request["client_id"],
                          model=request["model"], attempt_id=request["attempt_id"])
            self.assertIsNotNone(policy.verify_broker_auto_allow(broker))
            self.assertIsNone(policy.verify_broker_auto_allow(dict(broker, attempt_id="other")))
            return {"status": "RESULT_READY"}

        with patch.object(policy, "consume_daily_budget", side_effect=race), \
                patch.object(self.bridge, "execute_step", side_effect=simulate) as execute, \
                ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.launch(), range(2)))
        self.assertEqual(execute.call_count, 1)
        self.assertCountEqual([r["status"] for r in results], ["RESULT_READY", "BLOCKED"])
        self.assertEqual(policy.inspect_daily_budget("r", 1)["used"], 1)

    def test_refund_then_retry(self):
        with patch.object(self.bridge, "execute_step", side_effect=[
            {"status": "FAILED", "reason_code": "START_FAILED"},
            {"status": "RESULT_READY"},
        ]):
            self.assertEqual(self.launch()["status"], "FAILED")
            self.assertEqual(policy.inspect_daily_budget("r", 1)["used"], 0)
            self.assertEqual(self.launch()["status"], "RESULT_READY")
            self.assertEqual(self.launch()["reason_code"], "DAILY_AUTO_LIMIT_EXHAUSTED")

    def test_unknown_exception_retains_charge_and_clears_context(self):
        with patch.object(self.bridge, "execute_step", side_effect=RuntimeError("unknown")):
            with self.assertRaises(RuntimeError):
                self.launch()
            self.assertEqual(self.launch()["status"], "BLOCKED")

    def test_lost_poll_is_not_a_refund(self):
        with patch.object(self.bridge, "execute_step", return_value={
                "status": "UNCERTAIN", "reason_code": "POLL_FAILED"}) as send:
            self.assertEqual(self.launch()["status"], "UNCERTAIN")
            self.assertEqual(policy.inspect_daily_budget("r", 1)["used"], 1)
            self.assertEqual(self.launch()["reason_code"], "DAILY_AUTO_LIMIT_EXHAUSTED")
            send.assert_called_once()

    def test_rejection_after_launch_is_not_a_refund(self):
        with patch.object(self.bridge, "execute_step", return_value={
                "status": "REJECTED", "reason_code": "ARTIFACT_REJECTED",
                "launch": {"status": "RUNNING"}}):
            self.launch()
            self.assertEqual(policy.inspect_daily_budget("r", 1)["used"], 1)

    def test_positive_usage_is_never_refunded(self):
        result = {"status": "BLOCKED", "usage": {"total_tokens": 10}}
        with patch.object(self.bridge, "execute_step", return_value=result):
            self.launch()
            self.assertEqual(policy.inspect_daily_budget("r", 1)["used"], 1)

    def test_corrupt_ledger_stops_launch(self):
        policy.daily_budget_path().write_text("corrupted", encoding="utf-8")
        with patch.object(self.bridge, "execute_step") as execute:
            with self.assertRaises(ValueError):
                self.launch()
            execute.assert_not_called()

    def test_matched_trust_root_debits_even_with_owner_lease(self):
        with patch.object(policy.owner_lease, "verify_active_lease", return_value={}), \
                patch.object(self.bridge, "execute_step", return_value={"status": "RESULT_READY"}):
            self.assertEqual(self.launch()["status"], "RESULT_READY")
            self.assertEqual(policy.inspect_daily_budget("r", 1)["used"], 1)


class ReservationIsolationTests(unittest.TestCase):
    def test_reconciliation_does_not_release_sibling(self):
        from tools.engineering_ops.quota_state import QuotaState
        from personal import quota
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp)
            with QuotaState(project / ".agenthub_personal" / "state" / "quota.sqlite3") as state:
                state.seed_budget("codex", "execute", 2)
                ids = [state.reserve(client="codex", role="execute", entrypoint="cli",
                                     project=project.name, operation_kind="model_call",
                                     request_key=k)["reservation_id"] for k in ("a", "b")]
            result = quota.reconcile_uncertain(project, client="codex", reservation_id=ids[0])
            self.assertEqual(result["reservation_ids"], ids[:1])
            self.assertEqual(result["remaining_reserved"], 1)
