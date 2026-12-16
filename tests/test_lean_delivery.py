import datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

from agenthub_orchestration.lean import run, routes
from agenthub_orchestration.lean_schedule import Schedule
from agenthub_orchestration.lean_counters import windows
from agenthub_workers.budget import BudgetLedger, BudgetError


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / "run-fixture"
        self.folder.mkdir()
        self.job = dict(goal="edit", leader_plan=dict(strategy="contract", risks="edge", acceptance="test"),
                        tasks={"main.c":"fix"},inputs={"main.c":"prefix\nold\nsuffix\n"},
                        edit_ranges={"main.c":[2,2]})

    def test_range_and_truncation(self):
        call = Mock(return_value="<<<FILE>>>\ncut")
        row = run(self.folder,self.job,call=call)
        self.assertEqual(row["failures"],["truncated"])
        self.assertEqual(run(self.folder,call=call)["attempts"],1)
        call.assert_called_once()

    def test_selective_interface_repair(self):
        self.job.update(tasks={"main.c":"fix","header.h":"api"},depends_on={"main.c":["header.h"]},
                        max_repairs=2, check=[sys.executable,"-c",
                        "from pathlib import Path; import sys; ok='fixed' in Path('main.c').read_text(); print('main.c:2: error: conflicting types secret');sys.exit(0 if ok else 1)"],
                        private_inputs=["private"])
        self.job["inputs"]["private"]="test hidden"
        call=Mock(side_effect=["<<<FILE>>>\napi\n<<<END>>>","<<<FILE>>>\nwrong\n<<<END>>>","<<<FILE>>>\nfixed\n<<<END>>>"])
        row=run(self.folder,self.job,call=call)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO")
        self.assertEqual(row["repairs"],1)
        self.assertEqual((self.folder/"candidate/main.c").read_text(),"prefix\nfixed\nsuffix\n")
        prompt=call.call_args.args[2]
        self.assertIn("INTERFACE_MISMATCH",prompt)
        self.assertNotIn("secret",prompt)
        self.assertEqual(call.call_count,3)
        stats=Schedule(self.root/"cooldown.sqlite").stats()
        self.assertEqual(sum(r["checked_outputs"] for r in stats),3)
        self.assertEqual(sum(r["passed_outputs"] or 0 for r in stats),2)

    def test_five_files(self):
        job=dict(goal="write",tasks={str(i):"x" for i in range(5)},leader_plan=self.job["leader_plan"])
        self.assertEqual(run(self.folder,job,limit=12,call=Mock(return_value="<<<FILE>>>\nx\n<<<END>>>"))["attempts"],5)
        with self.assertRaises(BudgetError):
            BudgetLedger(self.root,9)

    def test_preferences(self):
        self.job["preference"]="free_first"
        call=Mock(return_value="<<<FILE>>>\nx\n<<<END>>>")
        run(self.folder,self.job,call=call)
        self.assertEqual(call.call_args.args[0],"intl")
        for role, expected in [("complex","neon"),("simple","hydrogen")]:
            self.assertIn(expected,dict(routes(role,9,[],"auto"))["agy"])
        self.assertNotIn("agy",dict(routes("complex",9,[],"claude-opus-5-5-low")))

    def test_observation(self):
        line=json.dumps(dict(timestamp=datetime.datetime.fromtimestamp(100,datetime.timezone.utc).isoformat(),
            type="event_msg",payload=dict(type="token_count",info=dict(last_token_usage=dict(
            input_tokens=13,cached_input_tokens=10,output_tokens=2)))),separators=(",",":")).encode()
        rows=windows([line,b"irrelevant"],102,104,5)
        self.assertEqual(rows["before_dispatch"]["cached_input_tokens"],10)
        self.assertIsNone(rows["after_return"])

    def test_two_round_repair_with_compiler(self):
        import shutil
        if not shutil.which("gcc"):
            self.skipTest("requires GCC")
        self.job.update(inputs={"check.c":'#include "api.h"\nint main(void){return f()!=42;}'},
                        tasks={"main.c":"implement","api.h":"declare"},depends_on={"main.c":["api.h"]},
                        private_inputs=["check.c"],max_repairs=2,repair_targets=["main.c"],
                        edit_ranges={},check=[sys.executable,"-c",
                        "import subprocess,sys; subprocess.run(['gcc','-Wall','-Werror','main.c','check.c','-o','app.exe'],check=True);sys.exit(subprocess.call(['./app.exe']))"])
        call=Mock(side_effect=["<<<FILE>>>\nint f(void);\n<<<END>>>",
            '<<<FILE>>>\n#include "api.h"\nlong f(void){return 41;}\n<<<END>>>',
            '<<<<<<< SEARCH\nlong f(void){return 41;}\n=======\nint f(void){return 41;}\n>>>>>>> REPLACE\n<<<END>>>',
            '<<<<<<< SEARCH\nint f(void){return 41;}\n=======\nint f(void){return 42;}\n>>>>>>> REPLACE\n<<<END>>>'])
        row=run(self.folder,self.job,call=call)
        self.assertEqual(row["status"],"CHECK_EXIT_ZERO",row)
        self.assertEqual((row["repairs"],call.call_count),(2,4))
        self.assertEqual(sum('api.h'==json.loads(x.args[2])["path"] for x in call.call_args_list),1)
