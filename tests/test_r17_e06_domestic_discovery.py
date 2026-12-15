# -*- coding: utf-8 -*-
"""Synthetic tests for R17-E06 read-only discovery/doctor."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from agenthub_ext import domestic_discovery as dd
from agenthub_ext import domestic_resources as dr

ROOT = Path(__file__).resolve().parents[1]


class _CatalogHandler(BaseHTTPRequestHandler):
    seen_headers = []

    def do_GET(self):
        self.__class__.seen_headers.append(dict(self.headers))
        if self.path == "/v1/models":
            body = json.dumps({"object": "list", "data": [
                {"id": "deepseek-v4.1-flash"},
                {"id": "hy4flash"},
            ]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def log_message(self, *args):
        pass


class DiscoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = dr.load(ROOT / "config" / "r17_e06_domestic_resources.json")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _CatalogHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        _CatalogHandler.seen_headers = []

    def test_http_probe_reads_models_without_authorization(self):
        result = dd.probe_http_models(self.base + "/v1/models")
        self.assertTrue(result["reachable"])
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["model_ids"], ["deepseek-v4.1-flash", "hy4flash"])
        self.assertFalse(result["auth_required"])
        self.assertTrue(_CatalogHandler.seen_headers)
        for headers in _CatalogHandler.seen_headers:
            self.assertFalse(any(key.lower() == "authorization" for key in headers))

    def test_http_probe_marks_401_as_auth_required(self):
        result = dd.probe_http_models(self.base + "/auth")
        self.assertTrue(result["reachable"])
        self.assertEqual(result["status"], 401)
        self.assertTrue(result["auth_required"])
        self.assertEqual(result["model_ids"], [])

    def test_local_probe_preserves_labels(self):
        result = dd.probe_local_http([{
            "endpoint": self.base + "/v1/models",
            "label": "synthetic",
            "eligibility": "DO_NOT_INTEGRATE",
            "reason": "synthetic test endpoint",
        }])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["label"], "synthetic")
        self.assertEqual(result[0]["model_count"], 2)

    def test_find_workbuddy_cli_prefers_versioned_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for version in ("5.12.3", "5.13.1"):
                target = base / "versions" / version / "resources" / "app.asar.unpacked" \
                    / "cli" / "dist" / "codebuddy-lite-wb.mjs"
                target.parent.mkdir(parents=True)
                target.write_text("// synthetic", encoding="utf-8")
            legacy = base / "resources" / "app.asar.unpacked" / "cli" / "dist" \
                / "codebuddy-lite-wb.mjs"
            legacy.parent.mkdir(parents=True)
            legacy.write_text("// legacy", encoding="utf-8")
            with mock.patch.dict(os.environ, {"AGENTHUB_WORKBUDDY_CLI": ""}):
                found = dd.find_workbuddy_cli(root=base)
            self.assertIsNotNone(found)
            self.assertIn("5.13.1", found.replace("\\", "/"))

    def test_parse_workbuddy_help(self):
        help_text = "\n".join([
            "  -p, --print                                  Run non-interactively",
            "  --output-format <format>                     text, json, stream-json",
            "  --json-schema <schema>                       Validate structured output",
            "  --acp                                        Start in ACP mode",
            "  --acp-transport <transport>                  stdio or streamable-http",
            "  --serve                                      Start HTTP server",
            "  --mcp-config <fileOrString>                  Load MCP servers",
            "  -r, --resume                                 Resume a session",
            "  -y, --dangerously-skip-permissions           Bypass permission prompts",
            "  --permission-mode <mode>                     Choices: acceptEdits, bypassPermissions, default, plan, dontAsk, auto",
            "  --auth <mode>                                choices: \"password\", \"none\"",
            "  Headless tool use must be pre-authorized (for example with -y).",
            "  Currently supported: (auto, glm-5.1, deepseek-v3-2-volc)",
        ])
        parsed = dd.parse_workbuddy_help(help_text)
        self.assertTrue(parsed["headless"])
        self.assertTrue(parsed["json_schema"])
        self.assertTrue(parsed["acp"])
        self.assertTrue(parsed["serve"])
        self.assertTrue(parsed["mcp"])
        self.assertTrue(parsed["bypass_flag"])
        self.assertTrue(parsed["headless_tool_preauthorization"])
        self.assertIn("glm-5.1", parsed["models"])
        self.assertIn("acceptEdits", parsed["permission_modes"])
        self.assertIn("password", parsed["serve_auth_modes"])

    def test_doubao_auth_status_redacts_identifiers(self):
        text = "登录成功\n用户ID: 123456789\n设备ID: device-abc\n会话: session-secret"
        result = dd.parse_doubao_auth_status(text)
        self.assertEqual(result["state"], "LOGGED_IN")
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("123456789", serialized)
        self.assertNotIn("device-abc", serialized)
        self.assertNotIn("session-secret", serialized)

    def test_doubao_model_list_parses_result_envelope(self):
        payload = {
            "type": "result", "subtype": "success", "is_error": False,
            "result": {"type": "model_list", "models": [
                {"id": "9", "name": "Auto", "is_default": False, "efforts": ["low"]},
                {"id": "seed-lite-7b", "name": "豆包 2.1 Lite", "is_default": True,
                 "efforts": ["low", "high"], "default_effort": "medium"},
            ]},
            "request_id": "should-not-survive",
        }
        lines = [
            '[cli-chat] {"level":"info","eventName":"cli_task_started"}',
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        ]
        models = dd.parse_doubao_model_list(lines)
        self.assertEqual([item["model_id"] for item in models], ["9", "seed-lite-7b"])
        self.assertTrue(models[1]["is_default"])
        self.assertNotIn("should-not-survive", json.dumps(models))

    def test_doctor_blocks_unsupported_reachable_channels(self):
        report = dd.doctor(self.document, probes={})
        self.assertEqual(report["status"], "BLOCKED")
        self.assertFalse(report["integration_ready"])
        self.assertFalse(report["safe_to_enable"])
        codes = [item["code"] for item in report["findings"]]
        self.assertGreaterEqual(codes.count("UNSUPPORTED_CHANNEL_REACHABLE"), 6)
        self.assertIn("BYPASS_FLAG_AVAILABLE", codes)
        self.assertIn("NO_REAL_MODEL_REQUEST", codes)

    def test_doctor_without_unsupported_channels_still_not_ready(self):
        minimal = {"resources": [self.document["resources"][0]], "local_http_observations": []}
        report = dd.doctor(minimal, probes={"local_http": []})
        self.assertEqual(report["status"], "NOT_READY")
        codes = [item["code"] for item in report["findings"]]
        self.assertIn("AUTH_UNVERIFIED", codes)
        self.assertIn("QUOTA_UNKNOWN", codes)
        self.assertNotIn("UNSUPPORTED_CHANNEL_REACHABLE", codes)

    def test_doctor_never_claims_integration_ready(self):
        report = dd.doctor(self.document, probes={"local_http": []})
        self.assertFalse(report["integration_ready"])
        self.assertFalse(report["safe_to_enable"])


if __name__ == "__main__":
    unittest.main()