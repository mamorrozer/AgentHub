"""Evidence accounting and packaging regressions, using only synthetic inputs."""
from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_release
import release_guard
import portability_scan
from run_acceptance_tests import test_counts as counts, suite_environment, acceptance_temp, ROOT


class SuiteEnvironmentTests(unittest.TestCase):
    def test_unified_tools_command_serializes_all_files_with_timeout(self):
        tree = ast.parse((SCRIPTS / "run_acceptance_tests.py").read_text(encoding="utf-8"))
        run = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "run")
        commands = next(node.value for node in run.body if isinstance(node, ast.Assign)
                        and any(isinstance(target, ast.Name) and target.id == "commands"
                                for target in node.targets))
        unified = next(command for command in commands.elts
                       if ast.literal_eval(command.elts[0]) == "unified_tools")
        self.assertEqual([ast.literal_eval(arg) for arg in unified.elts[2].elts[1:]],
                         ["--test", "--test-concurrency=1", "--test-timeout=120000", "tests/*.test.mjs"])

    def test_explicit_temp_is_worktree_local_and_outside_app(self):
        work = ROOT / "runtime" / "synthetic-final"
        temp = ROOT / "runtime" / "synthetic-earlier" / "temp"
        self.assertEqual(acceptance_temp(work, temp), temp.resolve())
        for invalid in (ROOT.parent / "outside-temp", ROOT / "runtime", work / "app" / "temp"):
            with self.subTest(path=invalid), self.assertRaises(ValueError):
                acceptance_temp(work, invalid)

    def test_af05_owns_its_root_declarations(self):
        inherited = {"AGENTHUB_DATA_DIR": "runner-root", "PYTHONPATH": "app",
                     "PLAYWRIGHT_BROWSERS_PATH": "explicit-cache"}
        for label in ("af05_recovery", "af05_integration", "af05_bypass"):
            env = suite_environment(inherited, label, Path("isolated-data"))
            self.assertNotIn("AGENTHUB_DATA_DIR", env)
            self.assertEqual(env["PYTHONPATH"], "")
            self.assertEqual(env["PLAYWRIGHT_BROWSERS_PATH"], "explicit-cache")
        self.assertEqual(inherited["AGENTHUB_DATA_DIR"], "runner-root")

    def test_normal_suite_receives_isolated_data_root(self):
        env = suite_environment({"PYTHONPATH": "app"}, "full_unit", Path("isolated-data"))
        self.assertEqual(env["AGENTHUB_DATA_DIR"], str(Path("isolated-data")))
        self.assertEqual(env["PYTHONPATH"], "app")

    def test_panel_uses_bundled_playwright_and_inherited_cache(self):
        base = {"PLAYWRIGHT_BROWSERS_PATH": "explicit-cache", "LOCALAPPDATA": "isolated-home"}
        env = suite_environment(base, "panel_browser", Path("isolated-data"))
        self.assertEqual(env["AGENTHUB_PLAYWRIGHT"], "../tools/browser/node_modules/playwright-core")
        self.assertEqual(env["PLAYWRIGHT_BROWSERS_PATH"], "explicit-cache")
        self.assertEqual(env["LOCALAPPDATA"], "isolated-home")
        self.assertEqual(env["CI"], "1")


class EvidenceAccountingTests(unittest.TestCase):
    def test_failed_unittest_does_not_count_errors_or_skips_as_passes(self):
        self.assertEqual(counts("\nRan 10 tests in 1.0s\n\nFAILED (failures=2, errors=3, skipped=1)\n",
                                "unittest")["pass"], 4)

    def test_af05_failure_list_and_recovery_integer_are_counted(self):
        for failed in ('["synthetic-case"]', '1'):
            result = counts('{"total": 3, "passed": 2, "failed": ' + failed + '}', "unittest")
            self.assertEqual(result["failures"], 1)
            self.assertEqual(result["pass"], 2)

    def test_missing_test_footer_is_unknown(self):
        self.assertEqual(counts("Import failed before discovery", "unittest"), {"reported": False})

    def test_expected_failures_are_not_double_counted_or_called_pass(self):
        result = counts("\nRan 5 tests in 1.0s\n\nOK (expected failures=2)\n", "unittest")
        self.assertEqual(result["pass"], 3)
        self.assertEqual(result["failures"], 0)
        self.assertEqual(result["expected failures"], 2)

    def test_node_failure_is_not_a_pass(self):
        result = counts("# tests 2\n# pass 1\n# fail 1\n# skipped 0\n", "node")
        self.assertEqual(result["pass"], 1)
        self.assertEqual(result["fail"], 1)


class PackagingRuntimeTests(unittest.TestCase):
    def test_source_runtime_is_pruned_but_packaged_runtime_still_blocks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "runtime" / ".venv").mkdir(parents=True)
            marker = "D:" + chr(92) + "AgentHub" + chr(92) + "synthetic"
            (root / "runtime" / "generated.py").write_text(marker, encoding="utf-8")
            (root / "runtime" / ".venv" / "pyvenv.cfg").write_text("home = " + marker, encoding="utf-8")
            (root / "app.py").write_text("# source\n", encoding="utf-8")
            original = Path.rglob

            def guarded(path, pattern):
                if path in (root, root / "runtime"):
                    raise OSError("synthetic dangling runtime junction")
                return original(path, pattern)

            symlink = Mock(name="synthetic-external-symlink")
            symlink.name = "external-link"
            symlink.is_symlink.return_value = True
            junction = Mock(name="synthetic-external-junction")
            junction.name = "external-junction"
            junction.is_symlink.return_value = False
            junction.lstat.return_value.st_file_attributes = 0x400
            with patch.object(Path, "rglob", guarded), \
                    patch.object(Path, "iterdir", return_value=iter([symlink, junction])):
                source = portability_scan.scan_tree(root, mode="tree")
            symlink.rglob.assert_not_called()
            junction.rglob.assert_not_called()
            self.assertTrue(source["ok"])
            self.assertTrue(source["skipped_runtime_root"])
            self.assertEqual(source["files_scanned"], 1)
            package = portability_scan.scan_tree(root, mode="package")
            self.assertFalse(package["ok"])
            self.assertGreater(package["blocking_total"], 0)

    def test_nested_product_runtime_source_is_still_scanned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "module" / "runtime"
            source.mkdir(parents=True)
            (source / "app.py").write_text("D:" + chr(92) + "AgentHub", encoding="utf-8")
            self.assertFalse(portability_scan.scan_tree(root, mode="tree")["ok"])

    def test_generated_results_and_worktree_instructions_are_excluded(self):
        root = SCRIPTS.parent
        for relative in ("antigravity/tests/TEST_RESULTS.json",
                         "client_integration/tests/TEST_RESULTS.json",
                         "docs/V05_INTEGRATION_RESULTS.json", ".agent_task_codex.txt"):
            with self.subTest(relative=relative):
                file = Path(relative)
                self.assertIn(relative, release_guard.DENY_PATHS)
                self.assertIn(relative, release_guard.DENY_REASONS)
                self.assertIn(file.name, build_release.ignored(root / file.parent, [file.name], root))

    def test_adjacent_test_sources_remain_packaged(self):
        root = SCRIPTS.parent
        directory = root / "antigravity/tests"
        self.assertEqual(build_release.ignored(directory, ["test_commands_and_parsers.py"], root), set())


if __name__ == "__main__":
    unittest.main()
