# -*- coding: utf-8 -*-
"""Comprehensive offline tests for R17-A10-R5 WorkBuddy Dual-Channel Integration.

Uses only a local loopback synthetic HTTP server (127.0.0.1:0) and synthetic
Python CLI fixtures. Never touches any real provider endpoint or credentials.
"""
from __future__ import annotations

import http.server
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CLIENT_SRC = ROOT / "adapters" / "client_integration" / "src"
CLIENT_TESTS = ROOT / "adapters" / "client_integration" / "tests"
for p in (str(ROOT), str(CLIENT_SRC), str(CLIENT_TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from client_integration import bootstrap  # noqa: E402, F401
from client_integration.personal_local import (  # noqa: E402
    build_client_config,
    load_clients,
    unavailable_handoffs,
)
from client_integration.pipeline import make_task, run_task  # noqa: E402
from test_client_integration import FixtureBroker  # noqa: E402

from agenthub_model_router import resource_binding as rb  # noqa: E402
from agenthub_orchestration.compat import to_worker_result_v1  # noqa: E402
from agenthub_orchestration.contracts import (  # noqa: E402
    CONTRACT_VERSION,
    TASK_CONTRACT_SCHEMA,
    validate_result_contract,
)
from agenthub_orchestration.control_plane import (  # noqa: E402
    ExtRegistryAdapter,
    ModelRouterCatalogAdapter,
    OrchestrationRouter,
    SharedControlPlane,
)
from agenthub_workers.adapters import ADAPTERS, create_adapter  # noqa: E402
from agenthub_workers.adapters.workbuddy_cn_canary import (  # noqa: E402
    CANARY_A_KIND,
    check_canary_preflight,
    provision_canary_sandbox,
    run_workbuddy_cn_canary,
)
from agenthub_workers.adapters.workbuddy_dual_channel import (  # noqa: E402
    AGENT_RUNTIME_CLIENT_ID,
    MODEL_ONLY_CLIENT_ID,
    build_next_real_acceptance_plan,
    build_workbuddy_dual_channel_registration,
    worker_result_to_orchestration_result,
)
from agenthub_workers.adapters.workbuddy_evidence import (  # noqa: E402
    FAILURE_EVIDENCE_SCHEMA,
    capture_redacted_evidence_bundle,
    sanitize_text_for_evidence,
)
from agenthub_workers.adapters.workbuddy_http import WorkBuddyHttpModelAdapter  # noqa: E402
from agenthub_workers.owner_lease import canonical_provider  # noqa: E402
from agenthub_workers.storage import sha256_file  # noqa: E402

HTTP_DESCRIPTOR_PATH = ROOT / "adapters" / "client_integration" / "configs" / "workbuddy-cn-http.service.json"

STRUCTURED_SCHEMA = {
    "type": "object",
    "required": ["answer", "note"],
    "properties": {
        "answer": {"type": "integer"},
        "note": {"type": "string"},
    },
}


# Exercise redaction with generated dummy data.
SYNTHETIC_API_KEY = "sk-" + "dummy" * 5

class _SyntheticOpenAIServer:
    """Configurable loopback HTTP server for deterministic tests."""

    def __init__(self) -> None:
        self.mode = "ok_structured"
        self.requests_received = 0
        self.last_headers: dict[str, str] = {}
        self.delay_seconds = 0.0
        self.release_event = threading.Event()
        self.request_entered = threading.Event()
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # noqa: D401
                return

            def _send(self, code: int, payload: bytes, extra_headers: dict[str, str] | None = None):
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(payload)
                self.wfile.flush()

            def do_POST(self):  # noqa: N802
                parent.requests_received += 1
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                parent.last_headers = dict(self.headers.items())
                try:
                    req_doc = json.loads(raw.decode("utf-8"))
                except ValueError:
                    req_doc = {}
                req_model = req_doc.get("model") or "synth-model"
                mode = parent.mode
                parent.request_entered.set()

                if mode == "sleep_read_timeout":
                    time.sleep(parent.delay_seconds or 1.5)
                    try:
                        self._send(200, b"{}")
                    except OSError:
                        pass
                    return
                if mode == "block_for_cancel":
                    parent.release_event.wait(timeout=5.0)
                    try:
                        self._send(200, b"{}")
                    except OSError:
                        pass
                    return
                if mode == "disconnect_after_send":
                    self.connection.close()
                    return
                if mode == "redirect_302":
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1:1/elsewhere")
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                if mode == "auth_401":
                    self._send(401, json.dumps({"error": {"message": "authentication required"}}).encode())
                    return
                if mode == "perm_403":
                    self._send(403, json.dumps({"error": {"message": "permission denied"}}).encode())
                    return
                if mode == "quota_402":
                    self._send(402, json.dumps({"error": {"message": "credits exhausted"}}).encode())
                    return
                if mode == "rate_limit_429":
                    self._send(429, json.dumps({"error": {"message": "too many requests"}}).encode())
                    return
                if mode == "server_500":
                    self._send(500, json.dumps({"error": {"message": "internal error Bearer " + SYNTHETIC_API_KEY}}).encode())
                    return
                if mode == "invalid_json":
                    self._send(200, b"not-json-at-all")
                    return
                if mode == "model_mismatch":
                    body = {
                        "id": "chatcmpl-mismatch",
                        "model": "other-unexpected-model",
                        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": '{"answer":42,"note":"ok"}'}}],
                    }
                    self._send(200, json.dumps(body).encode())
                    return
                if mode == "tool_call_unexpected":
                    body = {
                        "id": "chatcmpl-tool",
                        "model": req_model,
                        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [{"id": "tc1", "type": "function"}]}}],
                    }
                    self._send(200, json.dumps(body).encode())
                    return
                if mode == "bad_schema":
                    body = {
                        "id": "chatcmpl-badschema",
                        "model": req_model,
                        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": '{"answer":"forty-two","note":"wrong-type"}'}}],
                    }
                    self._send(200, json.dumps(body).encode())
                    return
                if mode == "ok_no_usage":
                    body = {
                        "id": "chatcmpl-nousage",
                        "model": req_model,
                        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": '{"answer":42,"note":"no-usage"}'}}],
                    }
                    self._send(200, json.dumps(body).encode())
                    return
                if mode == "ok_upstream_header":
                    body = {
                        "id": "chatcmpl-up",
                        "model": req_model,
                        "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
                        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": '{"answer":42,"note":"counted"}'}}],
                    }
                    self._send(200, json.dumps(body).encode(), {"X-AgentHub-Upstream-Requests": "2"})
                    return

                # Default: ok_structured
                body = {
                    "id": "chatcmpl-ok-1",
                    "model": req_model,
                    "usage": {"prompt_tokens": 15, "completion_tokens": 9, "total_tokens": 24},
                    "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": '{"answer":42,"note":"synthetic-ok"}'}}],
                }
                self._send(200, json.dumps(body).encode())

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.release_event.set()
        self.httpd.shutdown()
        self.httpd.server_close()


