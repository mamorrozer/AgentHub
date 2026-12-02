"""Mainline state-machine tests.

The bridge used here is a TEST-ONLY double that runs the real command and
 hashes real files.  It is injected into sys.modules only inside these tests;
 production runs always use personal/workers/bridge.py (real Host Broker).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personal import core  # noqa: E402


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class StubBridge:
    """Test-only bridge: real subprocess, real files, no fabricated artifacts."""

    def __init__(self):
        self.calls = []
        self.fail_artifact_step = None
        self.lie_about_artifacts = False
        self.uncertain_step = None

    def execute_step(self, request: dict) -> dict:
        self.calls.append(request)
        if request["step_id"] == self.uncertain_step:
            return {"status": "UNCERTAIN", "reason_code": "TEST_UNCERTAIN"}
        proc = subprocess.run(request["command"], cwd=request["cwd"], capture_output=True,
                              text=True, timeout=request.get("timeout_seconds", 60))
        artifacts = []
        project = Path(request["project"])
        for rel in request["expected_artifacts"]:
            path = project / rel
            if path.is_file():
                artifacts.append({"path": rel, "sha256": _sha(path)})
        if request["step_id"] == self.fail_artifact_step:
            artifacts = []
        if request["step_id"] == self.fail_artifact_step and self.lie_about_artifacts:
            status = "RESULT_READY"  # deliberately lying; mainline must still reject
        else:
            status = "RESULT_READY" if proc.returncode == 0 and artifacts else "REJECTED"
        return {
            "status": status,
            "reason_code": "TEST_OK" if status == "RESULT_READY" else "TEST_FAILED",
            "artifacts": artifacts,
            "stdout_sha256": hashlib.sha256(proc.stdout.encode()).hexdigest(),
            "stderr_sha256": hashlib.sha256(proc.stderr.encode()).hexdigest(),
            "launch_fact": {"sha256": "a" * 64},
            "outcome_fact": {"sha256": "b" * 64},
        }


def install_stub(stub: StubBridge):
    module = types.ModuleType("personal.workers.bridge")
    module.execute_step = stub.execute_step
    sys.modules["personal.workers.bridge"] = module
    return module


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name) / "demo"
        core.project_init(self.project, "实现一个可复用计算器模块并配齐测试")
        core.plan_configure(self.project, ["local"], 2, 60, 8)
        self.stub = StubBridge()
        install_stub(self.stub)

    def tearDown(self):
        sys.modules.pop("personal.workers.bridge", None)
        self.tmp.cleanup()

    def events(self):
        return [json.loads(line) for line in (self.project / core.STATE_NAME / "events.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_full_dag_completes_and_review_gate(self):
        result = core.dispatch(self.project)
        self.assertEqual(result["status"], "COMPLETED_REVIEW_REQUIRED", result)
        state = core.load_state(self.project)
        self.assertTrue(all(s["status"] == "COMPLETED" for s in state["steps"]))
        self.assertEqual(state["review"]["status"], "REVIEW_REQUIRED")
        self.assertEqual(state["review"]["local_conclusion"], "ACCEPTED")
        self.assertEqual(state["budget"]["used"], 6)
        self.assertEqual(state["budget"]["reserved"], 0)
        ev = self.events()
        launches = [e["step_id"] for e in ev if e["kind"] == "STEP_LAUNCH"]
        self.assertEqual(launches[0], "STEP-01")
        self.assertLess(launches.index("STEP-04"), launches.index("STEP-05"))
        self.assertTrue((self.project / "results" / "FINAL_DELIVERY.md").is_file())

    def test_missing_artifact_never_succeeds(self):
        self.stub.fail_artifact_step = "STEP-02"
        self.stub.lie_about_artifacts = True
        result = core.dispatch(self.project)
        self.assertEqual(result["status"], "PARTIAL")
        state = core.load_state(self.project)
        step2 = next(s for s in state["steps"] if s["step_id"] == "STEP-02")
        self.assertEqual(step2["status"], "FAILED")
        # The bridge claimed RESULT_READY; mainline must independently fail closed.
        self.assertEqual(step2["reason_code"], "ARTIFACT_MISSING")
        self.assertEqual(state["review"]["status"], "PENDING")

    def test_uncertain_is_not_auto_replayed(self):
        self.stub.uncertain_step = "STEP-01"
        core.dispatch(self.project)
        first = len(self.stub.calls)
        core.dispatch(self.project)
        self.assertEqual(len(self.stub.calls), first)
        state = core.load_state(self.project)
        step1 = next(s for s in state["steps"] if s["step_id"] == "STEP-01")
        self.assertEqual(step1["status"], "UNCERTAIN")
        with self.assertRaises(ValueError):
            core.reconcile_manual(self.project, "STEP-01", "", "")

    def test_pause_stop_and_recovery(self):
        core.set_control(self.project, "pause")
        core.dispatch(self.project)
        self.assertEqual(len(self.stub.calls), 0)
        core.set_control(self.project, "resume")
        core.dispatch(self.project)
        self.assertGreater(len(self.stub.calls), 0)

    def test_review_requires_bound_evidence(self):
        with self.assertRaises(ValueError):
            core.apply_review(self.project, "ACCEPTED", None)
        core.dispatch(self.project)
        state = core.load_state(self.project)
        artifact_hash = state["steps"][1]["artifacts"][0]["sha256"]
        evidence = self.project / "external-review.json"
        evidence.write_text(json.dumps({
            "schema": "ah-plan-review-evidence/1",
            "artifact_sha256": artifact_hash,
            "reviewer": {"id": "independent-reviewer", "kind": "human"},
            "review": {"conclusion": "ACCEPTED", "notes": "实际复验"},
        }, ensure_ascii=False), encoding="utf-8")
        result = core.apply_review(self.project, "ACCEPTED", evidence)
        self.assertEqual(result["status"], "ACCEPTED")
        self.assertEqual(core.load_state(self.project)["review"]["status"], "ACCEPTED")


if __name__ == "__main__":
    unittest.main()
