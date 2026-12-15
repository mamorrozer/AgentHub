# -*- coding: utf-8 -*-
"""Closure regression tests: safe projection, zero-write GET, drafts, S03 grants, writeback."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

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


class ClosureProjectionGrantsWritebackTests(unittest.TestCase):
    def setUp(self) -> None:
        base_tmp = _safe_temp_base()
        self.tmp = Path(tempfile.mkdtemp(prefix="ah_closure_proj_", dir=str(base_tmp)))
        self.data = self.tmp / "data"
        self.data.mkdir(parents=True, exist_ok=True)
        self.src_proj = self.tmp / "user_repo"
        (self.src_proj / "src").mkdir(parents=True)
        (self.src_proj / "src" / "main.py").write_text("print('v1')\n", encoding="utf-8")
        (self.src_proj / ".env").write_text("API_KEY=SYNTHETIC_SECRET_VALUE\n", encoding="utf-8")
        (self.src_proj / ".git").mkdir()
        (self.src_proj / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (self.src_proj / "node_modules" / "pkg").mkdir(parents=True)
        (self.src_proj / "node_modules" / "pkg" / "index.js").write_text("module.exports={};\n", encoding="utf-8")
        (self.src_proj / ".agenthub_personal").mkdir()
        (self.src_proj / ".agenthub_personal" / "state.json").write_text("{}\n", encoding="utf-8")

        self._old_env = {k: os.environ.get(k) for k in (
            "AGENTHUB_DATA_ROOT_MODE", "AGENTHUB_TEST_DATA_ROOT", "AGENTHUB_DATA_DIR",
            "AGENTHUB_N02_CONFIG", "AGENTHUB_APPROVAL_TEST",
        )}
        os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
        os.environ["AGENTHUB_TEST_DATA_ROOT"] = str(self.data)
        os.environ["AGENTHUB_N02_CONFIG"] = str(self.data / "config" / "n02.json")
        os.environ["AGENTHUB_APPROVAL_TEST"] = "1"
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

    def _import_attach(self) -> str:
        from agenthub_projects import service
        plan = service.import_preview(
            str(self.src_proj), name="UserRepo", goal="real user goal", import_mode="attach")
        self.assertTrue(plan["can_apply"], plan)
        res = service.import_apply(plan["token"], approver="test-owner")
        self.assertTrue(res["ok"], res)
        return res["project_id"]

    def test_auto_draft_inputs_follow_workflow_contract(self) -> None:
        from agenthub_task_center.drafts import _pick_inputs
        paths = ["inputs/contract.md", "files/sample.py", "README.txt", "src/main.py", "README.md"]
        self.assertEqual(_pick_inputs([{"path": path} for path in paths]), ["README.md", "src/main.py"])

    def test_ordinary_import_workflow_flags_default_false(self) -> None:
        pid = self._import_attach()
        from agenthub_integration import project_bridge
        vroot = project_bridge.view_root(pid)
        marker = json.loads((vroot / "project.json").read_text(encoding="utf-8"))
        workflow = marker["workflow"]
        self.assertFalse(workflow["synthetic"], "ordinary imports must not default to synthetic")
        self.assertFalse(workflow["fake_workers_only"],
                         "ordinary imports must not default to fake-workers-only")

    def test_safe_projection_zero_write_get_drafts_grants_and_writeback(self) -> None:
        pid = self._import_attach()
        from agenthub_integration import model, project_bridge, writeback
        from agenthub_projects import grants, service

        vroot = project_bridge.view_root(pid)
        vfiles = vroot / "files"
        self.assertTrue((vfiles / "src" / "main.py").is_file())
        self.assertFalse((vfiles / ".env").exists())
        self.assertFalse((vfiles / ".git").exists())
        self.assertFalse((vfiles / "node_modules").exists())
        self.assertFalse((vfiles / ".agenthub_personal").exists())

        marker = json.loads((vroot / "project.json").read_text(encoding="utf-8"))
        self.assertEqual(marker["goal"], "real user goal")
        self.assertFalse(marker["workflow"]["synthetic"])

        # Zero-write GET check: record mtime of view manifest & project.json
        manifest = vroot / ".view_manifest.json"
        m_before = manifest.stat().st_mtime_ns
        doc = model.build(pid)
        self.assertEqual(manifest.stat().st_mtime_ns, m_before)
        self.assertTrue(any(p["id"] == pid and p["goal"] == "real user goal" for p in doc["projects"]))

        # Code-only project draft-compose + draft-write succeeds without NO_TEXT_INPUT
        from agenthub_task_center import config as tc_cfg, drafts
        cfg = tc_cfg.load()
        src_id = cfg.sources[0].id
        n02_pid = project_bridge.n02_id(pid)
        draft = drafts.compose(cfg, source_id=src_id, template="A_quick_fix",
                               project_id=n02_pid, goal="update main")
        self.assertFalse(any("no project code is executed" in item.lower() for item in draft["constraints"]))
        self.assertTrue(any("only workflow-owned files" in item.lower() for item in draft["constraints"]))
        self.assertTrue(any("project code may execute during verification" in item.lower()
                            for item in draft["constraints"]))
        self.assertTrue(any("max_model_launches=0" in item for item in draft["constraints"]))
        check = drafts.validate(cfg, draft, src_id)
        self.assertTrue(check["ok"], check)
        written = drafts.write(cfg, draft, src_id)
        self.assertTrue(written["written"], written)

        # Grant revocation blocks sync_n02, drafts.compose, and writeback
        active_g = grants.active_for(pid)
        self.assertIsNotNone(active_g)
        service.grant_revoke(active_g["grant_id"], approver="test-owner", reason="test revoke")
        sync_res = project_bridge.sync_n02(pid)
        self.assertFalse(sync_res["ok"])
        self.assertEqual(sync_res["code"], "S03_GRANT_REVOKED")
        with self.assertRaises(drafts.DraftRefused) as ctx:
            drafts.compose(cfg, source_id=src_id, template="A_quick_fix",
                           project_id=n02_pid, goal="blocked")
        self.assertEqual(ctx.exception.code, "S03_GRANT_REVOKED")

        # Re-grant write scope and test writeback plan -> apply -> rollback
        profiles = service._profiles()
        prev = grants.preview(profiles[pid], mode="files_writable",
                              write_allow=["src/**"], expires_hours=2)
        grants.approve(prev["ticket"], "test-owner", profiles)

        # Seed a completed task row + output dir in N02 ledger
        db_path = self.data / "n02" / "var" / "n02.db"
        from n02.store import open_store
        store = open_store(db_path)
        store.close()
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "INSERT INTO tasks (task_id, idempotency_key, content_sha256, file_sha256, "
                "draft_path, project_id, project_identity, mode, template, task_key, "
                "goal, constraints, allowed_files, expected_artifacts, required_capabilities, "
                "preferred_worker, budget, expires_at, state, received_at, updated_at, submitted_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("N02-WB-TEST-1", "idem-wb-1", "0" * 64, "1" * 64,
                 "x.task.json", n02_pid, pid, "WORKFLOW", "A_quick_fix", "k-wb-1",
                 "update main", "[]", "[]", "[]", "[]",
                 "local", "{}", "2099-01-01T00:00:00Z", "SUCCEEDED",
                 "2026-12-06T00:00:00Z", "2026-12-06T00:00:00Z", "test"),
            )
            conn.commit()
        finally:
            conn.close()

        out_dir = self.data / "n02" / "outbox" / "results" / "N02-WB-TEST-1" / "workspace" / "src"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "main.py").write_text("print('v2')\n", encoding="utf-8")

        planned = writeback.plan_writeback("N02-WB-TEST-1")
        self.assertTrue(planned["ok"])
        # Source file still v1 before apply
        self.assertEqual((self.src_proj / "src" / "main.py").read_text(encoding="utf-8"), "print('v1')\n")

        applied = writeback.apply_writeback(
            "N02-WB-TEST-1", confirm_sha256=planned["plan"]["plan_sha256"])
        self.assertTrue(applied["ok"])
        self.assertEqual((self.src_proj / "src" / "main.py").read_text(encoding="utf-8"), "print('v2')\n")

        rolled = writeback.rollback_writeback(applied["apply_id"])
        self.assertTrue(rolled["ok"])
        self.assertEqual((self.src_proj / "src" / "main.py").read_text(encoding="utf-8"), "print('v1')\n")

    def test_200_file_model_performance(self) -> None:
        perf_dir = self.tmp / "perf_200"
        (perf_dir / "src").mkdir(parents=True)
        for idx in range(200):
            (perf_dir / "src" / f"mod_{idx:03d}.py").write_text(f"VAL = {idx}\n", encoding="utf-8")
        from agenthub_projects import service
        plan = service.import_preview(str(perf_dir), name="Perf200", goal="perf", import_mode="attach")
        res = service.import_apply(plan["token"], approver="test-owner")
        pid = res["project_id"]
        from agenthub_integration import model
        _ = model.build(pid)
        t0 = time.monotonic()
        _ = model.build(pid)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        self.assertLess(elapsed_ms, 500.0, f"2nd model.build took {elapsed_ms:.1f}ms")


if __name__ == "__main__":
    unittest.main()
