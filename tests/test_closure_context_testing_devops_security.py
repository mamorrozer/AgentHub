# -*- coding: utf-8 -*-
"""Closure regression tests: S06 context, S07 interactive testing, S09 devops, security & UI."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "src" / "app") not in sys.path:
    sys.path.insert(0, str(ROOT / "src" / "app"))
if str(ROOT / "src" / "testing_studio") not in sys.path:
    sys.path.insert(0, str(ROOT / "src" / "testing_studio"))

import agenthub_data_root  # noqa: E402


def _safe_temp_base() -> Path:
    from agenthub_projects import scanner
    candidates = [
        os.environ.get("AGENTHUB_SAFE_TEST_TEMP"),
        os.environ.get("RUNNER_TEMP"),
        tempfile.gettempdir(),
        str(ROOT.parent / "_ah_safe_test_tmp"),
        str(Path(ROOT.drive + "\\_ah_safe_test_tmp")) if ROOT.drive else "/tmp/_ah_safe_test_tmp",
    ]
    for raw in candidates:
        if not raw:
            continue
        cand = Path(raw).expanduser().resolve()
        key = os.path.normcase(str(cand))
        if key == scanner.USER_PROFILE or any(
            key == s or key.startswith(s.rstrip("\\") + "\\") for s in scanner.SYSTEM_ROOTS
        ):
            continue
        cand.mkdir(parents=True, exist_ok=True)
        return cand
    raise RuntimeError("No safe non-system temp directory available")


class ClosureContextTestingDevopsSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        base_tmp = _safe_temp_base()
        self.tmp = Path(tempfile.mkdtemp(prefix="ah_closure_ctd_", dir=str(base_tmp)))
        self.data = self.tmp / "data"
        self.data.mkdir(parents=True, exist_ok=True)
        self.src_proj = self.tmp / "ctx_repo"
        self.src_proj.mkdir(parents=True)
        (self.src_proj / "README.md").write_text("# Context Repo\n\nReal docs.\n", encoding="utf-8")
        (self.src_proj / "app.py").write_text("x = 1\n", encoding="utf-8")

        self._old_env = {k: os.environ.get(k) for k in (
            "AGENTHUB_DATA_ROOT_MODE", "AGENTHUB_TEST_DATA_ROOT", "AGENTHUB_DATA_DIR",
            "AGENTHUB_N02_CONFIG", "L05_DATA_DIR",
        )}
        os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
        os.environ["AGENTHUB_TEST_DATA_ROOT"] = str(self.data)
        os.environ["AGENTHUB_N02_CONFIG"] = str(self.data / "config" / "n02.json")
        os.environ["L05_DATA_DIR"] = str(self.data)
        os.environ.pop("AGENTHUB_DATA_DIR", None)
        self.addCleanup(self._cleanup)
        agenthub_data_root.reset_entries()

        from scripts import v040_bootstrap
        v040_bootstrap.main(["--test", "--data-root", str(self.data)])

    def _cleanup(self) -> None:
        agenthub_data_root.reset_entries()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_s06_context_resolves_project_id_and_stores_in_data_root(self) -> None:
        from agenthub_projects import service
        from agenthub_ux import panel_api as ux_api
        plan = service.import_preview(str(self.src_proj), name="CtxRepo", goal="ctx", import_mode="attach")
        res = service.import_apply(plan["token"], approver="test-owner")
        pid = res["project_id"]

        status, doc = ux_api.handle_get("/api/l06/context/overview", {"project": pid})
        self.assertEqual(status, 200, doc)
        panel = doc["panel"]
        self.assertEqual(Path(panel["project"]["root"]).resolve(), self.src_proj.resolve())
        self.assertGreater(panel["counts"]["sources"], 0)
        self.assertTrue(agenthub_data_root.is_inside(self.data, Path(panel["store"]["dir"])))
        self.assertFalse((ROOT / ".context_store").exists())

        # Unregistered project ID must be refused
        bad_status, bad_doc = ux_api.handle_get("/api/l06/context/overview", {"project": "prj_nonexistent_999"})
        self.assertEqual(bad_status, 403)
        self.assertEqual(bad_doc["code"], "UX_PROJECT_UNREGISTERED")

    def test_s07_post_route_mounted_and_s09_snapshot_in_data_root(self) -> None:
        from agenthub_integration import panel_modules
        # S07 POST /api/l05/testing/run mounted
        st, doc = panel_modules.handle_post("/api/l05/testing/run", {"target": "nonexistent_target"})
        self.assertEqual(st, 400, doc)
        self.assertEqual(doc["code"], "BAD_TARGET")

        # S09 CLI init + ui-export writes to <data>/devops/snapshot.json
        from agenthub_devops import cli as devops_cli, schema, split, ui as devops_ui
        devops_cli.main(["init"])
        dev_root = self.data / "devops"
        self.assertTrue((dev_root / "state" / "freeze.json").is_file())
        self.assertFalse((ROOT / "goals").exists())

        # Write minimal goal and export snapshot
        sample_src = dev_root / "s09_src"
        (sample_src / "src").mkdir(parents=True)
        (sample_src / "src" / "mod.py").write_text("def ok(): return True\n", encoding="utf-8")
        goal = {
            "schema": schema.SCHEMA_GOAL,
            "goal_id": "G_CLOSURE_TEST",
            "title": "Closure S09 test",
            "baseline": {"source": "s09_src"},
            "modules": [{"module_id": "M1", "task_id": "T_M1", "title": "M1",
                         "owned_files": ["src/mod.py"], "depends_on": [],
                         "test_command": ["@PYTHON@", "-c", "print('ok')"]}],
        }
        (dev_root / "goals" / "G_CLOSURE_TEST.json").write_text(
            json.dumps(goal, ensure_ascii=False), encoding="utf-8")
        doc_split = split.split(dev_root, schema.load_goal(dev_root / "goals" / "G_CLOSURE_TEST.json"))
        devops_ui.export(dev_root, doc_split)
        self.assertTrue((dev_root / "snapshot.json").is_file())

        st_snap, snap_doc = panel_modules.handle_get("/api/v04/devops/snapshot", {})
        self.assertEqual(st_snap, 200, snap_doc)

    def test_security_hardening_and_ui_truthfulness(self) -> None:
        from agenthub_task_center.model import state_group
        self.assertEqual(state_group("SOME_NEW_STATE"), "unknown")

        from l05.l05_security import Security
        sec = Security(8910)
        for _ in range(80):
            sec.new_session()
        self.assertLessEqual(len(sec.sessions), 64)

        # Verify UI assets do not contain stale placeholders or machine paths
        for rel in ("ui/index.html", "ui/app.js", "ui/views.js", "ui/testing.html"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("未接入 T01", text, rel)
            self.assertNotIn("D:\\" + "AgentHub\\lab", text, rel)

        # Verify trusted approver on grant-revoke ignores spoofed caller approver
        from agenthub_projects import api as s03_api, grants, service
        plan = service.import_preview(str(self.src_proj), name="SecRepo", goal="sec", import_mode="attach")
        res = service.import_apply(plan["token"], approver="test-owner")
        g = grants.active_for(res["project_id"])
        st, rev = s03_api.handle_post("/api/s03/action", {
            "action": "grant-revoke",
            "grant_id": g["grant_id"],
            "approver": "spoofed-admin",
            "reason": "security check",
        })
        self.assertEqual(st, 200, rev)
        self.assertTrue(rev["grant"]["revoked_by"].startswith("os:"))
        self.assertNotEqual(rev["grant"]["revoked_by"], "spoofed-admin")


if __name__ == "__main__":
    unittest.main()
