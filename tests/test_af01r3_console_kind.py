# -*- coding: utf-8 -*-
"""AF01-R3: AGENTHUB_APPROVAL_TEST is not a production trust boundary.

The switch may only stand in for a TTY inside an explicitly isolated test data
root, and every request it approves is stamped ``console_kind=TEST_HARNESS``.
On a production root the same switch changes nothing.
"""
from __future__ import annotations

import io
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.l05 import l05_approval  # noqa: E402


class _FakeStdin(io.StringIO):
    def __init__(self, tty: bool):
        super().__init__("")
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


class ConsoleKindTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = {k: os.environ.get(k) for k in
                       ("AGENTHUB_APPROVAL_TEST", "AGENTHUB_DATA_ROOT_MODE",
                        "AGENTHUB_TEST_DATA_ROOT")}
        for key in self._saved:
            os.environ.pop(key, None)
        self._stdin = sys.stdin

    def tearDown(self) -> None:
        sys.stdin = self._stdin
        for key, value in self._saved.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value

    def test_non_tty_without_flag_is_refused(self) -> None:
        sys.stdin = _FakeStdin(False)
        with self.assertRaises(PermissionError):
            l05_approval._console_kind()

    def test_flag_alone_on_production_root_is_refused(self) -> None:
        sys.stdin = _FakeStdin(False)
        os.environ["AGENTHUB_APPROVAL_TEST"] = "1"
        with self.assertRaises(PermissionError):
            l05_approval._console_kind()

    def test_flag_with_partial_test_env_is_refused(self) -> None:
        sys.stdin = _FakeStdin(False)
        os.environ["AGENTHUB_APPROVAL_TEST"] = "1"
        os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
        with self.assertRaises(PermissionError):
            l05_approval._console_kind()

    def test_flag_inside_isolated_test_root_is_harness(self) -> None:
        sys.stdin = _FakeStdin(False)
        os.environ["AGENTHUB_APPROVAL_TEST"] = "1"
        os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
        os.environ["AGENTHUB_TEST_DATA_ROOT"] = os.path.join(
            os.environ.get("TEMP", "."), "af01r3-iso")
        self.assertEqual("TEST_HARNESS", l05_approval._console_kind())

    def test_real_tty_is_tty(self) -> None:
        sys.stdin = _FakeStdin(True)
        self.assertEqual("TTY", l05_approval._console_kind())


if __name__ == "__main__":
    unittest.main()
