# -*- coding: utf-8 -*-
"""Reusable Dynamic Workflow: Python & General Software Development."""
import json
import re

ARTIFACT_SCHEMA = "agenthub.client-integration.artifact/1"
_FORBIDDEN = re.compile(r"(?i)(?:^|[/._-])(codex|gpt-\d|o[134]-|openai)(?:$|[/._-])")

task_id = str(args.get("task_id", "TASK-PYDEV-001"))
run_id = str(args.get("run_id", "RUN-PYDEV-001"))
specification = str(args["specification"]).strip()
if not specification:
    raise ValueError("INPUT_INVALID: specification required")
target_modules = list(args.get("target_modules") or ["module.py"])
output_dir = str(args.get("output_dir", "outputs")).strip() or "outputs"
is_complex = bool(args.get("complex", False))
workspace_mode = str(args.get("workspace", "inherit")).strip() or "inherit"
if workspace_mode not in {"inherit", "branch", "share"}:
    raise ValueError(f"INPUT_INVALID: unsupported workspace {workspace_mode}")

impl_tier = "pro" if is_complex else "flash"
log("python_general_dev start:", task_id, "tier=", impl_tier, "modules=", target_modules)

phase("Implement Modules")
impl_schema = {
    "type": "object",
    "required": ["module", "output_path", "summary"],
    "properties": {
        "module": {"type": "string"},
        "output_path": {"type": "string"},
        "summary": {"type": "string"},
    },
}
impl_results = await parallel(
    target_modules,
    lambda mod: agent(
        f"Implement {output_dir}/{mod} for {task_id}. Spec: {specification}. "
        "Keep code clean, typed, stdlib-first, and do not access credentials.",
        schema=impl_schema,
        role=f"Implement {mod}",
        workspace=workspace_mode,
        model=impl_tier,
    ),
)

phase("Test & Artifact")
refs = [{"module": r["module"], "path": r["output_path"], "summary": r["summary"]} for r in impl_results]
test_schema = {
    "type": "object",
    "required": ["passed", "test_file", "artifact_path"],
    "properties": {
        "passed": {"type": "boolean"},
        "test_file": {"type": "string"},
        "artifact_path": {"type": "string"},
    },
}
test_res = await agent(
    f"Write and run stdlib unittest cases for artifact refs {json.dumps(refs)} into {output_dir}/test_suite.py, "
    f"and emit {output_dir}/artifact.json with schema={ARTIFACT_SCHEMA}, task_id={task_id}, run_id={run_id}, "
    f"attempt_id={task_id}-a1, status=OK.",
    schema=test_schema,
    role="Verify & package artifact",
    model="flash",
)
log("python_general_dev done:", test_res["passed"], test_res["artifact_path"])
print(json.dumps({"workflow": "python_general_dev", "refs": refs, "test": test_res}))
