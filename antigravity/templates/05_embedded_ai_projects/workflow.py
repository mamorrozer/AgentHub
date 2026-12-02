# -*- coding: utf-8 -*-
"""Reusable Dynamic Workflow: Embedded AI Projects (TinyML / Edge NPU)."""
import json

ARTIFACT_SCHEMA = "agenthub.client-integration.artifact/1"

task_id = str(args.get("task_id", "TASK-EMBAI-001"))
run_id = str(args.get("run_id", "RUN-EMBAI-001"))
model_spec = str(args["model_spec"]).strip()
target_mcu = str(args["target_mcu"]).strip()
sram_kb = int(args.get("sram_kb", 256))
output_dir = str(args.get("output_dir", "outputs")).strip() or "outputs"

phase("Memory & Operator Budget")
budget_schema = {
    "type": "object",
    "required": ["fits_sram", "peak_arena_kb", "unsupported_ops", "pipeline_path", "budget_path"],
    "properties": {
        "fits_sram": {"type": "boolean"},
        "peak_arena_kb": {"type": "number"},
        "unsupported_ops": {"type": "array", "items": {"type": "string"}},
        "pipeline_path": {"type": "string"},
        "budget_path": {"type": "string"},
    },
}
budget = await agent(
    f"Design embedded AI pipeline for {target_mcu} (SRAM limit {sram_kb} KB). Model spec: {model_spec}. "
    f"Write pre/post-processing + int8 quantization helper to {output_dir}/infer_pipeline.py and memory budget JSON "
    f"to {output_dir}/budget_report.json. Do not access credentials.",
    schema=budget_schema,
    role="Embedded AI architect",
    model="pro",
)

phase("Quantization Parity Test")
test_schema = {
    "type": "object",
    "required": ["passed", "max_abs_err", "test_path"],
    "properties": {
        "passed": {"type": "boolean"},
        "max_abs_err": {"type": "number"},
        "test_path": {"type": "string"},
    },
}
test_res = await agent(
    f"Using compact budget ref {json.dumps(budget)}, write host parity unit tests at {output_dir}/test_infer_pipeline.py "
    "checking int8 quantization bounds and SRAM guardrails, run them, and report max_abs_err.",
    schema=test_schema,
    role="Embedded AI tester",
    model="flash",
)

phase("Independent Review & Artifact")
rev_schema = {
    "type": "object",
    "required": ["approved", "artifact_path"],
    "properties": {
        "approved": {"type": "boolean"},
        "artifact_path": {"type": "string"},
    },
}
rev = await agent(
    f"Review Embedded AI refs budget={json.dumps(budget)} test={json.dumps(test_res)}. "
    f"Write {output_dir}/review.json and {output_dir}/artifact.json with schema={ARTIFACT_SCHEMA}, "
    f"task_id={task_id}, run_id={run_id}, attempt_id={task_id}-a1, status=OK.",
    schema=rev_schema,
    role="Embedded AI reviewer",
    model="pro",
)
print(json.dumps({"workflow": "embedded_ai_projects", "budget": budget, "test": test_res, "review": rev}))
