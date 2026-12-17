from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from agenthub_orchestration.lean import run
from agenthub_orchestration.lean_managed import _client_path, workflow
from agenthub_orchestration.lean_transport import TransportError


class Integration(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "run-demo"
        self.path.mkdir()
        self.job = dict(goal="write", outputs=["x"], review=False, worker_plan=True)

    def test_managed_client_requires_explicit_configuration(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(_client_path())

    def test_managed_client_environment_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = Path(tmp) / "ah.py"
            client.write_text("# fixture\n", encoding="utf-8")
            with patch.dict(os.environ, {"AGENTHUB_LEAN_CLIENT": str(client)}):
                self.assertEqual(_client_path(), client)

    def test_restart_reuses_plan_and_budget(self):
        call = Mock(side_effect=['{"tasks":{"x":"a"}}', TransportError("auth"),
                                 TransportError("429"), TransportError("429")])
        self.assertEqual(run(self.path, self.job, 6, call=call)["status"],"BLOCKED")
        self.assertEqual(call.call_count,4)
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.path.parent/"cooldown.sqlite")) as db, db:
            db.execute("UPDATE cooldown SET until=0")
        call = Mock(return_value='{"content":"ok"}')
        result = run(self.path, call=call)
        self.assertEqual((result["attempts"],result["remaining"]),(5,1))
        self.assertEqual(run(self.path, call=call),result)
        call.assert_called_once()
        self.assertEqual(json.loads((self.path/"budget.json").read_text())["consumed"],5)

    def test_uncertain_no_replay(self):
        call = Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            run(self.path,self.job,call=call)
        self.assertIn("uncertain",run(self.path,call=call)["reason"])
        call.assert_called_once()

    def test_goal_only(self):
        call=Mock(side_effect=['{"tasks":{"src/a.c":"function"}}','{"content":"ok"}','{"ok":true}'])
        self.assertEqual(run(self.path,dict(goal="write code", worker_plan=True),call=call)["outputs"],["src/a.c"])

    def test_managed_no_fallback(self):
        rpc=Mock(return_value=dict(ok=False,status="BLOCKED",reason_code="OWNER_LEASE_REQUIRED"))
        result=workflow(self.path,self.job,"gemini-4-hydrogen-low",rpc)
        self.assertEqual(result["reason_code"],"OWNER_LEASE_REQUIRED")
        self.assertTrue(rpc.call_args.args[-1]["dry_run"])
        rpc.assert_called_once()

    def test_no_expensive_default(self):
        rpc=Mock(return_value=dict(ok=True,status="READY"))
        self.assertEqual(workflow(self.path,self.job,rpc=rpc)["status"],"BLOCKED")
        rpc.assert_called_once()

    def test_resume_managed(self):
        (self.path/"managed.json").write_text("{}")
        (self.path/"managed.log").write_text("run_id=abc\n")
        rpc=Mock(return_value=dict(status="COMPLETED"))
        self.assertEqual(workflow(self.path,rpc=rpc)["status"],"COMPLETED")
        rpc.assert_called_once_with(self.path,"ah_task_status",dict(run_id="abc",include_stages=False))

    def test_dependencies_and_repair_route(self):
        job=dict(goal="write", outputs=["b","a"], tasks={"a":"header","b":"body"},
                 depends_on={"b":["a"]}, review=False)
        call=Mock(side_effect=['{"content":"header"}','{"content":"body"}'])
        self.assertEqual(run(self.path,job,call=call)["status"],"CANDIDATE")
        self.assertEqual(json.loads(call.call_args.args[2])["inputs"]["a"],"header")

    def test_reject_cycle_before_call(self):
        call=Mock()
        self.assertEqual(run(self.path,dict(self.job,depends_on={"x":["x"]}),call=call)["status"],"BLOCKED")
        call.assert_not_called()

    def test_no_implicit_planning(self):
        call = Mock()
        self.assertEqual(run(self.path, {"goal":"just a goal"},call=call)["status"], "PLAN_REQUIRED")
        call.assert_not_called()

    def test_leader_contract(self):
        leader = dict(strategy="compare", risks="negative values", acceptance="all boundaries")
        job = dict(goal="sign", tasks={"sign.c":"implement signum"}, leader_plan=leader,
                   inputs={"checks.c":"DO_NOT_SEND", "api.h":"public_api"},private_inputs=["checks.c"])
        call = Mock(return_value='{"content":"candidate"}')
        summary = run(self.path, job, call=call)
        self.assertEqual(summary["final_review"], "REQUIRED")
        self.assertFalse(summary["reviewed"])
        call.assert_called_once()
        payload = json.loads(call.call_args.args[2])
        self.assertEqual(payload["leader_plan"],leader)
        self.assertEqual(payload["inputs"],{"api.h":"public_api"})
        self.assertEqual((self.path/"candidate/checks.c").read_text(),"DO_NOT_SEND")

    def test_hide_check_feedback(self):
        import sys
        leader = dict(strategy="a", risks="b", acceptance="c")
        job = dict(goal="test",tasks={"a":"write"},leader_plan=leader,inputs={"test":"hidden"},
                   private_inputs=["test"],check=[sys.executable,"-c","print('secret failure');exit(1)"])
        call = Mock(side_effect=['{"content":"candidate"}',
            '<<<<<<< SEARCH\ncandidate\n=======\nfixed\n>>>>>>> REPLACE\n<<<END>>>'])
        self.assertEqual(run(self.path,job,call=call)["status"],"FAILED")
        self.assertEqual(call.call_count,2)
        self.assertNotIn("secret failure",call.call_args.args[2])

    def test_explicit_review_still_required(self):
        leader = dict(strategy="a", risks="b", acceptance="c")
        job = dict(goal="test",tasks={"a":"write"},leader_plan=leader,review=True)
        call = Mock(return_value='{"content":"candidate"}')
        self.assertEqual(run(self.path,job,limit=1,call=call)["status"],"BLOCKED")

    def test_incomplete_plan(self):
        call=Mock()
        self.assertEqual(run(self.path,dict(goal="g",leader_plan={},tasks={"a":"b"}),call=call)["status"],"BLOCKED")
        call.assert_not_called()
