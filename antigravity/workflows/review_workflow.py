# -*- coding: utf-8 -*-
"""Reusable Antigravity run_workflow script for AgentHub code review."""
import json
import re

ARTIFACT_SCHEMA = "agenthub.client-integration.artifact/1"
_FORBIDDEN_MODEL_RE = re.compile(r"(?i)(?:^|[/._-])(codex|gpt-\d|o[134]-|openai)(?:$|[/._-])")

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
    model_id = str(raw_model or "claude-sonnet-5-5").strip()
    if not model_id:
        model_id = "claude-sonnet-5-5"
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


task_id = str(args.get("task_id", "TASK-REV-001"))
run_id = str(args.get("run_id", "RUN-REV-001"))
target_files = list(args.get("target_files") or ["module.py", "test_module.py"])
review_angles = list(args.get("review_angles") or ["correctness", "edge-cases", "security-hygiene", "test-coverage"])
output_dir = str(args.get("output_dir", "outputs")).strip() or "outputs"
effort = str(args.get("effort", "medium")).strip() or "medium"

requested_model, agent_tier = resolve_workflow_model(args.get("model", "claude-sonnet-5-5"))
log("review_workflow start:", task_id, run_id, "model=", requested_model, "tier=", agent_tier)

phase("Parallel Review")
angle_schema = {
    "type": "object",
    "required": ["angle", "approved", "highest_severity", "findings"],
    "properties": {
        "angle": {"type": "string"},
        "approved": {"type": "boolean"},
        "highest_severity": {"type": "string", "enum": ["none", "info", "low", "medium", "high", "critical"]},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["file", "severity", "detail"],
                "properties": {
                    "file": {"type": "string"},
                    "severity": {"type": "string"},
                    "detail": {"type": "string"},
                },
            },
        },
    },
}


def build_review_agent(angle):
    return agent(
        (
            "Review files [%s] from angle '%s' for task %s (run %s, requested_model=%s, effort=%s).\n"
            "Do not read credentials, cookies, tokens, or modify ~/.gemini.\n"
            "Return concrete findings with file, severity, and remediation detail."
        ) % (", ".join(target_files), angle, task_id, run_id, requested_model, effort),
        schema=angle_schema,
        role="Review (%s)" % angle,
        model=agent_tier,
    )


angle_results = await parallel(review_angles, build_review_agent)
for item in angle_results:
    log("Angle:", item["angle"], "approved=", item["approved"], "findings=", len(item["findings"]))

phase("Synthesize")
synth_schema = {
    "type": "object",
    "required": ["schema", "task_id", "run_id", "attempt_id", "status", "approved", "files"],
    "properties": {
        "schema": {"type": "string"},
        "task_id": {"type": "string"},
        "run_id": {"type": "string"},
        "attempt_id": {"type": "string"},
        "status": {"type": "string", "enum": ["OK", "FAILED"]},
        "approved": {"type": "boolean"},
        "files": {"type": "array", "items": {"type": "string"}},
    },
}
overall_approved = all(r["approved"] for r in angle_results)
synth_report = await agent(
    (
        "Consolidate review findings into %s/review.json and %s/artifact.json for task %s (run %s) "
        "with schema=%s, task_id=%s, run_id=%s, attempt_id=%s-a1, role=review, status=OK, "
        "model=%s, approved=%s, files=[\"review.json\"].\n"
        "Angle findings: %s"
    ) % (
        output_dir,
        output_dir,
        task_id,
        run_id,
        ARTIFACT_SCHEMA,
        task_id,
        run_id,
        task_id,
        requested_model,
        str(overall_approved).lower(),
        json.dumps(angle_results),
    ),
    schema=synth_schema,
    role="Synthesize code review",
    model=agent_tier,
)
log("Review synthesized:", synth_report["status"], "approved=", synth_report["approved"])
print(json.dumps({"workflow": "review", "requested_model": requested_model, "tier": agent_tier, "angles": angle_results, "artifact": synth_report}))
