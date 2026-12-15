"""IC01 offline direct API shape through the same Invocation as MCP."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agenthub_orchestration import mcp_runtime
from agenthub_orchestration.contracts import ContractValidationError
from agenthub_orchestration.host_profile import SyntheticHostProfile, SyntheticService
from agenthub_workers.deepseek_model_only import DeepSeekFixturePort, chat_request


class DeepSeekBoundary(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = root / "project"
        self.project.mkdir()
        self.model = "deepseek-flash"
        self.service_id = "deepseek-official-api#" + self.model
        service = SyntheticService("deepseek", self.model, self.service_id, Path(__file__), "")
        self.bindings = SyntheticHostProfile.discovery_snapshot([service])
        self.row = self.bindings["bindings"][0]
        self.row["agent_runtime"].update(execution_form="model_only", supports_agent_file_edit=False,
                                         adapter_config=dict(execution_form="model_only",
                                                             supports_agent_file_edit=False))
        self.fixture = {"model": self.model, "choices": [{"finish_reason": "stop",
                        "message": {"content": '{"ok":true}'}}],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7,
                                  "prompt_cache_hit_tokens": 3, "prompt_cache_miss_tokens": 2,
                                  "cost_usd": 0}}
        self.port = DeepSeekFixturePort(root, self.fixture)
        self.enterContext(patch.object(mcp_runtime, "host_bindings", return_value=self.bindings))
        self.enterContext(patch.object(mcp_runtime, "host_test_only", return_value=True))
        self.enterContext(patch.object(mcp_runtime, "host_model_only_port", return_value=self.port))

    def invocation(self, **kwargs):
        return mcp_runtime.Invocation(self.project, "deepseek", self.model,
                                      {"authorized": True}, service_id=self.service_id, **kwargs)

    def test_json_usage_and_project_are_isolated(self):
        inv = self.invocation(execution_class="MODEL_ONLY")
        self.assertEqual(inv.prepare()["status"], "PREPARED")
        body = chat_request(inv.task, inv.resource)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertNotIn("tools", body)
        result = inv.execute(self.project, None, None)
        self.assertEqual(result["status"], "RESULT_READY", result)
        self.assertTrue(result["orchestration"]["test_only"])
        self.assertEqual(result["orchestration"]["data"]["structured_output"], {"ok": True})
        self.assertEqual(result["orchestration"]["usage"]["state"], "REPORTED")
        counters = result["usage_accounting"]["counters"]
        self.assertEqual(counters["input_tokens"]["value"], 5)
        self.assertEqual(counters["total_tokens"]["value"], 7)
        self.assertEqual(counters["cost_usd"]["state"], "UNKNOWN")
        self.assertEqual(result["model_requests"], 0)
        report = json.loads(Path(result["artifacts"][0]["path"]).read_text())
        self.assertEqual(report["usage"]["prompt_cache_miss_tokens"], 2)
        self.assertFalse((self.project / "out.txt").exists())

    def test_class_conflict_and_output_request_denied(self):
        self.assertEqual(self.invocation(outputs=["out.txt"]).prepare()["reason_code"],
                         "MODEL_ONLY_FILE_EDIT_FORBIDDEN")
        self.row["agent_runtime"].update(execution_form="agent_runtime", supports_agent_file_edit=True)
        self.assertEqual(self.invocation().prepare()["reason_code"], "EXECUTION_CLASS_MISMATCH")

    def test_rejects_truncated_tool_or_non_json_output(self):
        inv = self.invocation()
        self.assertEqual(inv.prepare()["status"], "PREPARED")
        for choice in ({"finish_reason": "length", "message": {"content": "{}"}},
                       {"finish_reason": "stop", "message": {"content": ""}},
                       {"finish_reason": "stop", "message": {"tool_calls": [{}], "content": "{}"}}):
            self.fixture["choices"] = [choice]
            with self.assertRaises(ContractValidationError):
                self.port.execute(inv.task, inv.resource)

