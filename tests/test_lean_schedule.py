from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agenthub_orchestration.lean_schedule import Schedule


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.db = Path(root) / "cooldown.sqlite"
        self.s = Schedule(self.db)
        self.clock = self.enterContext(patch("agenthub_orchestration.lean_schedule.time.time", return_value=1000))

    def quota(self, n, stamp=999, expiry=1100):
        self.s.snapshot.write_text(json.dumps({"cn": dict(observed_at=stamp, expires_at=expiry,
                                                          remaining=n)}))

    def test_concurrent_last_credit(self):
        self.quota(1)
        workers = [Schedule(self.db) for _ in range(6)]
        with ThreadPoolExecutor(6) as pool:
            tickets = list(pool.map(lambda w: w.claim("cn", "m", "simple"), workers))
        self.assertEqual(sum(map(bool, tickets)), 1)
        self.clock.return_value = 1001
        self.quota(20)  # same observation cannot refill
        self.assertIsNone(self.s.claim("cn", "m", "simple"))
        self.quota(1, 1001)
        self.assertTrue(self.s.claim("cn", "m", "simple"))

    def test_reject_bad_observations(self):
        for count, start, expiry in [(True,999,1100),(1,999,1000),(1,1001,1100),(0,999,1100)]:
            self.quota(count, start, expiry)
            self.assertIsNone(self.s.claim("cn", "m", "simple"))
        self.quota(2, 998)
        self.assertIsNone(self.s.claim("cn", "m", "simple"))
        self.s.snapshot.unlink()
        self.assertIsNone(self.s.claim("cn", "m", "simple"))
        self.assertTrue(self.s.claim("intl", "m", "simple"))

    def test_role_winrate_and_idempotence(self):
        routes = [("cn", "a"), ("cn", "b")]
        self.assertEqual(self.s.order("review", routes), routes)
        ticket = self.s.claim("cn", "b", "review")
        self.assertTrue(self.s.finish(ticket, "ok", 1))
        self.assertFalse(self.s.finish(ticket, "429", 2))
        self.assertEqual(Schedule(self.db).order("review", routes), routes[::-1])
        self.assertEqual(self.s.order("simple", routes), routes)
        self.clock.return_value += 86401
        self.assertEqual(self.s.order("review", routes), routes)

    def test_crash_slot_expires(self):
        self.assertTrue(self.s.claim("intl", "free", "review"))
        self.assertIsNone(Schedule(self.db).claim("intl", "other", "plan"))
        self.clock.return_value += 181
        self.assertTrue(self.s.claim("intl", "other", "plan"))

    def test_cooldown_scope_and_expiry(self):
        for channel, reason, seconds in [("a","timeout",90), ("b","model_not_found",86400),
                                         ("c","429",900)]:
            t = self.s.claim(channel,"m","plan")
            self.s.finish(t, reason, 1)
            self.clock.return_value += seconds - 1
            self.assertIsNone(self.s.claim(channel,"m","review"))
            other = self.s.claim(channel,"n","plan")
            self.assertEqual(bool(other), reason != "429")
            if other:
                self.s.finish(other,"ok",1)
            self.clock.return_value += 1
            self.assertTrue(self.s.claim(channel,"m","review"))
