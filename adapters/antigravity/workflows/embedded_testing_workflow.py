# -*- coding: utf-8 -*-
"""Reusable Dynamic Workflow: Embedded Software Testing (artifact-ref handoff)."""
import json
import re

ARTIFACT_SCHEMA = "agenthub.client-integration.artifact/1"
_FORBIDDEN = re.compile(r"(?i)(?:^|[/._-])(codex|gpt-\d|o[134]-|openai)(?:$|[/._-])")

def _tier(model_name, default="flash"):
    m = str(model_name or default).strip()
    if _FORBIDDEN.search(m):
        raise ValueError(f"CODEX_DISABLED: {m}")
    if m in {"flash_lite", "flash", "pro", "inherit"}:
        return m
    return "pro" if ("opus" in m.lower() or "carbon" in m.lower()) else "flash"

task_id = str(args.get("task_id", "TASK-EMB-TEST-001"))
run_id = str(args.get("run_id", "RUN-EMB-TEST-001"))
target_mcu = str(args["target_mcu"])
source_files = list(args["source_files"])
output_dir = str(args.get("output_dir", "outputs")).strip() or "outputs"
test_tier = _tier(args.get("test_model", "flash"))
review_tier = _tier(args.get("review_model", "flash"))

log("embedded_testing start:", task_id, target_mcu, source_files)

phase("Analyze Boundaries")
plan_schema = {
    "type": "object",
    "required": ["cases", "mock_interfaces"],
    "properties": {
        "cases": {"type": "array", "items": {"type": "string"}},
        "mock_interfaces": {"type": "array", "items": {"type": "string"}},
    },
}
plan = await agent(
    f"Inspect embedded sources {source_files} for {target_mcu}. "
    "List critical ISR, DMA, buffer-wrap, and timeout boundary test cases and mock HAL interfaces. "
    "Do not access credentials or flash hardware.",
    schema=plan_schema,
    role="Embedded boundary analyst",
    model=test_tier,
)

phase("Generate & Run Host Harness")
harness_schema = {
    "type": "object",
    "required": ["harness_path", "report_path", "passed", "summary"],
    "properties": {
        "harness_path": {"type": "string"},
        "report_path": {"type": "string"},
        "passed": {"type": "boolean"},
        "summary": {"type": "string"},
    },
}
harness_res = await agent(
    f"Create host-side unit test harness at {output_dir}/emb_test_harness.py and run it. "
    f"Write test report JSON to {output_dir}/emb_test_report.json. "
    f"Boundary cases: {json.dumps(plan['cases'])}. Mocks: {json.dumps(plan['mock_interfaces'])}.",
    schema=harness_schema,
    role="Embedded test runner",
    model=test_tier,
)

phase("Independent Review & Artifact")
rev_schema = {
    "type": "object",
    "required": ["approved", "gaps", "artifact_path"],
    "properties": {
        "approved": {"type": "boolean"},
        "gaps": {"type": "array", "items": {"type": "string"}},
        "artifact_path": {"type": "string"},
    },
}
# Pass only compact artifact ref instead of full history
ref = {"harness": harness_res["harness_path"], "report": harness_res["report_path"], "summary": harness_res["summary"]}
rev = await agent(
    f"Review embedded test artifact ref {json.dumps(ref)} against {source_files}. "
    f"Write {output_dir}/review.json and {output_dir}/artifact.json with schema={ARTIFACT_SCHEMA}, "
    f"task_id={task_id}, run_id={run_id}, attempt_id={task_id}-a1, status=OK.",
    schema=rev_schema,
    role="Embedded test reviewer",
    model=review_tier,
)
log("embedded_testing done:", rev["approved"], rev["artifact_path"])
print(json.dumps({"workflow": "embedded_software_testing", "harness": harness_res, "review": rev}))