def _http_task(task_id: str, run_id: str, *, client_id: str = MODEL_ONLY_CLIENT_ID) -> dict:
    task = make_task(
        task_id=task_id,
        run_id=run_id,
        prompt='Compute 19+23 and reply ONLY with JSON {"answer":42,"note":"ok"}',
        answer=42,
        client_id=client_id,
    )
    task["external_judgement"] = True
    task["real_mode"] = False
    task["expected_artifacts"] = [{
        "path": "client_report.json",
        "schema": "agenthub.client-report/1",
        "required": True,
    }]
    return task


class TestWorkBuddyDualChannelRegistration(unittest.TestCase):
    def test_http_descriptor_fail_closed_and_independent_from_cli(self):
        doc = json.loads(HTTP_DESCRIPTOR_PATH.read_text(encoding="utf-8"))
        self.assertEqual(doc["schema"], "agenthub.client-service/1")
        entry = doc["clients"][MODEL_ONLY_CLIENT_ID]
        self.assertIs(entry["enabled"], False)
        self.assertIs(entry["real_mode"], False)
        self.assertIs(entry["real_preflight_approved"], False)
        self.assertEqual(entry["execution_form"], "model_only")
        self.assertIs(entry["supports_agent_file_edit"], False)
        self.assertEqual(entry["model"], "UNKNOWN")
        self.assertEqual(entry["real_status"], "NOT_PROVEN")
        self.assertIs(entry["allow_redirects"], False)
        self.assertIs(entry["use_env_proxy"], False)
        self.assertEqual(entry["retry"], "FORBIDDEN")
        self.assertIs(entry["zero_cost_assumed"], False)
        self.assertIs(entry["cost_boundary"]["server_side_cap_verified"], False)

        # No hardcoded models, credentials, or machine paths.
        raw = HTTP_DESCRIPTOR_PATH.read_text(encoding="utf-8")
        self.assertNotRegex(raw, r"(?<![A-Za-z])[A-Za-z]:[/\\]")
        self.assertNotRegex(raw, r"/(?:Users|home)/")
        lowered = raw.lower()
        for forbidden_model in ("hy4flash", "deepseek", "gpt", "claude", "gemini"):
            self.assertNotIn(forbidden_model, lowered)
        for sensitive_key in ("api_key", "apikey", "token", "secret", "password", "cookie"):
            self.assertNotIn(f'"{sensitive_key}"', lowered)

        # Loaded alongside workbuddy-cn without conflict; both disabled in handoffs.
        clients = load_clients()
        self.assertIn(MODEL_ONLY_CLIENT_ID, clients["clients"])
        self.assertIn(AGENT_RUNTIME_CLIENT_ID, clients["clients"])
        self.assertIs(build_client_config(clients, MODEL_ONLY_CLIENT_ID)["enabled"], False)
        handoffs = unavailable_handoffs(clients)
        self.assertIn(MODEL_ONLY_CLIENT_ID, handoffs)
        self.assertIn(AGENT_RUNTIME_CLIENT_ID, handoffs)

    def test_adapter_registry_and_provider_alias_isolation(self):
        self.assertIn("workbuddy-http", ADAPTERS)
        self.assertIn("workbuddy-cn-http", ADAPTERS)
        self.assertEqual(canonical_provider("workbuddy-cn-http"), "workbuddy-cn-http")
        self.assertEqual(canonical_provider("workbuddy-http"), "workbuddy-cn-http")
        self.assertEqual(canonical_provider("workbuddy-cn"), "workbuddy-cn")
        self.assertNotEqual(
            canonical_provider("workbuddy-cn-http"),
            canonical_provider("workbuddy-cn"),
        )
        with tempfile.TemporaryDirectory(prefix="wb-dual-reg-") as td:
            adapter = create_adapter("workbuddy-http", {"enabled": False}, None, Path(td))
            self.assertIsInstance(adapter, WorkBuddyHttpModelAdapter)
            self.assertEqual(adapter.doctor()["status"], "BLOCKED")

    def test_resource_binding_separates_model_only_and_agent_runtime(self):
        clients = load_clients()
        reg = build_workbuddy_dual_channel_registration(
            http_model="synth-fast",
            cli_model="synth-agent",
            clients_doc=clients,
            quota_policy={
                "model_catalog": {
                    MODEL_ONLY_CLIENT_ID: ["synth-fast"],
                    AGENT_RUNTIME_CLIENT_ID: ["synth-agent"],
                },
                "budgets": {
                    MODEL_ONLY_CLIENT_ID: {"execute": 0},
                    AGENT_RUNTIME_CLIENT_ID: {"execute": 0},
                },
            },
        )
        bindings = reg["bindings"]
        self.assertEqual(bindings["schema"], rb.SCHEMA)
        self.assertEqual(len(bindings["bindings"]), 2)
        by_sid = {b["model_service"]["service_id"]: b for b in bindings["bindings"]}
        http_b = by_sid["workbuddy-cn-http/synth-fast"]
        cli_b = by_sid["workbuddy-cn/synth-agent"]

        # Both discoverable with zero channel conflicts, fail-closed on selectable/executable.
        self.assertEqual(http_b["levels"]["discoverable"]["state"], rb.YES)
        self.assertEqual(cli_b["levels"]["discoverable"]["state"], rb.YES)
        self.assertNotIn("CHANNEL_CLIENT_CONFLICT", http_b["reasons"])
        self.assertNotIn("CHANNEL_CLIENT_CONFLICT", cli_b["reasons"])
        # Default descriptors keep model="UNKNOWN" -> ADAPTER_MODEL_UNBOUND (UNKNOWN, never YES).
        self.assertIn(http_b["levels"]["selectable"]["state"], {rb.NO, rb.UNKNOWN})
        self.assertIn(cli_b["levels"]["selectable"]["state"], {rb.NO, rb.UNKNOWN})
        self.assertEqual(http_b["levels"]["executable"]["state"], rb.NO)
        self.assertEqual(cli_b["levels"]["executable"]["state"], rb.NO)
        self.assertEqual(http_b["levels"]["execution_verified"]["state"], rb.NO)
        self.assertEqual(cli_b["levels"]["execution_verified"]["state"], rb.NO)
        self.assertEqual(http_b["model_service"]["channel_kind"], "DIRECT_API")
        self.assertEqual(cli_b["model_service"]["channel_kind"], "CLI")

        # When model is bound on a disabled descriptor, selectable is explicitly NO (ADAPTER_DISABLED).
        bound_clients = json.loads(json.dumps(clients))
        bound_clients["clients"][MODEL_ONLY_CLIENT_ID]["model"] = "synth-fast"
        bound_clients["clients"][AGENT_RUNTIME_CLIENT_ID]["model"] = "synth-agent"
        reg_bound = build_workbuddy_dual_channel_registration(
            http_model="synth-fast",
            cli_model="synth-agent",
            clients_doc=bound_clients,
        )
        by_sid_bound = {b["model_service"]["service_id"]: b for b in reg_bound["bindings"]["bindings"]}
        self.assertEqual(by_sid_bound["workbuddy-cn-http/synth-fast"]["levels"]["selectable"]["state"], rb.NO)
        self.assertIn("ADAPTER_DISABLED", by_sid_bound["workbuddy-cn-http/synth-fast"]["reasons"])
        self.assertEqual(by_sid_bound["workbuddy-cn/synth-agent"]["levels"]["selectable"]["state"], rb.NO)
        self.assertIn("ADAPTER_DISABLED", by_sid_bound["workbuddy-cn/synth-agent"]["reasons"])


