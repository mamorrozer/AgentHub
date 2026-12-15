"""R17-E02: domestic execution resources through the real MCP stdio entry.

Synthetic loopback server + stub CLI only.  No provider call, no account change.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.test_r17_workbuddy_dual_channel import _SyntheticOpenAIServer


class DomesticRuntimeTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(
            os.environ, AGENTHUB_DATA_ROOT_MODE="test",
            AGENTHUB_TEST_DATA_ROOT=root, AH_TEST_MODE="ok"))
        os.environ.pop("AGENTHUB_DATA_DIR", None)
        self.root = Path(root)
        self.project = self.root / "proj"
        self.project.mkdir()
        self.stub = self.root / "stub_workbuddy_cn.py"
        self.stub.write_text(_STUB, encoding="utf-8")
        profile = self.project / ".agenthub_personal" / "workers" / "workbuddy-cn.json"
        profile.parent.mkdir(parents=True)
        profile.write_text(json.dumps({
            "enabled": True, "test_only": True, "preflight_approved": True,
            "executable": sys.executable,
            "argv_prefix": [str(self.stub)],
            "model": "client-default",
            "execution_mode": "agent_runtime",
            "tools": "Read,Edit,Write",
            "subscription_status": "available",
            "login_verified": True,
            "test_auth": {"status": "ready", "subscription_status": "available"},
            "timeout_seconds": 30,
        }), encoding="utf-8")
        policy = self.project / ".agenthub_personal" / "worker_policy.json"
        policy.write_text(json.dumps({
            "schema": "agenthub.external-workers.config/1",
            "defaults": {},
            "projects": {
                "proj": {
                    "project_id": str(self.project).lower(),
                    "workbuddy": {
                        "enabled": True,
                        "subscription_status": "available",
                        "model": "client-default",
                        "timeout_seconds": 30,
                    },
                }
            },
        }), encoding="utf-8")
        state = self.project / ".agenthub_personal" / "state"
        state.mkdir(parents=True, exist_ok=True)
        (state / "budget_overrides.json").write_text(json.dumps({
            "budgets": {
                "workbuddy-cn": {"execute": 5},
                "workbuddy-cn-http": {"execute": 5},
            }
        }), encoding="utf-8")
        self.server = _SyntheticOpenAIServer()
        self.addCleanup(self.server.close)

    def session(self, *calls):
        requests = [
            dict(id=1, method="initialize", params=dict(
                protocolVersion="2025-06-18", capabilities={},
                clientInfo=dict(name="e02-leader", version="1"))),
            dict(method="notifications/initialized"),
            dict(id=2, method="tools/list"),
        ]
        for i, (name, args) in enumerate(calls, 3):
            requests.append(dict(id=i, method="tools/call",
                                 params=dict(name=name, arguments=args)))
        requests.append(dict(id=3 + len(calls), method="shutdown"))
        wire = "".join(json.dumps(dict(req, jsonrpc="2.0")) + "\n" for req in requests)
        env = dict(os.environ)
        env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                   E02_PROJECT=str(self.project),
                   E02_HTTP_PORT=str(self.server.port))
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "tests.e02_runtime_host"],
            cwd=Path(__file__).resolve().parents[1], env=env, input=wire,
            text=True, encoding="utf-8", capture_output=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], list(range(1, len(requests))),
                         proc.stderr)
        names = {tool["name"] for tool in replies[1]["result"]["tools"]}
        self.assertTrue({"ah_execution_resources", "ah_authorize_check",
                         "ah_dispatch_task", "ah_task_status"} <= names)
        results = []
        for reply in replies[2:-1]:
            result = reply["result"]
            self.assertFalse(result.get("isError"), result)
            results.append(result["structuredContent"])
        return results

    def test_discovery_exposes_all_classes_without_execution(self):
        view, = self.session(("ah_execution_resources", dict(project=str(self.project))))
        rows = view["resources"]
        by_client = {}
        for row in rows:
            by_client.setdefault(row["client_id"], []).append(row)
        cn = next(r for r in by_client["workbuddy-cn"] if r["model_binding"] == "BOUND")
        http = next(r for r in by_client["workbuddy-cn-http"] if r["model_binding"] == "BOUND")
        self.assertEqual(cn["execution_class"], "AGENT_RUNTIME")
        self.assertTrue(cn["supports_agent_file_edit"])
        self.assertEqual(http["execution_class"], "MODEL_ONLY")
        self.assertFalse(http["supports_agent_file_edit"])
        self.assertIn("workbuddy-manual", by_client)
        self.assertEqual(by_client["workbuddy-manual"][0]["execution_class"],
                         "MANUAL_HANDOFF")
        deepseek = next(r for r in by_client["deepseek"] if r["model_binding"] == "BOUND")
        self.assertEqual(deepseek["execution_class"], "AGENT_RUNTIME")
        self.assertFalse(deepseek["selectable"])
        self.assertEqual(view["model_requests"], 0)
        self.assertEqual(self.server.requests_received, 0)

    def test_agent_runtime_dispatch_status_and_artifact(self):
        from agenthub_orchestration import validate_result_contract
        base = dict(project=str(self.project), provider="workbuddy-cn",
                    model="client-default", execution_class="AGENT_RUNTIME",
                    task_kind="coding", prompt="Create out.txt",
                    expected_artifacts=["out.txt"], from_git_diff=False)
        dry, auth, result = self.session(
            ("ah_dispatch_task", dict(base, dry_run=True)),
            ("ah_authorize_check", dict(
                project=str(self.project), provider="workbuddy-cn",
                model="client-default", execution_class="AGENT_RUNTIME")),
            ("ah_dispatch_task", dict(base)),
        )
        self.assertEqual(dry["status"], "DRY_RUN", dry)
        self.assertEqual(dry["execution_class"], "AGENT_RUNTIME", dry)
        self.assertTrue(auth["authorized"], auth)
        self.assertEqual(auth["status"], "AUTHORIZED", auth)
        self.assertEqual(auth["execution_class"], "AGENT_RUNTIME", auth)
        self.assertEqual(auth["model_requests"], 0, auth)
        self.assertEqual(result["status"], "RESULT_READY", result)
        self.assertEqual(result["execution_class"], "AGENT_RUNTIME", result)
        validate_result_contract(result["orchestration"])
        self.assertIn("out.txt", result["artifact_paths"], result)
        self.assertEqual((self.project / "out.txt").read_text(encoding="utf-8"),
                         "synthetic workbuddy cn edit\n")
        status, = self.session(("ah_task_status", dict(
            project=str(self.project), run_id=result["run_id"])))
        self.assertEqual(status["status"], "RESULT_READY", status)
        self.assertEqual(result["model_requests"], 0)

    def test_model_only_returns_structured_result_without_project_edit(self):
        from agenthub_orchestration import validate_result_contract
        before = {p.name for p in self.project.iterdir()}
        auth, result = self.session(
            ("ah_authorize_check", dict(
                project=str(self.project), provider="workbuddy-cn-http",
                model="client-default", execution_class="MODEL_ONLY")),
            ("ah_dispatch_task", dict(
                project=str(self.project), provider="workbuddy-cn-http",
                model="client-default", execution_class="MODEL_ONLY",
                task_kind="analysis", prompt="Return JSON",
                expected_artifacts=[],
                output_schema={"type": "object", "required": ["answer", "note"],
                               "properties": {"answer": {"type": "integer"},
                                              "note": {"type": "string"}}})))
        self.assertTrue(auth["authorized"], auth)
        self.assertEqual(auth["execution_class"], "MODEL_ONLY", auth)
        self.assertEqual(result["status"], "RESULT_READY", result)
        self.assertEqual(result["execution_class"], "MODEL_ONLY", result)
        self.assertEqual(result["structured_output"]["answer"], 42, result)
        self.assertTrue(result["artifact_paths"][0].endswith("client_report.json"))
        validate_result_contract(result["orchestration"])
        after = {p.name for p in self.project.iterdir()}
        self.assertEqual(before, after)
        self.assertEqual(self.server.requests_received, 1)

    def test_deepseek_and_manual_fail_closed(self):
        deep, manual = self.session(
            ("ah_dispatch_task", dict(
                project=str(self.project), provider="deepseek",
                model="deepseek-flash", execution_class="AGENT_RUNTIME",
                task_kind="coding", prompt="x", expected_artifacts=["out.txt"])),
            ("ah_dispatch_task", dict(
                project=str(self.project), provider="workbuddy-manual",
                execution_class="MANUAL_HANDOFF", task_kind="coding",
                prompt="x", expected_artifacts=["out.txt"])),
        )
        self.assertEqual(deep["status"], "BLOCKED", deep)
        self.assertEqual(deep["model_requests"], 0)
        self.assertEqual(manual["status"], "MANUAL_REQUIRED", manual)
        self.assertEqual(manual["reason_code"], "MANUAL_ONLY", manual)
        self.assertFalse((self.project / "out.txt").exists())
        self.assertEqual(self.server.requests_received, 0)


_STUB = r'''import json
import sys
from pathlib import Path
prompt = ""
for i, arg in enumerate(sys.argv):
    if arg == "-p" and i + 1 < len(sys.argv):
        prompt = sys.argv[i + 1]
Path("out.txt").write_text("synthetic workbuddy cn edit\n", encoding="utf-8")
for event in [
    {"type": "system", "subtype": "init", "session_id": "wbcn-synth-1",
     "model": "client-default", "tools": ["Read", "Edit", "Write"]},
    {"type": "assistant", "message": {"model": "client-default", "content": [
        {"type": "text", "text": "synthetic edit complete"}]}},
    {"type": "result", "subtype": "success", "is_error": False,
     "session_id": "wbcn-synth-1", "model": "client-default",
     "usage": {"input_tokens": 11, "output_tokens": 4}, "num_turns": 1},
]:
    print(json.dumps(event), flush=True)
'''