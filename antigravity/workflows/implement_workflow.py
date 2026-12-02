# -*- coding: utf-8 -*-
"""Reusable Antigravity run_workflow script for AgentHub implementation."""
import json
import re

ARTIFACT_SCHEMA = "agenthub.client-integration.artifact/1"
_FORBIDDEN_MODEL_RE = re.compile(r"(?i)(?:^|[/._-])(codex|gpt-\d|o[134]-|openai)(?:$|[/._-])")
_VALID_WORKSPACES = ("inherit", "branch", "share")

_GEMINI_CLAUDE_TO_TIER = {
    "inherit": "inherit",
    "flash_lite": "flash_lite",
    "flash": "flash",
    "pro": "pro",
    "gemini-3.8-flash-high": "flash",
    "gemini-4-hydrogen": "flash",
    "gemini-4-neon": "flash",
    "gemini-4-argon": "flash",
    "gemini-4-carbon": "pro",
    "gemini-pro-orchestrator": "pro",
    "claude-sonnet-5-5": "flash",
    "claude-sonnet-5-5-medium": "flash",
    "claude-opus-5-5": "pro",
    "claude-opus-5-5-medium": "pro",
}


def resolve_workflow_model(raw_model):
    """Validate configurable Gemini/Claude model and map to run_workflow tier."""
    model_id = str(raw_model or "flash").strip()
    if not model_id:
        model_id = "flash"
    if _FORBIDDEN_MODEL_RE.search(model_id):
        raise ValueError("CODEX_DISABLED: forbidden model '%s'" % model_id)
    if model_id in _GEMINI_CLAUDE_TO_TIER:
        return model_id, _GEMINI_CLAUDE_TO_TIER[model_id]
    lowered = model_id.lower()
    if "opus" in lowered or "orchestrator" in lowered or "carbon" in lowered:
        return model_id, "pro"
    if "lite" in lowered:
        return model_id, "flash_lite"
    if "gemini" in lowered or "claude" in lowered:
        return model_id, "flash"
    raise ValueError("MODEL_INVALID: unsupported model '%s'" % model_id)


task_id = str(args.get("task_id", "TASK-IMPL-001"))
run_id = str(args.get("run_id", "RUN-IMPL-001"))
specification = str(args.get("specification", "")).strip()
if not specification:
    raise ValueError("INPUT_INVALID: args['specification'] is required")

target_modules = list(args.get("target_modules") or ["module.py"])
output_dir = str(args.get("output_dir", "outputs")).strip() or "outputs"
effort = str(args.get("effort", "medium")).strip() or "medium"
workspace_mode = str(args.get("workspace", "inherit")).strip() or "inherit"
if workspace_mode not in _VALID_WORKSPACES:
    raise ValueError("INPUT_INVALID: unsupported workspace '%s'" % workspace_mode)

requested_model, agent_tier = resolve_workflow_model(args.get("model", "flash"))
log("implement_workflow start:", task_id, run_id, "model=", requested_model, "tier=", agent_tier)

phase("Plan")
plan_schema = {
    "type": "object",
    "required": ["modules", "notes"],
    "properties": {
        "modules": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["path", "responsibilities"],
                "properties": {
                    "path": {"type": "string"},
                    "responsibilities": {"type": "string"},
                },
            },
        },
        "notes": {"type": "string"},
    },
}
plan = await agent(
    (
        "Plan implementation for AgentHub task %s (run %s).\n"
        "Requested model=%s (effort=%s). Zero credential access; write outputs strictly under %s/.\n"
        "Specification: %s\n"
        "Target modules: %s"
    ) % (task_id, run_id, requested_model, effort, output_dir, specification, ", ".join(target_modules)),
    schema=plan_schema,
    role="Implementation planner",
    model=agent_tier,
)
log("Planned %d module(s)" % len(plan["modules"]))

phase("Implement")
impl_item_schema = {
    "type": "object",
    "required": ["module", "output_path", "status", "summary"],
    "properties": {
        "module": {"type": "string"},
        "output_path": {"type": "string"},
        "status": {"type": "string", "enum": ["OK", "FAILED"]},
        "summary": {"type": "string"},
    },
}


def build_impl_agent(item):
    mod_path = item["path"]
    resp = item["responsibilities"]
    return agent(
        (
            "Implement module %s for task %s (run %s).\n"
            "Write clean, well-typed code strictly to %s/%s.\n"
            "Do not read credentials, cookies, tokens, or modify ~/.gemini.\n"
            "Specification: %s\n"
            "Module responsibilities: %s"
        ) % (mod_path, task_id, run_id, output_dir, mod_path, specification, resp),
        schema=impl_item_schema,
        role="Implement %s" % mod_path,
        workspace=workspace_mode,
        model=agent_tier,
    )


impl_results = await parallel(plan["modules"], build_impl_agent)
for res in impl_results:
    log("Implemented:", res["output_path"], res["status"])

phase("Verify & Artifact")
artifact_schema = {
    "type": "object",
    "required": ["schema", "task_id", "run_id", "attempt_id", "status", "files"],
    "properties": {
        "schema": {"type": "string"},
        "task_id": {"type": "string"},
        "run_id": {"type": "string"},
        "attempt_id": {"type": "string"},
        "status": {"type": "string", "enum": ["OK", "FAILED"]},
        "files": {"type": "array", "items": {"type": "string"}},
    },
}
artifact_report = await agent(
    (
        "Verify all implemented files under %s/ for task %s (run %s) and write %s/artifact.json "
        "with schema=%s, task_id=%s, run_id=%s, attempt_id=%s-a1, role=implement, status=OK, "
        "model=%s, files=%s.\n"
        "Implementation results: %s"
    ) % (
        output_dir,
        task_id,
        run_id,
        output_dir,
        ARTIFACT_SCHEMA,
        task_id,
        run_id,
        task_id,
        requested_model,
        json.dumps([r["module"] for r in impl_results]),
        json.dumps(impl_results),
    ),
    schema=artifact_schema,
    role="Verify implementation artifact",
    model=agent_tier,
)
log("Artifact verified:", artifact_report["status"], artifact_report["schema"])
print(json.dumps({"workflow": "implement", "requested_model": requested_model, "tier": agent_tier, "results": impl_results, "artifact": artifact_report}))
