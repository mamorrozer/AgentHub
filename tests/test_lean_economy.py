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
        (d/"summary.json").write_text("{}")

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
