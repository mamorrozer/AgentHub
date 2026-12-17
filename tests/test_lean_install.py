from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_managed


class PortableLauncher(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.install = runpy.run_path(str(Path(__file__).resolve().parents[1]/
                                         "scripts"/"install_agenthub_skill.py"))["install"]
        self.ah = self.home/"owner's tools"/"AH.cmd"
        self.ah.parent.mkdir()
        self.ah.write_text("echo test")

    def test_remembers_launcher_and_preserves_user_edits_across_clients(self):
        secondary = self.home/".claude/skills"
        secondary.mkdir(parents=True)
        self.install(self.home,self.ah)
        primary = self.home/".agents/skills/agenthub/SKILL.md"
        text = primary.read_text(encoding="utf8")
        self.assertIn("owner''s tools/AH.cmd' submit",text)
        self.install(self.home)
        self.assertEqual(primary.read_text(encoding="utf8"),text)
        custom = secondary/"agenthub/workers.md"
        custom.write_text("private")
        moved = self.home/"AH.cmd"
        self.ah.rename(moved)
        with self.assertRaisesRegex(ValueError,"preserved"):
            self.install(self.home,moved)
        self.assertEqual(custom.read_text(),"private")
        self.assertEqual(primary.read_text(encoding="utf8"),text)

    def test_portable_launcher_from_unrelated_directory(self):
        import subprocess
        root = Path(__file__).resolve().parents[1]
        launcher = root/"scripts/bin/AH.cmd"
        self.assertTrue(launcher.is_file())
        if os.name == "nt" and (root/".venv/Scripts/python.exe").exists():
            proc = subprocess.run([str(launcher), "submit", "--help"], cwd=self.home,
                                  capture_output=True, timeout=20)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(b"--prove-fix", proc.stdout)

    def test_missing_or_relative_client_cannot_start_managed(self):
        for val in ("", "ah.py", str(self.home/"missing.py")):
            with patch.dict(os.environ,AGENTHUB_LEAN_CLIENT=val),patch.object(
                    lean_managed.subprocess,"run") as child:
                result = lean_managed.call(self.home,"ah_workflow_run",{})
                self.assertEqual(result["reason_code"],"MANAGED_CLIENT_NOT_CONFIGURED")
                child.assert_not_called()

    def test_absolute_client_receives_dry_run(self):
        client = self.home/"ah.py"
        client.write_text("import json,sys\nprint(json.dumps(json.load(sys.stdin)))\n")
        with patch.dict(os.environ, AGENTHUB_LEAN_CLIENT=str(client)):
            self.assertTrue(lean_managed.call(self.home,"ah_workflow_run",{"dry_run":True})["dry_run"])
