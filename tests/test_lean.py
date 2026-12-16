import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

from agenthub_orchestration.lean import Pool, execute, routes, TransportError


class LeanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "run"
        self.folder.mkdir()
        self.call = Mock(return_value='{"content":"ok"}')
        self.pool = Pool(self.folder, 5, call=self.call)
        self.job = dict(goal="write", outputs=["a.txt"], tasks={"a.txt": "write ok"}, review=False)

    def test_cooldown_across_runs(self):
        self.call.side_effect = [TransportError("429"), '{"content":"good"}', '{"content":"again"}']
        execute(self.job, self.pool)
        other = self.folder.parent / "second"
        other.mkdir()
        execute(self.job, Pool(other, 1, call=self.call))
        self.assertEqual([c.args[0] for c in self.call.call_args_list], ["intl","intl","intl"])
        self.assertEqual([c.args[1] for c in self.call.call_args_list],
                         ["hy4flash-free","deepseek-v4.1-flash","deepseek-v4.1-flash"])
        self.assertEqual((other/"candidate/a.txt").read_text(), "again")

    def test_question(self):
        self.job.pop("tasks")
        self.job["worker_plan"] = True
        self.call.return_value = '{"question":"which format?"}'
        self.assertEqual(execute(self.job,self.pool)["status"], "QUESTION")
        self.assertFalse((self.folder/"candidate").exists())

    def test_budget_parallel(self):
        self.pool.limit = 1
        self.job["outputs"].append("b.txt")
        self.job["tasks"]["b.txt"] = "b"
        with self.assertRaisesRegex(RuntimeError, "cap"):
            execute(self.job,self.pool)
        self.assertEqual(self.call.call_count,1)

    def test_repair(self):
        self.job["check"] = [sys.executable,"-c","from pathlib import Path; assert Path('a.txt').read_text()=='ok'"]
        self.call.side_effect = ['{"content":"wrong"}','<<<<<<< SEARCH\nwrong\n=======\nok\n>>>>>>> REPLACE\n<<<END>>>']
        result = execute(self.job,self.pool)
        self.assertEqual(result["repairs"],1)
        self.assertIn("AssertionError", json.loads(self.call.call_args.args[2])["feedback"])
        self.assertEqual(result["status"],"CHECK_EXIT_ZERO")

    def test_review_separate(self):
        self.call.side_effect = ['{"content":"a"}',TransportError("429"),'{"ok":true}']
        self.job["review"] = True
        self.assertTrue(execute(self.job,self.pool)["reviewed"])
        self.assertNotEqual(self.call.call_args_list[0].args[:2],self.call.call_args.args[:2])

    def test_invalid(self):
        self.call.side_effect = ["quota", '{"content":""}', '{"content":"ok"}']
        self.assertEqual(execute(self.job,self.pool)["status"],"CANDIDATE")
        self.assertEqual(self.call.call_count,3)

    def test_priority(self):
        self.assertEqual(routes("simple",12,[12],None)[0],("cn","deepseek-v4.1-flash"))
        self.assertEqual(routes("complex",13,[],"gemini")[0][0],"agy")
        self.assertEqual(routes("simple",13,[],"gemini")[0],("cn","hy4flash"))
        self.assertEqual(routes("simple",13,[],None)[-1][0],"opencode")

    def test_scope(self):
        for outputs in [["../bad"],["a","A"],["a","a"]]:
            with self.assertRaises(ValueError):
                execute(dict(self.job, outputs=outputs),self.pool)
        self.call.assert_not_called()

    def test_failed_review(self):
        self.call.side_effect = ['{"content":"a"}','{"ok":false,"reason":"bad"}',
            '<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE\n<<<END>>>','{"ok":false,"reason":"bad"}']
        self.assertEqual(execute(dict(self.job,review=True),self.pool)["status"],"FAILED")
        self.assertEqual(self.call.call_count,4)
