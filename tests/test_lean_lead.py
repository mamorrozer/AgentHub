import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_lead, lean_submit


class Lead(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root/"run-abc"
        self.folder.mkdir()
        (self.folder/"summary.json").write_text("{}")
        self.patch=self.folder/"review.patch"
        self.patch.write_bytes(b"prod\r\ntest\n")
        self.report=dict(run=self.folder.name,status="CHECK_EXIT_ZERO",mode="SINGLE",
                         patches_verified=True,review_scope="full",final_review="REQUIRED",
                         review_id="abc",fix_proof="ASSERTION_TO_PASS")

    def test_recheck_and_no_partial_diff(self):
        with patch.object(lean_submit,"receipt",return_value=self.report):
            view=lean_lead.render(self.report,self.root)
            self.assertEqual(view.split("\n",1)[1].encode(),self.patch.read_bytes())
            self.patch.write_bytes(b"x"*7001)
            self.assertIn("required_read",lean_lead.render(self.report,self.root))
            altered=dict(self.report,review_id="old")
            self.assertEqual(json.loads(lean_lead.render(altered,self.root))["status"],"BLOCKED")

    def test_takeover_never_grants_approval(self):
        import hashlib
        file=self.folder/"candidate/src/f.py"
        file.parent.mkdir(parents=True)
        file.write_bytes(b"broken")
        (self.folder/"request.json").write_text(json.dumps({"job":{"mode":"SINGLE","tasks":{"src/f.py":"x"}}}))
        (self.folder/"native.json").write_text(json.dumps({"hashes":{"src/f.py":hashlib.sha256(b"broken").hexdigest()}}))
        failed=dict(run=self.folder.name,status="FAILED")
        result=json.loads(lean_lead.render(failed,self.root))
        self.assertIn("takeover",result)
        self.assertEqual(Path(result["takeover"]["folder"]),self.folder/"candidate")
        self.assertNotIn("review_id",result)
        file.write_bytes(b"changed")
        self.assertNotIn("takeover",lean_lead.render(failed,self.root))

    def test_apply_summary_requires_complete_clean_check(self):
        check=dict(status="PASS", exit_code=0, tests=3, errors=0, failures=0, skipped=0, sha256="a"*64)
        row=dict(status="APPLIED", run="run-x", review_id="id", check=check)
        self.assertEqual(lean_lead.render_apply(row),"APPLIED run-x id PASS 3 tests")
        for item in (dict(row,status="BLOCKED"),dict(row,status="ALREADY_APPLIED"),
                     *(dict(row,check=dict(check,**x)) for x in
                       (dict(skipped=1),dict(errors=1),dict(exit_code=2),dict(tests=0),dict(sha256=None)))):
            self.assertEqual(json.loads(lean_lead.render_apply(item)),item)

    def test_focused_keeps_literal_assertions(self):
        snippet="before\nassert actual == expected"
        report=dict(self.report,review_scope="focused",production="diff",test_review=dict(snippet=snippet,path="test"))
        with patch.object(lean_submit,"receipt",return_value=report):
            view=lean_lead.render(report,self.root)
            self.assertIn("diff",view)
            self.assertIn(snippet,view)

    def test_verified_gate_receipt_does_not_repeat_machine_fields(self):
        report=dict(self.report,passed_checks=["frame"],production="prod",review_tail="test")
        self.patch.write_bytes(b"x"*7100)
        with patch.object(lean_submit,"receipt",return_value=report) as get:
            header,changes=lean_lead.render(report,self.root).split("\n",1)
            self.assertEqual(json.loads(header)["passed_checks"],["frame"])
            self.assertNotIn("review_tail",header)
            self.assertEqual(changes,get.call_args.kwargs["review_text"])
            self.assertEqual(changes.encode(),self.patch.read_bytes())
            self.assertIn("BLOCKED",lean_lead.render(dict(report,passed_checks=["wrong"]),self.root))

    def test_contract_locations_use_only_authorized_visible_definitions(self):
        from agenthub_orchestration.lean_focus import contract_locations
        inputs={"src/a.py":"def read_data(): pass\ndef other(): pass",
                "src/b.cpp":"bool check_data() { return true; }",
                "tests/test.py":"def check_data(): pass",
                "src/context.py":"def read_data(): pass"}
        rows=contract_locations("read_data and check_data",inputs,
                                ["src/a.py","src/b.cpp","tests/test.py","src/hidden.py"])
        self.assertEqual(rows,["src/a.py:1 read_data","src/b.cpp:1 check_data"])