class TestWorkBuddyHttpModelAdapter(unittest.TestCase):
    def setUp(self):
        self.server = _SyntheticOpenAIServer()
        self.tmp = tempfile.TemporaryDirectory(prefix="wb-http-test-")
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.server.close()
        self.tmp.cleanup()

    def _make_adapter(self, **overrides) -> WorkBuddyHttpModelAdapter:
        cfg = {
            "client_id": MODEL_ONLY_CLIENT_ID,
            "adapter_id": "workbuddy-cn-http-adapter",
            "enabled": True,
            "test_only": True,
            "real_mode": False,
            "preflight_approved": True,
            "endpoint": self.server.base_url,
            "model": "synth-fast",
            "connect_timeout_seconds": 2.0,
            "read_timeout_seconds": 3.0,
            "max_tokens": 128,
            "max_launches": 1,
            "retry": "FORBIDDEN",
            "allow_redirects": False,
            "use_env_proxy": False,
            "output_schema": STRUCTURED_SCHEMA,
        }
        cfg.update(overrides)
        return WorkBuddyHttpModelAdapter(cfg, None, self.base / "state")

    def test_structured_output_success_and_honest_accounting(self):
        self.server.mode = "ok_structured"
        adapter = self._make_adapter()
        task = _http_task("T-HTTP-OK", "R-HTTP-OK")
        summary = run_task(adapter, task, install_agent=False, poll_attempts=30, poll_interval=0.05)
        self.assertEqual(summary["final_status"], "RESULT_READY", summary)
        self.assertEqual(self.server.requests_received, 1)
        collect_data = summary["collect_artifacts"]["data"]
        obs = collect_data["http_observation"]
        self.assertEqual(obs["local_http_requests"], 1)
        self.assertIs(obs["http_request_sent"], True)
        # Proxy does not declare upstream request count -> honest None (UNKNOWN), not fabricated 1.
        self.assertIsNone(obs["actual_model_requests"])
        self.assertEqual(obs["reported_model"], "synth-fast")
        self.assertEqual(obs["usage"], {"input_tokens": 15, "output_tokens": 9, "total_tokens": 24})
        self.assertIs(obs["zero_cost_assumed"], False)

        # Orchestration contract projection preserves MEASURED usage and validates cleanly.
        orch = worker_result_to_orchestration_result(summary["collect_artifacts"])
        self.assertEqual(orch["usage"]["state"], "MEASURED")
        self.assertEqual(orch["usage"]["total_tokens"], 24)
        self.assertIsNone(orch["usage"]["cost_usd"])
        v1_back = to_worker_result_v1(orch)
        self.assertEqual(v1_back["status"], "RESULT_READY")

    def test_explicit_upstream_request_header_and_missing_usage_stays_unknown(self):
        self.server.mode = "ok_upstream_header"
        adapter = self._make_adapter()
        t1 = _http_task("T-HTTP-UP", "R-HTTP-UP")
        s1 = run_task(adapter, t1, install_agent=False, poll_attempts=30, poll_interval=0.05)
        self.assertEqual(s1["final_status"], "RESULT_READY")
        self.assertEqual(s1["collect_artifacts"]["data"]["http_observation"]["actual_model_requests"], 2)

        self.server.mode = "ok_no_usage"
        t2 = _http_task("T-HTTP-NOUSE", "R-HTTP-NOUSE")
        s2 = run_task(adapter, t2, install_agent=False, poll_attempts=30, poll_interval=0.05)
        self.assertEqual(s2["final_status"], "RESULT_READY")
        self.assertIsNone(s2["collect_artifacts"]["data"]["http_observation"]["usage"])
        orch = worker_result_to_orchestration_result(s2["collect_artifacts"])
        self.assertEqual(orch["usage"]["state"], "UNKNOWN")
        self.assertIsNone(orch["usage"]["total_tokens"])

    def test_connect_timeout_vs_read_timeout_vs_disconnect(self):
        # 1. Connect timeout: request never sent, actual_model_requests == 0, budget released.
        adapter_ct = self._make_adapter(connect_timeout_seconds=0.1)
        t_ct = _http_task("T-HTTP-CT", "R-HTTP-CT")
        with mock.patch("http.client.HTTPConnection.connect", side_effect=socket.timeout("connect timed out")):
            s_ct = run_task(adapter_ct, t_ct, install_agent=False, poll_attempts=30, poll_interval=0.02)
        self.assertEqual(s_ct["final_status"], "TIMEOUT")
        self.assertEqual(s_ct["polls"][-1]["reason_code"], "HTTP_CONNECT_TIMEOUT")
        obs_ct = s_ct["collect_artifacts"]["data"]["http_observation"]
        self.assertIs(obs_ct["http_request_sent"], False)
        self.assertEqual(obs_ct["local_http_requests"], 0)
        self.assertEqual(obs_ct["actual_model_requests"], 0)
        self.assertEqual(obs_ct["external_execution_state"], "NOT_SENT")

        # 2. Read timeout: request WAS sent -> TIMEOUT / HTTP_READ_TIMEOUT, external UNCERTAIN, no replay.
        self.server.mode = "sleep_read_timeout"
        self.server.delay_seconds = 1.2
        adapter_rt = self._make_adapter(read_timeout_seconds=0.15)
        t_rt = _http_task("T-HTTP-RT", "R-HTTP-RT")
        adapter_rt.prepare(t_rt)
        adapter_rt.start(t_rt)
        polled = None
        for _ in range(40):
            polled = adapter_rt.poll(t_rt)
            if polled["status"] != "RUNNING":
                break
            time.sleep(0.05)
        self.assertEqual(polled["status"], "TIMEOUT")
        self.assertEqual(polled["reason_code"], "HTTP_READ_TIMEOUT")
        obs_rt = polled["data"]["http_observation"]
        self.assertIs(obs_rt["http_request_sent"], True)
        self.assertEqual(obs_rt["local_http_requests"], 1)
        self.assertIsNone(obs_rt["actual_model_requests"])
        self.assertEqual(obs_rt["external_execution_state"], "UNCERTAIN")
        # Budget debit stays consumed; second start forbidden.
        self.assertEqual(polled["budget"]["consumed"], 1)
        replay = adapter_rt.start(t_rt)
        self.assertEqual(replay["reason_code"], "NO_SAFE_REPLAY")
        self.assertTrue(replay["data"]["no_second_launch"])
        # Reconcile records hashed receipt without refunding.
        rec1 = adapter_rt.reconcile(t_rt, actor="operator", note="checked read timeout")
        self.assertEqual(rec1["data"]["disposition"], "HELD_NO_REFUND_NO_REPLAY")
        rec2 = adapter_rt.reconcile(t_rt, actor="operator", note="checked read timeout")
        self.assertEqual(rec2["reason_code"], "IDEMPOTENT_REPLAY")

        # 3. Disconnect after send -> UNCERTAIN / DISCONNECTED, reconcile_required=True.
        self.server.mode = "disconnect_after_send"
        adapter_dc = self._make_adapter()
        t_dc = _http_task("T-HTTP-DC", "R-HTTP-DC")
        adapter_dc.prepare(t_dc)
        adapter_dc.start(t_dc)
        for _ in range(30):
            polled = adapter_dc.poll(t_dc)
            if polled["status"] != "RUNNING":
                break
            time.sleep(0.03)
        self.assertEqual(polled["status"], "UNCERTAIN")
        self.assertEqual(polled["reason_code"], "DISCONNECTED")
        orch_dc = worker_result_to_orchestration_result(polled)
        self.assertIs(orch_dc["reconcile_required"], True)
        self.assertIs(orch_dc["replay_allowed"], False)

    def test_cancel_before_start_and_in_flight(self):
        # Pre-start cancel releases budget and records 0 requests.
        adapter_pre = self._make_adapter()
        t_pre = _http_task("T-HTTP-CPRE", "R-HTTP-CPRE")
        adapter_pre.prepare(t_pre)
        c_pre = adapter_pre.cancel(t_pre)
        self.assertEqual(c_pre["status"], "CANCELLED")
        self.assertEqual(c_pre["budget"]["consumed"], 0)
        self.assertEqual(c_pre["budget"]["released"], 1)
        self.assertEqual(c_pre["data"]["http_observation"]["actual_model_requests"], 0)
        self.assertEqual(self.server.requests_received, 0)

        # In-flight cancel aborts socket promptly and retains debit.
        self.server.mode = "block_for_cancel"
        self.server.request_entered.clear()
        self.server.release_event.clear()
        adapter_inf = self._make_adapter(read_timeout_seconds=10.0)
        t_inf = _http_task("T-HTTP-CINF", "R-HTTP-CINF")
        adapter_inf.prepare(t_inf)
        adapter_inf.start(t_inf)
        self.assertTrue(self.server.request_entered.wait(timeout=2.0))
        t0 = time.monotonic()
        c_inf = adapter_inf.cancel(t_inf)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 2.5)
        self.assertEqual(c_inf["status"], "CANCELLED")
        self.assertEqual(c_inf["budget"]["consumed"], 1)
        self.assertEqual(c_inf["data"]["http_observation"]["external_execution_state"], "UNCERTAIN")
        self.assertIsNone(c_inf["data"]["http_observation"]["actual_model_requests"])

    def test_error_classifications_and_structured_output_validation(self):
        cases = [
            ("redirect_302", "REJECTED", "HTTP_REDIRECT_FORBIDDEN"),
            ("auth_401", "MANUAL_REQUIRED", "CLIENT_AUTH_REQUIRED"),
            ("perm_403", "MANUAL_REQUIRED", "CLIENT_PERMISSION_REQUIRED"),
            ("quota_402", "BLOCKED", "CLIENT_QUOTA_EXHAUSTED"),
            ("rate_limit_429", "REJECTED", "RATE_LIMITED"),
            ("server_500", "FAILED", "CLIENT_ERROR_EVENT"),
            ("invalid_json", "REJECTED", "INVALID_JSON"),
            ("model_mismatch", "REJECTED", "MODEL_MISMATCH"),
            ("tool_call_unexpected", "REJECTED", "UNEXPECTED_TOOL_EVENT"),
            ("bad_schema", "REJECTED", "OUTPUT_SCHEMA_INVALID"),
        ]
        for idx, (mode, exp_status, exp_reason) in enumerate(cases):
            self.server.mode = mode
            before = self.server.requests_received
            adapter = self._make_adapter()
            task = _http_task(f"T-ERR-{idx}", f"R-ERR-{idx}")
            adapter.prepare(task)
            adapter.start(task)
            polled = None
            for _ in range(30):
                polled = adapter.poll(task)
                if polled["status"] != "RUNNING":
                    break
                time.sleep(0.03)
            self.assertEqual(polled["status"], exp_status, (mode, polled))
            self.assertEqual(polled["reason_code"], exp_reason, (mode, polled))
            # Single attempt only — zero retries.
            self.assertEqual(self.server.requests_received - before, 1, mode)
            # Every error envelope validates against agenthub.agent-result/1.
            orch = worker_result_to_orchestration_result(polled)
            validate_result_contract(orch)

    def test_safety_blocks_cost_boundary_non_loopback_and_file_edit_refusal(self):
        # 1. Real mode without verified cost boundary -> BLOCKED / COST_BOUNDARY_UNKNOWN (0 requests).
        adapter_cost = self._make_adapter(
            test_only=False,
            real_mode=True,
            real_preflight_approved=True,
            cost_boundary={"server_side_cap_verified": False, "owner_accepted_unbounded_risk": False},
        )
        doc = adapter_cost.doctor()
        self.assertEqual(doc["status"], "BLOCKED")
        self.assertEqual(doc["reason_code"], "COST_BOUNDARY_UNKNOWN")
        t_cost = _http_task("T-COST", "R-COST")
        prep = adapter_cost.prepare(t_cost)
        self.assertEqual(prep["status"], "BLOCKED")
        self.assertEqual(prep["reason_code"], "COST_BOUNDARY_UNKNOWN")
        self.assertEqual(self.server.requests_received, 0)

        # 2. Non-loopback endpoint rejected.
        adapter_ext = self._make_adapter(endpoint="https://api.example.com")
        self.assertEqual(adapter_ext.doctor()["reason_code"], "NON_LOOPBACK_ENDPOINT_REJECTED")

        # 3. Model-only adapter refuses Agent file editing task.
        adapter_ok = self._make_adapter()
        t_edit = make_task(
            task_id="T-EDIT-REFUSE",
            run_id="R-EDIT-REFUSE",
            prompt="Edit files",
            answer=42,
            client_id=MODEL_ONLY_CLIENT_ID,
        )
        t_edit["real_mode"] = False
        prep_edit = adapter_ok.prepare(t_edit)
        self.assertEqual(prep_edit["status"], "REJECTED")
        self.assertEqual(prep_edit["reason_code"], "PERMISSION_DENIED")
        self.assertEqual(self.server.requests_received, 0)

    def test_pre_cleanup_redacted_failure_evidence_survives_tempdir_deletion(self):
        # HTTP failure evidence saved outside temp dir before cleanup.
        self.server.mode = "server_500"
        durable_dir = self.base / "durable_evidence"
        durable_dir.mkdir()
        http_ev_path = durable_dir / "http_fail_evidence.json"

        with tempfile.TemporaryDirectory(prefix="wb-ephemeral-http-") as ephem:
            adapter = WorkBuddyHttpModelAdapter(
                {
                    "client_id": MODEL_ONLY_CLIENT_ID,
                    "enabled": True,
                    "test_only": True,
                    "preflight_approved": True,
                    "endpoint": self.server.base_url,
                    "model": "synth-fast",
                    "failure_evidence_path": str(http_ev_path),
                },
                None,
                Path(ephem) / "state",
            )
            task = _http_task("T-EV-HTTP", "R-EV-HTTP")
            run_task(adapter, task, install_agent=False, poll_attempts=30, poll_interval=0.03)
            ephem_path = Path(ephem)

        self.assertFalse(ephem_path.exists())
        self.assertTrue(http_ev_path.is_file())
        ev_doc = json.loads(http_ev_path.read_text(encoding="utf-8"))
        self.assertEqual(ev_doc["schema"], FAILURE_EVIDENCE_SCHEMA)
        self.assertTrue(ev_doc["captured_before_cleanup"])
        self.assertEqual(ev_doc["outcome"]["final_status"], "FAILED")
        self.assertEqual(ev_doc["http_evidence"]["http_status"], 500)
        # Raw secrets must never appear.
        raw_ev = http_ev_path.read_text(encoding="utf-8")
        self.assertNotIn(SYNTHETIC_API_KEY, raw_ev)

        # CLI Canary failure evidence saved outside temp dir before cleanup + redaction verified.
        cli_ev_path = durable_dir / "cli_fail_evidence.json"
        fake_fail_cli = (
            'import json, sys\n'
            'print(json.dumps({"type":"system","subtype":"init","session_id":"s1","model":"hy4flash","tools":[]}), flush=True)\n'
            'sys.stderr.write("fatal: Bearer secret_token_1234567890 user@example.com C:\\\\Users\\\\Alice\\\\secret.txt\\n")\n'
            'sys.exit(2)\n'
        )
        with tempfile.TemporaryDirectory(prefix="wb-ephemeral-cli-") as ephem_cli:
            ephem_cli_path = Path(ephem_cli)
            script = ephem_cli_path / "fail_cli.py"
            script.write_text(fake_fail_cli, encoding="utf-8")
            bridge = FixtureBroker(root=ephem_cli_path / "bridge", state_root=ephem_cli_path / "bstate")
            rec = run_workbuddy_cn_canary(
                canary_kind=CANARY_A_KIND,
                model="hy4flash",
                broker=bridge,
                state_root=ephem_cli_path / "astate",
                adapter_config={
                    "executable": sys.executable,
                    "executable_sha256": sha256_file(sys.executable),
                    "argv_prefix": [str(script)],
                },
                dry_run=False,
                test_only=True,
                failure_evidence_path=cli_ev_path,
            )
            self.assertFalse(rec["passed"])

        self.assertFalse(ephem_cli_path.exists())
        self.assertTrue(cli_ev_path.is_file())
        cli_ev = json.loads(cli_ev_path.read_text(encoding="utf-8"))
        self.assertEqual(cli_ev["process_evidence"]["observation"]["exit_code"], 2)
        self.assertEqual(cli_ev["process_evidence"]["stdout_stream"]["event_sequence"], ["system:init"])
        excerpt = cli_ev["process_evidence"]["stderr"]["redacted_excerpt"]
        self.assertNotIn("secret_token_1234567890", excerpt)
        self.assertNotIn("user@example.com", excerpt)
        self.assertNotIn("Alice", excerpt)
        self.assertIn("[REDACTED]", excerpt)
        self.assertIn("[REDACTED_EMAIL]", excerpt)
        self.assertIn("<USER_HOME>", excerpt)

    def test_orchestration_router_and_next_real_acceptance_plan_blocked_on_unknown_cost(self):
        # 1. OrchestrationRouter (LIGHTWEIGHT_INVOKE & FULL_GOVERNANCE) blocks disabled workbuddy-cn-http.
        reg = build_workbuddy_dual_channel_registration(
            http_model="hy4flash",
            cli_model="hy4flash",
            clients_doc=load_clients(),
        )
        plane = SharedControlPlane(
            agent_registry=ExtRegistryAdapter(reg["registry"]),
            model_catalog=ModelRouterCatalogAdapter(reg["catalog"]),
        )
        router = OrchestrationRouter(plane)
        task_contract = {
            "schema": TASK_CONTRACT_SCHEMA,
            "version": CONTRACT_VERSION,
            "layer": "FULL_GOVERNANCE",
            "operation": "start",
            "identity": {
                "task_id": "T-ORCH-WB-1",
                "plan_id": "PL-WB-1",
                "step_id": "ST-1",
                "run_id": "R-WB-1",
                "attempt_id": "ATT-WB-1",
                "client_id": MODEL_ONLY_CLIENT_ID,
            },
            "caller": {"role": "LEADER", "caller_id": "leader-1"},
            "authority": {
                "permission_state": "VERIFIED",
                "identity_state": "VERIFIED",
                "quota_state": "VERIFIED",
                "execution_tier": "TEST_ONLY",
                "approval_epoch": "ep-1",
            },
            "target": {
                "client_id": MODEL_ONLY_CLIENT_ID,
                "service_id": "workbuddy-cn-http/hy4flash",
                "model_id": "hy4flash",
                "selection_mode": "EXPLICIT",
                "explicit_human_selection": True,
            },
            "payload": {
                "prompt": "Analyze JSON",
                "inputs": [],
                "expected_artifacts": [],
            },
        }
        decision = router.evaluate(task_contract)
        self.assertEqual(decision["status"], "MANUAL_REQUIRED")
        validate_result_contract(decision)

        # 2. CLI Canary preflight with enforce_cost_boundary=True blocks with COST_BOUNDARY_UNKNOWN.
        with tempfile.TemporaryDirectory(prefix="wb-cb-check-") as td:
            prov = provision_canary_sandbox(
                data_root=Path(td) / "data",
                work_dir=Path(td) / "work",
                model="hy4flash",
                canary_kind=CANARY_A_KIND,
            )
            pf = check_canary_preflight(
                canary_kind=CANARY_A_KIND,
                model="hy4flash",
                project_root=Path(td) / "work",
                data_root=Path(td) / "data",
                quota_policy_path=prov["quota_policy_path"],
                personal_local_policy_path=prov["personal_local_policy_path"],
                owner_approved=True,
                approval_ref="R17-A10-R5-CHECK",
                enforce_cost_boundary=True,
            )
            self.assertFalse(pf["ready_to_launch"])
            self.assertIn("COST_BOUNDARY_UNKNOWN", pf["blockers"])

        # 3. Next real acceptance plan reports BLOCKED / COST_BOUNDARY_UNKNOWN by default.
        plan = build_next_real_acceptance_plan()
        self.assertEqual(plan["status"], "BLOCKED")
        self.assertEqual(plan["reason_code"], "COST_BOUNDARY_UNKNOWN")
        self.assertIs(plan["real_generation_executed"], False)
        self.assertIs(plan["auto_retry_allowed"], False)
        self.assertIs(plan["default_enabled"], False)
        self.assertIn("COST_BOUNDARY_UNKNOWN", plan["routes"]["model_only_http"]["blockers"])
        self.assertIn("COST_BOUNDARY_UNKNOWN", plan["routes"]["agent_runtime_cli"]["blockers"])

    def test_sanitize_text_strips_query_secrets_and_cookies(self):
        dirty = "GET /v1?api_key=abc12345&token=xyz999 Cookie: sid=secret123"
        clean = sanitize_text_for_evidence(dirty)
        self.assertNotIn("abc12345", clean)
        self.assertNotIn("xyz999", clean)
        self.assertNotIn("secret123", clean)


if __name__ == "__main__":
    unittest.main()
