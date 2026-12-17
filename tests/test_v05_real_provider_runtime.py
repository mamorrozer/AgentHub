"""Offline integration tests for AgentHub v0.5 real-provider runtime.

Exercises real Win32 DPAPI KeyProvider, real Windows Job Object / POSIX process
group backend, real Ed25519 Host Broker grants & launch/outcome facts, and real
SQLite quota reservations against real OS subprocesses speaking the actual
``agy.exe --output-format stream-json`` and ``codex exec --json`` protocols.
No live vendor API is contacted.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT), str(ROOT / "src"), str(ROOT / "adapters" / "client_integration" / "src"),
           str(ROOT / "adapters" / "client_integration" / "vendor" / "task27_src"),
           str(ROOT / "antigravity" / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agenthub_workers.broker_port import (  # noqa: E402
    BrokerError, HostLaunchBrokerPort, build_launch_request,
)
from agenthub_workers.host_trust import (  # noqa: E402
    BACKEND_ACKS,
    provision_local_owner_trust,
    verify_host_trust,
)
from agenthub_workers.key_provider import (  # noqa: E402
    ExternalProductionKeyProvider,
    KeyProviderError,
    default_local_key_provider,
)
from agenthub_workers.storage import atomic_write_json, sha256_file  # noqa: E402
from client_integration.broker_bridge import (  # noqa: E402
    OutOfProcessHostBrokerBridge,
    Task27HostBrokerBridge,
)
from launch_broker.isolation import (  # noqa: E402
    IsolationEvidence,
    IsolationPolicy,
    MODE_REAL_LOW_PRIVILEGE,
    PRODUCTION_PROVIDER_ABSENT,
)


FAKE_CLI_SOURCE = r'''
import json
import os
import subprocess
import sys
import time
from pathlib import Path

mode = os.environ.get("FAKE_CLI_MODE", "success")
pid_marker = os.environ.get("FAKE_CHILD_PID_FILE")
mode_file = Path(__file__).with_name("fake_mode.json")
if mode_file.is_file():
    try:
        _cfg = json.loads(mode_file.read_text(encoding="utf-8"))
        mode = _cfg.get("mode") or mode
        pid_marker = _cfg.get("pid_file") or pid_marker
    except Exception:
        pass
is_codex = "exec" in sys.argv[1:4]
is_agy = not is_codex

if mode == "sleep_with_child":
    # Spawn a grandchild process so process-tree termination is exercised for real.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    if pid_marker:
        Path(pid_marker).write_text(str(child.pid), encoding="utf-8")
    time.sleep(60)
    sys.exit(0)

if mode == "eligibility_error":
    print(json.dumps({"type": "error", "message": "Account eligibility denied: not eligible for this preview"}), flush=True)
    sys.exit(1)

if mode == "quota_exhausted":
    print(json.dumps({"type": "error", "message": "429 resource exhausted: quota limit reached"}), flush=True)
    sys.exit(1)

if mode == "unauthenticated":
    print(json.dumps({"type": "error", "message": "401 unauthenticated: login required"}), flush=True)
    sys.exit(1)

if mode == "rate_limited":
    print(json.dumps({"type": "error", "message": "rate limit exceeded (429)"}), flush=True)
    sys.exit(1)

out_dir = Path.cwd() / "outputs"
out_dir.mkdir(parents=True, exist_ok=True)
(out_dir / "result.txt").write_text("OK\n", encoding="utf-8")

if is_agy:
    model = "gemini-4-hydrogen-medium"
    for idx, tok in enumerate(sys.argv):
        if tok == "--model" and idx + 1 < len(sys.argv):
            model = sys.argv[idx + 1]
    print(json.dumps({"type": "init", "session_id": "agy-sess-001", "model": model}), flush=True)
    print(json.dumps({
        "type": "result",
        "status": "success",
        "session_id": "agy-sess-001",
        "model": model,
        "response": "OK",
        "usage": {"input_tokens": 12, "output_tokens": 4, "total_tokens": 16},
    }), flush=True)
    sys.exit(0)

# Codex exec --json protocol
model = "gpt-6.1-sol"
last_msg_path = None
for idx, tok in enumerate(sys.argv):
    if tok == "-m" and idx + 1 < len(sys.argv):
        model = sys.argv[idx + 1]
    elif tok == "-o" and idx + 1 < len(sys.argv):
        last_msg_path = Path(sys.argv[idx + 1])

if last_msg_path is not None:
    last_msg_path.write_text("OK", encoding="utf-8")
out_dir = (Path.cwd().parent / "outputs") if Path.cwd().name == "work" else (Path.cwd() / "outputs")
out_dir.mkdir(parents=True, exist_ok=True)
(out_dir / "result.txt").write_text("codex-ok\n", encoding="utf-8")

print(json.dumps({"type": "thread.started", "thread_id": "thread-v05-001", "model": model}), flush=True)
print(json.dumps({
    "type": "item.completed",
    "item": {"id": "msg-1", "type": "agent_message", "text": "OK"},
}), flush=True)
print(json.dumps({
    "type": "turn.completed",
    "model": model,
    "usage": {"input_tokens": 20, "cached_input_tokens": 8, "output_tokens": 5, "reasoning_output_tokens": 2},
}), flush=True)
sys.exit(0)
'''


class V05RealProviderRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_root = self.root / "data_root"
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.project = self.root / "project"
        self.project.mkdir(parents=True, exist_ok=True)
        (self.project / "src").mkdir(exist_ok=True)
        (self.project / "src" / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
        atomic_write_json(self.project / ".agenthub_personal" / "worker_policy.json", {
            "schema": "agenthub.external-workers.config/1",
            "default_project": self.project.name,
            "projects": {
                self.project.name: {
                    "project_id": str(self.project.resolve()),
                    "preferred_clients": ["antigravity-cli", "codex", "local"],
                    "antigravity": {
                        "enabled": True,
                        "auth_status": "ready",
                        "subscription_status": "available",
                        "billing_source": "personal_subscription",
                        "runtime": {
                            "installed": True,
                            "executable_exists": True,
                            "headless": True,
                            "verified": True,
                        },
                    },
                    "antigravity-cli": {"enabled": True},
                    "codex": {
                        "enabled": True,
                        "subscription_status": "available",
                        "auth_mode": "api_key",
                        "sandbox": "workspace-write",
                        "timeout_seconds": 30,
                    },
                }
            },
        })

        self.fake_cli = self.root / "fake_cli.py"
        self.fake_cli.write_text(FAKE_CLI_SOURCE, encoding="utf-8")
        self.py_sha = sha256_file(sys.executable).lower()

        self._orig_env = dict(os.environ)
        os.environ["AGENTHUB_DATA_DIR"] = str(self.root / "prod_data_unused")
        os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
        os.environ["AGENTHUB_TEST_DATA_ROOT"] = str(self.data_root)
        # Ensure agenthub_data_root cache does not collide across test cases.
        import agenthub_data_root
        agenthub_data_root._ENTRIES.clear()

    def tearDown(self) -> None:
        try:
            from personal import quota
            key = str(self.project.resolve())
            entry = quota._GATEWAYS.pop(key, None)
            if entry is not None:
                try:
                    entry["gateway"].state.close()
                except Exception:
                    pass
        except Exception:
            pass
        os.environ.clear()
        os.environ.update(self._orig_env)
        import agenthub_data_root
        agenthub_data_root._ENTRIES.clear()
        self._tmp.cleanup()

    def _provision_trust(self, providers=("antigravity-cli", "codex")) -> dict:
        backend = "windows-job" if os.name == "nt" else "posix-process-group"
        return provision_local_owner_trust(
            self.data_root,
            backend=backend,
            allowed_providers=list(providers),
            acknowledgement=BACKEND_ACKS[backend],
        )

    def _grant_quota(self, client: str, bucket: str = "execute", amount: int = 2) -> None:
        from personal import quota
        quota.grant(self.project, client, role=bucket, amount=amount)

    # ------------------------------------------------------------------ 1. KeyProvider & Host Trust
    def test_key_provider_seal_unseal_tamper_and_external_refusal(self):
        kp = default_local_key_provider(self.data_root / "keys" / "test")
        rec = kp.ensure_keypair("host", "AH-HOST-TEST-1")
        self.assertEqual(rec.mode, "LOCAL_SEALED")
        health = kp.health()
        self.assertTrue(health["available"])
        self.assertNotIn("private", json.dumps(rec.to_dict()).lower())
        self.assertNotIn("private", json.dumps(health).lower())

        key1 = kp.load_signing_key("host", "AH-HOST-TEST-1")
        key2 = kp.load_signing_key("host", "AH-HOST-TEST-1")
        self.assertEqual(key1.key_id, key2.key_id)

        # Wrong host_instance_id (entropy mismatch) must fail closed.
        with self.assertRaises(KeyProviderError):
            kp.load_signing_key("host", "AH-HOST-OTHER")

        # Tampering with key_id in sealed file must fail closed.
        sealed_path = Path(rec.path)
        doc = json.loads(sealed_path.read_text(encoding="utf-8"))
        doc["key_id"] = "0" * 64
        sealed_path.write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaises(KeyProviderError):
            kp.load_signing_key("host", "AH-HOST-TEST-1")

        # ExternalProductionKeyProvider stays fail-closed.
        ext = ExternalProductionKeyProvider()
        with self.assertRaises(KeyProviderError) as ctx:
            ext.load_signing_key("host", "AH-HOST-TEST-1")
        self.assertEqual(ctx.exception.code, "PRODUCTION_KEY_PROVIDER_ABSENT")

    def test_host_trust_and_broker_port_gate(self):
        # Missing host trust fails closed.
        missing = verify_host_trust(self.data_root, provider="codex")
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["code"], "HOST_TRUST_NOT_PROVISIONED")

        # Unprovisioned local bridge cannot authorize LOCAL_TRUSTED_OWNER.
        eph_bridge = Task27HostBrokerBridge(
            root=self.root / "eph_b", state_root=self.root / "eph_s",
        )
        eph_request = build_launch_request(
            {"client_id": "codex", "task_id": "t", "plan_id": "p",
             "step_id": "s", "run_id": "r", "attempt_id": "a"},
            adapter_id="codex", argv=[sys.executable], cwd=str(self.project), env={},
            timeout_seconds=10, prompt_sha256="0" * 64,
            input_manifest_sha256="1" * 64,
            budget={"unit": "launches", "max_launches": 1},
            execution_tier="LOCAL_TRUSTED_OWNER",
        )
        with self.assertRaises(BrokerError) as ctx:
            HostLaunchBrokerPort(eph_bridge).prepare(eph_request)
        self.assertEqual(ctx.exception.code, "LOCAL_OWNER_TRUST_NOT_READY")

        # Provisioned LOCAL_TRUSTED_OWNER bridge admits real_mode=True.
        trust = self._provision_trust()
        self.assertTrue(trust["ok"])
        self.assertEqual(trust["trust_profile"], "LOCAL_TRUSTED_OWNER")
        real_bridge = Task27HostBrokerBridge(
            root=self.root / "real_b", state_root=self.root / "real_s",
            trust_context=trust,
        )
        doc = HostLaunchBrokerPort(real_bridge).doctor()
        self.assertEqual(doc["status"], "READY")
        self.assertTrue(doc["supports_real_mode"])
        self.assertEqual(doc["trust_profile"], "LOCAL_TRUSTED_OWNER")

        # Tampered host_trust.json fails closed.
        mpath = Path(trust["manifest_path"])
        mdoc = json.loads(mpath.read_text(encoding="utf-8"))
        mdoc["allowed_providers"].append("evil")
        mpath.write_text(json.dumps(mdoc), encoding="utf-8")
        tampered = verify_host_trust(self.data_root, provider="codex")
        self.assertFalse(tampered["ok"])
        self.assertEqual(tampered["code"], "HOST_TRUST_TAMPERED")

        # REAL_LOW_PRIVILEGE remains strictly blocked by IsolationPolicy.
        policy = IsolationPolicy()
        ev = IsolationEvidence(
            platform="windows", host_sid="S-1-5-1", executor_sid="S-1-5-2",
            principal_source="MEASURED_ACCOUNT_LOOKUP", account_exists=True,
            job_lifecycle_supported=True, job_object_assigned=True,
            job_limit_flags=0, job_active_limit=1,
            cgroup_lifecycle_supported=None, cgroup_attached=None, cgroup_path=None,
            token_restricted_sid_count=1, integrity_level="LOW",
            filesystem_boundary="VERIFIED", filesystem_evidence_sha256="a" * 64,
            network_boundary="VERIFIED", network_evidence_sha256="b" * 64,
            evidence_source="OS_MEASURED", test_only=False,
        )
        dec = policy.evaluate(MODE_REAL_LOW_PRIVILEGE, ev)
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, PRODUCTION_PROVIDER_ABSENT)

    # ------------------------------------------------------------------ 2. Antigravity CLI (Gemini) Lifecycle
    def _run_agy(self, fake_mode: str = "success", *, timeout_seconds: int = 30,
                 pin_override: str | None = None, stop_after: float | None = None,
                 pid_file: Path | None = None, run_tag: str | None = None) -> dict:
        from personal import core
        (self.project / ".agenthub_personal" / "stop.request").unlink(missing_ok=True)
        self._provision_trust()
        self._grant_quota("antigravity", "execute", 1)
        self._grant_quota("antigravity-cli", "execute", 1)

        clients_doc = json.loads((ROOT / "adapters" / "client_integration" / "configs" / "clients.json").read_text(encoding="utf-8"))
        clients_doc["antigravity-cli"]["argv_prefix"] = [str(self.fake_cli)]
        clients_doc["antigravity-cli"]["executable"] = sys.executable
        clients_doc["antigravity-cli"]["executable_sha256"] = self.py_sha
        clients_doc["clients"]["antigravity-cli"].update({
            "enabled": True,
            "real_mode": True,
            "execution_tier": "LOCAL_TRUSTED_OWNER",
            "real_preflight_approved": True,
        })

        ctx = {
            "context_ok": True,
            "mode": "cli",
            "executable": sys.executable,
            "executable_sha256": self.py_sha,
            "sha256_pin": pin_override or self.py_sha,
            "model": "gemini-4-hydrogen-medium",
        }
        tag = run_tag or fake_mode
        request = {
            "project": str(self.project),
            "task_id": f"t-agy-{tag}",
            "leader_task_id": f"t-agy-{tag}",
            "plan_id": "p-agy-1",
            "step_id": f"s-agy-{tag}",
            "run_id": f"run-agy-{tag}",
            "attempt": 1,
            "attempt_id": f"att-agy-{tag}",
            "agent": "antigravity",
            "client_id": "antigravity-cli",
            "execution_tier": "LOCAL_TRUSTED_OWNER",
            "model": "gemini-4-hydrogen-medium",
            "role": "execute",
            "origin": "v05_test",
            "prompt": "Write outputs/result.txt",
            "expected_artifacts": ["outputs/result.txt"],
            "timeout_seconds": timeout_seconds,
            "antigravity": ctx,
        }
        atomic_write_json(self.root / "fake_mode.json", {
            "mode": fake_mode,
            "pid_file": str(pid_file) if pid_file else None,
        })
        os.environ["FAKE_CLI_MODE"] = fake_mode
        if pid_file:
            os.environ["FAKE_CHILD_PID_FILE"] = str(pid_file)

        if stop_after is not None:
            def _trigger_stop():
                time.sleep(stop_after)
                stop_file = self.project / ".agenthub_personal" / "stop.request"
                stop_file.parent.mkdir(parents=True, exist_ok=True)
                stop_file.write_text("cancel", encoding="utf-8")
            threading.Thread(target=_trigger_stop, daemon=True).start()

        orig_read_text = Path.read_text
        clients_json_path = (ROOT / "adapters" / "client_integration" / "configs" / "clients.json").resolve()

        def _patched_read_text(path_self, *args, **kwargs):
            if path_self.resolve() == clients_json_path:
                return json.dumps(clients_doc)
            return orig_read_text(path_self, *args, **kwargs)

        fake_disc = {
            "installed": True,
            "executable": sys.executable,
            "verified": True,
            "auth_status": "ready",
            "subscription_status": "available",
        }
        with patch("personal.authorization._discovery_record", return_value=fake_disc), \
             patch.object(Path, "read_text", _patched_read_text), \
             patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", return_value=f"RUN ANTIGRAVITY-CLI-ADAPTER {request['attempt_id']}"):
            return core._run_antigravity_step(self.project, request)

    def test_timeout_tree_requires_bound_host_outcome(self):
        from personal.core import _agy_timeout_tree
        from unittest.mock import Mock
        broker = Mock(launches={"a": {"broker_fact_sha256": "bound"}})
        status = {"launch": {"launch_id": "a", "fact_sha256": "bound"}}
        broker.host.status.return_value = status
        self.assertIsNone(_agy_timeout_tree(broker))
        for empty in (False, True):
            status["outcome"] = {"tree_empty": empty, "timed_out": True}
            self.assertIs(_agy_timeout_tree(broker), empty)
        status["launch"]["fact_sha256"] = "changed"
        self.assertIsNone(_agy_timeout_tree(broker))

    def test_antigravity_success_cancel_timeout_and_errors(self):
        # Success
        res = self._run_agy("success")
        self.assertEqual(res["status"], "RESULT_READY", res)
        self.assertEqual(res["requested_model"], "gemini-4-hydrogen-medium")
        self.assertEqual(res["reported_model"], "gemini-4-hydrogen-medium")
        self.assertFalse(res["model_mismatch"])
        self.assertEqual(res["trust_profile"], "LOCAL_TRUSTED_OWNER")
        self.assertEqual((res["usage"] or {}).get("total_tokens"), 16)
        self.assertTrue((self.project / "outputs" / "result.txt").is_file())

        from personal import quota
        snap = next(
            b for b in quota.snapshot(self.project)["buckets"]
            if b["client"] == "antigravity" and b["role"] == "execute"
        )
        self.assertEqual(snap["spent"], 1)
        self.assertEqual(snap["reserved"], 0)

        # Error classifications
        for mode_name, expected_code in (
            ("eligibility_error", "ACCOUNT_ELIGIBILITY_DENIED"),
            ("quota_exhausted", "QUOTA_EXHAUSTED"),
            ("unauthenticated", "UNAUTHENTICATED"),
        ):
            quota.circuit_success(self.project, "antigravity")
            err_res = self._run_agy(mode_name)
            self.assertIn(err_res["status"], {"REJECTED", "BLOCKED"}, err_res)
            self.assertEqual(err_res["reason_code"], expected_code, err_res)

        # Cancel with grandchild process tree
        pid_file = self.root / "agy_child.pid"
        cancel_res = self._run_agy("sleep_with_child", timeout_seconds=20,
                                   stop_after=1.0, pid_file=pid_file)
        self.assertEqual(cancel_res["status"], "CANCELLED", cancel_res)
        if pid_file.is_file():
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())
            from personal.workers.codex_bridge import _pid_alive
            self.assertFalse(_pid_alive(child_pid), "grandchild process survived cancel")

        # Timeout
        quota.circuit_success(self.project, "antigravity")
        to_res = self._run_agy("sleep_with_child", timeout_seconds=2, run_tag="timeout")
        self.assertEqual(to_res["status"], "TIMEOUT", to_res)
        self.assertIs(to_res.get("tree_empty"), True, to_res)

    # ------------------------------------------------------------------ 3. Codex CLI Lifecycle
    def _run_codex(self, fake_mode: str = "success", *, auth_mode: str = "api_key",
                   timeout_seconds: int = 30, run_id: str = "run-codex-1",
                   cancel_after: float | None = None, pid_file: Path | None = None) -> dict:
        from personal.workers import codex_bridge
        codex_bridge.invalidate()
        self._provision_trust()
        atomic_write_json(self.project / ".agenthub_personal" / "worker_policy.json", {
            "schema": "agenthub.external-workers.config/1",
            "default_project": self.project.name,
            "projects": {
                self.project.name: {
                    "project_id": str(self.project.resolve()),
                    "preferred_clients": ["codex", "local"],
                    "codex": {
                        "enabled": True,
                        "subscription_status": "available",
                        "auth_mode": auth_mode,
                        "execution_tier": "LOCAL_TRUSTED_OWNER",
                        "real_mode": True,
                        "real_preflight_approved": True,
                        "sandbox": "workspace-write",
                        "timeout_seconds": timeout_seconds,
                    },
                }
            },
        })
        discovery_doc = {
            "schema": "agenthub.external-workers.discovery/1",
            "clients": {
                "codex": {
                    "client": "codex",
                    "installed": True,
                    "executable": sys.executable,
                    "sha256": self.py_sha,
                    "argv_prefix": [str(self.fake_cli)],
                }
            },
        }
        login_doc = {
            "configured": True,
            "returncode": 0,
            "auth_status": "LOGGED_IN",
            "auth_method": auth_mode,
        }
        atomic_write_json(self.root / "fake_mode.json", {
            "mode": fake_mode,
            "pid_file": str(pid_file) if pid_file else None,
        })
        os.environ["FAKE_CLI_MODE"] = fake_mode
        if pid_file:
            os.environ["FAKE_CHILD_PID_FILE"] = str(pid_file)

        if cancel_after is not None:
            def _do_cancel():
                time.sleep(cancel_after)
                codex_bridge.cancel(run_id)
            threading.Thread(target=_do_cancel, daemon=True).start()

        req = {
            "project": str(self.project),
            "task_id": "t-codex-1",
            "leader_task_id": "t-codex-1",
            "plan_id": "p-codex-1",
            "step_id": "s-codex-1",
            "run_id": run_id,
            "attempt": 1,
            "attempt_id": f"att-{run_id}",
            "client_id": "codex",
            "model": "gpt-6.1-sol",
            "reasoning_effort": "low",
            "prompt": "Write result.txt",
            "inputs": ["src/app.py"],
            "expected_artifacts": ["result.txt"],
            "timeout_seconds": timeout_seconds,
        }
        with patch.object(codex_bridge, "_load_discovery", return_value=discovery_doc), \
             patch.object(codex_bridge, "_auth_state_unverified", return_value=login_doc), \
             patch("sys.stdin.isatty", return_value=True), \
             patch("builtins.input", return_value=f"RUN CODEX-EXEC-ADAPTER att-{run_id}"):
            return codex_bridge.run(req)

    def test_codex_success_cancel_timeout_and_quota(self):
        self._grant_quota("codex", "execute", 3)

        # Full codex_bridge.run -> DPAPI Task27HostBrokerBridge
        res = self._run_codex("success", auth_mode="api_key", run_id="run-codex-ok")

        self.assertEqual(res["status"], "RESULT_READY", res)
        self.assertEqual(res["model_id"], "gpt-6.1-sol")
        self.assertEqual(res["trust_profile"], "LOCAL_TRUSTED_OWNER")
        self.assertTrue((self.project / "result.txt").is_file())
        self.assertTrue(res.get("stdout_sha256"))
        self.assertTrue(res.get("stderr_sha256"))
        self.assertEqual((res.get("usage") or {}).get("cached_input_tokens"), 8)

        # Cancel with grandchild process tree
        pid_file = self.root / "codex_child.pid"
        c_res = self._run_codex("sleep_with_child", timeout_seconds=20,
                                run_id="run-codex-cancel", cancel_after=1.0, pid_file=pid_file)
        self.assertEqual(c_res["status"], "CANCELLED", c_res)
        if pid_file.is_file():
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())
            from personal.workers.codex_bridge import _pid_alive
            self.assertFalse(_pid_alive(child_pid), "codex grandchild survived cancel")

        # Timeout
        t_res = self._run_codex("sleep_with_child", timeout_seconds=1, run_id="run-codex-to")
        self.assertEqual(t_res["status"], "TIMEOUT", t_res)
        self.assertTrue(t_res.get("tree_empty"))

        # Error classification (rate limit)
        r_res = self._run_codex("rate_limited", run_id="run-codex-rl")
        self.assertEqual(r_res["status"], "REJECTED", r_res)
        self.assertEqual(r_res["reason_code"], "RATE_LIMITED", r_res)

    def test_codex_executable_discovery_hoisted_and_nested_npm(self):
        from agenthub_ext import discovery
        fake_npm = self.root / "npm_prefix"
        hoisted = fake_npm / "node_modules" / "@openai" / "codex-win32-x64" / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe"
        hoisted.parent.mkdir(parents=True, exist_ok=True)
        hoisted.write_bytes(b"MZ")
        with patch.dict(os.environ, {"AGENTHUB_CODEX_EXE": ""}), \
             patch("shutil.which", return_value=str(fake_npm / "codex.CMD")), \
             patch("subprocess.run", side_effect=OSError("no npm")):
            found = discovery.codex_executable()
        self.assertEqual(Path(found).resolve(), hoisted.resolve())

    # ------------------------------------------------------------------ 4. Out-of-process Host Broker
    def test_out_of_process_host_broker_service(self):
        trust = self._provision_trust()
        oop = OutOfProcessHostBrokerBridge(
            root=self.root / "oop_b", state_root=self.root / "oop_s", trust_context=trust,
        )
        try:
            doc = oop.doctor()
            self.assertEqual(doc["status"], "READY")
            self.assertTrue(doc["out_of_process"])
            work = self.root / "oop_run" / "work"
            work.mkdir(parents=True, exist_ok=True)
            req = {
                "schema": "agenthub.launch-request/1",
                "adapter_id": "codex-exec-adapter",
                "client_id": "codex",
                "task_id": "t-oop",
                "leader_task_id": "t-oop",
                "plan_id": "p-oop",
                "step_id": "s-oop",
                "run_id": "r-oop",
                "attempt_id": "a-oop",
                "argv": [sys.executable, str(self.fake_cli), "exec", "--json"],
                "cwd": str(work),
                "env": {"FAKE_CLI_MODE": "success"},
                "timeout_seconds": 15,
            }
            prep = oop.prepare(req)
            self.assertEqual(prep["state"], "PREPARED")
            started = oop.start(prep)
            self.assertTrue(started["started"])
            self.assertTrue(started["host_fact_verified"])
            polled = oop.poll(started)
            self.assertEqual(polled["state"], "EXITED")
            self.assertEqual(polled["exit_code"], 0)
        finally:
            oop.close()

    # ------------------------------------------------------------------ 5. Operator CLI Wizard
    def test_provider_cli_wizard_end_to_end(self):
        from agenthub_workers import provider_cli
        # Non-TTY without --test-harness must refuse trust init.
        with patch("sys.stdin.isatty", return_value=False):
            rc = provider_cli.main([
                "trust", "init", "--profile", "local-owner",
                "--yes-ack", BACKEND_ACKS["windows-job" if os.name == "nt" else "posix-process-group"],
            ])
        self.assertEqual(rc, 1)

        # In isolated test harness, trust init + doctor + verify-plan succeed.
        rc_init = provider_cli.main([
            "trust", "init", "--profile", "local-owner",
            "--yes-ack", BACKEND_ACKS["windows-job" if os.name == "nt" else "posix-process-group"],
            "--test-harness", "--json",
        ])
        self.assertEqual(rc_init, 0)
        rc_doc = provider_cli.main(["doctor", "--project", str(self.project), "--json"])
        self.assertEqual(rc_doc, 0)
        verify_dir = self.root / "verify_sample"
        rc_plan = provider_cli.main([
            "verify-plan", "--provider", "codex", "--model", "gpt-6.1-sol",
            "--work", str(verify_dir), "--json",
        ])
        self.assertEqual(rc_plan, 0)
        self.assertTrue((verify_dir / "verify_plan.json").is_file())
        self.assertTrue((verify_dir / "src" / "sample_math.py").is_file())
        plan = json.loads((verify_dir / "verify_plan.json").read_text(encoding="utf-8"))
        self.assertEqual(plan["execution_tier"], "LOCAL_TRUSTED_OWNER")
        self.assertEqual(plan["max_launches"], 1)
        self.assertEqual(plan["retry"], "FORBIDDEN")
        self.assertEqual(plan["budget_approval"], "PENDING_SEPARATE_OWNER_APPROVAL")
        profile = json.loads(Path(plan["worker_profile_path"]).read_text(encoding="utf-8"))
        self.assertFalse(profile["enabled"])
        self.assertFalse(profile["real_preflight_approved"])


if __name__ == "__main__":
    unittest.main()
