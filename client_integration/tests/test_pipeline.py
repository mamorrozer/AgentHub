# -*- coding: utf-8 -*-
"""adapter 生命周期流水线测试：用内存桩替换全部八项操作，不启动真实客户端。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import _test_support as support

pl = support.pipeline


class StubAdapter:
    """记录调用顺序并返回固定 envelope 的纯内存适配器。"""

    def __init__(self, *, doctor=None, prepare=None, start=None, polls=None,
                 collect=None, cancel=None, cleanup=None, state_root=None):
        self.client_id = "opencode-cli"
        self.adapter_id = "opencode-cli-adapter"
        self.state_root = Path(state_root or tempfile.gettempdir())
        self.calls = []
        self.doctor_response = doctor or {"status": "SUPPORTED", "data": {}}
        self.prepare_response = prepare or {"status": "PREPARED", "data": {}}
        self.start_response = start or {"status": "STARTED", "data": {}}
        self.poll_sequence = list(polls or [{"status": "EXITED", "data": {}}])
        self.collect_response = collect or {"status": "RESULT_READY", "data": {}}
        self.cancel_response = cancel or {"status": "CANCELLED", "data": {}}
        self.cleanup_response = cleanup or {"status": "CLEANED", "data": {}}
        self.seen_task = None

    def _respond(self, operation, response):
        self.calls.append(operation)
        return dict(response)

    def doctor(self):
        return self._respond("doctor", self.doctor_response)

    def prepare(self, task):
        self.seen_task = dict(task)
        return self._respond("prepare", self.prepare_response)

    def start(self, task):
        self.seen_task = dict(task)
        return self._respond("start", self.start_response)

    def poll(self, task):
        self.calls.append("poll")
        value = (self.poll_sequence.pop(0) if len(self.poll_sequence) > 1
                 else self.poll_sequence[0])
        return dict(value)

    def cancel(self, task):
        return self._respond("cancel", self.cancel_response)

    def collect_artifacts(self, task):
        return self._respond("collect_artifacts", self.collect_response)

    def cleanup(self, task):
        return self._respond("cleanup", self.cleanup_response)


class TestMakeTask(unittest.TestCase):
    def test_default_fields(self):
        task = pl.make_task(task_id="T-1", run_id="RUN-1",
                            prompt="Compute 42", answer=42)
        self.assertEqual(task["task_id"], "T-1")
        self.assertEqual(task["leader_task_id"], "T-1")
        self.assertEqual(task["plan_id"], "PL-LOCAL")
        self.assertEqual(task["step_id"], "ST-1")
        self.assertEqual(task["run_id"], "RUN-1")
        self.assertEqual(task["attempt_id"], "T-1-a1")
        self.assertEqual(task["client_id"], "opencode-cli")
        self.assertEqual(task["prompt"], "Compute 42")
        self.assertEqual(task["inputs"], [])
        self.assertEqual(task["expected_artifacts"], [{
            "path": "artifact.json",
            "schema": "agenthub.client-integration.artifact/1",
            "required": True,
        }])
        self.assertIs(task["real_mode"], True)
        self.assertEqual(task["budget"], {"unit": "launches", "max_launches": 1})
        self.assertEqual(task["answer"], 42)

    def test_explicit_overrides(self):
        task = pl.make_task(
            task_id="T-2", run_id="RUN-2", prompt="x", answer=7,
            client_id="opencode-cli-b", attempt_id="T-2-a9", plan_id="PL-X",
            step_id="ST-9", leader_task_id="T-LEAD")
        self.assertEqual(task["leader_task_id"], "T-LEAD")
        self.assertEqual(task["attempt_id"], "T-2-a9")
        self.assertEqual(task["client_id"], "opencode-cli-b")
        self.assertEqual(task["plan_id"], "PL-X")
        self.assertEqual(task["step_id"], "ST-9")


class TestArtifactPrompt(unittest.TestCase):
    def test_prompt_is_single_line_and_carries_json_object(self):
        task = pl.make_task(task_id="T-1", run_id="RUN-1",
                            prompt="Compute 42", answer=42)
        prompt = pl.artifact_prompt(task)

        self.assertNotIn("\n", prompt)
        self.assertNotIn("\r", prompt)
        self.assertIn("T-1", prompt)
        self.assertIn("RUN-1", prompt)
        self.assertIn("Compute 42", prompt)
        objects = list(support.extract_json_objects(prompt))
        self.assertEqual(len(objects), 1)
        obj = objects[0]
        self.assertEqual(obj["schema"], "agenthub.client-integration.artifact/1")
        self.assertEqual(obj["task_id"], "T-1")
        self.assertEqual(obj["run_id"], "RUN-1")
        self.assertEqual(obj["attempt_id"], "T-1-a1")
        self.assertEqual(obj["status"], "OK")
        self.assertEqual(obj["result"]["answer"], 42)

    def test_answer_is_coerced_to_int(self):
        task = pl.make_task(task_id="T-3", run_id="RUN-3",
                            prompt="x", answer="7")
        prompt = pl.artifact_prompt(task)
        obj = list(support.extract_json_objects(prompt))[0]
        self.assertEqual(obj["result"]["answer"], 7)
        self.assertIsInstance(obj["result"]["answer"], int)


class TestCollectSummary(unittest.TestCase):
    def _result(self):
        return {
            "task_id": "T-1",
            "client_id": "opencode-cli",
            "adapter_id": "opencode-cli-adapter",
            "final_status": "RESULT_READY",
            "duration_seconds": 1.25,
            "doctor": {"session_id": "ses-1"},
            "polls": [
                {"status": "RUNNING", "reason_code": None},
                {"status": "EXITED", "reason_code": "OK"},
            ],
            "collect_artifacts": {
                "status": "RESULT_READY",
                "data": {"artifacts": [{
                    "path": "artifact.json", "sha256": "abc", "bytes": 10,
                    "verified": True, "schema_match": True, "ignored": "drop me",
                }]},
            },
        }

    def test_flattened_summary(self):
        summary = pl.collect_summary(self._result())
        self.assertEqual(summary, {
            "task_id": "T-1",
            "client_id": "opencode-cli",
            "adapter_id": "opencode-cli-adapter",
            "final_status": "RESULT_READY",
            "reason_code": "OK",
            "reconcile_status": None,
            "reconcile_reason_code": None,
            "session_id": "ses-1",
            "artifacts": [{
                "path": "artifact.json", "sha256": "abc", "bytes": 10,
                "verified": True, "schema_match": True,
            }],
            "duration_seconds": 1.25,
        })

    def test_reconcile_fields_are_flattened(self):
        result = self._result()
        result["reconcile"] = {"status": "EXITED", "reason_code": "OK"}
        summary = pl.collect_summary(result)
        self.assertEqual(summary["reconcile_status"], "EXITED")
        self.assertEqual(summary["reconcile_reason_code"], "OK")

    def test_reason_code_falls_back_to_final_status(self):
        result = self._result()
        result["polls"] = [{"status": "EXITED", "reason_code": None}]
        summary = pl.collect_summary(result)
        self.assertEqual(summary["reason_code"], "RESULT_READY")
        self.assertEqual(summary["artifacts"][0]["path"], "artifact.json")

    def test_empty_polls_and_missing_artifacts(self):
        result = {"task_id": "T-9", "final_status": "FAILED",
                  "polls": [], "collect_artifacts": {}}
        summary = pl.collect_summary(result)
        self.assertEqual(summary["reason_code"], "FAILED")
        self.assertEqual(summary["artifacts"], [])
        self.assertIsNone(summary["session_id"])


class TestRunTaskWithStub(unittest.TestCase):
    def setUp(self):
        self.task = pl.make_task(task_id="T-RUN", run_id="RUN-RUN",
                                 prompt="Compute 42", answer=42)

    def _run(self, adapter, **kwargs):
        return pl.run_task(adapter, self.task, install_agent=False,
                           poll_interval=0, **kwargs)

    def test_doctor_blocked_short_circuits(self):
        adapter = StubAdapter(doctor={"status": "BLOCKED",
                                      "reason_code": "CODEX_DISABLED"})
        result = self._run(adapter)
        self.assertEqual(result["final_status"], "BLOCKED")
        self.assertEqual(adapter.calls, ["doctor"])
        self.assertNotIn("collect_artifacts", result)

    def test_prepare_rejected_short_circuits(self):
        adapter = StubAdapter(prepare={"status": "REJECTED",
                                       "reason_code": "INPUT_INVALID"})
        result = self._run(adapter)
        self.assertEqual(result["final_status"], "REJECTED")
        self.assertEqual(adapter.calls, ["doctor", "prepare"])

    def test_start_failed_short_circuits(self):
        adapter = StubAdapter(start={"status": "FAILED",
                                     "reason_code": "PROCESS_NOT_STARTED"})
        result = self._run(adapter)
        self.assertEqual(result["final_status"], "FAILED")
        self.assertEqual(adapter.calls, ["doctor", "prepare", "start"])

    def test_full_lifecycle_with_artifact_upgrade(self):
        adapter = StubAdapter(polls=[
            {"status": "RUNNING", "reason_code": "OK"},
            {"status": "EXITED", "reason_code": "OK"},
        ])
        result = self._run(adapter, poll_attempts=3)

        self.assertEqual(adapter.calls, [
            "doctor", "prepare", "start", "poll", "poll",
            "collect_artifacts", "cleanup",
        ])
        self.assertEqual(result["final_status"], "RESULT_READY")
        self.assertEqual(len(result["polls"]), 2)
        self.assertEqual(result["schema"], "agenthub.client-integration.run-result/1")
        self.assertNotIn("\n", adapter.seen_task["prompt"])
        summary = pl.collect_summary(result)
        self.assertEqual(summary["final_status"], "RESULT_READY")

    def test_verified_artifact_does_not_overwrite_terminal_states(self):
        """A verified artifact must never promote REJECTED/FAILED/CANCELLED/TIMEOUT.

        Real evidence 050726 shows a REJECTED/UNEXPECTED_TOOL_EVENT run whose
        artifact.json is present and hash-verified.  Without this guard the
        run level is falsely promoted to RESULT_READY, hiding the real outcome.
        """
        for terminal in ("REJECTED", "FAILED", "CANCELLED", "TIMEOUT"):
            with self.subTest(terminal=terminal):
                adapter = StubAdapter(
                    polls=[{"status": terminal, "reason_code": "TERMINAL"}],
                    collect={"status": "RESULT_READY", "data": {"artifacts": [{
                        "path": "artifact.json", "verified": True,
                        "sha256": "abc", "bytes": 10, "schema_match": True,
                    }]}},
                )
                result = self._run(adapter)
                self.assertEqual(result["final_status"], terminal)
                self.assertEqual(result["collect_artifacts"]["status"], "RESULT_READY")
                self.assertEqual(
                    pl.collect_summary(result)["final_status"], terminal)

    def test_verified_artifact_still_resolves_unresolved_run(self):
        """Non-terminal runs may still be resolved by a verified artifact."""
        adapter = StubAdapter(
            polls=[{"status": "UNKNOWN", "reason_code": "UNKNOWN_REQUIRES_RECONCILE"}],
            collect={"status": "RESULT_READY", "data": {"artifacts": [{
                "path": "artifact.json", "verified": True,
            }]}},
        )
        adapter.reconcile = lambda task, **kwargs: {
            "status": "UNKNOWN", "reason_code": "UNKNOWN_REQUIRES_RECONCILE", "data": {}}
        result = self._run(adapter)
        self.assertEqual(result["final_status"], "RESULT_READY")

    def test_external_judgement_keeps_custom_prompt_without_answer(self):
        """A blind task keeps its own pre-filled-free prompt and needs no answer."""
        task = pl.make_task(task_id="T-BLIND", run_id="RUN-BLIND",
                            prompt="Compute 17 + 25 without a given answer", answer=0)
        task["external_judgement"] = True
        del task["answer"]
        adapter = StubAdapter(polls=[{"status": "EXITED", "reason_code": "OK"}])
        result = pl.run_task(adapter, task, install_agent=False, poll_interval=0)
        self.assertEqual(adapter.seen_task["prompt"],
                         "Compute 17 + 25 without a given answer")
        self.assertNotIn("answer", adapter.seen_task)


class TestRunCancelDemo(unittest.TestCase):
    def test_cancel_demo_records_no_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = StubAdapter(
                start={"status": "STARTED", "data": {}},
                cancel={"status": "CANCELLED", "data": {}},
                polls=[{"status": "CANCELLED",
                        "data": {"replay_allowed": False}}],
                state_root=tmp)
            task = pl.make_task(task_id="T-CANCEL", run_id="RUN-CANCEL",
                                prompt="Compute 42", answer=42)
            result = pl.run_cancel_demo(adapter, task)

            self.assertEqual(result["schema"], "agenthub.client-integration.cancel-result/1")
            self.assertEqual(result["task_id"], "T-CANCEL")
            self.assertEqual(adapter.calls, [
                "prepare", "start", "cancel", "poll", "cleanup",
            ])
            self.assertIs(result["replay_allowed"], False)
            agent = (Path(tmp) / "runs" / support.run_dir_name(task)
                     / "work" / ".opencode" / "agents" / "ah_worker.md")
            self.assertTrue(agent.exists())


if __name__ == "__main__":
    unittest.main()
