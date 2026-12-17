import json
from pathlib import Path
import tempfile
import unittest

from agenthub_orchestration import lean_economy as econ
from agenthub_orchestration.lean_compare import compare, equal_start


class LocalRouter(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.rows = {}
        self.spec = dict(goal="CTest summary " + "x"*70, sources=["src/u.py"],
                         regression="tests/base.py", test="tests/new.py")

    def add(self, gain, *, goal=None, gates=False, accepted=True, delay=2, context=0):
        seq = len(self.rows)+1
        row = dict(scope="py-one", mode="SINGLE", sequence=seq, accepted=accepted,
                   features=econ.profile(goal or self.spec["goal"], context, False, gates),
                   saved=gain, time_ratio=delay)
        self.rows[f"run-{seq}"] = row
        return row

    def choose(self, *, gates=False, **extra):
        (self.root/"economy.json").write_text(json.dumps(self.rows))
        return econ.decide(dict(self.spec, **extra), "DIRECT", self.root, gates=gates)

    def test_similar_task_and_gate_match(self):
        self.add(.42)
        self.add(-.9, goal="rename "+"x"*80)
        self.assertEqual(self.choose()["samples"], 1)
        self.assertEqual(self.choose()["route"], "SINGLE")
        for result in (self.choose(gates=True), self.choose(goal="atomic "+self.spec["goal"]),
                       self.choose(context=["a", "b", "c"])):
            self.assertEqual(result["route"], "DIRECT")
            self.assertEqual(result["samples"], 0)
        self.assertEqual(self.choose(independent=True)["route"], "TEAM")
        self.assertEqual(self.choose(goal="CTest")["route"], "DIRECT")

    def test_rejection_and_older_overrun(self):
        self.add(-2, accepted=False)
        self.add(.55)
        self.assertEqual(self.choose()["reason"], "recent quality rejection")
        self.add(.55)
        self.assertLess(self.choose()["score_pct"], 0)
        self.assertEqual(self.choose()["route"], "DIRECT")

    def test_nearest_five_tie_break_and_repair(self):
        self.add(-4)
        for _ in range(5):
            self.add(.28)
        self.assertEqual(self.choose()["samples"], 5)
        self.assertEqual(self.choose()["route"], "SINGLE")
        self.assertEqual(self.choose()["repair_limit"], 0)
        self.add(.8, accepted=False)
        self.assertEqual(self.choose()["route"], "DIRECT")

    def test_recent_nearby_rejection_not_hidden_by_older_exact_matches(self):
        for _ in range(5):
            self.add(.6)
        self.add(.8, accepted=False, context=1)
        self.assertEqual(self.choose()["reason"], "recent quality rejection")

    def test_c11_multi_uses_default_worker_history(self):
        self.add(.2, accepted=False)["scope"] = "c11-multi"
        self.choose()
        spec = dict(self.spec, sources=["a.c", "b.c"], test="tests/new.c", regression="tests/base.c")
        self.assertEqual(econ.decide(spec, "SINGLE", self.root)["route"], "DIRECT")
        spec["independent"] = True
        self.assertEqual(econ.decide(spec, "SINGLE", self.root)["route"], "TEAM")

    def test_one_slow_case(self):
        self.add(.31, delay=4.1)
        self.assertEqual(self.choose()["threshold_pct"], 35)
        self.assertEqual(self.choose()["route"], "DIRECT")

    def test_legacy_backfill_is_local(self):
        row = self.add(.41)
        del row["features"]
        folder = self.root/"run-1"
        folder.mkdir()
        job = dict(goal=self.spec["goal"], tasks={"src/u.py": "s", "tests/new.py": "t"},
                   baseline_test="tests/base.py", inputs={"tests/base.py": "", "src/u.py": ""})
        (folder/"request.json").write_text(json.dumps(dict(job=job)))
        self.assertEqual(self.choose()["route"], "SINGLE")
        self.assertNotIn("features", json.loads((self.root/"economy.json").read_text())["run-1"])
        self.assertNotIn("xxxx", json.dumps(econ.job_profile(job)))
        self.assertEqual(self.choose(goal="protocol "+"x"*80)["samples"], 0)

    def test_forward_replay_only_uses_earlier_neighbors(self):
        self.add(.2)
        self.add(.41)
        self.add(.6, goal="queue "+"x"*80)
        self.choose()
        stats = econ.routing_stats(self.root)
        self.assertEqual((stats["forward_matches"], stats["unscored"]), (1, 2))
        loose, normal, strict = stats["thresholds"]
        self.assertEqual(loose["mean_saved_pct"], 41)
        self.assertEqual(normal["delegated"] + strict["delegated"], 0)

    def test_rejection_no_positive_credit(self):
        self.add(.51)
        self.add(.7, accepted=False)
        self.choose()
        normal = econ.routing_stats(self.root)["thresholds"][1]
        self.assertEqual((normal["quality_misses"], normal["mean_saved_pct"]), (1, 0))

    def test_cache_skew_cannot_buy_a_promotion(self):
        def arm(cost, first):
            return dict(uncached_plus_output=cost, first_uncached_input=first,
                        input_tokens=100, output_tokens=10, seconds=1)
        a, b = arm(100, 65), arm(40, 10)
        result = compare(a,b)
        self.assertEqual(result["reduction_percent"]["uncached_plus_output"], 60)
        self.assertEqual(result["equal_start_saved_pct"], 5)
        self.add(.6)["equal_start_saved"] = equal_start(a,b)
        self.assertEqual(self.choose()["route"], "DIRECT")
        self.assertIsNone(equal_start({},b))
        self.assertEqual(econ._gain(dict(saved=-.3, equal_start_saved=.2, accepted=True)), -.3)

    def cpp(self, mode, gain, *, pair=False, risk=False, accepted=True):
        goal=("atomic " if risk else "")+self.spec["goal"]
        row=self.add(gain,goal=goal,accepted=accepted)
        row.update(scope="pair" if pair else "multi", mode=mode,
                   features=econ.profile(goal,0,True,False))
        self.spec.update(headers=["include/a.hpp"],sources=["src/a.cpp" if pair else "src/b.cpp"],
                         regression="tests/base.cpp",test="tests/new.cpp")
        (self.root/"economy.json").write_text(json.dumps(self.rows))
        return econ.decide(dict(self.spec,goal=goal),"TEAM",self.root)

    def test_pair_uses_team_verdict_before_falling_back(self):
        self.assertEqual(self.cpp("TEAM",.7,pair=True,accepted=False)["route"],"DIRECT")

    def test_multi_requires_repeated_single_evidence(self):
        self.assertEqual(self.cpp("SINGLE",.45)["route"],"TEAM")
        self.assertEqual(self.cpp("SINGLE",.45)["route"],"SINGLE")
        self.assertEqual(self.cpp("TEAM",.60)["route"],"TEAM")
        self.assertEqual(self.cpp("TEAM",.45)["route"],"TEAM")
        self.assertEqual(self.choose(independent=True)["route"],"TEAM")

    def test_multi_no_downgrade_for_risk_or_quality_stop(self):
        for _ in range(2):
            self.assertEqual(self.cpp("SINGLE",.65,risk=True)["route"],"TEAM")
        self.cpp("SINGLE",.7)
        self.cpp("SINGLE",.7)
        self.assertEqual(self.cpp("TEAM",.5,accepted=False)["route"],"DIRECT")

    def test_replay_never_credits_unobserved_mode(self):
        self.cpp("SINGLE",.6)
        self.cpp("SINGLE",.6)
        self.cpp("TEAM",.4)
        self.cpp("SINGLE",.6)
        replay=econ.routing_stats(self.root)
        self.assertEqual(replay["forward_matches"],1)
        self.assertEqual(replay["thresholds"][1]["mean_saved_pct"],60)
        self.assertEqual(sum(replay["unscored_reasons"].values()),3)

    def test_test_output_lesson(self):
        from agenthub_orchestration.lean_lessons import lessons
        self.assertIn("test-output",lessons("诊断 CTest 测试摘要"))
        self.assertNotIn("test-output",lessons("fix queue"))

    def test_risky_pair_keeps_review_and_tie_prefers_team(self):
        self.assertEqual(self.cpp("SINGLE",.9,pair=True,risk=True)["route"],"TEAM")
        self.assertEqual(self.cpp("SINGLE",.5,pair=True)["route"],"SINGLE")
        choice=self.cpp("TEAM",.5,pair=True)
        self.assertEqual(choice["route"],"TEAM")
        self.assertEqual(choice["margins_pct"],{"TEAM":25,"SINGLE":25})

    def test_single_rejection_does_not_trigger_unmeasured_team(self):
        self.assertEqual(self.cpp("SINGLE",.6,accepted=False)["route"],"DIRECT")
