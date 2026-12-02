# -*- coding: utf-8 -*-
"""Reusable Dynamic Workflow: Independent Code Review & Repair."""
import json

ARTIFACT_SCHEMA = "agenthub.client-integration.artifact/1"

task_id = str(args.get("task_id", "TASK-REVREP-001"))
run_id = str(args.get("run_id", "RUN-REVREP-001"))
target_files = list(args["target_files"])
output_dir = str(args.get("output_dir", "outputs")).strip() or "outputs"
auto_repair = bool(args.get("auto_repair", True))

phase("Parallel Independent Review")
finding_schema = {
    "type": "object",
    "required": ["file", "approved", "findings"],
    "properties": {
        "file": {"type": "string"},
        "approved": {"type": "boolean"},
        "findings": {"type": "array", "items": {"type": "string"}},
    },
}
reviews = await parallel(
    target_files,
    lambda path: agent(
        f"Review {path} strictly for correctness, edge cases, security hygiene, and resource leaks. "
        "Do not inspect credentials. Return concise findings only.",
        schema=finding_schema,
        role=f"Review {path}",
        model="pro",
    ),
)

actionable = [r for r in reviews if not r["approved"] and r["findings"]]
log("Review actionable files:", len(actionable))

repairs = []
if auto_repair and actionable:
    phase("Targeted Repair")
    repair_schema = {
        "type": "object",
        "required": ["file", "fixed", "summary"],
        "properties": {
            "file": {"type": "string"},
            "fixed": {"type": "boolean"},
            "summary": {"type": "string"},
        },
    }
    repairs = await parallel(
        actionable,
        lambda item: agent(
            f"Apply minimal surgical fixes to {item['file']} for findings: {json.dumps(item['findings'])}. "
            "Run relevant unit tests and report summary.",
            schema=repair_schema,
            role=f"Repair {item['file']}",
            model="flash",
        ),
    )

phase("Emit Review & Artifact")
summary_schema = {
    "type": "object",
    "required": ["review_path", "artifact_path", "status"],
    "properties": {
        "review_path": {"type": "string"},
        "artifact_path": {"type": "string"},
        "status": {"type": "string"},
    },
}
out = await agent(
    f"Write {output_dir}/review.json with reviews={json.dumps(reviews)} and repairs={json.dumps(repairs)}, "
    f"and {output_dir}/artifact.json with schema={ARTIFACT_SCHEMA}, task_id={task_id}, run_id={run_id}, "
    f"attempt_id={task_id}-a1, status=OK.",
    schema=summary_schema,
    role="Package review artifact",
    model="flash",
)
print(json.dumps({"workflow": "code_review_repair", "reviews": reviews, "repairs": repairs, "artifact": out}))
