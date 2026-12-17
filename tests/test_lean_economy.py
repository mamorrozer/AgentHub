import json
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_economy as econ, lean_submit, lean_transport
from agenthub_orchestration.lean_schedule import Schedule


class Economy(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.spec=dict(goal="a"*90,headers=["include/a.hpp"],regression="tests/b.cpp")
        self.run="run-test"
        d=self.root/self.run
        d.mkdir()
        job=dict(tasks={"include/a.hpp":"implementation","tests/new.cpp":"test"},baseline_test="tests/b.cpp")
        (d/"request.json").write_text(json.dumps(dict(job=job)))
        (d/"summary.json").write_text('{"status":"CHECK_EXIT_ZERO"}')

    def learn(self,cost,accepted=True):
        totals=dict(direct=dict(uncached_plus_output=100,seconds=1),
                    delegated=dict(uncached_plus_output=cost,seconds=2))
        with patch.object(lean_submit,"receipt",return_value=dict(status="CHECK_EXIT_ZERO",mode="SINGLE")):
            return econ.learn(self.root,self.run,"a"*32,"b"*32,totals,accepted)

    def choose(self,**kw):
        return econ.decide(dict(self.spec,**kw),"DIRECT",self.root)

    def test_accepted_rejected_and_idempotent(self):
        self.assertEqual(self.choose()["route"],"DIRECT")
        self.learn(60)
        self.learn(60)
        self.assertEqual(self.choose()["samples"],1)
        self.assertEqual(self.choose()["route"],"SINGLE")
        self.assertEqual(self.choose(independent=True)["route"],"TEAM")
        self.assertEqual(self.choose(goal="typo")["route"],"DIRECT")
        self.learn(60,False)
        self.assertEqual(self.choose()["route"],"DIRECT")

    def test_stop_repairs_and_avoid_overhead(self):
        self.learn(72)
        self.assertEqual(self.choose()["repair_limit"],0)
        self.learn(105)
        self.assertEqual(self.choose()["route"],"DIRECT")

    def test_interrupted_takeover_is_accounted_but_never_training_data(self):
        summary=self.root/self.run/"summary.json"
        summary.unlink()
        with self.assertRaises(ValueError):
            self.learn(40)
        totals=dict(direct=dict(uncached_plus_output=100,seconds=1),
                    delegated=dict(uncached_plus_output=40,seconds=2))
        econ.learn(self.root,self.run,"a"*32,"b"*32,totals,False,takeover=True)
        raw=json.loads((self.root/"economy.json").read_text())[self.run]
        self.assertNotIn("saved",raw)
        self.assertEqual(econ.run_stats(self.root)["comparisons"],{"takeover":1})
        stats=econ.routing_stats(self.root)
        self.assertEqual(stats["interrupted"]["delegated"]["uncached_plus_output"],40)
        self.assertNotIn("observed_saved_pct",stats["interrupted"])
        self.assertEqual((stats["paired"]["pairs"], self.choose()["available"]),(0,0))
        summary.write_text('{"status":"CHECK_EXIT_ZERO"}')
        self.learn(40)
        stats=econ.routing_stats(self.root)
        self.assertEqual((stats["interrupted"]["pairs"],stats["paired"]["pairs"]),(0,1))
        updated=json.loads((self.root/"economy.json").read_text())[self.run]
        self.assertGreater(updated["sequence"],raw["sequence"])

    def test_weighted_shadow_direct_rejections_and_partial_counters(self):
        def arm(n, first):
            return dict(uncached_plus_output=n,first_uncached_input=first)
        row=dict(direct=arm(100,70),delegated=arm(50,10),accepted=True)
        self.assertEqual(econ._weighted_shadow([(row,True)],10)["saved_pct"],-10)
        row["delegated"]=arm(20,10)
        self.assertEqual(econ._weighted_shadow([(row,True),(row,False)],10)["saved_pct"],10)
        row["accepted"]=False
        self.assertEqual(econ._weighted_shadow([(row,True)],0)["saved_pct"],0)
        row["delegated"]=arm(20,None)
        self.assertIsNone(econ._weighted_shadow([(row,True)],0))

    def test_weighted_shadow_never_changes_selection_or_thresholds(self):
        rows={}
        def add(a,b):
            def arm(cost):
                return dict(uncached_plus_output=cost,first_uncached_input=100)
            rows[str(len(rows))]=dict(scope="one",mode="SINGLE",sequence=len(rows),
                features=econ.profile(self.spec["goal"],0,True,False),accepted=True,
                direct=arm(a),delegated=arm(b),saved=1-b/a,equal_start_saved=1-b/a,time_ratio=1)
            (self.root/"economy.json").write_text(json.dumps(rows))
        add(2000,1000)
        add(2000,1000)
        self.assertFalse(self.choose()["weighted_shadow"]["direction_conflict"])
        add(20000,28000)
        plan=self.choose()
        self.assertEqual((plan["route"],plan["score_pct"],plan["threshold_pct"]),("SINGLE",20,15))
        self.assertEqual(plan["weighted_shadow"],dict(saved_pct=-25,direction_conflict=True))
        replay=econ.routing_stats(self.root)["thresholds"][1]
        self.assertEqual((replay["mean_saved_pct"],replay["weighted_shadow"]["saved_pct"]),(5,-31.82))
        self.assertTrue(replay["weighted_shadow"]["direction_conflict"])
        rows["0"].pop("direct")
        (self.root/"economy.json").write_text(json.dumps(rows))
        self.assertIsNone(self.choose()["weighted_shadow"])

    def test_single_honors_repair_cap_and_never_claims_independent_review(self):
        from agenthub_orchestration import lean_native as native
        from agenthub_orchestration.lean import run
        for cap in [0,1]:
            folder=self.root/("run-single"+str(cap))
            folder.mkdir()
            calls=[]
            def fake(work, model, prompt, timeout):
                calls.append(model)
                (work/"module").write_text("good" if len(calls)>1 else "bad")
                return "done", {}
            job=dict(goal="module",harness="native",mode="SINGLE",max_repairs=cap,
                     baseline_test="original",workers=["doubao-dsflash"],
                     inputs={"original":"keep","module":"old"},tasks={"module":"change"},
                     leader_plan=dict(strategy="api",risks="risk",acceptance="cmd"),
                     check=[sys.executable,"-c","from pathlib import Path;assert Path('module').read_text()=='good'"])
            with patch.object(native,"launch",fake):
                row=run(folder,job,limit=1+cap)
            self.assertEqual(len(calls),1+cap)
            self.assertEqual(row["status"],"CHECK_EXIT_ZERO" if cap else "FAILED",row)
            if cap:
                self.assertFalse(row["reviewed"])
                self.assertFalse((folder/"review-1.json").exists())

    def test_parallel_lanes_share_limit(self):
        db=Schedule(self.root/"schedule.db")
        for _ in range(2):
            self.assertTrue(db.claim("doubao","m","complex",second_lane=True))
        self.assertIsNone(db.claim("doubao","m","review",second_lane=True))
        self.assertTrue(db.claim("intl","m","simple",second_lane=True))
        self.assertIsNone(db.claim("intl","m","simple",second_lane=True))

    def test_intl_display_label(self):
        with patch("http.client.HTTPConnection") as cls:
            conn=cls.return_value
            conn.request.side_effect=ValueError("stop")
            with self.assertRaises(ValueError):
                lean_transport._chat("intl","deepseek-v4.1-flash (intl, free)","hello",5)
            self.assertEqual(json.loads(conn.request.call_args.args[2])["model"],"deepseek-v4.1-flash")
