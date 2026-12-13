# -*- coding: utf-8 -*-
"""Offline unit tests for AntigravityCliWorkerAdapter and AntigravityLocalSessionAdapter."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _test_support  # noqa: F401

from antigravity_worker import (
    ARTIFACT_SCHEMA,
    AntigravityCliWorkerAdapter,
    AntigravityLocalSessionAdapter,
    build_antigravity_config,
    create_antigravity_adapter,
    run_antigravity_task,
)
from agenthub_workers.ids import run_dir_name
from client_integration.broker_bridge import Task27HostBrokerBridge
from launch_broker.binding import sha256_file

try:  # optional locked dependency; install.cmd --with-deps provides it
    import cryptography  # noqa: F401
    HAS_CRYPTO = True
except ImportError:  # pragma: no cover - depends on the install profile
    HAS_CRYPTO = False
CRYPTO_SKIP = "cryptography not installed; run install.cmd --with-deps"

_STUB_CLI_CODE = r'''
import json, os, sys, time
from pathlib import Path

mode = os.environ.get("AH_SYNTH_MODE", "ok")
cwd = Path.cwd()
req_path = cwd.parent / "request.json"
req = json.loads(req_path.read_text(encoding="utf-8")) if req_path.is_file() else {}
ids = req.get("identity") or {}

if mode == "ok":
    out_file = cwd / "outputs" / "artifact.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps({
        "schema": "agenthub.client-integration.artifact/1",
        "task_id": ids.get("task_id", "T"),
        "run_id": ids.get("run_id", "R"),
        "attempt_id": ids.get("attempt_id", "A"),
        "status": "OK",
    }), encoding="utf-8")
    events = [
        {"event": "init", "conversation_id": "conv-fake-1", "init": {"model": "gemini-4-hydrogen-medium", "cwd": str(cwd)}},
        {"event": "step_update", "step_update": {"conversation_id": "conv-fake-1", "step_index": 1, "state": "DONE", "step_type": "tool", "tool_name": "write_file", "tool_info": {"name": "write_file", "parameters": {"Path": str(out_file)}}}},
        {"event": "result", "result": {"conversation_id": "conv-fake-1", "status": "SUCCESS", "response": "done", "num_turns": 1}},
    ]
    for ev in events:
        print(json.dumps(ev), flush=True)
    sys.exit(0)
elif mode == "quota":
    print(json.dumps({
        "event": "result",
        "result": {"conversation_id": "conv-q-1", "status": "ERROR", "error": "RESOURCE_EXHAUSTED: quota exceeded (429)"},
    }), flush=True)
    sys.stderr.write("429 quota exceeded\n")
    sys.exit(1)
elif mode == "unauth":
    sys.stderr.write("authentication required\n")
    sys.exit(1)
elif mode == "sleep":
    time.sleep(10)
    sys.exit(0)
'''


class TestAdapterLifecycle(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.exe_path = Path(sys.executable).resolve()
        self.exe_sha, _ = sha256_file(str(self.exe_path))
        self.stub_py = self.root / "stub_cli.py"
        self.stub_py.write_text(_STUB_CLI_CODE, encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _make_task(self, suffix: str = "1", session_id: str | None = None, client_id: str = "antigravity-cli") -> dict:
        t = {
            "task_id": f"TASK-TEST-{suffix}",
            "leader_task_id": f"TASK-TEST-{suffix}",
            "plan_id": "PL-TEST",
            "step_id": "ST-1",
            "run_id": f"RUN-TEST-{suffix}",
            "attempt_id": f"TASK-TEST-{suffix}-a1",
            "client_id": client_id,
            "model": "gemini-4-hydrogen-medium",
            "prompt": "Generate artifact.json",
            "inputs": [],
            "expected_artifacts": [
                {"path": "artifact.json", "schema": ARTIFACT_SCHEMA, "required": True},
            ],
            "budget": {"unit": "launches", "max_launches": 1},
            "timeout_seconds": 30,
        }
        if session_id:
            t["session_id"] = session_id
        return t

    def _make_cfg(self, mode: str) -> dict:
        return {
            "executable": str(self.exe_path),
            "executable_sha256": self.exe_sha,
            "argv_prefix": [str(self.stub_py)],
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "allow_file_tools": True,
            "model": "gemini-4-hydrogen-medium",
            "output_format": "stream-json",
            "synthetic_env": {"AH_SYNTH_MODE": mode},
        }

    @unittest.skipUnless(HAS_CRYPTO, CRYPTO_SKIP)
    def test_cli_adapter_full_lifecycle_and_continuation(self):
        state_root = self.root / "state_ok"
        broker = Task27HostBrokerBridge(root=self.root / "br_ok", state_root=state_root)
        broker.test_only = True
        adapter = AntigravityCliWorkerAdapter(self._make_cfg("ok"), broker, state_root)
        task = self._make_task("OK", session_id="conv-fake-1")
        res = run_antigravity_task(adapter, task, poll_attempts=20, poll_interval=0.1)
        self.assertEqual(res["final_status"], "RESULT_READY")
        req_doc = json.loads((state_root / "runs" / run_dir_name(task) / "request.json").read_text(encoding="utf-8"))
        argv = req_doc["launch_request"]["argv"]
        self.assertIn("--conversation", argv)
        self.assertEqual(argv[argv.index("--conversation") + 1], "conv-fake-1")

    @unittest.skipUnless(HAS_CRYPTO, CRYPTO_SKIP)
    def test_cli_adapter_quota_and_unauth_classification(self):
        for mode, expected_code in (("quota", "QUOTA_EXHAUSTED"), ("unauth", "UNAUTHENTICATED")):
            state_root = self.root / f"state_{mode}"
            broker = Task27HostBrokerBridge(root=self.root / f"br_{mode}", state_root=state_root)
            broker.test_only = True
            adapter = AntigravityCliWorkerAdapter(self._make_cfg(mode), broker, state_root)
            res = run_antigravity_task(adapter, self._make_task(mode), poll_attempts=20, poll_interval=0.1)
            self.assertEqual(res["final_status"], "BLOCKED")
            self.assertEqual(res["last_poll"]["reason_code"], expected_code)
            report = res["last_poll"]["data"]["client_report"]
            self.assertEqual(report["requested_model"], "gemini-4-hydrogen-medium")
            self.assertEqual(report["reported_model"], "unknown")
            self.assertFalse(report["paid_overage_enabled"])

    @unittest.skipUnless(HAS_CRYPTO, CRYPTO_SKIP)
    def test_cli_adapter_cancel_while_running(self):
        state_root = self.root / "state_cancel"
        broker = Task27HostBrokerBridge(root=self.root / "br_cancel", state_root=state_root)
        broker.test_only = True
        adapter = AntigravityCliWorkerAdapter(self._make_cfg("sleep"), broker, state_root)
        task = self._make_task("CANCEL")
        self.assertEqual(adapter.prepare(task)["status"], "PREPARED")
        self.assertEqual(adapter.start(task)["status"], "RUNNING")
        self.assertEqual(adapter.cancel(task)["status"], "CANCELLED")
        replay = adapter.start(task)
        self.assertEqual(replay["status"], "CANCELLED")
        self.assertTrue(replay["data"]["no_second_launch"])

    @unittest.skipUnless(HAS_CRYPTO, CRYPTO_SKIP)
    def test_local_fallback_adapter_zero_secret_leak(self):
        state_root = self.root / "state_local"
        broker = Task27HostBrokerBridge(root=self.root / "br_local", state_root=state_root)
        task = self._make_task("LS", client_id="antigravity-local")

        def fake_http(method, payload, timeout):
            if method == "CreateConversation":
                return {"conversation": {"id": "conv-ls-1", "state": {"runState": "RUN_STATE_RUNNING"}}}
            if method == "GetConversation":
                out = state_root / "runs" / run_dir_name(task) / "work" / "outputs" / "artifact.json"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(json.dumps({
                    "schema": ARTIFACT_SCHEMA,
                    "task_id": task["task_id"],
                    "run_id": task["run_id"],
                    "attempt_id": task["attempt_id"],
                    "status": "OK",
                }), encoding="utf-8")
                return {"conversation": {"id": "conv-ls-1", "state": {"runState": "RUN_STATE_IDLE"}}}
            return {"conversation": {"id": "conv-ls-1", "annotations": {"archived": True}}}

        cfg = {
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "model": "flash",
            "env_allowlist": [],
        }
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_CSRF_TOKEN": "SUPER_SECRET_CSRF_XYZ"}, clear=False):
            adapter = AntigravityLocalSessionAdapter(cfg, broker, state_root, http_client=fake_http)
            res = run_antigravity_task(adapter, task, poll_attempts=5, poll_interval=0.01)
        self.assertEqual(res["final_status"], "RESULT_READY")
        self.assertEqual(res["last_poll"]["data"]["client_report"]["reported_model"], "unknown")
        for p in state_root.rglob("*"):
            if p.is_file():
                self.assertNotIn("SUPER_SECRET_CSRF_XYZ", p.read_text(encoding="utf-8", errors="replace"))

    @unittest.skipUnless(HAS_CRYPTO, CRYPTO_SKIP)
    def test_factory_blocks_codex(self):
        clients_doc = json.loads((_test_support.ROOT / "configs" / "antigravity.json").read_text(encoding="utf-8"))
        policy = {
            "mode": "PERSONAL_LOCAL",
            "allowed_adapters": ["antigravity-cli", "antigravity-local"],
            "forbidden": ["codex"],
            "dispatch": {
                "requires_host_launch_broker": True,
                "requires_verified_host_launch_fact": True,
                "max_launches_per_attempt": 1,
            },
        }
        built = build_antigravity_config(clients_doc, "antigravity-cli")
        self.assertEqual(built["model"], "gemini-4-hydrogen-medium")
        broker = Task27HostBrokerBridge(root=self.root / "br_fac", state_root=self.root / "st_fac")
        with self.assertRaises(PermissionError):
            create_antigravity_adapter("codex", clients_doc, policy, broker, self.root / "st_fac")

    @unittest.skipUnless(HAS_CRYPTO, CRYPTO_SKIP)
    def test_cli_adapter_preserves_relative_inputs_handles_collisions_and_augments_prompt(self):
        from l01.bridge import _project_inputs

        state_root = self.root / "state_rel"
        proj = self.root / "cpp_proj"
        (proj / "include" / "edge_vision").mkdir(parents=True)
        (proj / "src" / "sub_a").mkdir(parents=True)
        h1 = proj / "include" / "edge_vision" / "config.hpp"
        h2 = proj / "src" / "sub_a" / "config.hpp"
        task_md = proj / "TASK.md"
        h1.write_text("// header config\n", encoding="utf-8")
        h2.write_text("// sub_a config\n", encoding="utf-8")
        task_md.write_text("# Task\n", encoding="utf-8")

        broker = Task27HostBrokerBridge(root=self.root / "br_rel", state_root=state_root)
        broker.test_only = True
        cfg = dict(self._make_cfg("ok"), mode="accept-edits")
        adapter = AntigravityCliWorkerAdapter(cfg, broker, state_root)

        inputs = _project_inputs(proj, [
            {"path": "include/edge_vision/config.hpp"},
            {"path": "src/sub_a/config.hpp"},
            {"path": "TASK.md"},
        ])
        task = {
            "project": str(proj),
            "project_path": str(proj),
            "task_id": "TASK-REL-1",
            "leader_task_id": "TASK-REL-1",
            "plan_id": "PL-REL",
            "step_id": "ST-REL",
            "run_id": "RUN-REL-1",
            "attempt_id": "TASK-REL-1-a1",
            "client_id": "antigravity-cli",
            "model": "gemini-4-hydrogen-medium",
            "prompt": "Implement modules.",
            "inputs": inputs,
            "expected_artifacts": ["src/a.cpp", "src/b.cpp"],
            "budget": {"unit": "launches", "max_launches": 1},
            "timeout_seconds": 30,
        }
        prep = adapter.prepare(task)
        self.assertEqual(prep["status"], "PREPARED", prep)
        work = state_root / "runs" / run_dir_name(task) / "work"
        self.assertEqual((work / "inputs" / "include" / "edge_vision" / "config.hpp").read_text(encoding="utf-8"), "// header config\n")
        self.assertEqual((work / "inputs" / "src" / "sub_a" / "config.hpp").read_text(encoding="utf-8"), "// sub_a config\n")
        self.assertFalse((work / "inputs" / "config.hpp").exists())  # ambiguous basename must not silently overwrite
        self.assertTrue((work / "inputs" / "TASK.md").is_file())  # unique basename compatibility alias preserved
        self.assertTrue((work / "include" / "edge_vision" / "config.hpp").is_file())  # include/ snapshotted

        req_doc = json.loads((state_root / "runs" / run_dir_name(task) / "request.json").read_text(encoding="utf-8"))
        prompt_sent = req_doc["launch_request"]["argv"][-1]
        self.assertIn("[Staged Inputs: inputs/include/edge_vision/config.hpp, inputs/src/sub_a/config.hpp, inputs/TASK.md]", prompt_sent)
        self.assertIn("[Expected Outputs: src/a.cpp, src/b.cpp]", prompt_sent)
        self.assertIn("Use ONLY built-in read/write tools", prompt_sent)


if __name__ == "__main__":
    unittest.main()
