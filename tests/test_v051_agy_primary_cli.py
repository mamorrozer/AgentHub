"""Offline tests for data-root runtime_probe, provider_cli probe/project-authorize, and Antigravity dual-model workflow."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agenthub_workers import provider_cli as cli, provider_verification as verification
from l01 import runtime_probe


class AntigravityPrimaryCliTests(unittest.TestCase):
    def test_runtime_probe_records_in_data_root_with_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data_root"
            legacy_dir = root / "legacy_evidence"
            doc = {
                "schema": "agenthub.l01.runtime-probe/1",
                "client": "antigravity",
                "executable": str(root / "agy.exe"),
                "executable_sha256": "a" * 64,
                "stdout_sha256": "b" * 64,
                "ok": True,
                "model_requests": 0,
            }
            with patch.object(runtime_probe, "EVIDENCE", legacy_dir), \
                    patch("agenthub_data_root.resolve", return_value=data_root):
                saved = runtime_probe.record(doc)
                self.assertEqual(saved, data_root / "evidence" / "runtime" / "antigravity.json")
                self.assertFalse((legacy_dir / "antigravity.json").exists())
                self.assertEqual(runtime_probe.load("antigravity")["executable_sha256"], "a" * 64)
                self.assertTrue(runtime_probe.valid("antigravity", expected_sha256="a" * 64))

                # Legacy fallback when data_root file does not exist
                saved.unlink()
                legacy_dir.mkdir(parents=True, exist_ok=True)
                (legacy_dir / "antigravity.json").write_text(json.dumps(doc), encoding="utf-8")
                self.assertEqual(
                    runtime_probe.evidence_path("antigravity", for_write=False),
                    legacy_dir / "antigravity.json",
                )
                self.assertTrue(runtime_probe.valid("antigravity", expected_sha256="a" * 64))

    def test_probe_command_requires_tty_and_pin_then_writes_data_root(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()

            # Non-TTY without --test-harness fails closed
            with patch("sys.stdin.isatty", return_value=False):
                with self.assertRaisesRegex(PermissionError, "TTY_REQUIRED"):
                    cli.cmd_probe(SimpleNamespace(provider="antigravity-cli", approved_by="owner", test_harness=False))

            # Unpinned executable fails closed
            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value={
                        "installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": False,
                    }):
                out = cli.cmd_probe(SimpleNamespace(provider="antigravity-cli", approved_by="owner", test_harness=True))
                self.assertFalse(out["ok"])
                self.assertEqual(out["code"], "OWNER_PIN_REQUIRED")

            # Pinned executable records into data_root with 0 model requests
            probe_doc = {
                "schema": "agenthub.l01.runtime-probe/1",
                "client": "antigravity",
                "executable": str(fake_exe),
                "executable_sha256": sha,
                "version_parsed": "1.5.29",
                "stdout_sha256": "c" * 64,
                "ok": True,
                "model_requests": 0,
            }
            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value={
                        "installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": True,
                    }), \
                    patch.object(runtime_probe, "probe", return_value=probe_doc):
                out = cli.cmd_probe(SimpleNamespace(provider="antigravity-cli", approved_by="owner", test_harness=True))
                self.assertTrue(out["ok"])
                self.assertEqual(out["model_requests"], 0)
                self.assertTrue(Path(out["path"]).is_file())
                self.assertEqual(Path(out["path"]), data_root / "evidence" / "runtime" / "antigravity.json")

    def test_project_authorize_unblocks_verify_check_to_preflight_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            work = root / "agy-check"
            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()

            cli.cmd_verify_plan(SimpleNamespace(work=str(work), provider="antigravity-cli", model="gemini-4-hydrogen-medium"))

            # Unknown model is rejected fail-closed
            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}):
                with self.assertRaisesRegex(ValueError, "MODEL_NOT_IN_CATALOG"):
                    cli.cmd_project_authorize(SimpleNamespace(
                        project=str(work), provider="antigravity-cli", model=["not-a-real-model"],
                        grant_launches=0, auth_mode=None, enable_verify_plan=False, test_harness=True,
                    ))

                # Authorize project + grant 1 launch + enable verify_plan
                res = cli.cmd_project_authorize(SimpleNamespace(
                    project=str(work), provider="antigravity-cli",
                    model=["gemini-4-hydrogen-medium", "claude-sonnet-5-5-medium"],
                    grant_launches=1, auth_mode=None, enable_verify_plan=True, test_harness=True,
                ))
                self.assertTrue(res["ok"])
                self.assertEqual(res["granted_launches"], 1)
                self.assertTrue(res["verify_plan_enabled"])
                self.assertEqual(res["model_requests"], 0)

                # With Host Trust, pin, and runtime_probe satisfied, verify-check advances to PREFLIGHT_ONLY
                with patch("agenthub_workers.host_trust.verify_host_trust", return_value={
                    "ok": True, "trust_profile": "LOCAL_TRUSTED_OWNER",
                }), patch("agenthub_workers.provider_config.get_provider_override", return_value={
                    "executable": str(fake_exe), "executable_sha256": sha,
                }), patch.object(runtime_probe, "valid", return_value=True):
                    report = verification.inspect(work, "antigravity-cli", "gemini-4-hydrogen-medium", "low")
                    self.assertEqual(report["status"], "PREFLIGHT_ONLY")
                    self.assertEqual(report["blockers"], [])
                    self.assertEqual(report["model_requests"], 0)

    def test_antigravity_dual_model_workflow_template_is_codex_free(self):
        wf_path = Path(__file__).resolve().parents[1] / "adapters" / "antigravity" / "workflows" / "antigravity_dual_model.workflow.json"
        doc = json.loads(wf_path.read_text(encoding="utf-8"))
        self.assertFalse(doc["codex_required"])
        self.assertFalse(doc["paid_overage_enabled"])
        self.assertEqual(doc["retry"], "FORBIDDEN")
        stages = {s["id"]: s for s in doc["stages"]}
        self.assertEqual(stages["implement"]["provider"], "antigravity-cli")
        self.assertEqual(stages["independent_review"]["provider"], "antigravity-cli")
        self.assertNotEqual(stages["implement"]["model"], stages["independent_review"]["model"])

    def test_verify_plan_sets_accept_edits_and_avoids_effort_conflict(self):
        from antigravity_worker.commands import build_agy_cli_argv
        with tempfile.TemporaryDirectory() as td:
            work = Path(td).resolve() / "agy-check"
            cli.cmd_verify_plan(SimpleNamespace(work=str(work), provider="antigravity-cli", model="gemini-4-hydrogen-medium"))
            profile = json.loads((work / ".agenthub_personal" / "workers" / "antigravity.json").read_text(encoding="utf-8"))
            self.assertEqual(profile["mode"], "accept-edits")
            self.assertEqual(profile["output_format"], "stream-json")
            self.assertTrue(profile["allow_file_tools"])
            self.assertFalse(profile["enabled"])
            cfg = dict(profile, executable="D:/agy.exe")
            argv = build_agy_cli_argv(cfg, cwd=work, prompt="hi", model="gemini-4-hydrogen-medium", effort="low")
            self.assertIn("--mode", argv)
            self.assertEqual(argv[argv.index("--mode") + 1], "accept-edits")
            self.assertNotIn("--effort", argv)

    def test_antigravity_dual_model_workflow_has_headless_mcp_guardrail(self):
        wf_path = Path(__file__).resolve().parents[1] / "adapters" / "antigravity" / "workflows" / "antigravity_dual_model.workflow.json"
        doc = json.loads(wf_path.read_text(encoding="utf-8"))
        hc = doc.get("headless_constraints") or {}
        self.assertIn("mcp_*", hc.get("forbidden_tools") or [])
        self.assertIn("Use ONLY built-in read_file and write_to_file", hc.get("prompt_guardrail") or "")
        stages = [s["id"] for s in doc["stages"]]
        self.assertEqual(stages, ["implement", "verify", "independent_review", "repair", "final_verify"])

    def test_client_catalog_and_ux_clients_reflect_data_root_probe_and_lease(self):
        from agenthub_ux import clients as ux_clients
        from personal.panel import client_catalog

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            (data_root / "config").mkdir(parents=True, exist_ok=True)
            (data_root / "evidence" / "runtime").mkdir(parents=True, exist_ok=True)
            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()

            (data_root / "config" / "providers.local.json").write_text(json.dumps({
                "schema": "agenthub.providers-local/1",
                "providers": {"antigravity-cli": {"executable": str(fake_exe), "executable_sha256": sha}},
            }), encoding="utf-8")
            (data_root / "evidence" / "runtime" / "antigravity.json").write_text(json.dumps({
                "schema": "agenthub.l01.runtime-probe/1",
                "client": "antigravity",
                "executable": str(fake_exe),
                "executable_sha256": sha,
                "version_parsed": "1.5.29",
                "ok": True,
            }), encoding="utf-8")
            (data_root / "config" / "owner_leases.json").write_text(json.dumps({
                "schema": "agenthub.owner-leases/1",
                "leases": [{
                    "lease_id": "lease-test-1",
                    "allowed_providers": ["antigravity-cli"],
                    "expires_at": "2099-01-01T00:00:00Z",
                    "revoked": False,
                }],
            }), encoding="utf-8")

            with patch("agenthub_data_root.resolve", return_value=data_root):
                cat = client_catalog.catalog("balanced")
                agy = next(r for r in cat["clients"] if r["agent"] == "antigravity")
                self.assertTrue(agy["installed"])
                self.assertEqual(agy["version"], "1.5.29")
                self.assertEqual(agy["capability"], "CLI_LEASE_READY")
                self.assertEqual(agy["auth"]["state"], "CLI_LEASED")
                self.assertFalse(agy["selectable"])
                self.assertIn("provider-setup.cmd run", agy["block_reason"])

                summary = ux_clients.summary()
                self.assertTrue(summary["available"])
                self.assertEqual(summary["source"], "core_catalog")
                self.assertGreaterEqual(summary["installed"], 2)
