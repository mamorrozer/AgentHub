#!/usr/bin/env python3
"""Execute the synthetic software review/remediation pilot through the public CLI.

The review records are explicitly FIXTURE_REVIEW, not real Agent collaboration.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run_pilot(project, evidence):
    project, evidence = Path(project).resolve(), Path(evidence).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    calls = []

    def cli(*arguments, expect=0):
        command = [sys.executable, str(ROOT / "agenthub.py"), "--project", str(project), *arguments]
        start = time.perf_counter()
        result = subprocess.run(command, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=40, check=False)
        elapsed = time.perf_counter() - start
        index = len(calls) + 1
        target = evidence / ("%02d-%s.json" % (index, arguments[0]))
        text = result.stdout.strip() or result.stderr.strip()
        payload = json.loads(text)
        target.write_text(json.dumps({"command": command, "exit_code": result.returncode,
                                     "elapsed_seconds": elapsed, "stdout": result.stdout,
                                     "stderr": result.stderr, "result": payload},
                                    ensure_ascii=False, indent=2), encoding="utf-8")
        calls.append({"command": list(arguments), "exit_code": result.returncode,
                      "duration_seconds": elapsed, "evidence": str(target), "sha256": digest(target)})
        assert result.returncode == expect, (arguments, result.stdout, result.stderr)
        return payload

    def fixture_review(status, conclusion, filename, findings):
        row = next(s for s in status["steps"] if s["step_id"] == "STEP-02")
        path = evidence / filename
        path.write_text(json.dumps({
            "schema": "ah-plan-review-evidence/1", "plan_id": status["plan"]["plan_id"],
            "plan_sha256": status["plan"]["plan_sha256"], "step_id": "STEP-02",
            "artifact_sha256": row["artifact_sha256"],
            "reviewer": {"id": "independent-reviewer", "display_name": "Synthetic review fixture",
                         "kind": "fixture", "relationship": "INDEPENDENT_REVIEWER"},
            "client_source": "LOCAL_FIXTURE_NO_AGENT", "model_request_parameters": None,
            "review": {"conclusion": conclusion, "notes": "Deterministic synthetic defect workflow fixture",
                       "reviewed_at": datetime.now(timezone.utc).isoformat(), "findings": findings},
            "evidence_semantics": "FIXTURE_REVIEW_NOT_REAL_AGENT_COLLABORATION",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    cli("init")
    cli("doctor")
    cli("plan")
    cli("dry-run")
    # Inject a semantic defect plus a missing test. L0 alone cannot detect this combination.
    source = project / "src" / "pricing.py"
    tests = project / "src" / "test_pricing.py"
    good_source, good_tests = source.read_text(encoding="utf-8"), tests.read_text(encoding="utf-8")
    source.write_text(good_source.replace(" or unit_price < 0", ""), encoding="utf-8")
    tests.write_text(good_tests.replace(", (-1, 1)", ""), encoding="utf-8")
    cli("plan", "--create", "--id", "P-DEFECT-01")
    result = cli("run")
    assert result["status"] == "COMPLETED_WITH_REVIEW_REQUIRED"
    before = cli("status")
    parent_plan = project / "plans" / "P-DEFECT-01" / "PLAN.json"
    parent_sha = digest(parent_plan)
    original_input_sha = digest(parent_plan.parent / "inputs" / "pricing.py")
    rejected = fixture_review(before, "REJECTED", "fixture-rejected.json", [
        {"severity": "P1", "requirement_id": "REQ-03",
         "detail": "total(-1, 1) returns -1; requirement demands ValueError; negative-price test is absent"}])
    cli("review", "--action", "reject", "--step", "STEP-02", "--by", "independent-reviewer",
        "--reason", "REQ-03 negative price regression", "--evidence", str(rejected))
    rejected_state = cli("status")
    assert next(s for s in rejected_state["steps"] if s["step_id"] == "STEP-02")["review_status"] == "REJECTED"
    source.write_text(good_source, encoding="utf-8")
    tests.write_text(good_tests, encoding="utf-8")
    remediation = cli("review", "--action", "remediate", "--step", "STEP-02", "--by", "independent-reviewer",
                      "--reason", "Restore price guard and missing regression test", "--budget", "0")
    child_plan = Path(remediation["plan"])
    child = json.loads(child_plan.read_text(encoding="utf-8"))
    assert child["budget"]["total_launches"] == 0
    assert child["remediation"]["max_attempts"] == 1
    assert digest(parent_plan) == parent_sha
    assert digest(parent_plan.parent / "inputs" / "pricing.py") == original_input_sha
    corrected = cli("run")
    assert corrected["status"] == "COMPLETED_WITH_REVIEW_REQUIRED"
    accepted = fixture_review(cli("status"), "ACCEPTED", "fixture-accepted.json", [])
    cli("review", "--action", "accept", "--step", "STEP-02", "--by", "independent-reviewer",
        "--reason", "Recheck corrected guard and tests", "--evidence", str(accepted))
    final = cli("status")
    assert next(s for s in final["steps"] if s["step_id"] == "STEP-02")["status"] == "ACCEPTED"
    exported = cli("export")
    exported_data = json.loads(Path(exported["json"]).read_text(encoding="utf-8"))
    assert exported_data["statuses"]["CONTENT_REVIEW_STATUS"] == "ACCEPTED"
    assert exported_data["entrypoint"]["actual_agent_collaboration"] == "NOT_RUN"
    # Reload the immutable rejected parent and prove that a second correction cannot be created.
    cli("plan", "--load", str(parent_plan))
    limited = cli("review", "--action", "remediate", "--step", "STEP-02", "--by", "independent-reviewer",
                  "--reason", "Second correction must be refused", expect=2)
    assert "count exhausted" in limited["error"]
    cli("plan", "--load", str(child_plan))
    cli("reconcile")
    out = {"schema": "agenthub.project-pilot/1", "status": "PASS", "project": str(project),
           "commands": calls, "model_launches": 0, "actual_agent_collaboration": "NOT_RUN",
           "review_semantics": "SYNTHETIC_FIXTURE", "os_isolation": "NOT_VERIFIED",
           "parent_plan_sha256": parent_sha, "child_plan_sha256": digest(child_plan),
           "acceptance": {"UNIFIED_ENTRYPOINT_PASS": "PASS", "PROJECT_INITIALIZATION_PASS": "PASS",
                          "REVIEW_REMEDIATION_WORKFLOW_PASS": "PASS_SYNTHETIC_FIXTURE"}}
    (evidence / "PILOT_RESULT.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--evidence", required=True)
    options = parser.parse_args()
    result = run_pilot(options.project, options.evidence)
    print(json.dumps({key: value for key, value in result.items() if key != "commands"}, ensure_ascii=False, indent=2))
