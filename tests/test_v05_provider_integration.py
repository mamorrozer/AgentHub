"""TEST_ONLY / SYNTHETIC provider integration tests for Gemini/Antigravity and Codex.

All executions use local stub scripts or synthetic broker doubles; no live
vendor requests are sent and no user credential files are read.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agenthub_workers.broker_port import BrokerError, HostLaunchBrokerPort, build_launch_request
from agenthub_workers.storage import sha256_file
from l01 import bridge, history, host_broker, provider_discovery, registry, runtime_probe
from personal import quota
from personal.workers.broker import PersonalLocalHostBroker

_STUB_WORKER_PY = r'''
import json, os, sys, time
from pathlib import Path

provider = os.environ.get("AH_TEST_PROVIDER", "antigravity")
mode = os.environ.get("AH_TEST_MODE", "ok")
report_model = os.environ.get("AH_TEST_REPORT_MODEL", "")
cwd = Path.cwd()

if mode == "sleep":
    time.sleep(5)
    sys.exit(0)

if mode == "quota":
    sys.stderr.write("429 RESOURCE_EXHAUSTED: quota exceeded\n")
    sys.exit(1)

if mode == "unauth":
    sys.stderr.write("401 authentication required\n")
    sys.exit(1)

if mode == "fail":
    sys.stderr.write("synthetic fatal failure\n")
    sys.exit(2)

if provider == "antigravity":
    if mode != "missing_artifact":
        out = cwd / "outputs" / "out.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("antigravity-synthetic-output\n", encoding="utf-8")
    init_ev = {"event": "init", "conversation_id": "conv-agy-001", "init": {"cwd": str(cwd)}}
    if report_model:
        init_ev["init"]["model"] = report_model
    res_ev = {
        "event": "result",
        "result": {
            "conversation_id": "conv-agy-001",
            "status": "SUCCESS",
            "response": "done",
            "num_turns": 1,
            "usage": {"input_tokens": 120, "cached_input_tokens": 40, "output_tokens": 30},
        },
    }
    if report_model:
        res_ev["result"]["model"] = report_model
    print(json.dumps(init_ev), flush=True)
    print(json.dumps(res_ev), flush=True)
    sys.exit(0)

if provider == "codex":
    if mode != "missing_artifact":
        out = cwd / "out.txt"
        out.write_text("codex-synthetic-output\n", encoding="utf-8")
    ev1 = {"type": "thread.started", "thread_id": "thr-codex-001"}
    if report_model:
        ev1["model"] = report_model
    ev2 = {"type": "item.completed", "item": {"type": "agent_message", "text": "codex done"}}
    ev3 = {
        "type": "turn.completed",
        "usage": {
            "input_tokens": 200,
            "cached_input_tokens": 50,
            "output_tokens": 45,
            "reasoning_output_tokens": 15,
        },
    }
    print(json.dumps(ev1), flush=True)
    print(json.dumps(ev2), flush=True)
    print(json.dumps(ev3), flush=True)
    sys.exit(0)
'''


class _SyntheticProductionBroker(PersonalLocalHostBroker):
    """TEST_ONLY synthetic contract double for a Production Host Broker."""

    is_host_broker = True
    test_only = False
    supports_real_mode = True

    def __init__(self, state_root: Path):
        super().__init__(state_root)
        self._hmac_secret = b"synthetic-test-only-host-key"
        self._fp = hashlib.sha256(b"synthetic-cng-pub").hexdigest()

    def _sign_doctor(self, doc: dict) -> dict:
        digest = host_broker.canonical_doctor_digest(doc)
        sig = hmac.new(self._hmac_secret, digest.encode("utf-8"), hashlib.sha256).hexdigest()
        signed = dict(doc)
        signed["ready_attestation"] = {
            "schema": host_broker.PRODUCTION_READY_PROOF_SCHEMA,
            "host_key_fingerprint": self._fp,
            "doctor_digest": digest,
            "signature_hex": sig,
        }
        return signed

    def doctor(self):
        doc = {
            "schema": host_broker.PRODUCTION_DOCTOR_SCHEMA,
            "status": "READY",
            "reason_code": "OK",
            "test_only": False,
            "protocol_test_only": False,
            "supports_real_mode": True,
            "execution_mode": "PRODUCTION_ISOLATED",
            "host_fact_verification": "VERIFIED",
            "isolation_claim": "VERIFIED_OS_ISOLATION",
            "key_provider_kind": "windows-cng-p256",
            "blockers": [],
            "observations": {
                "host": {"sid": "S-1-5-21-100-200-300-1001"},
                "isolation": {
                    "executor_sid": "S-1-5-21-100-200-300-1002",
                    "file_canary_verified": True,
                    "network_canary_verified": True,
                },
                "service": {"matches_current_process": True},
                "host_key": {"non_exportable": True, "fingerprint": self._fp},
                "journal": {"valid": True},
            },
        }
        return self._sign_doctor(doc)

    def verify_ready_proof(self, doc: dict) -> bool:
        att = doc.get("ready_attestation") or {}
        expected_digest = host_broker.canonical_doctor_digest(doc)
        expected_sig = hmac.new(
            self._hmac_secret, expected_digest.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(str(att.get("signature_hex") or ""), expected_sig)

    def start(self, prepared):
        res = super().start(prepared)
        if res.get("started"):
            res["host_fact_verified"] = True
        return res

    def verify_launch_fact(self, response):
        return bool(response.get("host_fact_verified"))


class ProviderIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.project = self.root / "proj"
        self.project.mkdir(parents=True)
        self.stub_py = self.root / "stub_worker.py"
        self.stub_py.write_text(_STUB_WORKER_PY, encoding="utf-8")
        self.py_exe = str(Path(sys.executable).resolve())
        self.py_sha = sha256_file(self.py_exe)

    def tearDown(self):
        proj_key = str(self.project.resolve())
        gw_entry = quota._GATEWAYS.pop(proj_key, None)
        if gw_entry and getattr(gw_entry.get("gateway"), "state", None) is not None:
            try:
                gw_entry["gateway"].state.close()
            except Exception:
                pass
        for key, value in list(quota._RESERVATION_STATE.items()):
            if gw_entry and value is getattr(gw_entry.get("gateway"), "state", None):
                quota._RESERVATION_STATE.pop(key, None)
        self._tmp.cleanup()

    def _write_worker_profile(self, key: str, body: dict) -> Path:
        data = dict(body)
        allow = list(data.get("env_allowlist") or [])
        for name in ("AH_TEST_PROVIDER", "AH_TEST_MODE", "AH_TEST_REPORT_MODEL"):
            if name not in allow:
                allow.append(name)
        data["env_allowlist"] = allow
        path = self.project / ".agenthub_personal" / "workers" / f"{key}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return path

    def _allow_project_and_budget(self, client: str, *, limit: int = 5):
        state_dir = self.project / ".agenthub_personal" / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        overrides_path = state_dir / "budget_overrides.json"
        existing = {}
        if overrides_path.is_file():
            existing = json.loads(overrides_path.read_text(encoding="utf-8"))
        budgets = dict(existing.get("budgets") or {})
        budgets[client] = {"execute": limit}
        overrides_path.write_text(json.dumps({"budgets": budgets}), encoding="utf-8")
        gw_entry = quota._GATEWAYS.pop(str(self.project.resolve()), None)
        if gw_entry and getattr(gw_entry.get("gateway"), "state", None) is not None:
            try:
                gw_entry["gateway"].state.close()
            except Exception:
                pass
        policy_path = self.project / ".agenthub_personal" / "worker_policy.json"
        policy_doc = {
            "projects": {
                self.project.name: {
                    "enabled": True,
                    "antigravity": {
                        "enabled": True,
                        "auth_status": "logged_in",
                        "subscription_status": "available",
                        "models": ["gemini-4-neon-high", "gemini-4-neon-medium", "gemini-4-hydrogen-medium"],
                    },
                    "codex": {
                        "enabled": True,
                        "auth_status": "logged_in",
                        "subscription_status": "available",
                        "models": ["gpt-6.1-sol"],
                        "reasoning_efforts": ["low", "medium", "high"],
                    },
                }
            }
        }
        policy_path.write_text(json.dumps(policy_doc, indent=2), encoding="utf-8")

    def _auth_ok_patch(self):
        from personal import authorization

        base_policy = authorization.load_global_policy()
        test_policy = dict(base_policy)
        test_policy["global_forbid_clients"] = []
        return patch("personal.authorization.load_global_policy", return_value=test_policy)

    def _task(self, *, client_id: str, model: str, attempt: str = "a1", effort: str | None = None):
        req = {
            "task_id": "T-INT-01",
            "leader_task_id": "T-INT-01",
            "plan_id": "P-INT-01",
            "step_id": f"S-{attempt}",
            "run_id": f"RUN-{attempt}",
            "attempt_id": f"ATT-{attempt}",
            "project": str(self.project),
            "client_id": client_id,
            "model": model,
            "role": "execute",
            "origin": "controller",
            "prompt": "Produce out.txt",
            "expected_artifacts": ["out.txt"],
        }
        if effort:
            req["reasoning_effort"] = effort
        return req

    def _check_plan_io(self, provider, client, model):
        from agenthub_workers import provider_verification as checks
        source = self.project / checks.SOURCE
        source.parent.mkdir()
        source.write_bytes(checks.SAMPLE.encode())
        self._allow_project_and_budget(client, limit=1)
        if provider == "codex":
            self._allow_project_and_budget("codex", limit=1)
        # This fixture fails unless the approved input actually reached cwd.
        stub = _STUB_WORKER_PY.replace("cwd = Path.cwd()", """cwd = Path.cwd()
