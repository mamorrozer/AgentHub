# -*- coding: utf-8 -*-
"""Closure regression tests: onboarding, program-root read-only, test isolation, codex fail-closed."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "testing_studio") not in sys.path:
    sys.path.insert(0, str(ROOT / "testing_studio"))

import agenthub_data_root  # noqa: E402


class ClosureOnboardingReadOnlyTests(unittest.TestCase):
    def setUp(self) -> None:
        base_tmp = Path(ROOT.anchor) / "AgentHub_Closure_Test_Tmp"
        base_tmp.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="ah_closure_ro_", dir=str(base_tmp)))
        self.data = self.tmp / "data"
        self.data.mkdir(parents=True, exist_ok=True)
        self.prod_sentinel = self.tmp / "prod_sentinel"
        self.prod_sentinel.mkdir(parents=True, exist_ok=True)
        (self.prod_sentinel / "marker.txt").write_text("do-not-touch\n", encoding="utf-8")

        self._old_env = {k: os.environ.get(k) for k in (
            "AGENTHUB_DATA_ROOT_MODE", "AGENTHUB_TEST_DATA_ROOT", "AGENTHUB_DATA_DIR",
            "AGENTHUB_N02_CONFIG", "L05_DATA_DIR", "AGENTHUB_S03_DATA",
            "AGENTHUB_CONTEXT_HOME",
        )}
        os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
        os.environ["AGENTHUB_TEST_DATA_ROOT"] = str(self.data)
        os.environ.pop("AGENTHUB_DATA_DIR", None)
        os.environ.pop("AGENTHUB_N02_CONFIG", None)
        os.environ.pop("L05_DATA_DIR", None)
        os.environ.pop("AGENTHUB_S03_DATA", None)
        os.environ.pop("AGENTHUB_CONTEXT_HOME", None)
        agenthub_data_root.reset_entries()

    def tearDown(self) -> None:
        agenthub_data_root.reset_entries()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_bootstrap_registers_demo_and_all_modules_stay_in_data_root(self) -> None:
        from scripts import v040_bootstrap
        rc = v040_bootstrap.main(["--test", "--data-root", str(self.data)])
        self.assertEqual(rc, 0)
        os.environ.pop("AGENTHUB_DATA_DIR", None)

        from agenthub_integration import model
        doc = model.build()
        projects = doc.get("projects") or []
        self.assertGreaterEqual(len(projects), 1)
        self.assertTrue(any("v030-demo" in p["name"] for p in projects), projects)

        # Four-view consistency must remain ok=True
        from scripts import consistency_report
        cons = consistency_report.collect(self.data)
        self.assertTrue(cons["ok"], cons)

        # Verify S05/S06/S07/S09 writable roots resolve inside self.data, NEVER app_root
        from agenthub_context import config as ctx_cfg
        ctx_root = ctx_cfg.default_store_root()
        self.assertTrue(agenthub_data_root.is_inside(self.data, ctx_root), ctx_root)
        self.assertFalse(agenthub_data_root.is_inside(ROOT, ctx_root), ctx_root)
        self.assertFalse((ROOT / ".context_store").exists())

        from agenthub_testing import util as test_util
        self.assertTrue(agenthub_data_root.is_inside(self.data, test_util.runs_dir(ROOT)))
        self.assertTrue(agenthub_data_root.is_inside(self.data, test_util.specs_dir(ROOT)))
        self.assertTrue(agenthub_data_root.is_inside(self.data, test_util.tools_dir(ROOT)))

        from agenthub_devops import cli as devops_cli
        dev_root = devops_cli._default_root()
        self.assertTrue(agenthub_data_root.is_inside(self.data, dev_root))
        self.assertFalse(agenthub_data_root.is_inside(ROOT, dev_root))

        from modules.s05_browser_workspace.agenthub_browser_workspace import config as s05_cfg
        cfg = s05_cfg.load_config()
        self.assertTrue(agenthub_data_root.is_inside(self.data, Path(cfg.var_dir)))
        self.assertTrue(agenthub_data_root.is_inside(self.data, Path(cfg.evidence_dir)))

        # Sentinel production root must be untouched
        self.assertEqual(["marker.txt"], [p.name for p in self.prod_sentinel.iterdir()])

    def test_codex_fail_closed_when_not_installed(self) -> None:
        if os.environ.get("AGENTHUB_CODEX_EXE"):
            self.skipTest("AGENTHUB_CODEX_EXE is set in this environment")
        from personal import core, quota
        from tests.agenthub_test_support import owner_enable_codex
        proj = self.data / "projects" / "codex_neg"
        core.project_init(proj, "codex fail closed check")
        owner_enable_codex(proj)
        quota.grant(proj, "codex", "execute", 1)
        res = quota.acquire(entrypoint="controller", project=proj,
                            client="codex", model="codex-local",
                            role="execute", origin="controller")
        self.assertFalse(res.get("allowed"))
        self.assertEqual(res.get("reason_code"), "RUNTIME_NOT_INSTALLED")


if __name__ == "__main__":
    unittest.main()
