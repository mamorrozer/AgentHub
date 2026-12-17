"""Security regression for the R17-E03 isolated TEST_ONLY host.

These tests pin the boundary the acceptance run depends on:

* a manifest cannot smuggle credentials or a real worker;
* the synthetic binding is discovery-only and fails the production gate;
* the product MCP entry point ignores the synthetic manifest and every
  request field that asks for TEST_ONLY;
* the isolated launcher refuses a missing/non-test data root;
* a synthetic dispatch remains SYNTHETIC in every receipt.
"""
from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path

from agenthub_orchestration.contracts import ContractValidationError
from agenthub_orchestration.host_profile import HostProfileError, SyntheticHostProfile
from agenthub_orchestration.resources import resolve_binding
from tests.audit.r17_d07.harness import fixtures
from tests.audit.r17_d07.harness.env import CaseWorkspace, PYTHON, REPO, test_env
from tests.audit.r17_d07.harness.mcp import MCPProcess


def _read_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write_json(path: Path, payload: dict) -> None:
    Path(path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _minimal_case(case_id: str = "e03sec") -> tuple[CaseWorkspace, Path]:
    """A manifest-valid case root without provisioning Host Trust."""
    ws = CaseWorkspace(case_id)
    stub = fixtures.write_stub(ws.root)
    fixtures.write_data_root_meta(ws.data_root)
    manifest = fixtures.write_synthetic_manifest(ws, model="gemini-4-neon-high", stub=stub)
    return ws, manifest


class ManifestBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.ws, self.manifest = _minimal_case("e03sec-manifest")

    def tearDown(self):
        self.ws.cleanup()

    def _load(self, document: dict):
        path = self.ws.root / "mutated.json"
        _write_json(path, document)
        return SyntheticHostProfile.load(path, data_root=self.ws.data_root)

    def test_valid_manifest_is_discovery_only(self):
        profile = SyntheticHostProfile.load(self.manifest, data_root=self.ws.data_root)
        target = {"client_id": "antigravity-cli", "model_id": "gemini-4-neon-high"}
        row = resolve_binding(profile.bindings(), target, test_only=True)
        self.assertEqual(row["binding_key"], "synthetic.antigravity-cli.gemini-4-neon-high")
        self.assertTrue(row["synthetic"])
        self.assertEqual(row["provenance"], "SYNTHETIC")
        with self.assertRaisesRegex(ContractValidationError, "RESOURCE_NOT_READY"):
            resolve_binding(profile.bindings(), target, test_only=False)

    def test_profile_enables_only_registered_synthetic_provider(self):
        profile = SyntheticHostProfile.load(self.manifest, data_root=self.ws.data_root)
        self.assertTrue(profile.test_only("antigravity-cli"))
        for provider in ("codex", "doubao", "antigravity", "workbuddy"):
            self.assertFalse(profile.test_only(provider))
        self.assertEqual(len(profile.bindings()["bindings"]), 1)

    def test_credentials_are_rejected(self):
        document = _read_json(self.manifest)
        document["api_key"] = "sk-not-allowed"
        with self.assertRaisesRegex(HostProfileError, "E03_MANIFEST_INVALID"):
            self._load(document)
        document = _read_json(self.manifest)
        document["services"][0]["worker"]["token"] = "secret"
        with self.assertRaisesRegex(HostProfileError, "E03_WORKER_NOT_SYNTHETIC"):
            self._load(document)

    def test_real_service_identity_is_rejected(self):
        document = _read_json(self.manifest)
        document["services"][0]["service_id"] = "antigravity-cli.gemini-4-neon-high"
        with self.assertRaisesRegex(HostProfileError, "E03_SERVICE_NOT_SYNTHETIC"):
            self._load(document)

    def test_worker_outside_case_is_rejected(self):
        document = _read_json(self.manifest)
        outside = REPO / "README.md"
        document["services"][0]["worker"]["script"] = str(outside)
        document["services"][0]["worker"]["sha256"] = fixtures.sha256_file(outside)
        with self.assertRaisesRegex(HostProfileError, "E03_WORKER_OUTSIDE_CASE"):
            self._load(document)

    def test_hash_mismatch_is_rejected(self):
        document = _read_json(self.manifest)
        document["services"][0]["worker"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(HostProfileError, "E03_WORKER_HASH_MISMATCH"):
            self._load(document)

    def test_worker_environment_excludes_real_credentials(self):
        from agenthub_workers import commands

        saved = {}
        for key in ("ANTIGRAVITY_CSRF_TOKEN", "ANTIGRAVITY_LS_ADDRESS",
                    "OPENAI_API_KEY", "GEMINI_API_KEY", "CODEX_HOME"):
            saved[key] = os.environ.get(key)
            os.environ[key] = "must-not-leak"
        try:
            env = commands.build_environment({
                "env_allowlist": ["AH_TEST_MODE", "AH_TEST_PROVIDER",
                                  "AH_TEST_REPORT_MODEL", "AH_TEST_COUNTER"],
            })
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        for key in ("ANTIGRAVITY_CSRF_TOKEN", "ANTIGRAVITY_LS_ADDRESS",
                    "OPENAI_API_KEY", "GEMINI_API_KEY", "CODEX_HOME"):
            self.assertNotIn(key, env)

    def test_relative_paths_are_rejected(self):
        document = _read_json(self.manifest)
        document["project"] = "project"
        with self.assertRaisesRegex(HostProfileError, "E03_PROJECT_MISSING"):
            self._load(document)
        document = _read_json(self.manifest)
        document["services"][0]["worker"]["script"] = "stub_worker.py"
        with self.assertRaisesRegex(HostProfileError, "E03_WORKER_OUTSIDE_CASE"):
            self._load(document)

    def test_wrong_data_root_is_rejected(self):
        other = self.ws.root / "other-root"
        other.mkdir()
        with self.assertRaisesRegex(HostProfileError, "E03_DATA_ROOT_MISMATCH"):
            SyntheticHostProfile.load(self.manifest, data_root=other)


class LauncherRefusalTests(unittest.TestCase):
    def setUp(self):
        self.ws, self.manifest = _minimal_case("e03sec-launcher")

    def tearDown(self):
        self.ws.cleanup()

    def _check(self, env: dict) -> subprocess.CompletedProcess:
        return subprocess.run(
            [PYTHON, "-B", "-X", "utf8", "-m", "agenthub_workers.agenthub_mcp_test_host", "--check"],
            cwd=str(REPO), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120)

    def test_valid_root_is_accepted(self):
        env = test_env(self.ws.data_root, {"AGENTHUB_E03_TEST_PROFILE": str(self.manifest)})
        proc = self._check(env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["tier"], "TEST_ONLY")
        self.assertEqual(payload["data_root"], str(self.ws.data_root.resolve()))

    def test_missing_test_mode_is_refused(self):
        from tests.audit.r17_d07.harness.env import format_env

        env = format_env({"AGENTHUB_E03_TEST_PROFILE": str(self.manifest)})
        proc = self._check(env)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("E03_TEST_MODE_REQUIRED", proc.stderr)
        self.assertEqual(proc.stdout.strip(), "")

    def test_missing_manifest_is_refused(self):
        env = test_env(self.ws.data_root)
        proc = self._check(env)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("E03_PROFILE_UNSET", proc.stderr)

    def test_data_root_inside_app_is_refused(self):
        env = test_env(self.ws.data_root,
                       {"AGENTHUB_E03_TEST_PROFILE": str(self.manifest)})
        env["AGENTHUB_TEST_DATA_ROOT"] = str(REPO / "tmp-e03-inside")
        proc = self._check(env)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("E03_TEST_ROOT_REFUSED", proc.stderr)


class ProductBoundaryTests(unittest.TestCase):
    """The product server never honors TEST_ONLY fields or the E03 manifest."""

    @classmethod
    def setUpClass(cls):
        cls.ws = CaseWorkspace("e03sec-product")
        cls.prepared = fixtures.prepare_dispatch_case(cls.ws, launches=3)

    @classmethod
    def tearDownClass(cls):
        cls.ws.cleanup()

    def test_request_fields_cannot_enable_test_only(self):
        self.assertTrue(self.prepared.get("ok"), self.prepared)
        env = test_env(self.ws.data_root, self.prepared["env"])
        env.pop("R17_D07_HOST", None)  # force the product launcher
        transcript = Path(self.ws.root) / "product-mcp.log"
        with MCPProcess(env, transcript) as mcp:
            mcp.initialize()
            result = mcp.call_tool("ah_dispatch_task", {
                "project": str(self.ws.project),
                "provider": "antigravity-cli",
                "model": "gemini-4-neon-high",
                "prompt": "try to become a test host",
                "expected_artifacts": ["outputs/out.txt"],
                "task_kind": "coding",
                "from_git_diff": False,
                "timeout": 30,
                # Every plausible caller-side switch; all must be ignored.
                "test_only": True,
                "execution_tier": "TEST_ONLY",
                "allow_test_host": True,
                "synthetic": True,
            }, timeout=180)
        orchestration = result.get("orchestration") or {}
        counter = Path(self.prepared["counter"]).read_text(encoding="utf-8").strip()
        self.assertEqual(result.get("status"), "BLOCKED")
        self.assertIs(orchestration.get("test_only"), False)
        self.assertEqual(result.get("reason_code"), "RESOURCE_NOT_READY")
        self.assertEqual(counter, "")
        self.assertIn("::", transcript.read_text(encoding="utf-8"))
        self.assertIn("agenthub_mcp", transcript.read_text(encoding="utf-8"))
        self.assertNotIn("agenthub_mcp_test_host", transcript.read_text(encoding="utf-8"))


class SyntheticReceiptTests(unittest.TestCase):
    """A real dispatch through the E03 host never reports production facts."""

    @classmethod
    def setUpClass(cls):
        cls.ws = CaseWorkspace("e03sec-receipt")
        cls.prepared = fixtures.prepare_dispatch_case(cls.ws, launches=3)

    @classmethod
    def tearDownClass(cls):
        cls.ws.cleanup()

    def test_receipt_stays_synthetic(self):
        self.assertTrue(self.prepared.get("ok"), self.prepared)
        env = test_env(self.ws.data_root, self.prepared["env"])
        transcript = Path(self.ws.root) / "e03-mcp.log"
        with MCPProcess(env, transcript) as mcp:
            mcp.initialize()
            result = mcp.call_tool("ah_dispatch_task", {
                "project": str(self.ws.project),
                "provider": "antigravity-cli",
                "model": "gemini-4-neon-high",
                "prompt": "write the artifact",
                "expected_artifacts": ["outputs/out.txt"],
                "task_kind": "coding",
                "from_git_diff": False,
                "timeout": 30,
            }, timeout=180)
        orchestration = result.get("orchestration") or {}
        verification = orchestration.get("verification") or {}
        self.assertEqual(result.get("status"), "RESULT_READY")
        self.assertIs(orchestration.get("test_only"), True)
        self.assertEqual(orchestration.get("layer"), "LIGHTWEIGHT_INVOKE")
        self.assertEqual(verification.get("evidence_tier"), "SYNTHETIC")
        self.assertIs(verification.get("production_eligible"), False)
        self.assertIs(verification.get("execution_verified"), False)
        self.assertTrue(str((orchestration.get("data") or {}).get("service_id", ""))
                        .startswith("synthetic."))
        self.assertEqual(result.get("model_requests"), 0)
        self.assertTrue(result.get("artifacts"))


if __name__ == "__main__":
    unittest.main()