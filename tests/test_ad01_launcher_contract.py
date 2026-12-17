# -*- coding: utf-8 -*-
"""AD01 B8/B9 contract tests: listener ownership and stop port resolution.

Run from the product tree root with its own interpreter:

    .venv\\Scripts\\python.exe -B tests\\test_ad01_launcher_contract.py

Only the standard library is used, and every temporary directory lives under
the system temp path.  The tests never signal, start or stop a real process:
process-killing behaviour is covered by the separate integration harness
(see REGRESSION_RESULTS.json), because a unit test must not touch the machine's
process table.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = tempfile.mkdtemp(prefix="ad01-launcher-")
# l05_ctl resolves the data root at import time.  An installed tree already has
# config/data_root.json pointing at the real data root, and W06 refuses an env
# value that disagrees with it, so bind the documented test root instead of
# faking AGENTHUB_DATA_DIR.
#
# AD05/C2: the binding is scoped to this import.  Leaving MODE=test and the
# temp root in ``os.environ`` (plus the entry cached in
# ``agenthub_data_root._ENTRIES``) made every later test in the same process
# resolve to ``ad01-launcher-*`` or fail with DATA_ROOT_ENTRY_CONFLICT: that was
# test-suite leakage, not a product defect.  ``l05_ctl.STATE`` keeps the temp
# root it computed here, which is all these cases need.
_ENV_KEYS = ("AGENTHUB_DATA_DIR", "AGENTHUB_DATA_ROOT_MODE", "AGENTHUB_TEST_DATA_ROOT")
for extra in (ROOT, ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import agenthub_data_root as _adr  # noqa: E402
from agenthub_onboarding import port_owner  # noqa: E402

_SAVED_ENV = {k: os.environ.get(k) for k in _ENV_KEYS}
_SAVED_ENTRIES = dict(_adr._ENTRIES)

os.environ.pop("AGENTHUB_DATA_DIR", None)
os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
os.environ["AGENTHUB_TEST_DATA_ROOT"] = TMP

import l05_ctl  # noqa: E402

for _key, _value in _SAVED_ENV.items():
    if _value is None:
        os.environ.pop(_key, None)
    else:
        os.environ[_key] = _value
_adr._ENTRIES.clear()
_adr._ENTRIES.update(_SAVED_ENTRIES)


class OwnershipPredicate(unittest.TestCase):
    """A PID or a port alone is never ownership; both facts must line up."""

    def test_exact_root_and_port_is_ours(self):
        cmd = ('"C:\\x\\s5\\AgentHub_v0.4.0-preview\\.venv\\Scripts\\python.exe" -B '
               '-X utf8 "C:\\x\\s5\\AgentHub_v0.4.0-preview\\app\\server\\l05_server.py" '
               '--port 8791')
        self.assertTrue(l05_ctl.cmdline_is_ours(cmd, 8791, "C:\\x\\s5\\AgentHub_v0.4.0-preview"))

    def test_same_port_other_program_root_is_foreign(self):
        cmd = ('"C:\\x\\s6\\Other\\.venv\\Scripts\\python.exe" -B '
               '"C:\\x\\s6\\Other\\app\\server\\l05_server.py" --port 8791')
        self.assertFalse(l05_ctl.cmdline_is_ours(cmd, 8791, "C:\\x\\s5\\AgentHub_v0.4.0-preview"))

    def test_other_port_is_foreign(self):
        cmd = '"C:\\x\\s5\\AgentHub_v0.4.0-preview\\app\\server\\l05_server.py" --port 8792'
        self.assertFalse(l05_ctl.cmdline_is_ours(cmd, 8791, "C:\\x\\s5\\AgentHub_v0.4.0-preview"))

    def test_unrelated_process_is_foreign(self):
        for cmd in ('python -m http.server 8791',
                    'notepad.exe',
                    '"C:\\x\\s5\\AgentHub_v0.4.0-preview\\app\\server\\l05_server.py"'):
            self.assertFalse(l05_ctl.cmdline_is_ours(cmd, 8791,
                                                     "C:\\x\\s5\\AgentHub_v0.4.0-preview"))
        self.assertFalse(l05_ctl.cmdline_is_ours("", 8791, "C:\\x"))

    def test_port_equals_form_is_accepted(self):
        cmd = '"C:\\a\\app\\server\\l05_server.py" --port=8791'
        self.assertTrue(l05_ctl.cmdline_is_ours(cmd, 8791, "C:\\a"))

    def test_port_owner_resolves_legacy_and_packaged_server_paths(self):
        for server_path in (
                "C:\\a\\app\\server\\l05_server.py",
                "C:\\a\\src\\app\\server\\l05_server.py"):
            with self.subTest(server_path=server_path):
                self.assertEqual(port_owner._extract_root('"' + server_path + '"'), "C:\\a")


class PortResolution(unittest.TestCase):
    """B9: stop must find a custom port without the caller repeating it."""

    def setUp(self):
        l05_ctl.STATE.mkdir(parents=True, exist_ok=True)
        for path in (l05_ctl.PORTFILE, l05_ctl.PIDFILE):
            try:
                path.unlink()
            except OSError:
                pass

    def test_explicit_wins(self):
        l05_ctl.PORTFILE.write_text("8799\n", encoding="utf-8")
        self.assertEqual(l05_ctl.resolve_port(8791, {"port": 8792}), (8791, "argument"))

    def test_port_file_beats_record(self):
        l05_ctl.PORTFILE.write_text("8799\n", encoding="utf-8")
        self.assertEqual(l05_ctl.resolve_port(None, {"port": 8792}), (8799, "port.txt"))

    def test_record_is_used_when_file_missing(self):
        self.assertEqual(l05_ctl.resolve_port(None, {"port": 8792}), (8792, "pid-record"))

    def test_default_only_when_nothing_is_known(self):
        self.assertEqual(l05_ctl.resolve_port(None, {}), (8765, "default"))

    def test_corrupt_port_file_is_ignored(self):
        l05_ctl.PORTFILE.write_text("not-a-port\n", encoding="utf-8")
        self.assertEqual(l05_ctl.resolve_port(None, {"port": 8792}), (8792, "pid-record"))


class WaitPortFree(unittest.TestCase):
    """Stop-timeout logic: a port still bound must not be reported as freed."""

    def test_bound_port_is_not_free(self):
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            self.assertFalse(l05_ctl._wait_port_free(port, 0.6))

    def test_released_port_is_free(self):
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            port = srv.getsockname()[1]
        self.assertTrue(l05_ctl._wait_port_free(port, 1.5))


class InstanceToken(unittest.TestCase):
    """The instance token must change whenever any ownership fact changes."""

    def test_token_is_stable_for_same_facts(self):
        a = {"pid": 10, "port": 8791, "process_created_filetime": 123, "data_root": "D:\\d"}
        self.assertEqual(l05_ctl._owner_token(a), l05_ctl._owner_token(dict(a)))

    def test_token_changes_on_pid_reuse_facts(self):
        a = {"pid": 10, "port": 8791, "process_created_filetime": 123, "data_root": "D:\\d"}
        b = dict(a, process_created_filetime=124)
        c = dict(a, data_root="D:\\other")
        self.assertNotEqual(l05_ctl._owner_token(a), l05_ctl._owner_token(b))
        self.assertNotEqual(l05_ctl._owner_token(a), l05_ctl._owner_token(c))


if __name__ == "__main__":
    unittest.main(verbosity=2)
