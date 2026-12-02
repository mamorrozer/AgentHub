# -*- coding: utf-8 -*-
"""Reusable Antigravity run_workflow script for AgentHub testing."""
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


task_id = str(args.get("task_id", "TASK-TEST-001"))
run_id = str(args.get("run_id", "RUN-TEST-001"))
target_modules = list(args.get("target_modules") or ["module.py"])
test_files = list(args.get("test_files") or [("test_%s" % m) for m in target_modules])
output_dir = str(args.get("output_dir", "outputs")).strip() or "outputs"
effort = str(args.get("effort", "medium")).strip() or "medium"
workspace_mode = str(args.get("workspace", "inherit")).strip() or "inherit"
if workspace_mode not in _VALID_WORKSPACES:
    raise ValueError("INPUT_INVALID: unsupported workspace '%s'" % workspace_mode)

requested_model, agent_tier = resolve_workflow_model(args.get("model", "flash"))
log("test_workflow start:", task_id, run_id, "model=", requested_model, "tier=", agent_tier)

phase("Discover Targets")
discovery_schema = {
    "type": "object",
    "required": ["pairs"],
    "properties": {
        "pairs": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["target_module", "test_file", "focus_cases"],
                "properties": {
                    "target_module": {"type": "string"},
                    "test_file": {"type": "string"},
                    "focus_cases": {"type": "string"},
                },
            },
        }
    },
}
discovered = await agent(
    (
        "Map target modules [%s] to test files [%s] for task %s (run %s, model=%s, effort=%s). "
        "Identify key edge cases and error paths without reading credentials or modifying ~/.gemini."
    ) % (", ".join(target_modules), ", ".join(test_files), task_id, run_id, requested_model, effort),
    schema=discovery_schema,
    role="Discover test targets",
    model=agent_tier,
)
log("Discovered %d test target(s)" % len(discovered["pairs"]))

phase("Run Tests")
test_run_schema = {
    "type": "object",
    "required": ["test_file", "tests_run", "failures", "errors", "status"],
    "properties": {
        "test_file": {"type": "string"},
        "tests_run": {"type": "integer"},
        "failures": {"type": "integer"},
        "errors": {"type": "integer"},
        "status": {"type": "string", "enum": ["OK", "FAILED"]},
    },
}


def build_test_agent(pair):
    target_mod = pair["target_module"]
    test_file = pair["test_file"]
    focus = pair["focus_cases"]
    return agent(
        (
            "Write thorough stdlib unittest cases for %s into %s/%s and execute them for task %s (run %s).\n"
            "Focus cases: %s\n"
            "Report exact tests_run, failures, and errors without skipping or relaxing assertions."
        ) % (target_mod, output_dir, test_file, task_id, run_id, focus),
        schema=test_run_schema,
        role="Test %s" % target_mod,
        workspace=workspace_mode,
        model=agent_tier,
    )


test_results = await parallel(discovered["pairs"], build_test_agent)
for item in test_results:
    log("Test suite:", item["test_file"], "run=", item["tests_run"], "status=", item["status"])

phase("Report")
report_schema = {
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
all_ok = all(r["status"] == "OK" and r["failures"] == 0 and r["errors"] == 0 for r in test_results)
expected_status = "OK" if all_ok else "FAILED"
artifact_report = await agent(
    (
        "Write %s/artifact.json for task %s (run %s) with schema=%s, task_id=%s, run_id=%s, "
        "attempt_id=%s-a1, role=test, status=%s, model=%s, files=%s.\n"
        "Suite outcomes: %s"
    ) % (
        output_dir,
        task_id,
        run_id,
        ARTIFACT_SCHEMA,
        task_id,
        run_id,
        task_id,
        expected_status,
        requested_model,
        json.dumps([r["test_file"] for r in test_results]),
        json.dumps(test_results),
    ),
    schema=report_schema,
    role="Consolidate test report",
    model=agent_tier,
)
log("Test artifact status:", artifact_report["status"])
print(json.dumps({"workflow": "test", "requested_model": requested_model, "tier": agent_tier, "suites": test_results, "artifact": artifact_report}))
