"""Use real subprocesses including Windows anonymous pipes; no model needed."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_cli, lean_native
from agenthub_orchestration.lean import run


class NativeProcess(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder=self.root/"run-task"
        self.folder.mkdir()

    def child(self,src,timeout=10,data=b"secret-message"):
        return lean_cli.process(self.root,[sys.executable,"-c",src],data,timeout)

    def test_no_events_and_bad_args_are_distinct(self):
        with self.assertRaises(lean_cli.NativeFailure) as empty:
            self.child("import sys;print('unstructured');sys.exit(3)")
        self.assertEqual(empty.exception.diagnostics["exit_code"],3)
        self.assertEqual(empty.exception.diagnostics["events"],0)
        row=dict(type="result",subtype="error_during_execution",is_error=True,
                 error=dict(code="invalid_arguments",message="secret-message"))
        with self.assertRaises(lean_cli.NativeFailure) as bad:
            self.child("import sys; print("+repr(json.dumps(row))+");sys.exit(2)")
        self.assertEqual(bad.exception.diagnostics["events"],1)
        self.assertEqual(bad.exception.diagnostics["subtype"],"error_during_execution")
        self.assertEqual(bad.exception.diagnostics["error_code"],"invalid_arguments")
        self.assertNotIn("secret",str(bad.exception))

    def test_nested_errors(self):
        for row in [{"errors":[{"code":"invalid_arguments"}]},
                    {"result":{"error":{"code":"invalid_arguments"}}}]:
            with self.assertRaises(lean_cli.NativeFailure) as e:
                lean_cli.summarize([json.dumps(dict(row,type="result",is_error=True))],2)
            self.assertEqual(e.exception.diagnostics["error_code"],"invalid_arguments")

    def test_unknown_metadata_redacted(self):
        with self.assertRaises(lean_cli.NativeFailure) as e:
            lean_cli.summarize([b'{"type":"error","subtype":"secret","error":{"code":"secret"}}'],1)
        self.assertNotIn("secret",str(e.exception))

    def test_pipe_pressure(self):
        out,tools=self.child("""import sys
for i in range(512):
 sys.stderr.buffer.write(b'x'*32768)
 sys.stdout.buffer.write(b'x'*8192+b'\\n')
sys.stdin.buffer.read()
print('{"type":"result","subtype":"success","result":"OK"}')
""",data=b"x"*500000)
        self.assertEqual((out,tools),("OK",{}))

    def test_oversized_output(self):
        with self.assertRaises(lean_cli.NativeFailure) as e:
            self.child("print('X'*3000000)")
        self.assertTrue(e.exception.diagnostics["oversized"])

    def test_timeout(self):
        with self.assertRaises(lean_cli.NativeTimeout):
            self.child("import time;time.sleep(20)",timeout=.5,data=b"x"*500000)

    def job(self):
        return dict(goal="Meal",harness="native",workers=["doubao-dsflash"],mode="SINGLE",
                    external_verification=True,max_repairs=0,baseline_test="MealTest.kt",
                    inputs={"Meal.kt":"original","MealTest.kt":"read only"},
                    tasks={"Meal.kt":"edit only"},leader_plan=dict(strategy="edit",risks="bad",
                    acceptance="hidden external command"),check=[sys.executable,"-c",
                    "from pathlib import Path;assert Path('Meal.kt').read_text()=='good'"])

    def test_no_change(self):
        with patch.object(lean_native,"launch",return_value=("ok",{})):
            self.assertIn("no changes",run(self.folder,self.job(),limit=1)["reason"])

    def test_failed_receipt_and_recovery(self):
        def bad(*args):
            return self.child("import sys;sys.exit(3)")
        with patch.object(lean_native,"launch",bad):
            result=run(self.folder,self.job(),limit=1)
        self.assertIn("no events",result["reason"])
        event=json.loads((self.folder/"attempts.json").read_bytes())[0]
        self.assertEqual(event["diagnostics"]["exit_code"],3)

    def test_external_prompt_and_recovery(self):
        def edit(work,model,prompt,timeout):
            self.assertNotIn("自行编译",prompt)
            self.assertNotIn("hidden external command",prompt)
            self.assertIn("外部验收",prompt)
            cmd=[sys.executable,"-c", """from pathlib import Path
Path("Meal.kt").write_text("good")
print('{"type":"result","subtype":"success","result":"OK"}')
"""]
            return lean_cli.process(work,cmd,prompt.encode(),timeout)
        with patch.object(lean_native,"launch",side_effect=edit) as mock:
            row=run(self.folder,self.job(),limit=1)
            self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
            self.assertEqual(run(self.folder),row)
            self.assertEqual(mock.call_count,1)

        from agenthub_orchestration.lean_meter import measure
        times = measure(self.folder)["workers"][0]["cli_ms"]
        self.assertIsNone(times["first_tool"])
        self.assertLessEqual(times["created"],times["result"])
        self.assertLessEqual(times["exit_observed"],times["drained"])
        self.assertIsNone(lean_cli.timing_sink.get())

    def test_durable_offsets_have_no_output_and_match_attempt(self):
        def invoke(*args):
            return self.child("print('{\"type\":\"result\",\"subtype\":\"success\",\"result\":\"secret\"}')")
        with patch.object(lean_native,"launch",invoke):
            run(self.folder,self.job(),limit=1)
        event, = json.loads((self.folder/"attempts.json").read_bytes())
        path = self.folder/"progress-0.json"
        self.assertNotIn("secret",path.read_text())
        self.assertEqual(json.loads(path.read_bytes()),dict(ticket=event["ticket"],cli_ms=event["cli_ms"]))
        self.assertIsNone(lean_cli.progress_sink.get())

    def test_timeline_contains_only_observed_offsets(self):
        marks={}
        token=lean_cli.timing_sink.set(marks)
        try:
            self.child("""print('{"type":"system","subtype":"init"}')
print('{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Read","input":"secret"}]}}')
print('{"type":"result","subtype":"success","result":"OK"}')""")
            self.assertEqual(set(marks),set(lean_cli.MARKS))
            self.assertIsNone(marks["max_tool_gap"])
            self.assertTrue(all(type(v) is int for k,v in marks.items() if k!="max_tool_gap"))
            self.child("""for _ in range(3):
 print('{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Read"}]}}')
print('{"type":"result","subtype":"success","result":"OK"}')""")
            self.assertLessEqual(0, marks["max_tool_gap"])
            self.assertLessEqual(marks["max_tool_gap"], marks["last_tool"]-marks["first_tool"])
            self.assertLessEqual(marks["first_tool"],marks["last_tool"])
            with self.assertRaises(lean_cli.NativeTimeout):
                self.child("import time; time.sleep(20)",timeout=.3)
            self.assertIsNone(marks["drained"])
            self.assertIsNone(marks["first_event"])
            self.assertIsNone(marks["exit_observed"])
        finally:
            lean_cli.timing_sink.reset(token)
