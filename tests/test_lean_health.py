import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from agenthub_orchestration.lean import Pool, TransportError
from agenthub_orchestration.lean_catalog import BUILTINS


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        folder = self.root / "run-health"
        folder.mkdir()
        self.call = Mock(return_value='{"ok":true}')
        self.pool = Pool(folder, 4, agy="auto", call=self.call)
        self.pool.allowed = ["intl-flash", "cn-flash", "agy", "opencode"]
        self.schedule = self.pool.schedule

    def record(self, statuses, worker="intl-flash", role="simple"):
        for status in statuses:
            ticket = self.schedule.claim(*BUILTINS[worker], role)
            self.assertTrue(self.schedule.finish(ticket, status, 1))

    def ask(self, role="simple", **kwargs):
        self.pool.ask(role, {"goal":str(len(self.pool.events))}, bool, **kwargs)
        return self.pool.events[-1]["worker"]

    def test_free_first_threshold_and_explicit_worker_without_probes(self):
        self.record(["truncated"] * 4)
        self.assertEqual(self.ask("simple"), "intl-flash")  # fifth record is ok
        self.assertEqual(self.ask("plan"), "intl-flash")
        self.assertEqual(self.ask(), "cn-flash")
        self.assertEqual(self.ask(worker="intl-flash"), "intl-flash")
        self.assertEqual(self.call.call_count, 4)

    def test_recovery_by_recent_successes(self):
        self.record(["truncated"] * 5)
        self.assertEqual(self.ask(), "cn-flash")
        self.record(["ok"] * 3)
        self.assertEqual(self.ask(), "intl-flash")

    def test_last_32_attempts_with_equal_timestamps(self):
        with patch("agenthub_orchestration.lean_schedule.time.time", return_value=time.time()):
            # 12/34 overall, but just 10/32 in the ranking window.
            self.record(["ok"] * 12 + ["truncated"] * 22)
            self.assertEqual(self.ask(), "cn-flash")

    def test_explicit_agy_stays_first(self):
        self.pool.agy = "gemini-4-hydrogen-low"
        for _ in range(5):
            ticket = self.schedule.claim("agy", self.pool.agy, "simple")
            self.assertTrue(self.schedule.finish(ticket, "truncated", 1))
        self.assertEqual(self.ask(), "agy")

    def test_refusals_and_interrupted_attempts_do_not_trigger_demotion(self):
        self.record(["truncated"] * 4 + ["refused", "interrupted"])
        with patch("agenthub_orchestration.lean_schedule.time.time", return_value=time.time()+181):
            self.assertEqual(self.ask(), "intl-flash")

    def test_cn_first_degrades_but_respects_cooldown(self):
        self.pool.preference = "cn_first"
        self.record(["truncated"] * 5, "cn-flash")
        self.assertEqual(self.ask(), "intl-flash")
        self.record(["429"])
        self.assertEqual(self.ask(), "cn-flash")
        self.assertEqual(self.call.call_count, 2)

    def test_complex_uses_alternate_free_model_before_charged_routes(self):
        self.pool.allowed.append("intl-deepseek")
        self.record(["ok"] * 2 + ["truncated"] * 4, "intl-deepseek", "complex")
        self.assertEqual(self.ask("complex"), "intl-flash")
        self.call.assert_called_once()

    def test_degraded_still_precedes_auto_fallback_and_respects_reserve(self):
        self.record(["truncated"] * 5)
        self.call.side_effect = [TransportError("timeout"), '{"ok":true}']
        self.assertEqual(self.ask(reserve=2), "intl-flash")
        self.assertEqual([e["worker"] for e in self.pool.events], ["cn-flash", "intl-flash"])
        with self.assertRaisesRegex(RuntimeError, "request cap"):
            self.ask(reserve=2)
        self.assertEqual(self.call.call_count, 2)

    def test_explicit_priority_and_quota(self):
        self.record(["truncated"] * 5)
        (self.root/"workers.json").write_text('{"intl-flash":{"priority":1}}')
        self.assertEqual(self.ask(), "intl-flash")
        now = time.time()
        self.schedule.snapshot.write_text(json.dumps({"intl":dict(
            observed_at=now-1, expires_at=now+60, remaining=0)}))
        self.assertEqual(self.ask(), "cn-flash")
        self.assertEqual(self.call.call_count, 2)

    def test_check_failures_and_expiry(self):
        for _ in range(5):
            ticket = self.schedule.claim(*BUILTINS["intl-flash"], "simple")
            self.schedule.finish(ticket, "ok", 1)
            self.schedule.verdict([dict(ticket=ticket, status="ok", path="x")], "test", False, ["x"])
        self.assertEqual(self.ask(), "cn-flash")
        with patch("agenthub_orchestration.lean_schedule.time.time", return_value=time.time()+86401):
            self.assertEqual(self.ask(), "intl-flash")
