"""Run a synthetic local review pilot. Never executes the project's source files."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ENTRY = Path(__file__).resolve().parents[1] / "agenthub.py"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    args = parser.parse_args()
    workspace = Path(args.workspace).resolve()
    if workspace.exists() and any(workspace.iterdir()):
        raise ValueError("pilot workspace must be empty")
    workspace.mkdir(parents=True, exist_ok=True)
    results = {"scope": "SYNTHETIC_ONLY", "project_code_executed": False, "scenarios": {}}
    for scenario in ("accept", "reject"):
        project = workspace / scenario
        transcript = []
        def command(*args, expected=0):
            run = subprocess.run([sys.executable, "-B", str(ENTRY), "--project", str(project), *args],
                                 capture_output=True, text=True, encoding="utf-8")
            transcript.append({"args": list(args), "exit": run.returncode,
                               "stdout": run.stdout, "stderr": run.stderr})
            if run.returncode != expected:
                raise RuntimeError("unexpected exit: %s" % transcript[-1])
            return json.loads(run.stdout)
        command("init")
        first = command("run")
        rows = {row["step_id"]: row for row in first["steps"]}
        assert rows["STEP-02"]["status"] == "COMPLETED_REVIEW_REQUIRED"
        assert rows["STEP-03"]["status"] == "PENDING"
        decision = scenario.upper()
        evidence = {"plan_id": first["plan"]["plan_id"], "step_id": "STEP-02",
                    "attempt_id": rows["STEP-02"]["attempt_id"],
                    "artifact_sha256": rows["STEP-02"]["artifact_sha256"],
                    "conclusion": decision, "findings": [] if scenario == "accept" else ["SYNTHETIC-01"],
                    "review_note": "synthetic pilot decision"}
        evidence_path = project / "synthetic_review.json"
        evidence_path.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        command("review", "--action", "human-" + scenario, "--step", "STEP-02",
                "--by", "synthetic-operator", "--reason", "synthetic pilot",
                "--evidence", str(evidence_path))
        second = command("run", expected=0 if scenario == "accept" else 2)
        final = {row["step_id"]: row["status"] for row in second["steps"]}
        if scenario == "accept":
            assert final == {"STEP-01": "COMPLETED", "STEP-02": "HUMAN_ACCEPTED", "STEP-03": "COMPLETED"}
            assert second["execution"]["steps_executed"] == 1
        else:
            assert final["STEP-02"] == "FAILED" and final["STEP-03"] == "BLOCKED_BY_DEPENDENCY"
        command("export")
        results["scenarios"][scenario] = {"initial": {k: v["status"] for k, v in rows.items()},
                                          "final": final, "transcript": transcript}
    results["remediation_revalidation"] = "NOT_IMPLEMENTED"
    (workspace / "PILOT_RESULTS.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps({"status": "PARTIAL", "results": str(workspace / "PILOT_RESULTS.json"),
                      "remediation_revalidation": "NOT_IMPLEMENTED"}, indent=2))


if __name__ == "__main__":
    main()
