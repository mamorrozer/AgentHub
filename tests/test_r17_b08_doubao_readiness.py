# -*- coding: utf-8 -*-
"""R17-B08: Doubao Worker integration readiness (SYNTHETIC, offline).

Scope discipline (do not weaken):
  * No real CLI launch, no model request, no credential read, no config write.
  * All JSON fixtures below are HAND-WRITTEN SYNTHETIC samples. They are NOT a
    real ``doubao -p --output-format json`` capture. The only real capture in
    the prior investigation was ``model list --json`` and it is used here only
    as a NEGATIVE fixture: it must never be accepted as task-execution JSON.
  * Tests assert the offline-repairable facts (registry path, contract,
    fail-closed defaults, capability boundaries). Items that need real model
    calls, signed trust or security-policy changes are NOT asserted as PASS;
    they are listed in reports/R17_B08_DOUBAO_WORKER_READINESS.md as pending
    acceptance.
"""
from __future__ import annotations

import dataclasses
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT), str(ROOT / "src" / "engine"), str(ROOT / "adapters" / "client_integration" / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from l01 import registry, capabilities  # noqa: E402
from agenthub_workers import parsers as worker_parsers  # noqa: E402
from agenthub_workers.adapters.doubao import DoubaoWorkerAdapter  # noqa: E402

MARKER = "AH_R17_B08_SYNTHETIC_NOT_A_REAL_CAPTURE"


def _model_list_json():
    """Shape copied from the prior investigation's ONLY real capture.

    This is a discovery response, not a task result: no session_id, no usage,
    no tool_calls, result.type == 'model_list'.
    """
    return json.dumps({
        "type": "result", "subtype": "success", "is_error": False,
        "result": {
            "type": "model_list",
            "models": [
                {"id": "seed-lite-7b", "display_name": "Doubao 2.1 Lite",
                 "cost_tier": "low"},
            ],
        },
    }, ensure_ascii=False)


def _synthetic_task_json(**overrides):
    """Hand-written, illustrative task-result envelope (NOT a real capture)."""
    obj = {
        "type": "result", "subtype": "success", "is_error": False,
        "session_id": "sess-b08-synthetic-1",
        "model": "seed-lite-7b",
        "result": {"type": "text", "content": '{"answer":42}'},
    }
    obj.update(overrides)
    return json.dumps(obj, ensure_ascii=False)


class TestL01RegistryPath(unittest.TestCase):
    """Check 1: L01 registry must resolve to the adapter that ships."""

    def test_doubao_spec_points_to_real_adapter(self):
        spec = registry.spec("doubao")
        self.assertEqual(spec.adapter_module, "agenthub_workers.adapters.doubao")
        self.assertEqual(spec.adapter_class, "DoubaoWorkerAdapter")
        self.assertEqual(spec.adapter_id, "doubao-cli-adapter")
        self.assertEqual(spec.transport, "stdio-json")
        # Authority chain keys on "doubao": never silently change it.
        self.assertEqual(spec.client_id, "doubao")

    def test_no_ghost_k03a_module(self):
        spec = registry.spec("doubao")
        self.assertNotEqual(spec.adapter_module, "l01.adapters")
        self.assertNotIn("k03a", spec.adapter_module + spec.adapter_class)

    def test_create_adapter_and_build_argv_offline(self):
        """The exact failure from R16-A12 must be gone (no ModuleNotFoundError)."""
        cfg = {"executable": "C:/synthetic/doubao.exe",
               "model_id": "seed-lite-7b", "effort": "low",
               "permission_mode": "ask_risky"}
        with tempfile.TemporaryDirectory() as tmp:
            adapter = registry.create_adapter("doubao", cfg, None, tmp)
            self.assertIsInstance(adapter, DoubaoWorkerAdapter)
            self.assertEqual(adapter.adapter_id, "doubao-cli-adapter")
            argv = adapter.build_argv(
                {"prompt": "say 42", "task_id": "T-B08"}, str(Path(tmp) / "work"), None)
        self.assertEqual(argv[1:3], ["-C", str(Path(tmp) / "work")])
        self.assertIn("-p", argv)
        self.assertIn("--output-format", argv)
        self.assertEqual(argv[-1], "json")
        # argv prefix order from the verified help contract: -C before -p,
        # output-format last.
        self.assertLess(argv.index("-C"), argv.index("-p"))
        self.assertLess(argv.index("-p"), argv.index("--output-format"))

    def test_aliases_still_canonicalise(self):
        self.assertEqual(registry.canonical("doubao-cli"), "doubao")
        self.assertEqual(registry.canonical("doubao-k03"), "doubao")
        self.assertEqual(registry.canonical("doubao"), "doubao")

    def test_capabilities_label_aligned_without_promoting_verification(self):
        entry = capabilities.load()["clients"]["doubao"]
        self.assertEqual(entry["adapter_id"], "doubao-cli-adapter")
        self.assertFalse(entry["execution_verified"])
        self.assertFalse(entry["production_eligible"])
        self.assertEqual(entry["real_model_requests"], 0)
        self.assertEqual(entry["execution_verified_scope"], "OFFLINE_FAKE_ONLY")

    def test_production_view_stays_not_proven(self):
        view = registry.production_view()["clients"]["doubao"]
        self.assertEqual(view["adapter_id"], "doubao-cli-adapter")
        self.assertFalse(view["execution_verified"])
        self.assertFalse(view["production_eligible"])
        self.assertFalse(view["runtime_verified"])


class TestOutputContractNotWeakened(unittest.TestCase):
    """Check 2: model-list JSON can never be task-execution evidence."""

    def test_model_list_rejected_by_worker_parser(self):
        result = worker_parsers.parse_doubao_stdout(
            _model_list_json(), expected_task_id="T-B08")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"], "SESSION_MISSING")
        self.assertIsNone(result["session_id"])
        self.assertIsNone(result["usage"])

    def test_model_list_rejected_with_expected_session_too(self):
        # Even if a caller supplies a session, a model-list body has no text
        # and must not become a successful result.
        result = worker_parsers.parse_doubao_stdout(
            _model_list_json(), expected_session="sess-b08-synthetic-1")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"], "SESSION_MISSING")

    def test_synthetic_task_result_accepted_with_real_shaped_envelope(self):
        result = worker_parsers.parse_doubao_stdout(
            _synthetic_task_json(), expected_task_id="T-B08",
            expected_session="sess-b08-synthetic-1")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["reason_code"], "OK")
        self.assertIn('"answer":42', result["text"])

    def test_task_id_mismatch_still_rejected(self):
        text = _synthetic_task_json(result={"task_id": "OTHER", "content": "x"})
        result = worker_parsers.parse_doubao_stdout(text, expected_task_id="T-B08")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"], "CLIENT_RESULT_TASK_MISMATCH")

    def test_error_subtype_still_rejected(self):
        result = worker_parsers.parse_doubao_stdout(
            _synthetic_task_json(is_error=True))
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"], "CLIENT_ERROR_EVENT")


