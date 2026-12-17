"""Run the release quick-fix without consuming a real approval or model budget."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class LocalFlow(unittest.TestCase):
    def test_virtual_delivery_and_prelaunch_refusals(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, AGENTHUB_DATA_ROOT_MODE="test",
                       AGENTHUB_TEST_DATA_ROOT=str(Path(tmp)/"data"), PYTHONPATH=str(root/"src"))
            check = subprocess.run([sys.executable, "-B", "-c", PROBE, tmp], cwd=root,
                                   env=env, capture_output=True, timeout=90)
            self.assertEqual(check.returncode, 0, check.stderr[-1500:])
            self.assertIn(b"checked 3 cases", check.stdout)


PROBE = """
from pathlib import Path
import sys, shutil
from unittest.mock import patch
from contextlib import nullcontext
sys.path.insert(0, "src/integration/l04_collab")
from l04_collab.orchestrator import Orchestrator, ownership
from l04_collab import h02
from n04_workflows.catalog import quick_fix
assert h02._load() is not None
for name, guard in [
    ("normal", nullcontext()),
    ("missing", patch.object(Orchestrator, "_request", side_effect=FileNotFoundError())),
    ("conflict", patch.object(ownership, "claim", return_value={"ok": False})),
]:
    project = Path(sys.argv[1])/name
    shutil.copytree("config/n04/payloads/A_quick_fix", project/"inputs/payloads/A_quick_fix")
    shutil.copytree("config/n04/task_tools", project/"tools")
    (project/"inputs/interface.md").write_text("pricing")
    for folder in ("src", "tests"):
        (project/folder).mkdir()
        (project/folder/"__init__.py").touch()
    engine = Orchestrator(project, quick_fix())
    engine.prepare()
    with guard:
        report = engine.run()
    assert report["status"] == ("COMPLETED" if name=="normal" else "BLOCKED"), report
    assert "IN_FLIGHT" not in report["dispatch_ledger"]["states"], report
    book = report["orchestration_budget"]
    assert book["reserved"] == 0 and book["used"] == int(name=="normal"), book
    assert (project/"src/pricing.py").exists() == (name=="normal")
print("checked 3 cases")
"""
