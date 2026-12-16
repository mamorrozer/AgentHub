"""Repository plans derive solely from static local evidence."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration.repo_plan import plan_repository


class RepositoryPlanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf8")

    def pair(self, name, code=""):
        self.write(f"src/pkg/{name}.py", code + "\ndef compute(x): return x + 1")
        self.write(f"tests/test_{name}.py", f"from pkg.{name} import compute\nassert compute(0)==1")

    def test_targeted_selection_is_stable_and_qualified(self):
        self.pair("billing")
        self.pair("shipping")
        self.write("src/other/billing.py", "raise Exception()")
        goal = "修复 billing 的失败测试"
        plan = plan_repository(self.root, goal)
        self.assertEqual(plan["repair_pairs"], [
            {"source": "src/pkg/billing.py", "test": "tests/test_billing.py"}])
        self.assertEqual(json.loads(json.dumps(plan)), plan_repository(self.root, goal))
        self.assertTrue(all(t["acceptance"] for t in plan["tasks"]))
        self.assertEqual(plan["tasks"][-1]["id"], "review")
        self.assertEqual(plan_repository(self.root, "fix missing.py")["repair_pairs"], [])

    def test_dependencies_parallelism_and_cycles(self):
        self.pair("storage")
        self.pair("audit")
        self.pair("view", "from .storage import compute")
        plan = plan_repository(self.root, "fix failing python tests")
        self.assertEqual(len(plan["repair_pairs"]), 3)
        self.assertTrue(any(len(wave) == 2 for wave in plan["waves"]))
        prior = set()
        tasks = {t["id"]: t for t in plan["tasks"]}
        for wave in plan["waves"]:
            for name in wave:
                self.assertLessEqual(set(tasks[name]["depends_on"]), prior)
            prior.update(wave)
        self.assertEqual(prior, set(tasks))
        self.pair("storage", "from pkg import view")
        cyclic = plan_repository(self.root, "fix failing python tests")
        self.assertTrue(any(len(t["outputs"]) == 2 for t in cyclic["tasks"]))
        self.assertIn("dependency_cycle", cyclic["issues"])

    def test_no_execution_or_sensitive_content(self):
        flag = self.root / "flag"
        self.write("task.py", f"open({str(flag)!r},'w').close()\ndef task(x): return x")
        self.write("test_task.py", "from task import task\nassert task(1)==1")
        self.write(".env", "hidden")
        self.write("credentials.py", "hidden")
        self.write(".git/other.py", "hidden")
        self.write("node_modules/other.py", "hidden")
        self.write("broken.py", "def x(")
        original = Path.open

        def checked(path, *args, **kwargs):
            self.assertIn(path.name, {"task.py", "test_task.py", "broken.py"})
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", checked):
            plan = plan_repository(self.root, "repair task.py")
        self.assertFalse(flag.exists())
        self.assertNotIn("hidden", json.dumps(plan))
        self.assertEqual(plan["repair_pairs"], [{"source": "task.py", "test": "test_task.py"}])

    def test_ambiguous_mapping_does_not_authorize_a_guess(self):
        self.write("p/x.py", "x=1")
        self.write("q/x.py", "x=2")
        self.write("tests/test_x.py", "from x import x\nassert x==1")
        plan = plan_repository(self.root, "fix failing tests")
        self.assertEqual(plan["repair_pairs"], [])
        self.assertIn("unmapped_test", plan["issues"])

    def test_other_languages_and_no_reliable_target(self):
        self.write("lib/cache.ts", "export const ttl=5")
        self.write("lib/mail.ts", "export const ttl=6")
        plan = plan_repository(self.root, "update cache.ts")
        self.assertIn("lib/cache.ts", [path for task in plan["tasks"] for path in task["outputs"]])
        self.assertEqual(plan["repair_pairs"], [])
        self.assertIn("missing_tests", plan["issues"])
        with self.assertRaises(ValueError):
            plan_repository(self.root, "   ")

    def test_integration_tests_are_coverage_not_single_module_repairs(self):
        self.write("src/one.py", "def total(a): return a")
        self.write("src/two.py", "from one import total")
        self.write("tests/test_consumer.py", "import two")
        self.write("tests/test_integration.py", "import one, two\n#" + "x"*70000)
        plan = plan_repository(self.root, "change one.py", advisory=True)
        self.assertEqual(plan["repair_pairs"], [])
        self.assertIn("pass tests/test_integration.py", plan["tasks"][0]["acceptance"])
        self.assertIn("pass tests/test_consumer.py", plan["acceptance"])
        self.assertNotIn("src/two.py", plan["inventory"]["selected"])
        strict = plan_repository(self.root, "fix one.py tests")
        self.assertIn("unscanned_python", strict["issues"])

    def test_complexity_uses_control_flow_and_affected_assertions(self):
        self.pair("price")
        simple = plan_repository(self.root, "fix price tests")
        self.assertEqual(simple["complexity"], "low")
        self.assertEqual(simple["signals"]["assertions"], 1)
        self.pair("price", "\n".join(f"if x == {i}: pass" for i in range(12)))
        complex_plan = plan_repository(self.root, "fix price tests")
        self.assertEqual(complex_plan["complexity"], "high")
        self.assertEqual(complex_plan["signals"]["decisions"], 12)
