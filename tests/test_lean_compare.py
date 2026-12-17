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

    def test_lead_calls_only_during_task(self):
        def item(kind):
            return json.dumps(dict(type="response_item",payload=dict(type=kind,name="tool")),
                              separators=(",",":")).encode()
        call = item("function_call")
        result = measure([call,self.start,call,item("function_call_output"),item("custom_tool_call"),
                          count(1),item("message"),self.end,call])
        self.assertEqual(result["tool_calls"],2)

    def test_adjust_for_first_cache_per_pair_before_summing_and_preserve_reversals(self):
        from agenthub_orchestration.lean_economy import paired_cost
        def pair(a, b, cold_a, cold_b):
            return dict(accepted=True, direct=dict(uncached_plus_output=a, first_uncached_input=cold_a),
                        delegated=dict(uncached_plus_output=b, first_uncached_input=cold_b))
        rows = [pair(100,70,60,5),pair(200,120,10,30),pair(20,10,None,4)]
        result = paired_cost(rows)
        self.assertEqual(result["pairs"],3)
        self.assertEqual(result["equal_start"],
                         dict(pairs=2,direct=320,delegated=245,saved_pct=23.44,reversed=1))

    def test_weighted_totals_include_losses_and_flag_missing(self):
        from agenthub_orchestration.lean_economy import paired_cost
        def arm(n):
            return dict(uncached_plus_output=n,seconds=n/5)
        rows = [dict(accepted=True,direct=arm(100),delegated=arm(40)),
                dict(accepted=False,direct=arm(1000),delegated=arm(1170)),{}]
        result = paired_cost(rows)
        self.assertEqual((result["pairs"],result["rejected"],result["missing"]), (2,1,1))
        self.assertEqual(result["observed_saved_pct"], -10)
        self.assertNotIn("tool_calls",result["direct"])
