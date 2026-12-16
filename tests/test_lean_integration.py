from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import Mock

from agenthub_orchestration.lean import run
from agenthub_orchestration.lean_managed import workflow
from agenthub_orchestration.lean_transport import TransportError


class Integration(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "run-demo"
        self.path.mkdir()
        self.job = dict(goal="write", outputs=["x"], review=False)

    def test_restart_reuses_plan_and_budget(self):
        call = Mock(side_effect=['{"tasks":{"x":"a"}}', TransportError("429"),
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
        self.assertEqual(run(self.path,dict(goal="write code"),call=call)["outputs"],["src/a.c"])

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
