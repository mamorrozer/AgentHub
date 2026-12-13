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
from agenthub_workers.broker_port import HostLaunchBrokerPort, build_launch_request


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
            port = HostLaunchBrokerPort(_DummyBroker())

            # Without lease + non-TTY -> still raises TTY_REQUIRED
            with patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(sys.stdin, "isatty", return_value=False):
                with self.assertRaises(Exception) as caught:
                    port._admit(request)
                self.assertEqual(getattr(caught.exception, "code", None), "TTY_REQUIRED")

            # With signed lease + non-TTY -> admitted without TTY prompt
            owner_lease.grant_lease(proj, providers=["antigravity-cli"], hours=8, data_root=data_root)
            with patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(sys.stdin, "isatty", return_value=False):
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
