# -*- coding: utf-8 -*-
"""Offline regression tests for the real TASK27/TASK28 client integration.

No real model request, credential, account file or competition platform is
used here.  A deterministic local stand-in exercises the same broker launch,
fact verification, cancel, reconcile and artifact verification path.
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from client_integration import bootstrap  # noqa: E402
from client_integration.broker_bridge import Task27HostBrokerBridge  # noqa: E402
from client_integration.personal_local import (  # noqa: E402
    PersonalLocalPolicy, load_clients, unavailable_handoffs,
)
from client_integration.pipeline import (  # noqa: E402
    ARTIFACT_SCHEMA, collect_summary, make_task, run_cancel_demo, run_task,
)
from agenthub_workers.base import CliWorkerAdapter  # noqa: E402
from agenthub_workers.manifest import collect_artifacts  # noqa: E402
from agenthub_workers.parsers import (  # noqa: E402
    parse_doubao_stdout, parse_opencode_stream,
)
from agenthub_workers.storage import sha256_file  # noqa: E402


CLIENT_SOURCE = '''\
import json, pathlib, sys, time
payload = json.loads(sys.argv[1])
work = pathlib.Path(sys.argv[2])
if payload.get("mode") == "slow":
    time.sleep(30)
out = work / "outputs"
out.mkdir(parents=True, exist_ok=True)
doc = {"schema": %r, "task_id": payload["task_id"],
       "run_id": payload["run_id"], "attempt_id": payload["attempt_id"],
       "status": "OK",
       "result": {"answer": payload["answer"], "note": "deterministic fixture"}}
(out / "artifact.json").write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "session_id": "deterministic-session",
                  "result": {"type": "text", "content": json.dumps(doc, separators=(",", ":"))}},
                 separators=(",", ":")))
''' % ARTIFACT_SCHEMA


class DeterministicAdapter(CliWorkerAdapter):
    """Local stand-in; the process is still launched by the real TASK27 Host."""

    adapter_id = "deterministic-adapter"
    client_id = "deterministic-cli"
    client_kind = "stdio-json"
    supported = True

    def __init__(self, config, broker, state_root, script):
        super().__init__(config, broker, state_root)
        self.script = Path(script)

    def build_argv(self, task, work_dir, session_id):
        payload = {
            "task_id": task["task_id"], "run_id": task["run_id"],
            "attempt_id": task["attempt_id"], "answer": task["answer"],
            "mode": self.config.get("mode", "fast"),
        }
        return [sys.executable, str(self.script),
                json.dumps(payload, separators=(",", ":")), str(work_dir)]

    def parse_stdout(self, stdout_text, stderr_text, exit_code, task):
        for line in reversed((stdout_text or "").splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                document = json.loads(line)
            except ValueError:
                continue
            if document.get("type") != "result":
                continue
            ok = (document.get("subtype") == "success"
                  and document.get("is_error") is False)
            return {
                "ok": ok,
                "reason_code": "OK" if ok else "CLIENT_ERROR_EVENT",
                "detail": None if ok else "deterministic client reported failure",
                "session_id": document.get("session_id"),
                "model_id": "deterministic/local",
                "text": (document.get("result") or {}).get("content"),
                "usage": None,
                "client_report": document,
                "event_count": 1,
                "event_types": ["result"],
                "stop_reason": "result",
            }
        return {
            "ok": False, "reason_code": "NO_TERMINAL_EVENT",
            "detail": "no deterministic result object", "session_id": None,
            "model_id": None, "text": None, "usage": None,
            "client_report": None, "event_count": 0,
            "event_types": [], "stop_reason": None,
        }


class TestStrictOutputParsers(unittest.TestCase):
    def test_doubao_json_success_and_failure(self):
        payload = {"schema": ARTIFACT_SCHEMA, "task_id": "T", "run_id": "R"}
        good = json.dumps({
            "type": "result", "subtype": "success", "is_error": False,
            "session_id": "ses-1",
            "result": {"type": "text", "content": json.dumps(payload)},
        })
        parsed = parse_doubao_stdout(good, expected_session="ses-1",
                                     expected_task_id="T")
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["reason_code"], "OK")
        self.assertEqual(parsed["session_id"], "ses-1")
        self.assertEqual(parsed["client_report"]["protocol"], "doubao-json")

        bad_obj = json.loads(good)
        bad_obj["is_error"] = True
        self.assertEqual(parse_doubao_stdout(json.dumps(bad_obj))["reason_code"],
                         "CLIENT_ERROR_EVENT")

    def test_opencode_jsonl_success_and_rejection(self):
        events = [
            {"type": "session", "sessionID": "ses-2"},
            {"type": "text", "sessionID": "ses-2",
             "part": {"type": "text", "text": "hello"}},
            {"type": "step_finish", "sessionID": "ses-2",
             "part": {"type": "step-finish", "reason": "stop",
                      "model": "mimo-v2.6-flash-free",
                      "tokens": {"total": 5}}},
        ]
        text = "\n".join(json.dumps(e) for e in events) + "\n"
        parsed = parse_opencode_stream(text)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["text"], "hello")
        self.assertEqual(parsed["client_report"]["protocol"], "opencode-jsonl")
        self.assertEqual(parsed["stop_reason"], "stop")

        hostile = [events[0],
                   {"type": "tool", "sessionID": "ses-2", "part": {}},
                   events[2]]
        self.assertEqual(
            parse_opencode_stream(
                "\n".join(json.dumps(e) for e in hostile) + "\n")["reason_code"],
            "UNEXPECTED_TOOL_EVENT")

    def test_artifact_verification_rejects_wrong_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "outputs").mkdir()
            (root / "outputs" / "artifact.json").write_text(
                json.dumps({"schema": "wrong", "task_id": "T", "run_id": "R"}),
                encoding="utf-8")
            result = collect_artifacts(root, [
                {"path": "artifact.json", "required": True,
                 "schema": ARTIFACT_SCHEMA, "sha256": None}],
                {"task_id": "T", "run_id": "R"})
            self.assertFalse(result["verified"])
            self.assertEqual(result["artifacts"][0]["reason"],
                             "ARTIFACT_SCHEMA_INVALID")


class TestPersonalLocalPolicy(unittest.TestCase):
    def test_policy_allows_only_approved_clients(self):
        clients = load_clients()
        policy = PersonalLocalPolicy()
        policy.assert_allowed("opencode-cli")
        policy.assert_allowed("doubao-cli")
        with self.assertRaises(PermissionError):
            policy.assert_allowed("codex")
        self.assertTrue(policy.is_manual("workbuddy-manual"))
        handoffs = unavailable_handoffs(clients)
        self.assertIn("workbuddy-acp", handoffs)
        self.assertFalse(handoffs["workbuddy-acp"]["automatic_dispatch"])


class FixtureBroker(Task27HostBrokerBridge):
    """Use the TASK27 process backend only for synthetic requests."""
    test_only = True


class TestRealBrokerLifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ah30-test-")
        self.base = Path(self.tmp.name)
        self.script = self.base / "deterministic_client.py"
        self.script.write_text(CLIENT_SOURCE, encoding="utf-8")
        self.bridge = FixtureBroker(
            root=self.base / "bridge", state_root=self.base / "state")
        self.config = {
            "executable": sys.executable,
            "executable_sha256": sha256_file(Path(sys.executable)),
            "enabled": True, "preflight_approved": True,
            "model": "deterministic/local",
            "test_only": True, "real_mode": False, "timeout_seconds": 20, "max_launches": 1,
        }

    def tearDown(self):
        self.tmp.cleanup()

    def _adapter(self, mode="fast"):
        config = dict(self.config, mode=mode)
        return DeterministicAdapter(config, self.bridge, self.base / "state",
                                    self.script)

    def _task(self, suffix="1", mode="fast"):
        task = make_task(
            task_id="TASK-DET-" + suffix, run_id="RUN-DET-" + suffix,
            prompt="Return the fixture artifact.", answer=42,
            client_id="deterministic-cli")
        task["mode"] = mode
        return task

    def test_full_pipeline_result_ready(self):
        result = run_task(self._adapter(), self._task(),
                          install_agent=False, poll_attempts=12,
                          poll_interval=0.25)
        self.assertEqual(result["final_status"], "RESULT_READY", result)
        self.assertTrue(result["start"]["data"]["launch"]["host_fact_verified"])
        launch = result["start"]["data"]["launch"]
        self.assertIs(launch["test_only"], True)
        self.assertEqual(launch["execution_tier"], "TEST_ONLY")
        self.assertIs(launch["production_eligible"], False)
        summary = collect_summary(result)
        self.assertTrue(summary["artifacts"])
        self.assertTrue(all(a["verified"] for a in summary["artifacts"]))
        artifact = json.loads((self.base / "state" / "runs"
                               / next((self.base / "state" / "runs").iterdir()).name
                               / "outputs" / "artifact.json").read_text(encoding="utf-8"))
        self.assertEqual(artifact["result"]["answer"], 42)

    def test_cancel_and_no_replay(self):
        result = run_cancel_demo(self._adapter("slow"), self._task("cancel", "slow"))
        self.assertEqual(result["cancel"]["status"], "CANCELLED", result)
        self.assertFalse(result["replay_allowed"])

    def test_status_query_reconcile_after_broker_outcome(self):
        adapter = self._adapter()
        task = self._task("reconcile")
        adapter.prepare(task)
        adapter.start(task)
        deadline = time.time() + 15
        handle = (self.base / "state" / "runs"
                  / next((self.base / "state" / "runs").iterdir()).name)
        launch_id = json.loads((handle / "state.json").read_text(encoding="utf-8"))[
            "launch"]["launch_id"]
        while time.time() < deadline:
            observation = self.bridge.poll({"launch_id": launch_id})
            if observation.get("state") != "RUNNING":
                break
            time.sleep(0.2)
        self.assertEqual(observation.get("state"), "EXITED", observation)
        reconciled = self.bridge.reconcile({"launch_id": launch_id})
        self.assertEqual(reconciled.get("state"), "EXITED", reconciled)
        self.assertEqual(reconciled["artifact_collection"]["reason_code"], "OK")
        self.assertTrue(reconciled["artifact_collection"]["moved"])
        blocked = adapter.reconcile(task)
        self.assertEqual(blocked.get("status"), "BLOCKED")
        self.assertEqual(blocked.get("reason_code"), "INPUT_INVALID")

    def test_unknown_grant_cannot_verify(self):
        verified = self.bridge.verify_launch_fact({"grant_id": "GRANT-UNKNOWN"})
        self.assertFalse(verified)


if __name__ == "__main__":
    unittest.main(verbosity=2)
