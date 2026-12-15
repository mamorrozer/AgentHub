"""Offline tests for Ed25519-signed owner leases, broker_port integration, quickstart, and lease CLI."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agenthub_workers import host_trust, owner_lease, provider_cli as cli
from agenthub_workers.broker_port import BrokerError, HostLaunchBrokerPort, build_launch_request


# R17-D05: the advisor route fails closed on an unmeasured quota, so workflow
# tests pin a measured healthy pool instead of depending on ambient `agy` state.
_HEALTHY_QUOTA = {
    "status": "ok",
    "gemini": {"remaining_pct": 90.0},
    "claude_gpt": {"remaining_pct": 90.0},
}


class _DummyBroker:
    is_host_broker = True
    supports_real_mode = True
    test_only = False

    def doctor(self):
        return {
            "status": "READY",
            "reason_code": "OK",
            "trust_profile": "LOCAL_TRUSTED_OWNER",
            "execution_mode": "LOCAL_TRUSTED_OWNER",
            "isolation_claim": "LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX",
            "test_only": False,
            "protocol_test_only": False,
            "host_fact_verification": "VERIFIED",
            "key_provider_kind": "windows_dpapi" if os.name == "nt" else "posix_mode0600_local",
        }


class OwnerLeaseTests(unittest.TestCase):
    def _provision_trust(self, data_root: Path):
        backend = "windows-job" if os.name == "nt" else "posix-process-group"
        ack = host_trust.expected_acknowledgement(backend)
        return host_trust.provision_local_owner_trust(
            data_root=data_root,
            backend=backend,
            allowed_providers=["antigravity-cli", "codex"],
            acknowledgement=ack,
        )

    def test_signed_lease_verifies_subpaths_and_rejects_tamper_expiry_wrong_project(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            proj_a = root / "proj_a"
            proj_b = root / "proj_b"
            nested = proj_a / ".agenthub_personal" / "state" / "workers" / "runs" / "r1" / "work"
            nested.mkdir(parents=True)
            proj_b.mkdir(parents=True)

            self._provision_trust(data_root)
            lease = owner_lease.grant_lease(proj_a, providers=["antigravity-cli"], hours=8, data_root=data_root)
            self.assertEqual(lease["schema"], owner_lease.LEASE_SCHEMA)

            # Valid for project_root and nested worker cwd
            self.assertIsNotNone(owner_lease.verify_active_lease(cwd=proj_a, provider="antigravity-cli", data_root=data_root))
            self.assertIsNotNone(owner_lease.verify_active_lease(cwd=nested, provider="antigravity-cli-adapter", data_root=data_root))

            # Different project or different provider fails closed
            self.assertIsNone(owner_lease.verify_active_lease(cwd=proj_b, provider="antigravity-cli", data_root=data_root))
            self.assertIsNone(owner_lease.verify_active_lease(cwd=proj_a, provider="codex", data_root=data_root))

            # Tampered signature fails closed
            store_path = owner_lease.lease_store_path(data_root)
            doc = json.loads(store_path.read_text(encoding="utf-8"))
            doc["leases"][0]["signature_b64url"] = "A" * len(doc["leases"][0]["signature_b64url"])
            store_path.write_text(json.dumps(doc), encoding="utf-8")
            self.assertIsNone(owner_lease.verify_active_lease(cwd=proj_a, provider="antigravity-cli", data_root=data_root))

            # Expired lease fails closed
            owner_lease.grant_lease(proj_a, providers=["antigravity-cli"], hours=1, data_root=data_root)
            doc = json.loads(store_path.read_text(encoding="utf-8"))
            doc["leases"][0]["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
            store_path.write_text(json.dumps(doc), encoding="utf-8")
            self.assertIsNone(owner_lease.verify_active_lease(cwd=proj_a, provider="antigravity-cli", data_root=data_root))

            # Revoke clears active lease
            owner_lease.grant_lease(proj_a, providers=["antigravity-cli"], hours=8, data_root=data_root)
            self.assertIsNotNone(owner_lease.verify_active_lease(cwd=proj_a, provider="antigravity-cli", data_root=data_root))
            rev = owner_lease.revoke_lease(proj_a, data_root=data_root)
            self.assertEqual(rev["revoked"], 1)
            self.assertIsNone(owner_lease.verify_active_lease(cwd=proj_a, provider="antigravity-cli", data_root=data_root))

    def test_broker_port_admits_non_tty_with_valid_lease_and_blocks_without_lease(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            proj = root / "uart_proj"
            cwd = proj / "work"
            cwd.mkdir(parents=True)

            self._provision_trust(data_root)
            request = build_launch_request(
                {"client_id": "antigravity-cli", "task_id": "t", "plan_id": "p",
                 "step_id": "s", "run_id": "r", "attempt_id": "att-1"},
                adapter_id="antigravity-cli-adapter", argv=["agy"], cwd=str(cwd), env={},
                timeout_seconds=10, prompt_sha256="0" * 64, input_manifest_sha256="1" * 64,
                budget={"unit": "launches", "max_launches": 1},
                execution_tier="LOCAL_TRUSTED_OWNER",
            )
            # The authorization data root must be bound explicitly; there is no
            # silent fallback to AGENTHUB_DATA_DIR or the default data root.
            unbound_port = HostLaunchBrokerPort(_DummyBroker())
            with patch.object(sys.stdin, "isatty", return_value=False):
                with self.assertRaises(BrokerError) as unbound:
                    unbound_port._admit(request)
            self.assertEqual(unbound.exception.code, "BROKER_DATA_ROOT_UNBOUND")

            port = HostLaunchBrokerPort(_DummyBroker(), data_root=data_root)

            # Without lease + non-TTY -> still raises TTY_REQUIRED
            with patch.object(sys.stdin, "isatty", return_value=False):
                with self.assertRaises(Exception) as caught:
                    port._admit(request)
                self.assertEqual(getattr(caught.exception, "code", None), "TTY_REQUIRED")

            # With signed lease + non-TTY -> admitted without TTY prompt
            owner_lease.grant_lease(proj, providers=["antigravity-cli"], hours=8, data_root=data_root)
            with patch.object(sys.stdin, "isatty", return_value=False):
                admitted = port._admit(request)
                self.assertTrue(admitted["report"]["ready"])
                self.assertEqual(admitted["report"]["code"], "OK")

    def test_quickstart_and_lease_cli_offline(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            proj = root / "proj"
            proj.mkdir()
            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()

            probe_doc = {
                "schema": "agenthub.l01.runtime-probe/1",
                "client": "antigravity",
                "executable": str(fake_exe),
                "executable_sha256": sha,
                "version_parsed": "1.5.29",
                "stdout_sha256": "d" * 64,
                "ok": True,
                "model_requests": 0,
            }
            discover_unpinned = {"installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": False}
            discover_pinned = {"installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": True}

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", side_effect=[discover_unpinned, discover_unpinned, discover_pinned]), \
                    patch("l01.runtime_probe.probe", return_value=probe_doc):
                res = cli.cmd_quickstart(SimpleNamespace(provider="antigravity-cli", yes=True, test_harness=True))
                self.assertTrue(res["ok"])
                self.assertEqual(res["model_requests"], 0)
                self.assertEqual(res["steps_run"], ["trust_init", "pin_sync", "runtime_probe"])

                lg = cli.cmd_lease(SimpleNamespace(lease_cmd="grant", project=str(proj), provider="antigravity-cli", hours=8, test_harness=True))
                self.assertTrue(lg["ok"])
                st = cli.cmd_lease(SimpleNamespace(lease_cmd="status"))
                self.assertEqual(len(st["leases"]), 1)
                self.assertTrue(st["leases"][0]["active"])
                rv = cli.cmd_lease(SimpleNamespace(lease_cmd="revoke", project=str(proj), test_harness=True))
                self.assertEqual(rv["revoked"], 1)

    def test_quickstart_writes_providers_local_even_when_default_pin_ok(self):
        from l01 import bridge
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            proj = root / "proj"
            (proj / ".agenthub_personal" / "workers").mkdir(parents=True)
            (proj / ".agenthub_personal" / "workers" / "antigravity.json").write_text(
                json.dumps({"enabled": True, "model": "gemini-4-hydrogen-medium"}),
                encoding="utf-8",
            )
            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()

            probe_doc = {
                "schema": "agenthub.l01.runtime-probe/1",
                "client": "antigravity",
                "executable": str(fake_exe),
                "executable_sha256": sha,
                "version_parsed": "1.5.29",
                "stdout_sha256": "e" * 64,
                "ok": True,
                "model_requests": 0,
            }
            already_pinned = {"installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": True}

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=already_pinned), \
                    patch("l01.runtime_probe.probe", return_value=probe_doc):
                res = cli.cmd_quickstart(SimpleNamespace(provider="antigravity-cli", yes=True, test_harness=True))
                self.assertTrue(res["ok"])
                self.assertIn("pin_sync", res["steps_run"])
                cfg = bridge._worker_config(proj, "antigravity")
                self.assertEqual(cfg["executable"], str(fake_exe))
                self.assertEqual(cfg["executable_sha256"], sha)

    def test_prompt_file_stdin_and_relative_inputs_staging(self):
        import io
        from agenthub_workers.manifest import stage_inputs
        from l01.bridge import _project_inputs

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            proj = root / "proj"
            (proj / "include" / "edge_vision").mkdir(parents=True)
            header = proj / "include" / "edge_vision" / "types.hpp"
            header.write_text("#pragma once\n", encoding="utf-8")
            pfile = root / "prompt.txt"
            pfile.write_text('Implement #include "edge_vision/types.hpp"\nLine 2\n', encoding="utf-8")

            text_file = cli._resolve_prompt_text(SimpleNamespace(prompt=None, prompt_file=str(pfile), prompt_stdin=False))
            self.assertIn('#include "edge_vision/types.hpp"', text_file)

            with patch("sys.stdin", io.StringIO("From stdin #include \"x.hpp\"")):
                text_stdin = cli._resolve_prompt_text(SimpleNamespace(prompt=None, prompt_file=None, prompt_stdin=True))
                self.assertIn("From stdin", text_stdin)

            with self.assertRaisesRegex(ValueError, "mutually exclusive"):
                cli._resolve_prompt_text(SimpleNamespace(prompt="a", prompt_file=str(pfile), prompt_stdin=False))
            with self.assertRaisesRegex(ValueError, "must not be empty"):
                cli._resolve_prompt_text(SimpleNamespace(prompt="   ", prompt_file=None, prompt_stdin=False))

            resolved = cli._resolve_project_inputs(proj, ["include/edge_vision/types.hpp"])
            self.assertEqual(resolved[0]["source_relpath"], "include/edge_vision/types.hpp")
            bridged = _project_inputs(proj, resolved)
            self.assertEqual(bridged[0]["source_relpath"], "include/edge_vision/types.hpp")
            staged = stage_inputs(root / "run_root", bridged)
            self.assertEqual(staged[0]["source_relpath"], "include/edge_vision/types.hpp")

    def test_ux_projects_list_and_resolve_include_linked_external_project(self):
        from agenthub_ux import projects as ux_projects
        from personal.v14 import projects as v14_projects

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            (data_root / "projects").mkdir(parents=True)
            ext = root / "external-cpp-repo"
            (ext / "src").mkdir(parents=True)
            (ext / "src" / "main.cpp").write_text("int main(){return 0;}\n", encoding="utf-8")

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}):
                import agenthub_data_root
                agenthub_data_root.reset_entries()
                v14_projects.import_external(ext, display_name="external-cpp-repo", goal="Test link", mode="link")
                listed = ux_projects.list_projects()
                names = [item["name"] for item in listed]
                self.assertIn("external-cpp-repo", names)
                resolved = ux_projects.resolve("external-cpp-repo")
                self.assertEqual(resolved.resolve(), ext.resolve())
                agenthub_data_root.reset_entries()

    def test_authorize_and_workflow_run_offline_stages(self):
        from agenthub_workers import host_trust, owner_lease, provider_config
        from l01 import bridge, runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            proj = root / "proj"
            (proj / "src").mkdir(parents=True)
            (proj / "TASK.md").write_text("# Task\n", encoding="utf-8")
            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()

            calls = []

            def fake_execute_step(req):
                calls.append((req["step_id"], req["model"], list(req["expected_artifacts"])))
                for rel in req["expected_artifacts"]:
                    out = proj / rel
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(f"generated by {req['step_id']}\n", encoding="utf-8")
                return {
                    "status": "RESULT_READY",
                    "reason_code": "OK",
                    "reported_model": req["model"],
                    "model_match": True,
                    "actual_model_requests": 1,
                    "usage": {"total_tokens": 100},
                    "artifacts": [{"path": r, "sha256": "a" * 64, "bytes": 16} for r in req["expected_artifacts"]],
                }

            discover_ok = {"installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": True}
            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "verify_host_trust", return_value={"ok": True, "trust_profile": "LOCAL_TRUSTED_OWNER"}), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True), \
                    patch.object(owner_lease, "grant_lease", return_value={"lease_id": "lease-mock", "expires_at": "2099-01-01T00:00:00Z"}), \
                    patch.object(owner_lease, "verify_active_lease", return_value={"lease_id": "lease-mock", "expires_at": "2099-01-01T00:00:00Z"}), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA), \
                    patch.object(bridge, "execute_step", side_effect=fake_execute_step):
                auth = cli.cmd_authorize(SimpleNamespace(
                    project=str(proj), provider="antigravity-cli", model="gemini-4-hydrogen-medium",
                    grant_launches=10, hours=8, timeout=180, yes=True, test_harness=True,
                ))
                self.assertTrue(auth["ok"])
                self.assertEqual(auth["model_requests"], 0)
                self.assertEqual(auth["lease_id"], "lease-mock")

                wf = cli.cmd_workflow_run(SimpleNamespace(
                    project=str(proj),
                    prompt="Implement src/mod.cpp cleanly.",
                    prompt_file=None,
                    prompt_stdin=False,
                    expected_artifact=["src/mod.cpp"],
                    input=["TASK.md"],
                    review_input=[],
                    review_artifact="outputs/review_report.md",
                    verify_cmd=f'"{cli.sys.executable}" -c "import pathlib; assert pathlib.Path(\'src/mod.cpp\').is_file()"',
                    verify_timeout=30,
                    auto_repair=True,
                    provider="antigravity-cli",
                    implement_model="gemini-4-hydrogen-medium",
                    review_model="claude-sonnet-5-5-medium",
                    effort=None,
                    grant_launches=10,
                    hours=8,
                    timeout=180,
                    yes=True,
                    test_harness=True,
                ))
                self.assertEqual(wf["status"], "SUCCEEDED")
                self.assertEqual(wf["model_requests"], 3)
                self.assertEqual([c[0] for c in calls], ["implement", "independent_review", "repair"])
                self.assertEqual(calls[0][1], "gemini-4-hydrogen-medium")
                self.assertEqual(calls[1][1], "claude-sonnet-5-5-medium")
                self.assertTrue(wf["stages"]["verify"]["ok"])
                self.assertTrue(wf["stages"]["final_verify"]["ok"])
