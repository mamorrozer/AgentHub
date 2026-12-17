import json
from pathlib import Path
import tempfile
import unittest

from agenthub_orchestration import lean_economy as econ


class Evidence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.spec = dict(goal="count " * 14, sources=["src/x.py"],
                         regression="tests/t.py", test="tests/n.py")
        self.rows = {}

    def add(self, accepted=True, **kw):
        n = len(self.rows)
        row = dict(sequence=n, mode="SINGLE", scope="py-one", accepted=accepted,
                   features=econ.profile(self.spec["goal"], 0, False, False),
                   saved=.6, time_ratio=1)
        row.update(kw)
        self.rows[str(n)] = row
        (self.root/"economy.json").write_text(json.dumps(self.rows))

    def decide(self):
        return econ.decide(self.spec,"SINGLE",self.root)

    def test_cold_start_and_shadow_use_same_risk(self):
        self.assertEqual(self.decide()["basis"],"fallback")
        self.add()
        self.assertEqual(self.decide()["basis"],"measured")
        self.spec["goal"] += "线程安全"
        self.assertEqual(econ.shadow(self.spec,"SINGLE")["route"],"DIRECT")

    def test_rejected_pair_cannot_earn_positive_savings(self):
        def arm(cost):
            return dict(uncached_plus_output=cost,first_uncached_input=10)
        row = dict(accepted=False, direct=arm(100), delegated=arm(30))
        data = econ.paired_cost([row])
        self.assertEqual(data["delegated"]["uncached_plus_output"],30)
        self.assertEqual(data["observed_saved_pct"],0)
        self.assertEqual(data["equal_start"]["saved_pct"],0)

    def test_incomplete_rows_never_promote_or_break_router(self):
        self.add(features={"size":0})
        self.add(time_ratio=None)
        self.add(stage="project_ctest")
        self.assertEqual(self.decide()["samples"],0)
        self.assertEqual(econ.routing_stats(self.root)["invalid_records"],3)

    def test_partial_cost_history_never_contributes_weighted_credit(self):
        self.add()
        self.add()
        replay=econ.routing_stats(self.root)
        self.assertEqual(replay["paired"]["missing"],2)
        self.assertIsNone(replay["thresholds"][1]["weighted_shadow"])
        self.assertEqual(replay["thresholds"][1]["delegated"],1)

    def test_mandatory_review_cannot_promote_optional_team(self):
        self.add(mode="TEAM",scope="pair",independent=True)
        self.add(mode="TEAM",scope="pair")
        replay=econ.routing_stats(self.root)
        self.assertEqual(replay["forward_matches"],0)
        self.assertEqual(replay["unscored_reasons"]["independent"],1)

    def test_contradictory_acceptance_cannot_promote(self):
        self.add(controller="BLOCKED")
        self.add(outcome="takeover")
        self.add(controller="FAILED")
        self.assertEqual(self.decide()["samples"],0)
        self.assertEqual(econ.routing_stats(self.root)["invalid_records"],3)

    def test_legacy_arm_counters_are_recomputed_in_memory(self):
        self.add(direct={"uncached_plus_output":100,"first_uncached_input":80},
                 delegated={"uncached_plus_output":40,"first_uncached_input":10})
        self.assertEqual(self.decide()["route"],"DIRECT")
        self.assertNotIn("equal_start_saved",json.loads((self.root/"economy.json").read_text())["0"])

    def test_legacy_runner_up_does_not_relabel_measured_winner(self):
        self.spec.update(sources=["src/x.cpp"],headers=["include/x.hpp"],test="tests/test_x.cpp")
        self.add(mode="TEAM",scope="pair",features=None,saved=.3)
        self.add(scope="pair",features=econ.profile(self.spec["goal"],0,True,False))
        plan=econ.decide(self.spec,"TEAM",self.root)
        self.assertEqual((plan["route"],plan["basis"]),("SINGLE","measured"))
