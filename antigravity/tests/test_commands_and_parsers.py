# -*- coding: utf-8 -*-
"""Offline unit tests for commands, env sanitization, and v1.5.x stream-json/json parsers."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _test_support  # noqa: F401

from antigravity_worker.commands import (
    build_agentapi_metadata_argv,
    build_agentapi_new_conversation_argv,
    build_agy_cli_argv,
    build_antigravity_environment,
    sanitize_single_line_prompt,
)
from antigravity_worker.parsers import (
    classify_cli_error,
    parse_agy_json,
    parse_agy_stdout,
    parse_agy_stream_json,
    parse_conversation_state,
)


class TestCommandsAndParsers(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.work_dir = Path(self._tmp.name) / "work"
        self.work_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_sanitize_prompt_and_env(self):
        self.assertEqual(sanitize_single_line_prompt(" a\r\nb\tc "), "a b c")
        with self.assertRaises(ValueError):
            sanitize_single_line_prompt("   ")
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_CSRF_TOKEN": "SECRET"}, clear=False):
            env = build_antigravity_environment({"env_allowlist": []})
        self.assertNotIn("ANTIGRAVITY_CSRF_TOKEN", env)
        with self.assertRaises(ValueError):
            build_antigravity_environment({"env_allowlist": ["ANTIGRAVITY_CSRF_TOKEN"]})

    def test_build_agy_cli_argv_real_flags(self):
        cfg = {
            "executable": "<AGENTHUB_ROOT>/tools/agy/bin/agy.exe",
            "model": "gemini-4-hydrogen-medium",
            "mode": "accept-edits",
            "output_format": "stream-json",
            "print_timeout": "60s",
        }
        argv = build_agy_cli_argv(cfg, cwd=self.work_dir, prompt="hello\nworld", session_id="conv-abc")
        self.assertIn("--conversation", argv)
        self.assertEqual(argv[argv.index("--conversation") + 1], "conv-abc")
        self.assertNotIn("--resume", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "gemini-4-hydrogen-medium")
        self.assertEqual(argv[argv.index("--mode") + 1], "accept-edits")
        self.assertEqual(argv[argv.index("--print-timeout") + 1], "60s")
        self.assertEqual(argv[-2:], ["-p", "hello world"])

    def test_build_agy_cli_argv_omits_conflicting_effort_for_suffixed_model(self):
        cfg = {"executable": "D:/agy.exe", "output_format": "stream-json", "mode": "accept-edits"}
        argv_suffixed = build_agy_cli_argv(
            cfg, cwd=self.work_dir, prompt="hi", model="gemini-4-hydrogen-medium", effort="low"
        )
        self.assertNotIn("--effort", argv_suffixed)
        self.assertEqual(argv_suffixed[argv_suffixed.index("--model") + 1], "gemini-4-hydrogen-medium")

        argv_unsuffixed = build_agy_cli_argv(
            cfg, cwd=self.work_dir, prompt="hi", model="gemini-4-hydrogen", effort="low"
        )
        self.assertIn("--effort", argv_unsuffixed)
        self.assertEqual(argv_unsuffixed[argv_unsuffixed.index("--effort") + 1], "low")

    def test_forbids_bypass_flags_and_auto_mode(self):
        for flag in ("--dangerously-skip-permissions", "--auto", "--yolo", "--no-sandbox"):
            with self.assertRaises(ValueError):
                build_agy_cli_argv({"executable": "D:/agy.exe", "argv_prefix": [flag]}, cwd=self.work_dir, prompt="hi")
        with self.assertRaises(ValueError):
            build_agy_cli_argv({"executable": "D:/agy.exe"}, cwd=self.work_dir, prompt="hi", mode="auto")

    def test_parse_real_v15_stream_json_and_unknown_model(self):
        target_file = str((self.work_dir / "outputs" / "ring.py").resolve())
        events = [
            {"event": "init", "conversation_id": "conv-real-1", "init": {"cwd": str(self.work_dir), "tools": ["write_to_file"], "permission_mode": "request-review"}},
            {"event": "step_update", "step_update": {"conversation_id": "conv-real-1", "step_index": 2, "state": "DONE", "step_type": "tool", "tool_name": "write_file", "tool_info": {"name": "write_file", "parameters": {"Path": target_file}}}},
            {"event": "step_update", "step_update": {"conversation_id": "conv-real-1", "step_index": 3, "state": "DONE", "step_type": "agent_response", "text_delta": "Created ring.py", "usage": {"total_tokens": 100}}},
            {"event": "result", "result": {"conversation_id": "conv-real-1", "status": "SUCCESS", "response": "Created ring.py", "num_turns": 1, "usage": {"total_tokens": 100}}},
        ]
        ndjson = "\n".join(json.dumps(e) for e in events) + "\n"
        parsed = parse_agy_stream_json(
            ndjson,
            expected_model="gemini-4-hydrogen-medium",
            requested_model="gemini-4-hydrogen-medium",
            allow_file_tools=True,
            expected_cwd=str(self.work_dir),
        )
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["requested_model"], "gemini-4-hydrogen-medium")
        # Crucial: no model emitted -> reported_model MUST stay "unknown"
        self.assertEqual(parsed["reported_model"], "unknown")
        self.assertEqual(parsed["client_report"]["tool_calls"][0]["path"], target_file)

    def test_parse_stream_json_tool_scope_violation_on_parameters(self):
        outside = str((self.work_dir.parent / "secret.txt").resolve())
        events = [
            {"event": "init", "conversation_id": "conv-esc", "init": {"model": "gemini-4-hydrogen-medium"}},
            {"event": "step_update", "step_update": {"conversation_id": "conv-esc", "step_index": 1, "state": "DONE", "step_type": "tool", "tool_name": "write_file", "tool_info": {"name": "write_file", "parameters": {"Path": outside}}}},
            {"event": "result", "result": {"conversation_id": "conv-esc", "status": "SUCCESS", "response": "done"}},
        ]
        parsed = parse_agy_stream_json(
            "\n".join(json.dumps(e) for e in events) + "\n",
            allow_file_tools=True,
            expected_cwd=str(self.work_dir),
        )
        self.assertFalse(parsed["ok"])
        self.assertEqual(parsed["reason_code"], "TOOL_SCOPE_VIOLATION")

    def test_parse_real_json_error_and_quota_classification(self):
        code, _ = classify_cli_error("RESOURCE_EXHAUSTED: You have reached your rate limit (429)")
        self.assertEqual(code, "QUOTA_EXHAUSTED")
        code_auth, _ = classify_cli_error("", "authentication required: run agy")
        self.assertEqual(code_auth, "UNAUTHENTICATED")

        err_json = json.dumps({
            "conversation_id": "",
            "status": "ERROR",
            "response": "",
            "error": "invalid model selection (--model \"bad\")",
        })
        parsed = parse_agy_stdout(err_json, output_format="json", requested_model="bad")
        self.assertFalse(parsed["ok"])
        self.assertEqual(parsed["reason_code"], "MODEL_INVALID")
        self.assertEqual(parsed["requested_model"], "bad")
        self.assertEqual(parsed["reported_model"], "unknown")

    def test_agentapi_and_conversation_state_compat(self):
        argv = build_agentapi_new_conversation_argv({"executable": "C:/ls.exe"}, prompt="hi\nthere", model="flash")
        self.assertEqual(argv[:3], ["C:/ls.exe", "agentapi", "new-conversation"])
        meta = build_agentapi_metadata_argv({"executable": "C:/ls.exe"}, conversation_id="cid-1")
        self.assertEqual(meta[-1], "cid-1")
        st = parse_conversation_state({"conversation": {"id": "c1", "state": {"runState": "RUN_STATE_IDLE"}}})
        self.assertEqual(st["reported_model"], "unknown")


if __name__ == "__main__":
    unittest.main()
