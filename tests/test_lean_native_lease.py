"""Native lease and quota integration, isolated from provider processes."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_native, lean_schedule
from agenthub_orchestration.lean import run


class NativeLease(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root/"cooldown.sqlite"
        self.schedule = lean_schedule.Schedule(self.db)
        self.clock = self.enterContext(patch("time.time", return_value=1000))

    def test_crashed_controller_releases_lock_not_credit_or_lease(self):
        folder = self.root/"run-crash"
        folder.mkdir()
        self.schedule.snapshot.write_text(json.dumps({"doubao":dict(
            observed_at=999,expires_at=3000,remaining=3)}))
        child = """import os,sys,tempfile
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from agenthub_orchestration import lean,lean_native
import time
time.time=lambda:1000
folder=Path(sys.argv[2])
tempfile.tempdir=str(folder.parent)
lean_native.launch=lambda *args:os._exit(23)
job=dict(goal="fixture",harness="native",native_timeout=900,workers=["doubao-dsflash"],
         leader_plan=dict(strategy="api",risks="overflow",acceptance="test"),
         inputs={"unit":"old"},tasks={"unit":"fix"},check=[sys.executable,"-V"])
lean.run(folder,job,limit=3)
"""
        result = subprocess.run([sys.executable,"-I","-B","-c",child,
                                 str(Path(lean_native.__file__).resolve().parents[1]),str(folder)],timeout=15)
        self.assertEqual(result.returncode,23)
        event, = json.loads((folder/"attempts.json").read_bytes())
        self.assertEqual(event["status"],"started")
        self.clock.return_value=1899
        with lean_native.native_lane(self.root,"doubao",False,0) as lane:
            self.assertEqual(lane,event["lane"])
            self.assertIsNone(self.schedule.claim("doubao","a","complex",second_lane=True,
                                                  native_timeout=900,lane=lane))
        def other(slot):
            return lean_schedule.Schedule(self.db).claim("doubao","b","complex",
                second_lane=True,native_timeout=720,lane=slot)
        self.assertTrue(other(lane+"-single"))
        self.clock.return_value=1960
        self.assertTrue(other(lane))
        self.clock.return_value=2900
        self.assertIsNone(other(lane))
        with patch.object(lean_native,"launch") as worker:
            row = run(folder)
            self.assertEqual((row["status"],row["attempts"],row["remaining"]),("BLOCKED",1,2))
            self.assertIn("already charged",row["reason"])
            worker.assert_not_called()

    def test_lifetime_evidence_does_not_change_daily_ranking(self):
        s=self.schedule
        ticket=s.claim("doubao","m","plan",native_timeout=720,lane="doubao-native")
        self.clock.return_value=1720
        self.assertFalse(s.expire_design(ticket))
        self.assertIsNone(s.claim("doubao","n","plan"))
        self.assertTrue(s.finish(ticket,"ok",720))
        self.assertFalse(s.finish(ticket,"timeout",720))
        s.verdict([dict(ticket=ticket,path="a",status="ok")],"test",True,["a"])
        self.clock.return_value+=86401
        row,=s.health()
        self.assertEqual((row["checked_lifetime"],row["passed_lifetime"]),(1,1))
        self.assertEqual((row["attempts"],row["checked"],row["degraded_by"]),(0,0,[]))
        routes=[("cn","n"),("doubao","m")]
        self.assertEqual(s.order("plan",routes),routes)

    def test_local_timeout_is_not_an_edit_request(self):
        from unittest.mock import Mock
        folder=self.root/"run-text"
        folder.mkdir()
        job=dict(goal="edit",leader_plan=dict(strategy="contract",risks="edge",acceptance="test"),
                 tasks={"file":"fix"},inputs={"file":"old\n"},edit_ranges={"file":[1,1]},
                 check=[sys.executable,"-V"],max_repairs=1)
        worker=Mock(return_value="<<<FILE>>>\nnew\n<<<END>>>")
        with patch("agenthub_orchestration.lean.verify",return_value=dict(status="TIMEOUT",exit_code=124)):
            for row in (run(folder,job,call=worker),run(folder,call=worker)):
                self.assertEqual((row["status"],row["attempts"]),("BLOCKED",1))
        worker.assert_called_once()

    def test_prior_uncertain_launch_blocks_run_even_if_next_prompt_differs(self):
        from unittest.mock import Mock
        for status in ("started","timeout"):
            folder=self.root/("run-"+status)
            folder.mkdir()
            (folder/"attempts.json").write_text(json.dumps([dict(key="prior",role="plan",status=status)]))
            job=dict(goal="edit",leader_plan=dict(strategy="contract",risks="edge",acceptance="test"),
                     tasks={"file":"fix"},inputs={"file":"old\n"},edit_ranges={"file":[1,1]})
            worker=Mock(return_value="<<<FILE>>>\nnew\n<<<END>>>")
            row=run(folder,job,call=worker)
            self.assertEqual((row["status"],row["attempts"]),("BLOCKED",1))
            worker.assert_not_called()

    def test_new_single_uses_free_lane_after_unconfirmed_exit(self):
        self.schedule.snapshot.write_text(json.dumps({"doubao":dict(
            observed_at=999,expires_at=3000,remaining=2)}))
        orphan = self.schedule.claim("doubao","m","complex",second_lane=True,
                                     native_timeout=720,lane="doubao-native-single")
        self.assertTrue(orphan)
        folder = self.root/"run-new"
        folder.mkdir()
        job = dict(goal="module", harness="native", mode="SINGLE", max_repairs=0,
                   baseline_test="old", workers=["doubao-dsflash"],
                   inputs={"old":"keep","module":"old"}, tasks={"module":"change"},
                   leader_plan=dict(strategy="api",risks="risk",acceptance="check"),
                   check=[sys.executable,"-c","from pathlib import Path;assert Path('module').read_text()=='ok'"])
        def edit(work,*args):
            (work/"module").write_text("ok")
            return "done", {}
        with patch.object(lean_native,"launch",side_effect=edit) as worker:
            result = run(folder,job,limit=1)
            self.assertEqual(result["status"],"CHECK_EXIT_ZERO",result)
            self.assertEqual(run(folder),result)
            worker.assert_called_once()
        event, = json.loads((folder/"attempts.json").read_bytes())
        self.assertEqual(event["lane"],"doubao-native")
        self.assertEqual(self.schedule.leased_lanes("doubao"), {"doubao-native-single"})
        self.clock.return_value=1900
        self.assertEqual(self.schedule.leased_lanes("doubao"),set())
        self.assertIsNone(self.schedule.claim("doubao","m","complex"))
