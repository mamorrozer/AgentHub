"""真实启动冒烟测试：成功 / 缺产物 / 取消 / 超时。

Run:
    python -B -X utf8 personal/workers/tests_smoke.py

Every case really calls subprocess.Popen through the PERSONAL_LOCAL broker.
Raw stdout/stderr, launch/outcome facts and operation envelopes are persisted
under personal/workers/evidence/ by bridge.execute_step.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

_EVIDENCE = Path(__file__).resolve().parent / "evidence"

if str(Path(__file__).resolve().parents[2]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from personal.workers.bridge import execute_step  # noqa: E402


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok and code.value == 259)  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _request(case, command, cwd, expected, timeout, **extra):
    token = uuid.uuid4().hex[:12]
    return {
        "leader_task_id": "L-%s" % case,
        "plan_id": "P-%s" % case,
        "step_id": "S-%s" % case,
        "run_id": "R-%s-%s" % (case, token),
        "attempt_id": "A-%s-1" % case,
        "task_id": "T-%s-%s" % (case, token),
        "client_id": "personal-local-test",
        "agent": "ah-personal-smoke",
        "command": command,
        "cwd": str(cwd),
        "timeout_seconds": timeout,
        "expected_artifacts": expected,
        "prompt": "smoke: %s" % case,
        **extra,
    }


def _evidence_dir(result):
    for entry in reversed(result.get("evidence") or []):
        if entry.get("evidence_dir"):
            return Path(entry["evidence_dir"])
    return None


def _save(case, request, result):
    """Write a raw case record to personal/workers/evidence/."""
    _EVIDENCE.mkdir(parents=True, exist_ok=True)
    outcome = result.get("outcome_fact") or {}
    launch = result.get("launch_fact") or {}
    pid = launch.get("executor_pid")
    record = {
        "case": case,
        "command": request["command"],
        "cwd": request["cwd"],
        "timeout_seconds": request["timeout_seconds"],
        "expected_artifacts": request["expected_artifacts"],
        "status": result.get("status"),
        "reason_code": result.get("reason_code"),
        "exit_code": outcome.get("exit_code"),
        "outcome": outcome.get("outcome"),
        "pid": pid,
        "pid_alive_after": _pid_alive(pid),
        "tree_empty": outcome.get("tree_empty"),
        "stdout_sha256": result.get("stdout_sha256"),
        "stderr_sha256": result.get("stderr_sha256"),
        "artifacts": result.get("artifacts"),
        "evidence_dir": str(_evidence_dir(result)),
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    path = _EVIDENCE / ("smoke_%s.json" % case)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True),
                    encoding="utf-8", newline="\n")
    print("SMOKE %s: cmd=%s exit=%s status=%s reason=%s pid=%s alive=%s evidence=%s" % (
        case, " ".join(request["command"]), record["exit_code"], record["status"],
        record["reason_code"], pid, record["pid_alive_after"], record["evidence_dir"]))
    return record


class PersonalLocalSmokeTests(unittest.TestCase):
    def test_01_success_real_process_and_artifact(self):
        with tempfile.TemporaryDirectory(prefix="ah-personal-success-") as cwd:
            command = [sys.executable, "-c",
                       "from pathlib import Path; Path('result.txt').write_text('ok', encoding='utf-8')"]
            request = _request("success", command, cwd, ["result.txt"], 30)
            result = execute_step(request)
            record = _save("success", request, result)
            self.assertEqual(result["status"], "RESULT_READY", result["reason_code"])
            self.assertEqual(result["reason_code"], "OK")
            self.assertEqual(result["artifacts"][0]["sha256"],
                             hashlib.sha256(b"ok").hexdigest())
            self.assertGreater(result["launch_fact"]["executor_pid"], 0)
            self.assertEqual(result["launch_fact"]["executor_pid"],
                             result["outcome_fact"]["executor_pid"])
            self.assertEqual(result["outcome_fact"]["outcome"], "SUCCEEDED")
            self.assertTrue(result["outcome_fact"]["tree_empty"])
            self.assertFalse(record["pid_alive_after"])
            self.assertEqual(len(result["stdout_sha256"]), 64)
            self.assertEqual(len(result["stderr_sha256"]), 64)

    def test_02_missing_artifact_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="ah-personal-missing-") as cwd:
            command = [sys.executable, "-c",
                       "from pathlib import Path; Path('other.txt').write_text('nope', encoding='utf-8')"]
            request = _request("missing", command, cwd, ["missing.txt"], 30)
            result = execute_step(request)
            _save("missing", request, result)
            self.assertEqual(result["status"], "REJECTED")
            self.assertEqual(result["reason_code"], "ARTIFACT_MISSING")
            self.assertIsNone(result["artifacts"][0]["sha256"])
            self.assertFalse(result["replay_allowed"])

    def test_03_cancel_kills_tree(self):
        with tempfile.TemporaryDirectory(prefix="ah-personal-cancel-") as cwd:
            command = [sys.executable, "-c", "import time; time.sleep(60)"]
            request = _request("cancel", command, cwd, ["never.txt"], 30,
                               cancel_after_seconds=1.5)
            result = execute_step(request)
            record = _save("cancel", request, result)
            self.assertEqual(result["status"], "CANCELLED", result["reason_code"])
            self.assertEqual(result["reason_code"], "CANCELLED")
            self.assertEqual(result["outcome_fact"]["outcome"], "CANCELLED")
            self.assertTrue(result["outcome_fact"]["tree_empty"])
            self.assertFalse(record["pid_alive_after"])

    def test_04_timeout_kills_tree_and_never_replays(self):
        with tempfile.TemporaryDirectory(prefix="ah-personal-timeout-") as cwd:
            command = [sys.executable, "-c", "import time; time.sleep(60)"]
            request = _request("timeout", command, cwd, ["never.txt"], 3)
            result = execute_step(request)
            record = _save("timeout", request, result)
            self.assertEqual(result["status"], "UNCERTAIN", result["reason_code"])
            self.assertEqual(result["reason_code"], "TIMEOUT")
            self.assertEqual(result["outcome_fact"]["outcome"], "TIMEOUT")
            self.assertTrue(result["outcome_fact"]["timed_out"])
            self.assertTrue(result["outcome_fact"]["tree_empty"])
            self.assertFalse(record["pid_alive_after"])
            self.assertFalse(result["replay_allowed"])
            self.assertFalse(result["auto_replay_performed"])


    def test_05_cancel_terminates_child_process_tree(self):
        with tempfile.TemporaryDirectory(prefix="ah-personal-tree-") as cwd:
            command = [sys.executable, "-c",
                       "import subprocess,sys,time; "
                       "c=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
                       "print(c.pid,flush=True); time.sleep(60)"]
            request = _request("tree", command, cwd, ["never.txt"], 30,
                               cancel_after_seconds=2)
            result = execute_step(request)
            record = _save("tree", request, result)
            self.assertEqual(result["status"], "CANCELLED", result["reason_code"])
            evidence_dir = _evidence_dir(result)
            stdout_path = evidence_dir / "stdout.log" if evidence_dir else None
            child_pid = None
            if stdout_path and stdout_path.is_file():
                first = stdout_path.read_text(encoding="utf-8", errors="replace").split()
                if first and first[0].isdigit():
                    child_pid = int(first[0])
            self.assertIsNotNone(child_pid, "the real child pid must be measured")
            self.assertFalse(_pid_alive(child_pid), "taskkill /T /F must kill the child")
            self.assertTrue(result["outcome_fact"]["tree_empty"])
            record["child_pid"] = child_pid
            record["child_alive_after"] = _pid_alive(child_pid)
            (_EVIDENCE / "smoke_tree.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8", newline="\n")


    def test_06_external_cancel_active(self):
        from threading import Thread

        from agenthub_workers.ids import run_dir_name
        from agenthub_workers.storage import read_json

        from personal.workers.bridge import _state_root, cancel_active

        unknown = cancel_active("R-NOT-ACTIVE-1")
        self.assertEqual(unknown["status"], "NOT_FOUND")

        with tempfile.TemporaryDirectory(prefix="ah-personal-extcancel-") as cwd:
            command = [sys.executable, "-c", "import time; time.sleep(60)"]
            request = _request("extcancel", command, cwd, ["never.txt"], 30)
            output = {}

            def run():
                output["result"] = execute_step(request)

            thread = Thread(target=run, daemon=True)
            thread.start()
            task = {k: request[k] for k in (
                "task_id", "plan_id", "step_id", "run_id", "attempt_id", "client_id")}
            task["leader_task_id"] = request["leader_task_id"]
            state_path = _state_root() / "runs" / run_dir_name(task) / "state.json"
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                document = read_json(state_path)
                if document and document.get("status") == "RUNNING":
                    break
                time.sleep(0.1)
            else:
                self.fail("process never reached RUNNING")
            cancel = cancel_active(request["run_id"])
            thread.join(timeout=15)
            result = output.get("result") or {}
            record = _save("extcancel", request, result)
            self.assertEqual(cancel["status"], "CANCELLED", cancel)
            self.assertGreater(cancel["pid"], 0)
            self.assertTrue(cancel["tree_empty"])
            self.assertFalse(_pid_alive(cancel["pid"]))
            self.assertEqual(result["status"], "CANCELLED", result["reason_code"])
            self.assertFalse(record["pid_alive_after"])
            # After the step finishes the registry entry must be gone.
            self.assertEqual(cancel_active(request["run_id"])["status"], "NOT_FOUND")

    # ------------------------------------------------------------------
    # Offline, controlled process-tree settle tests. These never launch a
    # real model, never replay a request and never touch stored evidence:
    # tree_snapshot / _kill_tree / time.sleep are injected with fakes.
    @staticmethod
    def _finalize_fixture(root):
        """Build a minimal _Handle backed by real stdout/stderr/artifact files."""
        from personal.workers.broker import _Handle

        cwd = Path(root) / "cwd"
        cwd.mkdir(parents=True)
        evidence_dir = Path(root) / "launches" / "AHPL-SETTLE-TEST"
        evidence_dir.mkdir(parents=True)
        stdout_path = evidence_dir / "stdout.log"
        stderr_path = evidence_dir / "stderr.log"
        stdout_path.write_bytes(b'{"cli_task_finished":"ok"}\n')
        stderr_path.write_bytes(b"")
        artifact = cwd / "calc.py"
        artifact.write_bytes(b"print(1)\n")
        spec = {
            "cwd": str(cwd),
            "expected_artifacts": [{"path": "calc.py"}],
            "run_id": "R-SETTLE-TEST", "attempt_id": "A-SETTLE-TEST",
            "task_id": "T-SETTLE-TEST",
        }
        handle = _Handle(
            prepared={}, spec=spec, launch_id="AHPL-SETTLE-TEST", pid=4242,
            proc=None, stdout_path=str(stdout_path), stderr_path=str(stderr_path),
            stdout_fh=None, stderr_fh=None,
            start_monotonic=0.0, start_wall_utc="2026-12-01T00:00:00Z",
            timeout_seconds=30,
            launch_fact={"fact_sha256": "a" * 64,
                         "process_start_time_utc": "2026-12-01T00:00:00Z"},
            evidence_dir=str(evidence_dir),
        )
        return handle, artifact, evidence_dir

    def test_07_transient_child_tree_settles_to_succeeded(self):
        """exit 0 + transient child residual -> bounded settle clears -> SUCCEEDED."""
        from personal.workers import broker as broker_mod

        artifact_sha = hashlib.sha256(b"print(1)\n").hexdigest()
        # 1st = pre-kill snapshot; 2nd = settle #1; 3rd = settle #2 (cleared).
        snapshots = [({4243, 4244}, "TEST_TREE"), ({4244}, "TEST_TREE"),
                     (set(), "TEST_TREE")]
        snapshot_calls, kills, sleeps = [], [], []

        def fake_snapshot(pid):
            snapshot_calls.append(pid)
            return snapshots.pop(0)

        def fake_kill(_self, handle):
            kills.append(handle.pid)
            handle.kill_record = {"method": "TEST_KILL", "returncode": 0}
            return handle.kill_record

        with tempfile.TemporaryDirectory(prefix="ah-personal-settle-") as root:
            handle, artifact, evidence_dir = self._finalize_fixture(root)
            with mock.patch.object(broker_mod, "tree_snapshot", fake_snapshot), \
                    mock.patch.object(broker_mod.time, "sleep",
                                      lambda seconds: sleeps.append(seconds)), \
                    mock.patch.object(broker_mod.PersonalLocalHostBroker,
                                      "_kill_tree", fake_kill):
                broker = broker_mod.PersonalLocalHostBroker(str(Path(root) / "state"))
                body = broker._finalize(handle, "SUCCEEDED", exit_code=0,
                                        note="controlled settle test")

            self.assertEqual(body["outcome"], "SUCCEEDED")
            self.assertTrue(body["tree_empty"])
            self.assertEqual(body["tree_active_processes"], 0)
            self.assertEqual(body["reason_code"], "OK")
            self.assertEqual(body["tree_settle_attempts"], 2)
            self.assertEqual(snapshot_calls, [4242, 4242, 4242])
            self.assertEqual(kills, [4242])
            self.assertEqual(sleeps, [broker_mod.TREE_SETTLE_INTERVAL_SECONDS])
            self.assertIn("settle_attempts=2", body["note"])
            self.assertIn("tree cleared within bounded settle", body["note"])
            # Artifact verification is still executed, not skipped by the settle.
            self.assertEqual(body["artifacts"][0]["sha256"], artifact_sha)
            self.assertTrue(body["artifacts"][0]["present"])
            self.assertEqual(body["artifact_sha256"],
                             broker_mod.sha256_obj(sorted([artifact_sha])))
            saved = json.loads((evidence_dir / "outcome_fact.json").read_text(
                encoding="utf-8"))
            self.assertEqual(saved, body)
            self.assertEqual(saved["fact_sha256"], broker_mod.sha256_obj(
                {k: v for k, v in saved.items() if k != "fact_sha256"}))

    def test_08_persistent_child_tree_stays_uncertain(self):
        """Residual after every bounded settle -> UNCERTAIN with actionable reason."""
        from personal.workers import broker as broker_mod

        artifact_sha = hashlib.sha256(b"print(1)\n").hexdigest()
        snapshot_calls, kills, sleeps = [], [], []

        def fake_snapshot(pid):
            snapshot_calls.append(pid)
            return {4243}, "TEST_TREE"

        def fake_kill(_self, handle):
            kills.append(handle.pid)
            handle.kill_record = {"method": "TEST_KILL", "returncode": 0}
            return handle.kill_record

        with tempfile.TemporaryDirectory(prefix="ah-personal-residual-") as root:
            handle, artifact, evidence_dir = self._finalize_fixture(root)
            with mock.patch.object(broker_mod, "tree_snapshot", fake_snapshot), \
                    mock.patch.object(broker_mod.time, "sleep",
                                      lambda seconds: sleeps.append(seconds)), \
                    mock.patch.object(broker_mod.PersonalLocalHostBroker,
                                      "_kill_tree", fake_kill):
                broker = broker_mod.PersonalLocalHostBroker(str(Path(root) / "state"))
                body = broker._finalize(handle, "SUCCEEDED", exit_code=0,
                                        note="controlled residual test")

            self.assertEqual(body["outcome"], "UNCERTAIN")
            self.assertFalse(body["tree_empty"])
            self.assertEqual(body["tree_active_processes"], 1)
            self.assertEqual(body["reason_code"], "CHILD_TREE_RESIDUAL_UNCERTAIN")
            self.assertEqual(body["tree_settle_attempts"],
                             broker_mod.TREE_SETTLE_ATTEMPTS)
            # Bounded: pre-kill snapshot + at most TREE_SETTLE_ATTEMPTS re-snapshots.
            self.assertEqual(len(snapshot_calls), broker_mod.TREE_SETTLE_ATTEMPTS + 1)
            self.assertEqual(len(sleeps), broker_mod.TREE_SETTLE_ATTEMPTS - 1)
            self.assertTrue(all(s == broker_mod.TREE_SETTLE_INTERVAL_SECONDS
                                for s in sleeps))
            self.assertIn("residual live pids=[4243]", body["note"])
            self.assertEqual(kills, [4242])
            # Residual must not skip artifact hashing either.
            self.assertEqual(body["artifacts"][0]["sha256"], artifact_sha)
            self.assertEqual(body["artifact_sha256"],
                             broker_mod.sha256_obj(sorted([artifact_sha])))
            saved = json.loads((evidence_dir / "outcome_fact.json").read_text(
                encoding="utf-8"))
            self.assertEqual(saved["outcome"], "UNCERTAIN")
            self.assertEqual(saved["fact_sha256"], broker_mod.sha256_obj(
                {k: v for k, v in saved.items() if k != "fact_sha256"}))

    def test_09_empty_tree_success_needs_no_settle(self):
        """A clean tree must not incur kill/settle work (no behavior inflation)."""
        from personal.workers import broker as broker_mod

        snapshot_calls, kills, sleeps = [], [], []

        def fake_snapshot(pid):
            snapshot_calls.append(pid)
            return set(), "TEST_TREE"

        def fake_kill(_self, handle):
            kills.append(handle.pid)
            return {}

        with tempfile.TemporaryDirectory(prefix="ah-personal-clean-") as root:
            handle, artifact, evidence_dir = self._finalize_fixture(root)
            with mock.patch.object(broker_mod, "tree_snapshot", fake_snapshot), \
                    mock.patch.object(broker_mod.time, "sleep",
                                      lambda seconds: sleeps.append(seconds)), \
                    mock.patch.object(broker_mod.PersonalLocalHostBroker,
                                      "_kill_tree", fake_kill):
                broker = broker_mod.PersonalLocalHostBroker(str(Path(root) / "state"))
                body = broker._finalize(handle, "SUCCEEDED", exit_code=0)

            self.assertEqual(body["outcome"], "SUCCEEDED")
            self.assertTrue(body["tree_empty"])
            self.assertEqual(body["tree_settle_attempts"], 0)
            self.assertEqual(snapshot_calls, [4242])
            self.assertEqual(kills, [])
            self.assertEqual(sleeps, [])


class VerifiedChainSmokeTests(unittest.TestCase):
    """Offline, controlled tests for the TASK27 verified real-client chain.

    No model request is sent: argv[0] is ``sys.executable`` running a tiny
    standard-library script that writes the declared artifact.  A real CLI is
    only *simulated* here; all process management goes through the same
    Task27HostBrokerBridge used by the verified TASK30 chain.
    """

    CLIENT_SOURCE = '''\
import json, pathlib, subprocess, sys, time
work = pathlib.Path(sys.argv[1])
mode = sys.argv[2]
rel = sys.argv[3]
if mode == "transient_child":
    # Parent exits quickly but deliberately leaves a short-lived child behind.
    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.05)"])
elif mode == "sleep":
    time.sleep(30)
if mode != "no_artifact":
    out = work / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"print(1)\\n")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "session_id": "sim-session",
                  "result": {"type": "text", "content": "ok"}}))
'''

    @classmethod
    def setUpClass(cls):
        cls._script = _EVIDENCE / "simulated_verified_client.py"
        _EVIDENCE.mkdir(parents=True, exist_ok=True)
        cls._script.write_text(cls.CLIENT_SOURCE, encoding="utf-8")

    def _request(self, case, work, mode, rel, *, timeout=20):
        token = uuid.uuid4().hex[:10]
        return {
            "leader_task_id": "L-V-%s" % case,
            "plan_id": "P-V-%s" % case,
            "step_id": "S-V-%s" % case,
            "run_id": "RV-%s-%s" % (case, token),
            "attempt_id": "AV-%s-1" % case,
            "task_id": "TV-%s-%s" % (case, token),
            "client_id": "doubao",
            "agent": "doubao",
            "command": [sys.executable, str(self._script), str(work), mode, rel],
            "cwd": str(work),
            "timeout_seconds": timeout,
            "expected_artifacts": [rel],
            "prompt": "simulated verified-client request: %s" % case,
        }

    def test_10_verified_client_routes_and_success_is_result_ready(self):
        """Real-client id routes to Task27 chain; exit 0 + artifact -> RESULT_READY."""
        from personal.workers import bridge as bridge_mod

        self.assertTrue(bridge_mod._uses_verified_chain(
            {"client_id": "doubao", "agent": "doubao"}))
        self.assertFalse(bridge_mod._uses_verified_chain(
            {"client_id": "local", "agent": "local"}))
        self.assertFalse(bridge_mod._uses_verified_chain(
            {"client_id": "doubao", "agent": "local"}))
        with tempfile.TemporaryDirectory(prefix="ah-verified-success-") as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            request = self._request("success", work, "transient_child",
                                    "tests/test_calc.py")
            result = execute_step(request)
            self.assertEqual(result["status"], "RESULT_READY",
                             "%s %s" % (result["reason_code"],
                                        result.get("reason_detail")))
            self.assertEqual(result["reason_code"], "OK")
            self.assertTrue(result["artifacts"][0]["verified"])
            self.assertEqual(result["artifacts"][0]["sha256"],
                             hashlib.sha256(b"print(1)\n").hexdigest())
            self.assertTrue(result.get("launch_fact"), "signed launch fact must be present")
            self.assertTrue(result.get("outcome_fact"), "signed outcome fact must be present")
            self.assertEqual(len(result["stdout_sha256"]), 64)
            ops = [o.get("operation") or o.get("state") for o in result["operation_results"]]
            self.assertIn("STARTED", ops)  # verified host fact accepted at start
            self.assertIn("EXITED", ops)

    def test_11_verified_client_missing_artifact_is_never_result_ready(self):
        """Process success alone never grants RESULT_READY without the artifact."""
        with tempfile.TemporaryDirectory(prefix="ah-verified-missing-") as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            request = self._request("missing", work, "no_artifact", "never_written.py")
            result = execute_step(request)
            self.assertNotEqual(result["status"], "RESULT_READY")
            self.assertEqual(result["status"], "REJECTED")
            self.assertEqual(result["reason_code"], "ARTIFACT_MISSING")
            self.assertFalse(result["replay_allowed"])
            self.assertFalse(result["auto_replay_performed"])

    def test_12_verified_client_cancel_never_auto_replays(self):
        """A bridge-confirmed cancel is terminal and never replayed.

        The real TASK27 poll blocks until the Host outcome is recorded, so a
        wall-clock ``cancel_after_seconds`` is exercised here with a minimal
        in-memory bridge that reports a confirmed cancel.  No model request
        and no process tree is created; this tests the status mapping only.
        """
        class _FakeStore:
            def get_outcome(self, launch_id):
                return None

        class _FakeHost:
            store = _FakeStore()

        class _FakeCancelledBridge:
            is_host_broker = True
            test_only = False
            backend_id = "fake-cancel-job"
            host = _FakeHost()

            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def doctor(self):
                return {"status": "READY", "reason_code": "OK"}

            def prepare(self, request):
                return {"state": "PREPARED", "prepared_id": "prep-cancel",
                        "host_authorized": True}

            def start(self, prepared):
                return {"state": "STARTED", "started": True,
                        "launch_id": "L-CANCEL-FAKE", "pid": 4242,
                        "host_fact_verified": True}

            def poll(self, handle):
                return {"state": "CANCELLED",
                        "reason_code": "CANCELLED_CONFIRMED_BY_BRIDGE",
                        "detail": "fake bridge confirmed cancel"}

            def cancel(self, handle):
                return {"state": "CANCELLED", "reason_code": "CANCELLED"}

            def reconcile(self, handle):
                return {"state": "CANCELLED", "reason_code": "CANCELLED"}

            def cleanup(self, handle):
                return {"state": "CLEANED"}

        ci_src = Path(__file__).resolve().parents[2] / "client_integration" / "src"
        if str(ci_src) not in sys.path:
            sys.path.insert(0, str(ci_src))
        import client_integration.bootstrap  # noqa: F401
        import client_integration.broker_bridge as bb_mod

        with tempfile.TemporaryDirectory(prefix="ah-verified-cancel-") as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            request = self._request("cancel", work, "fast", "never.py")
            request["cancel_after_seconds"] = 1.0
            with mock.patch.object(bb_mod, "Task27HostBrokerBridge",
                                   _FakeCancelledBridge):
                result = execute_step(request)
            self.assertEqual(result["status"], "CANCELLED", result["reason_code"])
            self.assertEqual(result["reason_code"], "CANCELLED")
            self.assertFalse(result["replay_allowed"])
            self.assertFalse(result["auto_replay_performed"])
            self.assertEqual(result["verified_chain"], "TASK27_HOST_JOB_OBJECT")

    def test_13_persistent_residual_stays_uncertain_in_local_path(self):
        """Fail-closed local path: a residual that survives settle is UNCERTAIN.

        This guards the original PERSONAL_LOCAL path (which is intentionally
        unchanged) so the verified-chain routing never weakens it.  All tree
        observations are injected; no real process is left behind.
        """
        from personal.workers import broker as broker_mod

        artifact_sha = hashlib.sha256(b"print(1)\n").hexdigest()
        snapshots = []

        def fake_snapshot(_pid):
            snapshots.append(1)
            return {99999}, "TEST_PERSISTENT_TREE"

        with tempfile.TemporaryDirectory(prefix="ah-verified-residual-") as root:
            handle, artifact, evidence_dir = PersonalLocalSmokeTests._finalize_fixture(root)
            with mock.patch.object(broker_mod, "tree_snapshot", fake_snapshot), \
                    mock.patch.object(broker_mod.time, "sleep", lambda _s: None), \
                    mock.patch.object(broker_mod.PersonalLocalHostBroker,
                                      "_kill_tree", lambda _s, h: {}):
                broker = broker_mod.PersonalLocalHostBroker(str(Path(root) / "state"))
                body = broker._finalize(handle, "SUCCEEDED", exit_code=0)
            self.assertEqual(body["outcome"], "UNCERTAIN")
            self.assertEqual(body["reason_code"], "CHILD_TREE_RESIDUAL_UNCERTAIN")
            self.assertFalse(body["tree_empty"])
            self.assertEqual(body["artifacts"][0]["sha256"], artifact_sha)
            self.assertEqual(len(snapshots), broker_mod.TREE_SETTLE_ATTEMPTS + 1)


class VerifiedChainArgvSmokeTests(unittest.TestCase):
    """The real-client chain flattens core's multi-line prompt for TASK27."""

    def test_14_multiline_prompt_is_single_line_and_keeps_contract(self):
        from personal.workers import bridge as bridge_mod
        from agenthub_workers.commands import build_environment

        request = {
            "leader_task_id": "L-ARGV-1", "plan_id": "P-ARGV-1",
            "step_id": "S-ARGV-1", "run_id": "R-ARGV-1",
            "attempt_id": "A-ARGV-1", "task_id": "T-ARGV-1",
            "client_id": "doubao", "agent": "doubao",
            "command": [sys.executable, "-p",
                        "任务 STEP-03：写 tests/test_calc.py\n"
                        "契约：div b=0 抛 ZeroDivisionError；clamp low>high 抛 ValueError\r\n"
                        "只写这一个文件。\x00"],
            "cwd": str(Path(__file__).resolve().parents[2]),
            "timeout_seconds": 30,
            "expected_artifacts": ["tests/test_calc.py"],
            "prompt": "任务 STEP-03\n契约 ZeroDivisionError",
        }
        validated = bridge_mod._validate(request)
        payload = bridge_mod._verified_launch_request(
            request, validated, build_environment)
        argv = payload["argv"]
        self.assertFalse(any(("\n" in x or "\r" in x or "\x00" in x) for x in argv))
        joined = " ".join(argv)
        self.assertIn("tests/test_calc.py", joined)
        self.assertIn("ZeroDivisionError", joined)
        self.assertIn("clamp", joined)
        self.assertEqual(payload["prompt_sha256"], validated["prompt_sha256"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
