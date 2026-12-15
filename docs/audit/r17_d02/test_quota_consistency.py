"""R17-D02 regression: execution transaction and quota consistency.

Run:
    python -B -m unittest audit.r17_d02.test_quota_consistency -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from audit.r17_d02 import harness


class Base(unittest.TestCase):
    def setUp(self):
        self.fx = harness.Fixture()
        self.addCleanup(self.fx.close)

    def assert_quota(self, *, spent=None, reserved=None, state=None, phase=None):
        view = self.fx.quota_view()
        if spent is not None:
            self.assertEqual(view["spent"], spent, view)
        if reserved is not None:
            self.assertEqual(view["reserved"], reserved, view)
        if state is not None:
            self.assertEqual(view["reservations"][-1][1], state, view)
        if phase is not None:
            self.assertEqual(view["lifecycle"][-1][1], phase, view)
        return view


class ExplicitRefusal(Base):
    def test_f3_start_refusal_releases_quota_and_daily(self):
        class Adapter(harness.ScriptedAdapter):
            start_envelope = {
                "status": "BLOCKED", "reason_code": "LAUNCH_BROKER_UNAVAILABLE",
                "reason_detail": "broker refused before spawning a process"}

        result = self.fx.run_dispatch(Adapter)
        self.assertEqual(result["status"], "BLOCKED", result)
        self.assertEqual(result["quota_settlement"]["action"], "release_not_started")
        self.assertFalse(result["quota_settlement"]["billable"])
        self.assertTrue(result["quota_settlement"]["daily_refund_eligible"])
        self.assert_quota(spent=0, reserved=0, state="RELEASED", phase="SETTLED")
        self.assertEqual(self.fx.daily_used(), {next(iter(self.fx.daily_used())): 0} if self.fx.daily_used() else None)
        entry = self.fx.daily_entry()
        if entry is not None:
            debit = next(iter(entry.get("debits", {}).values()))
            self.assertTrue(debit["refunded"])

    def test_f3_retry_is_idempotent_and_does_not_touch_owner(self):
        class Adapter(harness.ScriptedAdapter):
            start_envelope = {"status": "BLOCKED", "reason_code": "PROCESS_NOT_STARTED"}

        first = self.fx.run_dispatch(Adapter, task=self.fx.task(attempt_id="att-dup"))
        second = self.fx.run_bridge(Adapter, task=self.fx.task(attempt_id="att-dup"))
        self.assertEqual(first["status"], "BLOCKED")
        self.assertEqual(second["status"], "REJECTED")
        self.assertEqual(second["reason_code"], "DUPLICATE_SEND_REFUSED")
        self.assert_quota(spent=0, reserved=0, state="RELEASED")

    def test_start_receipt_lost_keeps_quota_and_daily(self):
        class Adapter(harness.ScriptedAdapter):
            start_envelope = {"status": "UNCERTAIN", "reason_code": "START_ACK_LOST"}

        result = self.fx.run_dispatch(Adapter)
        self.assertEqual(result["status"], "UNCERTAIN", result)
        self.assertEqual(result["quota_settlement"]["action"], "uncertain")
        self.assertFalse(result["quota_settlement"]["daily_refund_eligible"])
        self.assert_quota(spent=0, reserved=1, state="RESERVED", phase="UNCERTAIN")
        if self.fx.daily_entry() is not None:
            self.assertEqual(self.fx.daily_entry()["used"], 1)


class StartedOutcomes(Base):
    def test_explicit_unknown_is_not_a_legacy_refusal(self):
        class Adapter(harness.ScriptedAdapter):
            start_envelope = {"status": "BLOCKED", "data": {"start_outcome": "UNKNOWN"}}

        result = self.fx.run_dispatch(Adapter)
        self.assertEqual(result["status"], "UNCERTAIN")
        self.assertIsNone(result["real_model_request"])
        self.assert_quota(spent=0, reserved=1, phase="UNCERTAIN")
        self.assertEqual(self.fx.daily_entry()["used"], 1)

    def test_unverified_start_cannot_release_on_zero_token_error(self):
        class Adapter(harness.ScriptedAdapter):
            start_envelope = {"status": "STARTED", "data": {"start_outcome": "STARTED_UNVERIFIED"}}
            polls = [{"status": "FAILED", "reason_code": "UNAUTHENTICATED"}]
            stdout_lines = ['{"usage":{"input_tokens":0,"output_tokens":0}}']

        result = self.fx.run_dispatch(Adapter)
        self.assertEqual(result["quota_settlement"]["action"], "uncertain")
        self.assertFalse(result["quota_settlement"]["daily_refund_eligible"])
        self.assert_quota(spent=0, reserved=1, phase="UNCERTAIN")
        self.assertEqual(self.fx.daily_entry()["used"], 1)

    def test_host_fact_alone_does_not_prove_a_provider_request(self):
        class Adapter(harness.ScriptedAdapter):
            start_envelope = {"status": "STARTED", "data": {
                "start_outcome": "STARTED", "launch": {"host_fact_verified": True}}}
            polls = [{"status": "FAILED", "reason_code": "WORKER_FAILURE"}]

        result = self.fx.run_dispatch(Adapter)
        self.assertTrue(result["launch_verified"])
        self.assertIsNone(result["real_model_request"])
        counts = result["usage_accounting"]["counters"]
        self.assertEqual(counts["process_launches"]["value"], 1)
        self.assertEqual(counts["provider_requests"]["state"], "UNKNOWN")
        self.assertFalse(result["production_eligible"])


    def test_zero_token_preflight_failure_refunds_both_layers(self):
        class Adapter(harness.ScriptedAdapter):
            start_envelope = {"status": "STARTED"}
            polls = [{"status": "FAILED", "reason_code": "UNAUTHENTICATED"}]
            stdout_lines = ['{"usage": {"input_tokens": 0, "output_tokens": 0}}']

        result = self.fx.run_dispatch(Adapter)
        self.assertEqual(result["status"], "FAILED", result)
        settlement = result["quota_settlement"]
        self.assertEqual(settlement["action"], "release_zero_token")
        self.assertFalse(settlement["billable"])
        self.assertTrue(settlement["daily_refund_eligible"])
        self.assert_quota(spent=0, reserved=0, state="RELEASED", phase="SETTLED")
        self.assertEqual(self.fx.quota_view()["reservations"][-1][2], "UNAUTHENTICATED")
        if self.fx.daily_entry() is not None:
            self.assertEqual(self.fx.daily_entry()["used"], 0)

    def test_zero_token_with_reported_cost_is_not_refunded(self):
        class Adapter(harness.ScriptedAdapter):
            start_envelope = {"status": "STARTED"}
            polls = [{"status": "FAILED", "reason_code": "UNAUTHENTICATED"}]
            stdout_lines = ['{"usage": {"input_tokens": 0, "output_tokens": 0, "total_cost_usd": 0.02}}']

        result = self.fx.run_dispatch(Adapter)
        settlement = result["quota_settlement"]
        self.assertEqual(settlement["action"], "consume", settlement)
        self.assertTrue(settlement["billable"])
        self.assertFalse(settlement["daily_refund_eligible"])
        self.assert_quota(spent=1, reserved=0, state="COMMITTED")
        if self.fx.daily_entry() is not None:
            self.assertEqual(self.fx.daily_entry()["used"], 1)

    def test_artifact_rejection_after_start_keeps_charge(self):
        class Adapter(harness.ScriptedAdapter):
            start_envelope = {"status": "STARTED"}
            polls = [{"status": "RESULT_READY"}]

            def collect_artifacts(self, task):
                return {"status": "REJECTED", "reason_code": "COLLECT_FAILED"}

        result = self.fx.run_dispatch(Adapter)
        self.assertEqual(result["status"], "REJECTED", result)
        self.assertEqual(result["quota_settlement"]["action"], "consume")
        self.assert_quota(spent=1, reserved=0, state="COMMITTED")

    def test_unknown_poll_keeps_reservation(self):
        class Adapter(harness.ScriptedAdapter):
            start_envelope = {"status": "STARTED"}

            def poll(self, task):
                raise TimeoutError("transport lost")

        result = self.fx.run_dispatch(Adapter)
        self.assertEqual(result["status"], "UNCERTAIN", result)
        self.assertEqual(result["quota_settlement"]["action"], "uncertain")
        self.assert_quota(spent=0, reserved=1, state="RESERVED", phase="UNCERTAIN")
        if self.fx.daily_entry() is not None:
            self.assertEqual(self.fx.daily_entry()["used"], 1)

    def test_started_unverified_keeps_reservation(self):
        class Adapter(harness.ScriptedAdapter):
            start_envelope = {
                "status": "UNCERTAIN", "reason_code": "HOST_FACT_UNVERIFIED",
                "data": {"start_outcome": "STARTED_UNVERIFIED"}}
            polls = [{"status": "UNCERTAIN", "reason_code": "HOST_FACT_UNVERIFIED"}]
            reconcile_envelope = {"status": "UNCERTAIN", "reason_code": "HOST_FACT_UNVERIFIED"}

        result = self.fx.run_dispatch(Adapter)
        self.assertEqual(result["status"], "UNCERTAIN", result)
        self.assertEqual(result["quota_settlement"]["start_outcome"], "STARTED_UNVERIFIED")
        self.assertFalse(result["quota_settlement"]["daily_refund_eligible"])
        self.assert_quota(spent=0, reserved=1, state="RESERVED", phase="UNCERTAIN")
        actions = [row[0] for row in self.fx.quota_view()["audit"]]
        self.assertIn("STARTED", actions)


class Reconciliation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "quota.db"
        from tools.engineering_ops.quota_state import QuotaState
        self.q = QuotaState(self.db)
        self.addCleanup(self.q.close)
        self.q.seed_budget("fake", "execute", 4)

    def reserve(self, key):
        return self.q.reserve(client="fake", role="execute", entrypoint="test",
                              project="tmp", operation_kind="model_call",
                              request_key=key)["reservation_id"]

    def bucket(self):
        return self.q.snapshot()["buckets"][0]

    def test_launching_reconcile_requires_explicit_targeted_flag(self):
        rid = self.reserve("launching")
        self.q.begin_launch(rid)
        default = self.q.reconcile_uncertain_reservations(
            reservation_id=rid, outcome="released", evidence="host journal says refusal")
        self.assertEqual(default["settled"], 0)
        self.assertEqual(self.bucket()["reserved"], 1)
        repaired = self.q.reconcile_uncertain_reservations(
            reservation_id=rid, outcome="released", evidence="host journal says refusal",
            allow_launching=True)
        self.assertEqual(repaired["reservation_ids"], [rid])
        self.assertEqual(self.bucket()["reserved"], 0)
        self.assertEqual(self.q.reservation_state(rid)["state"], "RECONCILED_RELEASED")
        self.assertEqual(self.q.reservation_state(rid)["outcome"], "reconciled_not_started")

    def test_started_uncertain_is_never_released_by_reconcile(self):
        rid = self.reserve("started")
        self.q.begin_launch(rid)
        self.q.confirm_started(rid)
        self.q.uncertain(rid)
        result = self.q.reconcile_uncertain_reservations(
            reservation_id=rid, outcome="released", evidence="receipt lost",
            allow_launching=True)
        self.assertEqual(result["reservation_ids"], [])
        self.assertEqual(result["skipped_started"], [rid])
        self.assertEqual(self.bucket()["reserved"], 1)
        charged = self.q.reconcile_uncertain_reservations(
            reservation_id=rid, outcome="consumed", evidence="provider may have billed")
        self.assertEqual(charged["reservation_ids"], [rid])
        self.assertEqual(self.bucket()["spent"], 1)
        self.assertEqual(self.bucket()["reserved"], 0)

    def test_release_not_started_is_idempotent_and_cannot_beat_start(self):
        rid = self.reserve("r")
        self.q.begin_launch(rid)
        first = self.q.release_not_started(rid, reason="EXPLICIT", evidence="adapter BLOCKED")
        second = self.q.release_not_started(rid, reason="EXPLICIT", evidence="adapter BLOCKED")
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertTrue(second["already_settled"])
        self.assertEqual(self.bucket()["reserved"], 0)

        rid2 = self.reserve("r2")
        self.q.begin_launch(rid2)
        self.q.confirm_started(rid2)
        refused = self.q.release_not_started(rid2, reason="LATE", evidence="no receipt")
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["code"], "ALREADY_STARTED")
        self.assertEqual(self.bucket()["reserved"], 1)


class BrokerPortClassification(unittest.TestCase):
    def _port(self, response, *, verified=False):
        from unittest import mock
        from agenthub_workers.broker_port import HostLaunchBrokerPort

        class Broker:
            is_host_broker = True
            test_only = False
            supports_real_mode = True

            def start(self, prepared):
                return dict(response)

            def verify_launch_fact(self, response):
                return verified

        port = HostLaunchBrokerPort(Broker())
        original = {
            "execution_tier": "LOCAL_TRUSTED_OWNER",
            "request_sha256": response.get("request_sha256", "sha"),
        }
        port._prepared_requests["prep-1"] = original
        port._admit = lambda request: None
        return port

    def test_not_started_and_unknown_are_distinct(self):
        from agenthub_workers.broker_port import BrokerError
        port = self._port({"started": False, "state": "NOT_STARTED",
                           "reason_code": "PROCESS_NOT_STARTED"})
        result = port.start({"prepared_id": "prep-1"})
        self.assertEqual(result["start_outcome"], "NOT_STARTED")
        port = self._port({"started": False, "state": "UNKNOWN",
                           "reason_code": "LAUNCH_ACK_LOST"})
        result = port.start({"prepared_id": "prep-1"})
        self.assertEqual(result["start_outcome"], "UNKNOWN")
        port = self._port({"started": True, "state": "STARTED",
                           "request_sha256": "sha", "launch_id": "L1"}, verified=False)
        with self.assertRaises(BrokerError) as raised:
            port.start({"prepared_id": "prep-1"})
        self.assertEqual(raised.exception.start_outcome, "STARTED_UNVERIFIED")


class DailyRefundIdempotency(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir()
        (Path(self.tmp.name) / "root").mkdir()
        import agenthub_data_root
        agenthub_data_root.reset_entries()
        os.environ["AGENTHUB_DATA_DIR"] = str(self.data)
        from agenthub_workers import host_trust, trust_policy
        backend = "windows-job" if os.name == "nt" else "posix-process-group"
        host_trust.provision_local_owner_trust(
            self.data, backend=backend, allowed_providers=["fake"],
            acknowledgement=host_trust.expected_acknowledgement(backend))
        self.root = trust_policy.add_trust_root(
            Path(self.tmp.name) / "root", providers=["fake"],
            auto_allow_models=["fake"], daily_auto_limit=5, data_root=self.data)
        self.policy = trust_policy
        self.debit = self._consume("debit-1")

    def _consume(self, debit_id):
        root_id = self.root["root_id"]
        snapshot = self.policy.consume_daily_budget(
            root_id, 5, project=self.tmp.name, provider="fake", model="fake",
            tier="TIER_1", operation_kind="coding", data_root=self.data,
            debit_id=debit_id, attempt_id="att-1")
        return {
            "root_id": root_id, "date": snapshot["date"], "project": self.tmp.name,
            "provider": "fake", "model": "fake", "attempt_id": "att-1",
            "debit_id": debit_id,
            "ledger_path": str(self.policy.daily_budget_path(self.data)),
        }

    def _used(self):
        doc = json.loads(self.policy.daily_budget_path(self.data).read_text(encoding="utf-8-sig"))
        return next(iter(doc["roots"].values()))["used"]

    def test_cross_process_refund_is_exactly_once(self):
        script = (
            "import json,sys\n"
            "from agenthub_workers import trust_policy\n"
            "debit=json.loads(sys.argv[1])\n"
            "print(json.dumps(trust_policy.refund_daily_debit(debit)))\n")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(harness.REPO)
        procs = [subprocess.Popen(
            [sys.executable, "-B", "-c", script, json.dumps(self.debit)],
            cwd=str(harness.REPO), env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True) for _ in range(4)]
        outcomes = []
        for proc in procs:
            out, err = proc.communicate(timeout=30)
            self.assertEqual(proc.returncode, 0, err)
            outcomes.append(json.loads(out.strip().splitlines()[-1]))
        self.assertEqual(self._used(), 0)
        self.assertEqual(sum(1 for item in outcomes if item.get("refunded")), 1)

    def test_foreign_debit_id_cannot_decrement(self):
        foreign = dict(self.debit, debit_id="not-in-ledger")
        result = self.policy.refund_daily_debit(foreign)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "unknown_debit_id")
        self.assertEqual(self._used(), 1)

    def test_stale_date_is_noop(self):
        stale = dict(self.debit, date="1970-01-01")
        result = self.policy.refund_daily_debit(stale)
        self.assertFalse(result["refunded"])
        self.assertEqual(result["reason"], "stale_or_missing_entry")
        self.assertEqual(self._used(), 1)

    def test_attempt_reconcile_reconstructs_lost_debit(self):
        result = self.policy.refund_daily_debits_for_attempt(
            project=self.tmp.name, provider="fake", model="fake",
            attempt_id="att-1", data_root=self.data)
        self.assertEqual(result["count"], 1)
        self.assertEqual(self._used(), 0)
        again = self.policy.refund_daily_debits_for_attempt(
            project=self.tmp.name, provider="fake", model="fake",
            attempt_id="att-1", data_root=self.data)
        self.assertEqual(again["count"], 0)
        self.assertEqual(self._used(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)