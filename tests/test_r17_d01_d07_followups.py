"""R17-D01 follow-ups for D07 findings F01, F02, F03, F06 (test-first)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "src", ROOT / "adapters" / "client_integration" / "src"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

_TEST_DATA_ROOT = tempfile.mkdtemp(prefix="r17-d01-d07-followups-")
os.environ.setdefault("AGENTHUB_DATA_ROOT_MODE", "test")
os.environ.setdefault("AGENTHUB_TEST_DATA_ROOT", _TEST_DATA_ROOT)


class F01ProjectPolicyGateTests(unittest.TestCase):
    """D07-F01: a project-shaped policy without default_project must not crash ah_status."""

    def test_project_named_policy_resolves_to_its_own_project(self):
        from agenthub_workers import provider_cli
        project = Path(tempfile.mkdtemp(prefix="r17-f01-")) / "r02-project"
        project.mkdir()
        policy = {"projects": {project.name: {
            "enabled": True,
            "antigravity": {"enabled": True, "auth_status": "logged_in",
                            "subscription_status": "available",
                            "models": ["gemini-4-neon-high"]}}}}
        gate = provider_cli._codex_gate_for_project(policy, project)
        self.assertFalse(gate["eligible"])
        self.assertNotIn("PROJECT_UNKNOWN", gate["reasons"])
        self.assertTrue(gate["reasons"])

    def test_unrelated_policy_reports_project_unknown_instead_of_agenthub(self):
        from agenthub_workers import provider_cli
        project = Path(tempfile.mkdtemp(prefix="r17-f01-")) / "other-project"
        project.mkdir()
        policy = {"projects": {"unrelated-a": {"enabled": True},
                               "unrelated-b": {"enabled": True}}}
        gate = provider_cli._codex_gate_for_project(policy, project)
        self.assertFalse(gate["eligible"])
        self.assertIn("PROJECT_UNKNOWN", gate["reasons"])

    def test_default_project_still_used_as_fallback(self):
        from agenthub_workers import provider_cli
        project = Path(tempfile.mkdtemp(prefix="r17-f01-")) / "worker"
        project.mkdir()
        policy = {"default_project": "main",
                  "projects": {"main": {"enabled": True,
                                        "codex": {"enabled": True,
                                                  "subscription_status": "available"}}}}
        gate = provider_cli._codex_gate_for_project(policy, project)
        self.assertTrue(gate["eligible"])


class F02ArtifactEvidenceTests(unittest.TestCase):
    """D07-F02: failed dispatch results never echo declared paths as artifacts."""

    TASK = {"task_id": "t1", "plan_id": "p1", "step_id": "s1", "run_id": "r1",
            "attempt_id": "a1", "client_id": "antigravity-cli", "model": "m"}

    def test_declared_paths_are_not_artifacts_when_collection_failed(self):
        from l01 import bridge
        result = bridge._public_result(
            self.TASK, status="REJECTED", reason="ARTIFACT_MISSING",
            artifacts=["outputs/out.txt"],
            publish={"published": [], "artifacts": []}, test_only=True)
        self.assertEqual(result["artifacts"], [])
        self.assertEqual(result["artifacts_state"], "NOT_COLLECTED")

    def test_verified_artifacts_are_reported_with_hash(self):
        from l01 import bridge
        result = bridge._public_result(
            self.TASK, status="RESULT_READY", reason="OK",
            artifacts=["outputs/out.txt"],
            publish={"published": [{"path": "outputs/out.txt", "sha256": "a" * 64, "bytes": 3}],
                     "artifacts": [{"path": "outputs/out.txt", "verified": True,
                                    "sha256": "a" * 64, "bytes": 3}]},
            test_only=True)
        self.assertEqual(result["artifacts_state"], "VERIFIED")
        self.assertEqual(result["artifacts"], [{"path": "outputs/out.txt",
                                                "sha256": "a" * 64, "bytes": 3}])


class F03A12ExternalEvidenceRootTests(unittest.TestCase):
    """D07-F03: A12 evidence root is configurable and sandbox can live outside the repo."""

    def test_evidence_root_env_places_sandbox_outside_repo(self):
        from tests.a12 import harness
        with tempfile.TemporaryDirectory(prefix="r17-f03-") as tmp:
            previous = os.environ.get("A12_EVIDENCE_ROOT")
            os.environ["A12_EVIDENCE_ROOT"] = tmp
            try:
                root = harness.evidence_root()
                self.assertEqual(root, Path(tmp).resolve())
                with harness.Isolation() as isolation:
                    self.assertTrue(str(isolation.data.resolve()).startswith(str(Path(tmp).resolve())))
                    self.assertNotIn(str(harness.ROOT.resolve()), str(isolation.data.resolve()))
            finally:
                if previous is None:
                    os.environ.pop("A12_EVIDENCE_ROOT", None)
                else:
                    os.environ["A12_EVIDENCE_ROOT"] = previous

    def test_report_path_tolerates_outside_repo(self):
        from tests.a12 import harness
        self.assertEqual(harness.display_path(harness.ROOT / "src" / "x.py"), "src/x.py")
        external = Path(tempfile.gettempdir()) / "a12-outside" / "REQUEST.json"
        shown = harness.display_path(external)
        self.assertNotIn(str(harness.ROOT.resolve()), shown)
        self.assertTrue(shown.endswith("REQUEST.json"))


class F06FirstRunDoctorTests(unittest.TestCase):
    """D07-F06: unconfigured data root is a consistent WARN before first run."""

    def test_unset_data_root_before_config_is_warn(self):
        from agenthub_install import clean_doctor
        checks = [
            {"name": "first_run_config", "status": "WARN", "detail": "missing"},
            {"name": "shipped_doctor", "status": "WARN", "pending": ["runtime_separation"]},
        ]
        status, next_step = clean_doctor.summarize_status(checks, config_present=False,
                                                          pending_first_run=["runtime_separation"])
        self.assertEqual(status, "WARN")
        self.assertIn("wizard.cmd", next_step)

    def test_configured_data_root_with_pending_checker_still_judged_by_checks(self):
        from agenthub_install import clean_doctor
        checks = [
            {"name": "first_run_config", "status": "WARN", "detail": "missing"},
            {"name": "shipped_doctor", "status": "PASS", "detail": {}},
        ]
        status, _ = clean_doctor.summarize_status(checks, config_present=False,
                                                  pending_first_run=[])
        self.assertEqual(status, "PASS")

    def test_real_failure_is_still_fail(self):
        from agenthub_install import clean_doctor
        checks = [{"name": "shipped_doctor", "status": "FAIL", "detail": "x"}]
        status, _ = clean_doctor.summarize_status(checks, config_present=True,
                                                  pending_first_run=[])
        self.assertEqual(status, "FAIL")

    def test_wizard_yes_never_reads_stdin(self):
        from agenthub_onboarding import wizard_flow
        with tempfile.TemporaryDirectory(prefix="r17-f06-") as tmp:
            base = Path(tmp)
            root = base / "app"
            data = base / "data"
            root.mkdir()
            card = {"install": {}, "python": {"gate": {"ok": True}}, "port": {"port": 8765},
                    "migration": {"supported": True}, "clients": []}
            written = {"ok": True, "config": {}, "receipt": {"created": str(root / "config.json"),
                                                             "agents": ["local"],
                                                             "effective_mode": "OFFLINE_BY_DEFAULT",
                                                             "online_enabled": False}}
            with patch.object(wizard_flow.preflight, "build", return_value=card), \
                 patch.object(wizard_flow.preflight, "render", return_value="card"), \
                 patch.object(wizard_flow.paths_probe, "data_root_state", return_value={}), \
                 patch.object(wizard_flow.paths_probe, "suggested_root", return_value=base / "suggested"), \
                 patch.object(wizard_flow.paths_probe, "write_panel_port"), \
                 patch("agenthub_install.first_run.write_config", return_value=written), \
                 patch("agenthub_onboarding.declarations.ensure", return_value={}), \
                 patch("agenthub_onboarding.contracts.collab_entry", return_value={"state": "DECLARED"}), \
                 patch("agenthub_onboarding.contracts.migration_contract", return_value={"state": "DECLARED"}), \
                 patch("builtins.input", side_effect=AssertionError("--yes must not prompt")):
                result = wizard_flow.run(root, yes=True, data_root=str(data))
            self.assertTrue(result["ok"])
            self.assertEqual(result["data_root"], str(data.resolve()))


if __name__ == "__main__":
    unittest.main()
