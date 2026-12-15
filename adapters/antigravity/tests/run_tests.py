# -*- coding: utf-8 -*-
"""Unified offline test runner for Antigravity Native Worker Integration."""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
SRC = ROOT / "src"
for _path in (str(ROOT), str(TESTS), str(SRC)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


class Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for stream in self.streams:
            stream.write(text)

    def flush(self):
        for stream in self.streams:
            stream.flush()


class RecordingResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cases: list[dict[str, str]] = []

    @staticmethod
    def _name(test) -> str:
        return test.id()

    def addSuccess(self, test):
        super().addSuccess(test)
        self.cases.append({"name": self._name(test), "status": "PASS"})

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.cases.append({"name": self._name(test), "status": "FAIL", "detail": self._exc_info_to_string(err, test)})

    def addError(self, test, err):
        super().addError(test, err)
        self.cases.append({"name": self._name(test), "status": "ERROR", "detail": self._exc_info_to_string(err, test)})

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.cases.append({"name": self._name(test), "status": "SKIP", "detail": reason})


def main() -> int:
    log_buffer = io.StringIO()
    suite = unittest.TestLoader().discover(start_dir=str(TESTS), pattern="test_*.py", top_level_dir=str(TESTS))
    runner = unittest.TextTestRunner(stream=Tee(sys.stdout, log_buffer), verbosity=2, resultclass=RecordingResult)
    result = runner.run(suite)

    total = result.testsRun
    passed = sum(1 for case in result.cases if case["status"] == "PASS")
    failed = len(result.failures)
    errors = len(result.errors)
    skipped = len(result.skipped)
    payload = {
        "schema": "agenthub.antigravity_native.test-results/1",
        "total": total,
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "skipped": skipped,
        "all_ok": failed == 0 and errors == 0,
        "cases": result.cases,
        "raw_log": "tests/test_raw.log",
    }
    (TESTS / "TEST_RESULTS.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (TESTS / "test_raw.log").write_text(log_buffer.getvalue(), encoding="utf-8")
    print(f"\nTotal {total} | Passed {passed} | Failed {failed} | Errors {errors} | Skipped {skipped}")
    return 0 if payload["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
