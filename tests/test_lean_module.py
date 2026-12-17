import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

from agenthub_orchestration.lean import run
from agenthub_orchestration.lean_module import parse_bundle
from agenthub_orchestration.lean_transport import TransportError


def block(name, text):
    return f"<<<FILE {name}>>>\n{text}\n<<<END>>>\n"


class ModuleTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / "run-test"
        self.folder.mkdir()
        self.job = dict(module=True, goal="test",
                        leader_plan=dict(strategy="api", risks="empty", acceptance="check"),
                        tasks={"a": "add", "b": "edit"},
                        inputs={"b": "prefix_secret\nold\nsuffix_secret\n", "hidden": "never_send"},
                        edit_ranges={"b": [2, 2]}, private_inputs=["hidden"],
                        check=[sys.executable, "-c", "pass"])

    def test_reviewer_targets_and_scopes(self):
        calls = Mock(side_effect=[block("a", "x")+block("b", "y"),
                                  '{"ok":false,"reason":"bug","targets":["b"]}',
                                  block("b", "fixed"), '{"ok":true}'])
        row = run(self.folder, self.job, call=calls)
        self.assertEqual(row["status"], "CHECK_EXIT_ZERO", row)
        self.assertEqual(row["repairs"], 1)
        self.assertTrue(row["reviewed"])
        self.assertEqual((self.folder/"candidate/b").read_text(), "prefix_secret\nfixed\nsuffix_secret\n")
        self.assertEqual(json.loads(calls.call_args_list[2].args[2])["outputs"], ["b"])
        for call in calls.call_args_list:
            self.assertNotIn("_secret", call.args[2])
            self.assertNotIn("never_send", call.args[2])
        self.assertNotEqual(calls.call_args_list[0].args[:2], calls.call_args.args[:2])

    def test_split_and_resume(self):
        calls = Mock(side_effect=[TransportError("truncated"), block("a", "impl"),
                                  block("b", "tests"), '{"ok":true}'])
        row = run(self.folder, self.job, limit=4, call=calls)
        self.assertEqual(row["status"], "CHECK_EXIT_ZERO", row)
        self.assertEqual(json.loads(calls.call_args_list[2].args[2])["inputs"]["a"], "impl\n")
        self.assertEqual(run(self.folder, call=calls), row)
        self.assertEqual(calls.call_count, 4)

    def test_cap(self):
        calls = Mock(side_effect=[TransportError("truncated"), block("a", "impl")])
        row = run(self.folder, self.job, limit=2, call=calls)
        self.assertEqual(row["status"], "BLOCKED")
        self.assertEqual(calls.call_count, 1)

    def test_malformed_bundle(self):
        for raw in [block("a", "x"), block("a", "x")*2, block("../x", "y"), block("a", "")]:
            with self.assertRaises(ValueError):
                parse_bundle(raw, ["a", "b"], {})

    def test_stop_after_two_truncations_and_do_not_relaunch(self):
        calls = Mock(side_effect=TransportError("truncated"))
        row = run(self.folder, self.job, limit=7, call=calls)
        self.assertEqual(row["status"], "BLOCKED")
        self.assertEqual(calls.call_count, 2)
        self.assertNotEqual(calls.call_args_list[0].args[:2], calls.call_args_list[1].args[:2])
        run(self.folder, call=calls)
        self.assertEqual(calls.call_count, 2)

    def test_two_file_batches_and_hashes(self):
        import hashlib
        self.job["tasks"].update({"c": "unit", "d": "build"})
        self.job["outputs"] = ["a", "b", "c", "d"]
        calls = Mock(side_effect=[block("a","one")+block("b","two"),
                                  block("c","test")+block("d","build"), '{"ok":true}'])
        row = run(self.folder, self.job, limit=3, call=calls)
        self.assertEqual(row["status"], "CHECK_EXIT_ZERO", row)
        self.assertEqual(calls.call_count, 3)
        data = json.loads((self.folder/"module-evidence.json").read_text())
        self.assertEqual(data["sha256"]["a"], hashlib.sha256(b"one\n").hexdigest())
        self.assertEqual(set(data["sha256"]), set("abcd"))
        self.assertTrue(data["reviewed"])

    @unittest.skipUnless(__import__("shutil").which("gcc"), "requires gcc")
    def test_module_repairs_compiler_error_before_review(self):
        self.job.update(inputs={"private.c":"int main(void){return value()!=42;}"},
                        tasks={"api.h":"declare", "impl.c":"implement"},
                        private_inputs=["private.c"], edit_ranges={}, repair_targets=["impl.c"],
                        check=[sys.executable, "-c",
                               "import subprocess as s;s.run(['gcc','-include','api.h','impl.c','private.c','-o','ok.exe'],check=True);s.run(['./ok.exe'],check=True)"])
        calls = Mock(side_effect=[block("api.h","int value(void);") +
                                  block("impl.c","long value(void){return 42;}"),
                                  block("impl.c","int value(void){return 42;}"), '{"ok":true}'])
        row = run(self.folder, self.job, limit=3, call=calls)
        self.assertEqual(row["status"], "CHECK_EXIT_ZERO", row)
        self.assertEqual(row["repairs"], 1)
        repair = json.loads(calls.call_args_list[1].args[2])
        self.assertEqual(repair["outputs"], ["impl.c"])
        self.assertNotIn("private.c", str(repair))

    def test_two_worker_repair_keeps_independent_reviewer(self):
        self.job["workers"]=["intl-deepseek","cn-deepseek"]
        calls=Mock(side_effect=[block("a","x")+block("b","y"),
                                '{"ok":false,"reason":"bug","targets":["a"]}',
                                block("a","fixed"),'{"ok":true}'])
        result=run(self.folder,self.job,limit=4,call=calls)
        self.assertEqual(result["status"],"CHECK_EXIT_ZERO",result)
        routes=[c.args[:2] for c in calls.call_args_list]
        self.assertEqual(routes,[routes[0],routes[1]]*2)
        self.assertNotEqual(routes[0],routes[1])
        self.assertEqual(run(self.folder,call=calls),result)
        self.assertEqual(calls.call_count,4)

    def test_single_eligible_reviewer_never_spent_on_implementation(self):
        self.job["workers"]=["intl-deepseek","cn-deepseek"]
        (self.folder.parent/"workers.json").write_text(json.dumps({
            "cn-deepseek":{"roles":["complex"]}}))
        calls=Mock(side_effect=[block("a","x")+block("b","y"),'{"ok":true}'])
        result=run(self.folder,self.job,limit=2,call=calls)
        self.assertEqual(result["status"],"CHECK_EXIT_ZERO",result)
        self.assertEqual([c.args[0] for c in calls.call_args_list],["cn","intl"])

    def test_impossible_independent_review_costs_no_launch(self):
        self.job["workers"]=["cn-deepseek"]
        calls=Mock(return_value=block("a","x")+block("b","y"))
        result=run(self.folder,self.job,limit=2,call=calls)
        self.assertEqual(result["status"],"BLOCKED")
        calls.assert_not_called()

    def test_split_not_launched_if_second_half_would_consume_review(self):
        calls=Mock(side_effect=[TransportError("truncated"),block("a","x")])
        result=run(self.folder,self.job,limit=3,call=calls)
        self.assertEqual(result["status"],"BLOCKED")
        self.assertEqual(calls.call_count,1)

    def test_missing_check_blocks_before_module_dispatch(self):
        self.job["check"]=["agenthub-absent-check-7094"]
        calls=Mock(return_value=block("a","x")+block("b","y"))
        row=run(self.folder,self.job,call=calls)
        self.assertEqual(row["status"],"BLOCKED")
        self.assertEqual(row["attempts"],0)
        calls.assert_not_called()