class TestWorkerAdapterContract(unittest.TestCase):
    """Check 2/3: adapter-level parse and honest capability self-report."""

    def test_adapter_parse_rejects_model_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = DoubaoWorkerAdapter(
                {"executable": "C:/synthetic/doubao.exe", "model": "seed-lite-7b",
                 "effort": "low"}, None, tmp)
            result = adapter.parse_stdout(
                _model_list_json(), "", 0,
                {"prompt": "list", "task_id": "T-B08"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"], "SESSION_MISSING")

    def test_adapter_capabilities_are_honest(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = DoubaoWorkerAdapter({}, None, tmp)
            caps = adapter.capabilities()
        self.assertEqual(caps["real_client_status"], "NOT_VERIFIED")
        self.assertTrue(caps["auto_dispatch_candidate"])
        self.assertIn("real_preconditions", caps)
        self.assertTrue(any("SHA-256 pin" in p for p in caps["real_preconditions"]))

    def test_expected_model_is_not_invented_when_config_uses_model_id(self):
        """Document (do not silently 'fix') the model-key drift.

        configs only carry ``model_id``; worker argv/parser read ``model``.
        Until a real -p capture exists this is a PENDING item, not a PASS of
        model-binding consistency. This test pins the current honest behaviour.
        """
        with tempfile.TemporaryDirectory() as tmp:
            adapter = DoubaoWorkerAdapter(
                {"executable": "C:/synthetic/doubao.exe", "model_id": "seed-lite-7b"},
                None, tmp)
            # config['model'] absent -> argv carries no --model today.
            argv = adapter.build_argv({"prompt": "x"}, str(Path(tmp) / "w"), None)
        self.assertNotIn("--model", argv)
        self.assertIsNone(adapter.config.get("model"))
        self.assertEqual(adapter.config.get("model_id"), "seed-lite-7b")


class TestFailClosedDefaults(unittest.TestCase):
    """Checks 4/5/6: defaults and boundaries stay disabled / unknown."""

    def test_engine_config_defaults_disabled(self):
        cfg = json.loads((ROOT / "src" / "engine" / "configs" / "doubao_cli.json").read_text(
            encoding="utf-8"))
        self.assertFalse(cfg["enabled"])
        self.assertFalse(cfg["artifact_worker"]["enabled"])
        self.assertEqual(cfg["mcp_config_entry"], "NONE")
        self.assertIsNone(cfg["canary_evidence"])
        self.assertEqual(cfg["permission_mode"], "ask_risky")

    def test_matrix_public_default_not_verified(self):
        from agenthub_workers import matrix
        self.assertEqual(matrix.DOUBAO["client_id"], "doubao-cli")
        self.assertEqual(matrix.DOUBAO["adapter_id"], "doubao-cli-adapter")
        self.assertIn("NOT_VERIFIED", matrix.DOUBAO["real_client_status"])
        self.assertEqual(matrix.DOUBAO["auto_dispatch_candidate"], True)

    def test_usage_is_unknown_not_fabricated(self):
        result = worker_parsers.parse_doubao_stdout(_synthetic_task_json())
        # The synthetic fixture has no usage key: parser must not invent one.
        self.assertIsNone(result["usage"])

    def test_sha_pin_present_in_adapter_table(self):
        clients = json.loads((ROOT / "adapters" / "client_integration" / "configs" /
                              "clients.json").read_text(encoding="utf-8"))
        doubao = clients["doubao"]  # top-level executable profile
        sha = str(doubao.get("executable_sha256") or "")
        self.assertEqual(len(sha), 64)
        self.assertTrue(all(c in "0123456789abcdefABCDEF" for c in sha))
        # NOT a claim that the binary currently on disk matches: that requires
        # a real file/hash check and is a pending acceptance item.

    def test_cli_has_no_mcp_config_entry(self):
        cfg = json.loads((ROOT / "src" / "engine" / "configs" / "doubao_cli.json").read_text(
            encoding="utf-8"))
        self.assertEqual(cfg["mcp_config_entry"], "NONE")
        self.assertTrue(cfg["mcp_config_note"].startswith(
            "Official 2.38.2 CLI has no CLI/project-level MCP config entry"))

    def test_acp_is_not_promoted_to_verified(self):
        # WorkBuddy-ACP is kept manual/NOT_PROVEN; doubao ACP 'serve' was never
        # validated. Assert no test fixture here claims an ACP execution PASS.
        from agenthub_workers.parsers import validate_acp_initialize
        out = validate_acp_initialize({
            "jsonrpc": "2.0", "id": 1,
            "result": {"protocolVersion": "2024-11-05",
                       "serverInfo": {"name": "synthetic-b08"},
                       "capabilities": {}},
        })
        self.assertFalse(out["real"])
        self.assertTrue(out["synthetic"])


if __name__ == "__main__":
    unittest.main()
