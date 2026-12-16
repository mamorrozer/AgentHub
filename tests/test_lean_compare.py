import json
import unittest

from agenthub_orchestration.lean_compare import compare, measure


def event(kind, **kw):
    return json.dumps(dict(type="event_msg", payload=dict(type=kind, turn_id="a", **kw)),
                      separators=(",", ":")).encode()


def count(n):
    usage = dict(input_tokens=n, cached_input_tokens=n//2, output_tokens=n)
    return event("token_count", info=dict(total_token_usage=usage, last_token_usage=usage))


class Compare(unittest.TestCase):
    start = event("task_started")
    end = event("task_complete", duration_ms=1200)

    def test_not_summing_cumulative(self):
        a = measure([self.start,count(10),count(20),self.end])
        b = measure([self.start,count(10),self.end])
        self.assertEqual(a["uncached_plus_output"],30)
        self.assertEqual(compare(a,b)["reduction_percent"]["uncached_plus_output"],50)
        self.assertIsNone(compare(a,b)["billed_quota"])

    def test_deny_incomplete_or_mixed(self):
        for group in ([self.start,count(3)], [self.start,self.end],
                      [self.start,count(4),count(3),self.end],
                      [self.start,count(3),self.end,self.start]):
            with self.assertRaises(ValueError):
                measure(group)
