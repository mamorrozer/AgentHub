from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_native, lean_submit as submit
from agenthub_orchestration.lean import run
from agenthub_orchestration.lean_verify import fix_asserted, fix_command, reported_line


SUITE = """import unittest, mod
class Case(unittest.TestCase):
    def test_contract(self):
        self.assertEqual(mod.f(2), 2)
"""
RED = SUITE.replace("mod.f(2)", "mod.f(-2)")


class TestProof(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("tests", "src", "run-job"):
            (self.root/name).mkdir()
        (self.root/"src/mod.py").write_text("def f(x): return x\n")
        (self.root/"tests/old.py").write_text(SUITE)
        self.folder = self.root/"run-job"
        self.spec = dict(goal="absolute value", sources=["src/mod.py"],
                         regression="tests/old.py", test="tests/new.py")
        self.job = submit.prepare(self.spec, "keep API", self.root)
        self.job.update(fix_test=self.spec["test"])

    def exercise(self, suites, drift=False, expression="abs(x)"):
        self.job["max_repairs"] = len(suites)-1
        prompts = []
        def edit(work, model, prompt, timeout):
            if prompts:
                self.assertIn("REGRESSION_NOT_PROVEN", prompt)
                self.assertIn("tests/new.py", prompt)
            if not prompts or drift:
                (work/"src/mod.py").write_text(f"def f(x): return {expression}\n"+("\n" if prompts else ""))
            (work/"tests/new.py").write_text(suites[len(prompts)])
            prompts.append(prompt)
            return "ok", {}
        with patch.object(lean_native, "launch", side_effect=edit):
            result = run(self.folder, self.job, limit=len(suites))
            self.assertEqual(run(self.folder)["status"], result["status"])
        self.assertEqual(len(suites), len(prompts))
        return result

    def test_wrapped_wrong_stream_type_requires_test_repair(self):
        wrong = RED.replace("self.assertEqual(mod.f(-2), 2)", """try:
            self.assertEqual(mod.f(-2), 2)
        except TypeError:
            self.fail('wrapped')""")
        # A genuine return-value failure on a different input remains usable.
        self.job["inputs"]["src/mod.py"] = "def f(x): return ('x' in b'bytes') if x == -2 else x\n"
        valid = RED.replace("-2", "-3").replace(", 2)", ", 3)")
        result = self.exercise([wrong, valid])
        self.assertEqual(result["status"], "CHECK_EXIT_ZERO", result)

    def test_scoped_call_hints(self):
        source = "def f(lines): return None\nwith p.open('rb') as stream: f(stream)"
        visible = {"src/x.py": source, "src/other.py": source, "tests/y.py": source}
        hints = lean_native._call_evidence(["src/x.py","tests/y.py"], visible, "fix f")
        self.assertEqual(hints, ["f@1: return None, L2 open(rb) -> arg0"])
        self.assertEqual(lean_native._call_evidence(visible, visible, "fix other"), [])

    def test_failing_case_cannot_be_skipped_on_candidate(self):
        suite = SUITE + """    @unittest.skipUnless(mod.f(-2), 'requires nonzero result')
    def test_boundary(self):
        self.assertEqual(mod.f(-2), 2)
"""
        row = self.exercise([suite], expression="max(0, x)")
        self.assertEqual(row["status"], "FAILED", row)
        self.assertIn("REGRESSION_NOT_PROVEN", row["reason"])

    def test_failing_subtest_must_pass_even_when_no_skips_reported(self):
        suite = SUITE + """    def test_table(self):
        for x in (-2, 2):
            if mod.f(x):
                with self.subTest(x=x):
                    self.assertEqual(mod.f(x), 2)
"""
        row = self.exercise([suite], expression="max(0, x)")
        self.assertEqual(row["status"], "FAILED", row)
        self.assertIn("REGRESSION_NOT_PROVEN", row["reason"])

    def test_small_internal_change_keeps_patch(self):
        self.job.update(fix_location=True,economy={"shadow":{"route":"SINGLE"}})
        self.job["inputs"]["src/mod.py"]="f = lambda x: x\n"
        def edit(work,*args):
            (work/"src/mod.py").write_text("f = lambda x: abs(x)\n")
            (work/"tests/new.py").write_text(RED)
            return "ok",{}
        with patch.object(lean_native,"launch",side_effect=edit):
            report=submit.receipt(self.folder,run(self.folder,self.job,limit=1))
        self.assertEqual(report["review_scope"],"focused")
        self.assertIn("abs(x)",report["production"])

    def test_multiple_failed_subtests_bound_to_receipt(self):
        suite = SUITE + """    def test_table(self):
        for x in (-2, -1, 2):
            with self.subTest(x=x):
                self.assertEqual(mod.f(x), abs(x))
"""
        self.job.update(fix_location=True,economy={"shadow":{"route":"SINGLE"}})
        row = self.exercise([suite], expression="abs(x)")
        self.assertEqual(submit.receipt(self.folder, row)["matched_failures"], 2)
        for name in ("check-0.txt", "check-baseline-0.txt"):
            path = self.folder/name
            data = path.read_bytes()
            path.write_bytes(data.replace(b"AH_CASES_V1", b"deleted"))
            with self.assertRaisesRegex(ValueError, "assertion-to-pass"):
                submit.receipt(self.folder, row)
            path.write_bytes(data)

    def test_ambiguous_repeated_subtest_ids_do_not_count(self):
        suite = SUITE + """    def test_table(self):
        for x in (-2, 2):
            with self.subTest():
                self.assertEqual(mod.f(x), abs(x))
"""
        row = self.exercise([suite])
        self.assertEqual(row["status"], "FAILED", row)
        self.assertIn("REGRESSION_NOT_PROVEN", row["reason"])

    def test_repair_only_the_weak_suite_and_bind_proof(self):
        row = self.exercise([SUITE, RED])
        self.assertEqual(row["status"], "CHECK_EXIT_ZERO", row)
        self.assertEqual(submit.receipt(self.folder, row)["fix_proof"], "ASSERTION_TO_PASS")
        self.assertEqual((self.root/"src/mod.py").read_text(), "def f(x): return x\n")
        record = self.folder/"module-evidence.json"
        proof = json.loads(record.read_bytes())
        proof["differential"]["baseline_exit"] = 0
        record.write_text(json.dumps(proof))
        with self.assertRaises(ValueError):
            submit.receipt(self.folder, row)

    def test_no_budget_no_delivery_without_red(self):
        row = self.exercise([SUITE])
        self.assertEqual(row["status"], "FAILED", row)
        self.assertIn("REGRESSION_NOT_PROVEN", row["reason"])
        self.assertFalse((self.folder/"module-evidence.json").exists())

    def test_review_hints_come_from_verified_test_and_bound_line(self):
        self.job["fix_location"] = True
        self.job["economy"] = {"shadow":{"route":"SINGLE"}}
        row = self.exercise([RED])
        report = submit.receipt(self.folder,row)
        self.assertEqual(report["review_scope"],"full")  # public signature line changed
        self.assertEqual(report["test_review"]["reported_line"],4)
        self.assertIn("mod.f(-2)",report["test_review"]["snippet"])
        self.assertNotIn("Traceback",str(report))
        log = self.folder/"check-baseline-0.txt"
        log.write_bytes(log.read_bytes().replace(b"AH_TEST_LINE 4",b"AH_TEST_LINE 2"))
        with self.assertRaisesRegex(ValueError,"assertion-to-pass"):
            submit.receipt(self.folder,row)

    def test_locate_call_site_over_shared_assertion_helper(self):
        self.job["fix_location"] = True
        table = RED.replace("self.assertEqual(mod.f(-2), 2)",
            "self.compare(mod.f(-2), 2)\n    def compare(self, got, expected):\n        self.assertEqual(got, expected)")
        review = submit.receipt(self.folder,self.exercise([table]))["test_review"]
        self.assertEqual(review["reported_line"],4)
        self.assertIn("self.compare(mod.f(-2), 2)",review["snippet"])

    def test_locate_the_first_failed_table_row(self):
        self.job["fix_location"] = True
        row = self.exercise([RED.replace("self.assertEqual", "with self.subTest(x=-2):\n            self.assertEqual")])
        report = submit.receipt(self.folder,row)
        self.assertEqual(report["test_review"]["reported_line"],5)
        self.assertIn("with self.subTest", report["test_review"]["snippet"])

    def test_missing_marker_cannot_authorize_apply(self):
        row = self.exercise([RED])
        (self.folder/"check-baseline-0.txt").write_text("expected assertion\n")
        with self.assertRaisesRegex(ValueError,"assertion-to-pass"):
            submit.receipt(self.folder,row)

    def test_timeout_is_terminal_and_does_not_spend_a_repair(self):
        real = lean_native.verify
        def check(*args, **kwargs):
            if args[2] == "baseline-0":
                return dict(status="TIMEOUT", exit_code=124)
            return real(*args, **kwargs)
        def edit(work,*args):
            (work/"src/mod.py").write_text("def f(x): return abs(x)\n")
            (work/"tests/new.py").write_text(RED)
            return "ok", {}
        with patch.object(lean_native,"verify",side_effect=check), \
                patch.object(lean_native,"launch",side_effect=edit) as worker:
            row = run(self.folder, self.job, limit=2)
            self.assertEqual(row["status"],"BLOCKED")
            self.assertIn("timed out", row["reason"])
            self.assertEqual(row["remaining"],1)
            self.assertEqual(run(self.folder)["status"],"BLOCKED")
            worker.assert_called_once()

    def test_repair_cannot_touch_implementation(self):
        row = self.exercise([SUITE, RED], drift=True)
        self.assertIn("test-only", row["reason"])

    def test_feedback_only_names_an_existing_test(self):
        info = dict(status="REGRESSION_NOT_PROVEN",targets=["tests/new.py"],diagnostics=["hint"])
        for name in ("test_missing","test_contract"):
            errors = [f"ERROR: {name} (new.Case.{name})","private log"]
            result = lean_native._python_fix_feedback(info,"tests/new.py",SUITE,errors=errors)
            expected = ["hint"] if name=="test_missing" else [name,"hint"]
            self.assertEqual(result["diagnostics"],expected)

    def test_error_on_old_is_not_assertion(self):
        row = self.exercise([RED.replace("mod.f(-2)", "2 if mod.f(-2)==2 else 1/0")])
        self.assertEqual(row["status"], "FAILED", row)
        self.assertIn("REGRESSION_NOT_PROVEN", row["reason"])

    def test_invalid_scope_rejected_before_spending(self):
        self.job.update(fix_test="tests/old.py")
        with patch.object(lean_native, "launch") as worker:
            row = run(self.folder, self.job, limit=1)
            worker.assert_not_called()
        self.assertEqual(row["status"], "BLOCKED")

    def test_proof_flag_keeps_direct_local_and_respects_independent_review(self):
        brief = self.root/"brief.json"
        brief.write_text(json.dumps(self.spec))
        with patch.object(submit.subprocess,"Popen") as launch, \
                redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            args = [str(brief),"--prove-fix","--explain"]
            submit.main(args)
            plan = json.loads(output.getvalue())
            self.assertEqual((plan["status"],plan["fix_proof"],plan["attempts"]),
                             ("DIRECT","LOCAL_REQUIRED",0))
            brief.write_text(json.dumps(dict(goal="independent",headers=["include/a.hpp"],
                regression="tests/old.cpp",test="tests/new.cpp",independent=True)))
            with self.assertRaises(SystemExit):
                submit.main(args+["--mode","single"])
            with self.assertRaises(SystemExit):
                submit.main(args)
            launch.assert_not_called()

    def test_no_build_order_drift_in_cpp_replay(self):
        job = dict(fix_test="tests/new.cpp", inputs={"src/a.cpp":"", "src/b.cpp":""},
                   fix_sources=["src/b.cpp","src/a.cpp"])
        self.assertIn("src/b.cpp src/a.cpp tests/new.cpp",fix_command(job)[-1])
        with self.assertRaises(ValueError):
            fix_command(dict(job,fix_sources=["src/a.cpp"]))

    def test_cannot_prove_fix_with_compile_error_or_skips(self):
        for text in ("syntax ?\n", "", "raise SystemExit(1)", "import nonexistent_module",
                     SUITE.replace("def test_", '@unittest.skip("skip")\n    def test_'),
                     RED+"\n    def test_error(self): raise RuntimeError()\n"):
            with self.subTest(text=text):
                (self.root/"tests/new.py").write_text(text)
                res = subprocess.run(fix_command(self.job), cwd=self.root, capture_output=True)
                self.assertNotEqual(res.returncode, 42)

    @unittest.skipUnless(os.name=="nt" and shutil.which("wsl.exe"), "requires WSL GCC")
    def test_cpp_assertion_requires_test_location_and_expected_code(self):
        job = dict(fix_test="tests/new.cpp", inputs={"src/f.cpp":"", "tests/orig.cpp":""})
        (self.root/"src/f.cpp").write_text("int f() {return 0;}")
        for snippet, red in (
                ("syntax?", False), ("return 42;", False), ("return 1;", False), ("return 0;", False),
                ("std::abort();", False), ('puts("[FAIL] tests/old.cpp:1 expected 0");return 1;',False),
                ('puts("[FAIL] tests/new.cpp:4 expected 1");return 1;',True),
                ('fputs("[FAIL] tests/new.cpp:5 expected 1\\n",stderr);std::abort();',True)):
            with self.subTest(snippet=snippet):
                (self.root/"tests/new.cpp").write_text(
                    "#include <cstdio>\n#include <cstdlib>\nint main(){"+snippet+"}")
                with (self.folder/"check-baseline-0.txt").open("wb") as log:
                    res = subprocess.run(fix_command(job), cwd=self.root, stdout=log,
                                         stderr=subprocess.STDOUT, timeout=30)
                info = dict(status="FAILED", exit_code=res.returncode)
                self.assertEqual(fix_asserted(self.folder, 0, info), red, res)
                if red:
                    self.assertIn(reported_line(self.folder,0), (4,5))
