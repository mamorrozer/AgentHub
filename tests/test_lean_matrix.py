import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_native as native
from agenthub_orchestration.lean import run


class Matrix(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))/"run-matrix"
        self.folder.mkdir()
        self.calls = []
        self.job = dict(goal="unit", harness="native", max_repairs=1,
                        leader_plan=dict(strategy="api", risks="bad", acceptance="check"),
                        tasks={"mod":"implement"}, inputs={"mod":"original", "private":"secret"},
                        private_inputs=["private"], check=[sys.executable, "-c", "pass"],
                        worker_acceptance=dict(min_cases=2, check=[sys.executable, "-c",
                            "from pathlib import Path as P;assert P('acceptance.cpp').read_text()=='suite';"
                            "assert not P('private').exists();print('AH_CASE normal PASS');"
                            "print('AH_CASE hidden', 'PASS' if P('mod').read_text()=='good' else 'FAIL')"]))

    def fake(self, work, model, prompt, timeout):
        self.calls.append(model)
        self.assertFalse((work/"private").exists())
        suite = work/"acceptance.cpp"
        if len(self.calls) == 1:
            self.assertEqual((work/"mod").read_text(), "original")
            (work/"mod").write_text("pollute")
            suite.write_text("suite")
            return "design", {}
        if len(self.calls) == 4:
            self.assertEqual(suite.read_text(), "suite")
            return "PASS", {}
        self.assertFalse(suite.exists())
        self.assertNotIn("hidden", prompt)
        self.assertNotIn("pollute", (work/"mod").read_text())
        suite.write_text("bogus")
        (work/"mod").write_text("bad" if len(self.calls)==2 else "good")
        return "done", {}

    def test_frozen_and_repaired_even_when_command_exits_zero(self):
        with patch.object(native, "launch", self.fake):
            row = run(self.folder,self.job,limit=5)
            self.assertEqual(row["status"], "CHECK_EXIT_ZERO", row)
            self.assertEqual(row, run(self.folder))
        self.assertEqual(len(self.calls), 4)
        self.assertFalse((self.folder/"candidate/acceptance.cpp").exists())
        for idx in range(2):
            result = json.loads((self.folder/f"matrix-{idx}.json").read_text())
            self.assertEqual(result["failed"], 1-idx)

    def test_reject_empty_duplicate_malformed_short(self):
        for log in ("", "AH_CASE a PASS", "AH_CASE a PASS\nAH_CASE a PASS",
                    "AH_CASE x PASS\nAH_CASE y PASS extra"):
            self.assertEqual(native.case_report(log, 2)["status"], "INVALID_CASES")

    def test_wsl_prefix_must_not_hide_first_failure(self):
        log = "w\0s\0l\0\r\0\n\0AH_CASE first FAIL\nAH_CASE second PASS"
        report = native.case_report(log, 1)
        self.assertEqual((report["total"], report["failed"]), (2, 1))

    def test_only_stale_design_can_resume(self):
        from agenthub_orchestration.lean_schedule import Schedule
        schedule = Schedule(self.folder/"clock.db")
        ticket = schedule.claim("doubao","flash","plan")
        other = schedule.claim("cn","flash","complex")
        self.assertFalse(schedule.expire_design(ticket))
        import time
        with patch("time.time", return_value=time.time()+181):
            self.assertTrue(schedule.expire_design(ticket))
            self.assertFalse(schedule.expire_design(other))

    def test_first_read_keeps_full_patch(self):
        result = native.review_files(self.folder, {"a.hpp":"old"}, {"a.hpp":"new", "tests/t.cpp":"body"})
        brief = (self.folder/result["first_read"]).read_text()
        self.assertIn("+new",brief)
        self.assertNotIn("body",brief)
        self.assertIn("+body",(self.folder/"review.patch").read_text())

    def test_no_budget_for_review(self):
        with patch.object(native, "launch", self.fake):
            self.assertNotEqual(run(self.folder,self.job,limit=2)["status"], "CHECK_EXIT_ZERO")
        self.assertEqual(self.calls, [])

    def test_changed_ids_block_delivery(self):
        self.job["worker_acceptance"]["check"][-1] += ";print('AH_CASE',P('mod').read_text(),'PASS')"
        with patch.object(native, "launch", self.fake):
            row = run(self.folder,self.job,limit=5)
        self.assertIn("case set changed",row["reason"])

    def test_blind_repair_receives_only_fixed_categories(self):
        self.job["worker_acceptance"]["check"][-1] = (
            "from pathlib import Path as P;bad=P('mod').read_text()!='good';"
            "print('AH_CASE normal.0 PASS');print('AH_CASE state.secret FAIL' if bad else 'AH_CASE state.secret PASS');"
            "print('AH_CASE state.private FAIL' if bad else 'AH_CASE state.private PASS');"
            "print('AH_CASE arbitrary.xyz FAIL' if bad else 'AH_CASE arbitrary.xyz PASS');"
            "exit(int(bad))")
        prompts=[]
        def worker(work,model,prompt,timeout):
            prompts.append(prompt)
            return self.fake(work,model,prompt,timeout)
        with patch.object(native,"launch",worker):
            result=run(self.folder,self.job,limit=4)
        self.assertEqual(result["status"],"CHECK_EXIT_ZERO",result)
        self.assertIn("state.",prompts[0])
        self.assertNotIn("failed_groups",prompts[1])
        self.assertIn('"failed_groups": {"state": 2, "other": 1}',prompts[2])
        for value in ("state.secret","private","arbitrary","xyz","AH_CASE"):
            self.assertNotIn(value,prompts[2])

    def test_group_summary_uses_exact_prefix_and_stable_case_identity(self):
        log="AH_CASE edge.12 FAIL\nAH_CASE edgecase.12 FAIL\nAH_CASE state FAIL"
        report=native.case_report(log,3)
        self.assertEqual(report["failed_groups"],{"edge":1,"other":2})
        passed=native.case_report(log.replace("FAIL","PASS"),3)
        self.assertEqual(passed["ids_sha256"],report["ids_sha256"])
        self.assertNotIn("failed_groups",passed)
