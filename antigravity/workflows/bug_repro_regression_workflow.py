# -*- coding: utf-8 -*-
"""Reusable Dynamic Workflow: Bug Reproduction & Regression Testing."""
import json

ARTIFACT_SCHEMA = "agenthub.client-integration.artifact/1"

task_id = str(args.get("task_id", "TASK-REPRO-001"))
run_id = str(args.get("run_id", "RUN-REPRO-001"))
bug_summary = str(args["bug_summary"]).strip()
target_module = str(args["target_module"]).strip()
output_dir = str(args.get("output_dir", "outputs")).strip() or "outputs"

phase("Reproduce Failure")
repro_schema = {
    "type": "object",
    "required": ["repro_test_path", "reproduced", "failure_signature"],
    "properties": {
        "repro_test_path": {"type": "string"},
        "reproduced": {"type": "boolean"},
        "failure_signature": {"type": "string"},
    },
}
repro = await agent(
    f"Reproduce defect in {target_module}: {bug_summary}. "
    f"Write minimal failing test at {output_dir}/repro_test.py, run it to confirm failure, and report failure signature.",
    schema=repro_schema,
    role="Reproduce bug",
    model="flash",
)

phase("Surgical Repair")
repair_schema = {
    "type": "object",
    "required": ["patched_path", "root_cause", "fix_summary"],
    "properties": {
        "patched_path": {"type": "string"},
        "root_cause": {"type": "string"},
        "fix_summary": {"type": "string"},
    },
}
repair = await agent(
    f"Fix root cause in {target_module} using compact repro ref {json.dumps(repro)}. "
    f"Write patched module and run {repro['repro_test_path']} to confirm it now passes.",
    schema=repair_schema,
    role="Apply surgical fix",
    model="flash",
)

phase("Regression & Artifact")
reg_schema = {
    "type": "object",
    "required": ["all_passed", "regression_path", "artifact_path"],
    "properties": {
        "all_passed": {"type": "boolean"},
        "regression_path": {"type": "string"},
        "artifact_path": {"type": "string"},
    },
}
reg = await agent(
    f"Run regression checks for {repair['patched_path']} and {repro['repro_test_path']}. "
    f"Write {output_dir}/regression.json and {output_dir}/artifact.json with schema={ARTIFACT_SCHEMA}, "
    f"task_id={task_id}, run_id={run_id}, attempt_id={task_id}-a1, status=OK.",
    schema=reg_schema,
    role="Regression verifier",
    model="flash",
)
print(json.dumps({"workflow": "bug_repro_regression", "repro": repro, "repair": repair, "regression": reg}))
