# -*- coding: utf-8 -*-
"""AD01 regression contract for the source digest (BUG-AA02-03).

The contract: the digest covers immutable release files.  Legal run-time
configuration written by the wizard (config/data_root.json) and the installer's
own venv quarantine (.venv.previous-*) must not change it, while a change to
product source or to a protected config file must still be detected.

All cases work on a throw-away temp directory; the installed tree is never
written to and no network call is made.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_runtime import version  # noqa: E402


def _seed(root: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "config").mkdir(parents=True)
    (root / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "config" / "authority_policy.json").write_text(
        json.dumps({"policy": "deny-by-default"}), encoding="utf-8")


def _digest(root: Path) -> dict:
    return version.source_digest(root)


class SourceDigestContract(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _seed(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_wizard_data_root_does_not_change_digest(self) -> None:
        """A wizard-written config/data_root.json is run-time state, not source."""
        before = _digest(self.root)
        (self.root / "config" / "data_root.json").write_text(
            json.dumps({"schema": "agenthub.data-root/1", "data_root": str(Path(tempfile.gettempdir()) / "root")}),
            encoding="utf-8")
        after = _digest(self.root)
        self.assertEqual(before["sha256"], after["sha256"])
        self.assertEqual(before["files"], after["files"])

    def test_protected_config_change_is_detected(self) -> None:
        """Only data_root.json is exempt; other config/ files stay protected."""
        before = _digest(self.root)
        path = self.root / "config" / "authority_policy.json"
        path.write_text(json.dumps({"policy": "allow-all"}), encoding="utf-8")
        after = _digest(self.root)
        self.assertNotEqual(before["sha256"], after["sha256"])

    def test_source_change_is_detected(self) -> None:
        before = _digest(self.root)
        (self.root / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        after = _digest(self.root)
        self.assertNotEqual(before["sha256"], after["sha256"])

    def test_installer_venv_quarantine_is_not_counted(self) -> None:
        """install.cmd moves the previous venv to .venv.previous-<rand>."""
        before = _digest(self.root)
        quarantine = self.root / ".venv.previous-123456"
        (quarantine / "Lib" / "site-packages").mkdir(parents=True)
        (quarantine / "pyvenv.cfg").write_text("home = /opt/python\n", encoding="utf-8")
        after = _digest(self.root)
        self.assertEqual(before["sha256"], after["sha256"])
        self.assertEqual(before["files"], after["files"])

    def test_active_venv_stays_excluded(self) -> None:
        before = _digest(self.root)
        active = self.root / ".venv" / "Lib"
        active.mkdir(parents=True)
        (active / "module.py").write_text("X = 1\n", encoding="utf-8")
        after = _digest(self.root)
        self.assertEqual(before["sha256"], after["sha256"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
