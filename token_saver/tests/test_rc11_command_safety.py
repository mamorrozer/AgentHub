import unittest
import tempfile
from pathlib import Path
from test_token_saver import load_helper_namespace

class CommandSafetyRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.check = staticmethod(load_helper_namespace()['check_command_safety'])

    def test_python_script_is_not_a_safe_executable(self):
        # H08 P1-01: a Python script can do anything, so it is not a safe
        # verification command even when the executable path is genuine.
        for command in [r'"C:\codex\python.exe" check.py', r'"C:\Python\python.exe" check.py', r'"C:\Python\python.exe" codex_test.py', r'"C:\Python\python.exe" check.py codex']:  # portability:ignore: synthetic command-safety fixture
            with self.subTest(command=command):
                self.assertIsNotNone(self.check(command, True, True))

    def test_python_unittest_entrypoint_remains_available(self):
        self.assertIsNone(self.check(r'"C:\\codex\\runtime\\python.exe" -B -X utf8 -m unittest discover -s tests', True, True))
        for command in ("python3.13 -c pass", "python -m codex", "python -c pass unittest"):
            with self.subTest(command=command):
                self.assertIsNotNone(self.check(command, True, True))

    def test_codex_cli_is_rejected(self):
        for command in ['codex', 'codex.exe exec hello', r'"C:\bin\codex.cmd" exec hello']:
            with self.subTest(command=command):
                self.assertIsNotNone(self.check(command, True, True))

    def test_ambiguous_or_shell_injection_is_rejected(self):
        for command in ['', '""', 'python check.py && codex', 'python check.py | codex', 'python check.py & calc', 'python check.py > result.txt', 'python check.py $(codex)', 'cmd /c codex', 'powershell -Command codex', 'sudo rm -rf /']:
            with self.subTest(command=command):
                self.assertIsNotNone(self.check(command, True, True))

    def test_global_codex_forbid_wins_over_hybrid_allow(self):
        validate = load_helper_namespace()['validate_inputs_and_policy']
        with tempfile.TemporaryDirectory() as tmp:
            ctx, report = validate({'task': 'Use codex to implement the change',
                                    'workdir': tmp, 'execution_backend': 'hybrid'}, (tmp,))
            self.assertIsNone(ctx)
            self.assertEqual(report['status'], 'BLOCKED_POLICY')

    def test_forbidden_codex_is_not_in_automatic_hybrid_routes(self):
        validate = load_helper_namespace()['validate_inputs_and_policy']
        with tempfile.TemporaryDirectory() as tmp:
            ctx, report = validate({'task': 'Implement a small change',
                                    'workdir': tmp, 'execution_backend': 'hybrid'}, (tmp,))
            self.assertIsNone(report)
            self.assertNotIn('codex', ctx['external_workers'])

if __name__ == '__main__':
    unittest.main()
