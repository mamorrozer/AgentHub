"""Independent cross-suite for the production correction. Exit 22 only for assertions."""
import importlib.util
from pathlib import Path
import sys
import unittest


def main():
    sys.path.insert(0, str(Path("src").resolve()))
    suite = unittest.TestSuite()
    for arm in ("direct", "focused"):
        spec = importlib.util.spec_from_file_location(arm, Path(__file__).with_name(f"py-{arm}_test.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(module))
    result = unittest.TextTestRunner().run(suite)
    if result.testsRun != 19 or result.errors or result.skipped or result.expectedFailures:
        return 3
    if result.failures:
        return 22
    if not result.wasSuccessful():
        return 3
    print("AH_CROSS_PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