assert (cwd / "inputs/sample_math.py").read_bytes() == %r
(cwd / 'outputs').mkdir(exist_ok=True)
(cwd / 'outputs/verify_note.txt').write_bytes(b'OK')
""" % source.read_bytes())
        self.stub_py.write_text(stub, encoding="utf8")
        self._write_worker_profile(provider, {
            "enabled": True, "test_only": True, "preflight_approved": True,
            "executable": self.py_exe, "executable_sha256": self.py_sha,
            "argv_prefix": [str(self.stub_py)], "model": model,
            "auth_mode": "chatgpt_oauth", "subscription_status": "available",
            "login_verified": True, "timeout_seconds": 15,
        })
        task = self._task(client_id=client, model=model, attempt="plan", effort="low")
        task.update(origin="cli", entrypoint="cli", prompt=checks.PROMPT,
                    inputs=[{"path": checks.SOURCE, "sha256": checks.SOURCE_HASH}],
                    expected_artifacts=[checks.OUTPUT])
        with patch.dict(os.environ, {"AH_TEST_PROVIDER": provider, "AH_TEST_MODE": "ok",
                                     "AH_TEST_REPORT_MODEL": model}):
            result = bridge.execute_step(task, auto_cleanup=True)
        self.assertEqual(result["status"], "RESULT_READY", result)
        self.assertEqual((self.project / checks.OUTPUT).read_bytes(), b"OK")
        self.assertTrue(result["test_only"])
        self.assertEqual(result["quota_settlement"]["action"], "consume")
        self.assertTrue(history.verify_export(self.project, task["task_id"])["ok"])
        self.assertEqual(checks.verify_result(self.project, task, result), "LAUNCH_EVIDENCE_UNVERIFIED")

    def test_codex_plan_io_offline(self):
        self._check_plan_io("codex", "codex-deep", "gpt-6.1-sol")

    def test_antigravity_plan_io_offline(self):
        self._check_plan_io("antigravity", "antigravity-cli", "gemini-4-hydrogen-medium")

    # 1. Antigravity / Gemini CLI lifecycle via l01/bridge.py
    def test_antigravity_full_lifecycle_and_reported_model(self):
        self._allow_project_and_budget("antigravity-cli", limit=3)
        self._write_worker_profile("antigravity", {
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "executable": self.py_exe,
            "executable_sha256": self.py_sha,
            "argv_prefix": [str(self.stub_py)],
            "model": "gemini-4-neon-high",
            "allow_file_tools": True,
            "timeout_seconds": 15,
        })
        task = self._task(client_id="antigravity-cli", model="gemini-4-neon-high", attempt="agy1")
        with self._auth_ok_patch(), patch.dict(os.environ, {
            "AH_TEST_PROVIDER": "antigravity",
            "AH_TEST_MODE": "ok",
            "AH_TEST_REPORT_MODEL": "gemini-4-neon-high",
        }):
            doc = bridge.doctor(self.project, "antigravity-cli")
            self.assertEqual(doc["status"], "SUPPORTED_TEST_ONLY")
            res = bridge.execute_step(task, auto_cleanup=True)

        self.assertEqual(res["status"], "RESULT_READY", res)
        self.assertEqual(res["requested_model"], "gemini-4-neon-high")
        self.assertEqual(res["reported_model"], "gemini-4-neon-high")
        self.assertEqual(res["model_source"], "reported")
        self.assertTrue(res["model_match"])
        self.assertEqual(res["session_id"], "conv-agy-001")
        self.assertEqual(res["usage"]["input_tokens"], 120)
        self.assertEqual(res["usage"]["cached_input_tokens"], 40)
        self.assertEqual(res["usage"]["uncached_input_tokens"], 80)
        self.assertTrue((self.project / "out.txt").is_file())
        self.assertEqual(res["cleanup"]["status"], "CLEANED")
        verified = history.verify_export(self.project, "T-INT-01")
        self.assertTrue(verified["ok"], verified)

    def test_antigravity_unreported_model_remains_unknown(self):
        self._allow_project_and_budget("antigravity-cli", limit=3)
        self._write_worker_profile("antigravity", {
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "executable": self.py_exe,
            "executable_sha256": self.py_sha,
            "argv_prefix": [str(self.stub_py)],
            "model": "gemini-4-hydrogen-medium",
            "allow_file_tools": True,
        })
        task = self._task(client_id="antigravity", model="gemini-4-hydrogen-medium", attempt="agy2")
        with self._auth_ok_patch(), patch.dict(os.environ, {
            "AH_TEST_PROVIDER": "antigravity",
            "AH_TEST_MODE": "ok",
            "AH_TEST_REPORT_MODEL": "",
        }):
            res = bridge.execute_step(task)
        self.assertEqual(res["status"], "RESULT_READY")
        self.assertEqual(res["requested_model"], "gemini-4-hydrogen-medium")
        self.assertEqual(res["reported_model"], "UNKNOWN")
        self.assertEqual(res["model_source"], "unreported")
        self.assertIsNone(res["model_match"])

    def test_antigravity_timeout_quota_and_missing_artifact(self):
        self._allow_project_and_budget("antigravity-cli", limit=5)
        self._write_worker_profile("antigravity", {
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "executable": self.py_exe,
            "executable_sha256": self.py_sha,
            "argv_prefix": [str(self.stub_py)],
            "model": "gemini-4-neon-medium",
            "allow_file_tools": True,
            "timeout_seconds": 1,
        })
        with self._auth_ok_patch(), patch.dict(os.environ, {"AH_TEST_PROVIDER": "antigravity", "AH_TEST_MODE": "sleep"}):
            t_res = bridge.execute_step(self._task(client_id="antigravity", model="gemini-4-neon-medium", attempt="agy_to"))
        self.assertEqual(t_res["status"], "TIMEOUT")
        self.assertEqual(t_res["reason_code"], "TIMEOUT")

        with self._auth_ok_patch(), patch.dict(os.environ, {"AH_TEST_PROVIDER": "antigravity", "AH_TEST_MODE": "quota"}):
            q_res = bridge.execute_step(self._task(client_id="antigravity", model="gemini-4-neon-medium", attempt="agy_q"))
        self.assertEqual(q_res["status"], "BLOCKED")
        self.assertEqual(q_res["reason_code"], "QUOTA_EXHAUSTED")

        with self._auth_ok_patch(), patch.dict(os.environ, {"AH_TEST_PROVIDER": "antigravity", "AH_TEST_MODE": "missing_artifact"}):
            m_res = bridge.execute_step(self._task(client_id="antigravity", model="gemini-4-neon-medium", attempt="agy_m"))
        self.assertEqual(m_res["status"], "REJECTED")
        self.assertFalse((self.project / "out.txt").exists())

    # 2. Codex CLI Worker lifecycle via l01/bridge.py
    def test_codex_full_lifecycle_usage_and_session(self):
        self._allow_project_and_budget("codex-deep", limit=3)
        self._allow_project_and_budget("codex", limit=3)
        self._write_worker_profile("codex", {
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "executable": self.py_exe,
            "executable_sha256": self.py_sha,
            "argv_prefix": [str(self.stub_py)],
            "model": "gpt-6.1-sol",
            "reasoning_effort": "low",
            "auth_mode": "chatgpt_oauth",
            "subscription_status": "available",
            "login_verified": True,
            "timeout_seconds": 15,
        })
        task = self._task(client_id="codex", model="gpt-6.1-sol", attempt="cdx1", effort="low")
        with self._auth_ok_patch(), patch.dict(os.environ, {
            "AH_TEST_PROVIDER": "codex",
            "AH_TEST_MODE": "ok",
            "AH_TEST_REPORT_MODEL": "gpt-6.1-sol",
        }):
            doc = bridge.doctor(self.project, "codex")
            self.assertEqual(doc["status"], "SUPPORTED_TEST_ONLY")
            res = bridge.execute_step(task, auto_cleanup=True)

        self.assertEqual(res["status"], "RESULT_READY", res)
        self.assertEqual(res["requested_model"], "gpt-6.1-sol")
        self.assertEqual(res["reported_model"], "gpt-6.1-sol")
        self.assertEqual(res["session_id"], "thr-codex-001")
        self.assertEqual(res["usage"]["input_tokens"], 200)
        self.assertEqual(res["usage"]["cached_input_tokens"], 50)
        self.assertEqual(res["usage"]["uncached_input_tokens"], 150)
        self.assertEqual(res["usage"]["reasoning_output_tokens"], 15)
        self.assertTrue((self.project / "out.txt").is_file())
        self.assertEqual(res["cleanup"]["status"], "CLEANED")

        verified = history.verify_export(self.project, "T-INT-01")
        self.assertTrue(verified["ok"], verified)

    def test_codex_pin_mismatch_timeout_and_cancel(self):
        self._allow_project_and_budget("codex-deep", limit=5)
        self._allow_project_and_budget("codex", limit=5)
        self._write_worker_profile("codex", {
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "executable": self.py_exe,
            "executable_sha256": "0" * 64,
            "argv_prefix": [str(self.stub_py)],
            "model": "gpt-6.1-sol",
            "reasoning_effort": "low",
            "auth_mode": "chatgpt_oauth",
            "subscription_status": "available",
            "login_verified": True,
        })
        with self._auth_ok_patch():
            pin_res = bridge.execute_step(self._task(client_id="codex", model="gpt-6.1-sol", attempt="cdx_pin", effort="low"))
        self.assertEqual(pin_res["status"], "BLOCKED")
        self.assertEqual(pin_res["reason_code"], "BINARY_PIN_MISMATCH")

        # Valid pin + step-by-step prepare -> start -> cancel
        self._write_worker_profile("codex", {
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "executable": self.py_exe,
            "executable_sha256": self.py_sha,
            "argv_prefix": [str(self.stub_py)],
            "model": "gpt-6.1-sol",
            "reasoning_effort": "low",
            "auth_mode": "chatgpt_oauth",
            "subscription_status": "available",
            "login_verified": True,
            "timeout_seconds": 30,
        })
        task = self._task(client_id="codex", model="gpt-6.1-sol", attempt="cdx_can", effort="low")
        shared_broker = PersonalLocalHostBroker(
            self.project / ".agenthub_personal" / "state" / "broker"
        )
        with patch.dict(os.environ, {"AH_TEST_PROVIDER": "codex", "AH_TEST_MODE": "sleep"}):
            prep = bridge.prepare_step(task, broker=shared_broker)
            self.assertEqual(prep["status"], "PREPARED", prep)
            started = bridge.start_step(task, broker=shared_broker)
            self.assertEqual(started["status"], "RUNNING", started)
            cancelled = bridge.cancel_step(task, broker=shared_broker)
            self.assertEqual(cancelled["status"], "CANCELLED", cancelled)

        # Child process inherited its own descriptors at launch. The parent
        # must not retain writable log handles until an optional cleanup call.
        self.assertTrue(shared_broker._handles)
        for handle in shared_broker._handles.values():
            self.assertTrue(handle.stdout_fh.closed)
            self.assertTrue(handle.stderr_fh.closed)

    # 3. Discovery, pin verification, and zero-credential probe
    def test_provider_discovery_pin_mismatch_never_spawns(self):
        with patch.object(provider_discovery, "_run_readonly") as run_mock:
            agy = provider_discovery.discover_antigravity_cli(
                executable=self.py_exe,
                expected_sha256="f" * 64,
                require_pin=True,
                run_probes=True,
            )
            cdx = provider_discovery.discover_codex_cli(
                executable=self.py_exe,
                expected_sha256="f" * 64,
                require_pin=True,
                run_probes=True,
            )
            run_mock.assert_not_called()
        self.assertFalse(agy["ok"])
        self.assertEqual(agy["code"], "BINARY_PIN_MISMATCH")
        self.assertEqual(agy["model_requests"], 0)
        self.assertFalse(cdx["ok"])
        self.assertEqual(cdx["code"], "BINARY_PIN_MISMATCH")
        self.assertEqual(cdx["model_requests"], 0)

        probe_res = runtime_probe.probe(
            "antigravity", self.py_exe, approved_by="owner", expected_sha256="f" * 64
        )
        self.assertFalse(probe_res["ok"])
        self.assertEqual(probe_res["code"], "BINARY_PIN_MISMATCH")

    # 4. Budget zero-default and duplicate send refusal
    def test_default_zero_budget_blocks_and_duplicate_send_refused(self):
        self._allow_project_and_budget("antigravity-cli", limit=0)
        self._write_worker_profile("antigravity", {
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "executable": self.py_exe,
            "executable_sha256": self.py_sha,
            "argv_prefix": [str(self.stub_py)],
            "model": "gemini-4-hydrogen-medium",
        })
        task = self._task(client_id="antigravity", model="gemini-4-hydrogen-medium", attempt="zero1")
        with self._auth_ok_patch():
            blocked = bridge.execute_step(task)
        self.assertEqual(blocked["status"], "BLOCKED")
        self.assertIn("BUDGET", str(blocked["reason_code"]))

        self._allow_project_and_budget("antigravity-cli", limit=5)
        with self._auth_ok_patch(), patch.dict(os.environ, {"AH_TEST_PROVIDER": "antigravity", "AH_TEST_MODE": "ok"}):
            first = bridge.execute_step(self._task(client_id="antigravity", model="gemini-4-hydrogen-medium", attempt="dup1"))
            self.assertEqual(first["status"], "RESULT_READY")
            second = bridge.execute_step(self._task(client_id="antigravity", model="gemini-4-hydrogen-medium", attempt="dup1"))
            self.assertEqual(second["status"], "REJECTED")
            self.assertEqual(second["reason_code"], "DUPLICATE_SEND_REFUSED")

    # 5. Production Host Broker READY proof gate
    def test_production_broker_gate_rejects_self_attested_synthetic_ready_contract(self):
        self._allow_project_and_budget("antigravity-cli", limit=5)
        self._allow_project_and_budget("codex-deep", limit=5)
        self._allow_project_and_budget("codex", limit=5)
        self._write_worker_profile("antigravity", {
            "enabled": True,
            "test_only": False,
            "execution_tier": "REAL_LOW_PRIVILEGE",
            "real_preflight_approved": True,
            "executable": self.py_exe,
            "executable_sha256": self.py_sha,
            "argv_prefix": [str(self.stub_py)],
            "model": "gemini-4-neon-high",
            "allow_file_tools": True,
        })
        task_agy = self._task(client_id="antigravity", model="gemini-4-neon-high", attempt="prod_block")
        task_agy["execution_tier"] = "REAL_LOW_PRIVILEGE"
        # No broker -> BLOCKED
        res_none = bridge.execute_step(task_agy)
        self.assertEqual(res_none["status"], "BLOCKED")
        self.assertEqual(res_none["reason_code"], "PRODUCTION_HOST_BROKER_ABSENT")

        # PersonalLocalHostBroker (test_only=True) -> REFUSED
        local_broker = PersonalLocalHostBroker(self.root / "local_broker")
        res_local = bridge.execute_step(task_agy, broker=local_broker)
        self.assertEqual(res_local["status"], "BLOCKED")
        self.assertEqual(res_local["reason_code"], "TEST_ONLY_BROKER_REFUSED")

        # Mock non-test broker without valid READY proof -> HostLaunchBrokerPort refuses before prepare
        mock_broker = Mock(is_host_broker=True, test_only=False, supports_real_mode=True)
        mock_broker.doctor.return_value = {"schema": host_broker.PRODUCTION_DOCTOR_SCHEMA, "status": "BLOCKED"}
        production_request = build_launch_request(
            task_agy, adapter_id="antigravity-cli-adapter", argv=[self.py_exe],
            cwd=str(self.project), env={}, timeout_seconds=10,
            prompt_sha256="0" * 64, input_manifest_sha256="1" * 64,
            budget={"unit": "launches", "max_launches": 1}, real_mode=True,
        )
        with self.assertRaises(BrokerError) as caught:
            HostLaunchBrokerPort(mock_broker).prepare(production_request)
        self.assertEqual(caught.exception.code, "EXTERNAL_HOST_TRUST_REQUIRED")
        mock_broker.prepare.assert_not_called()

        # Tampered attestation -> READY_PROOF_VERIFICATION_FAILED
        synth_broker = _SyntheticProductionBroker(
            self.project / ".agenthub_personal" / "state" / "prod_broker"
        )
        tampered = synth_broker.doctor()
        tampered["observations"]["isolation"]["file_canary_verified"] = False
        self.assertFalse(host_broker.verify_production_broker_ready(
            Mock(is_host_broker=True, test_only=False, supports_real_mode=True, doctor=lambda: tampered)
        )["ready"])

        # A self-attesting synthetic broker cannot satisfy caller-pinned trust.
        with self._auth_ok_patch(), patch.object(runtime_probe, "valid", return_value=True), patch.dict(
            os.environ, {"AH_TEST_PROVIDER": "antigravity", "AH_TEST_MODE": "ok", "AH_TEST_REPORT_MODEL": "gemini-4-neon-high"}
        ):
            prod_agy = bridge.execute_step(
                dict(task_agy, attempt_id="prod_agy"),
                broker=synth_broker,
            )
        self.assertEqual(prod_agy["status"], "BLOCKED", prod_agy)
        self.assertEqual(prod_agy["reason_code"], "EXTERNAL_HOST_TRUST_REQUIRED")

        self._write_worker_profile("codex", {
            "enabled": True,
            "test_only": False,
            "execution_tier": "REAL_LOW_PRIVILEGE",
            "real_preflight_approved": True,
            "executable": self.py_exe,
            "executable_sha256": self.py_sha,
            "argv_prefix": [str(self.stub_py)],
            "model": "gpt-6.1-sol",
            "reasoning_effort": "low",
            "auth_mode": "chatgpt_oauth",
            "subscription_status": "available",
            "login_verified": True,
        })
        task_cdx = self._task(client_id="codex", model="gpt-6.1-sol", attempt="prod_cdx", effort="low")
        task_cdx["execution_tier"] = "REAL_LOW_PRIVILEGE"
        with self._auth_ok_patch(), patch.object(runtime_probe, "valid", return_value=True), patch.dict(
            os.environ, {"AH_TEST_PROVIDER": "codex", "AH_TEST_MODE": "ok", "AH_TEST_REPORT_MODEL": "gpt-6.1-sol"}
        ):
            prod_cdx = bridge.execute_step(
                task_cdx,
                broker=synth_broker,
            )
        self.assertEqual(prod_cdx["status"], "BLOCKED", prod_cdx)
        self.assertEqual(prod_cdx["reason_code"], "EXTERNAL_HOST_TRUST_REQUIRED")

    # 6. History and export tamper detection
    def test_history_export_tamper_fails_closed(self):
        self._allow_project_and_budget("antigravity-cli", limit=3)
        self._write_worker_profile("antigravity", {
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "executable": self.py_exe,
            "executable_sha256": self.py_sha,
            "argv_prefix": [str(self.stub_py)],
            "model": "gemini-4-hydrogen-medium",
            "allow_file_tools": True,
        })
        with self._auth_ok_patch(), patch.dict(os.environ, {"AH_TEST_PROVIDER": "antigravity", "AH_TEST_MODE": "ok"}):
            res = bridge.execute_step(self._task(client_id="antigravity", model="gemini-4-hydrogen-medium", attempt="hist1"))
        self.assertEqual(res["status"], "RESULT_READY")
        self.assertTrue(history.verify_export(self.project, "T-INT-01")["ok"])

        # Tamper artifact on disk -> verify_export must fail closed
        (self.project / "out.txt").write_text("tampered\n", encoding="utf-8")
        bad = history.verify_export(self.project, "T-INT-01")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["code"], "EXPORT_ARTIFACT_HASH_MISMATCH")


if __name__ == "__main__":
    unittest.main()
