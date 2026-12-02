# -*- coding: utf-8 -*-
"""Schemas, constants, and policy definitions for the AgentHub Planner."""
from __future__ import annotations

from typing import Any

PROJECT_INDEX_SCHEMA = "agenthub.planner.project-index/1"
REQUIREMENT_ANALYSIS_SCHEMA = "agenthub.planner.requirement-analysis/1"
PLAN_SCHEMA = "agenthub.planner.plan/1"
INCREMENTAL_DIFF_SCHEMA = "agenthub.planner.incremental-diff/1"

FORBIDDEN_MODEL_PREFIXES = ("codex", "gpt-", "o1", "o3", "o4", "openai")
OPUS_MARKER = "opus"
ALLOWED_AGENTS = frozenset({"local", "antigravity", "doubao"})
ALLOWED_MODES = frozenset({"review_first", "auto_execute"})
ALLOWED_APPROVAL_STATUSES = frozenset({"PENDING_APPROVAL", "APPROVED", "AUTO_APPROVED", "EXECUTED"})

LOCAL_ROLE_ARTIFACTS: dict[str, list[str]] = {
    "requirements": ["inputs/requirements.json"],
    "verify": [
        "results/test_results.json",
        "results/test_stdout.log",
        "results/test_stderr.log",
    ],
    "review": ["results/review.json", "results/review_evidence.json"],
    "summarize": ["results/FINAL_DELIVERY.md"],
    "asset_verify": ["results/imported_assets.json"],
}

PLAN_JSON_SCHEMA: dict[str, Any] = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "AgentHub Intelligent Project Plan",
    "type": "object",
    "required": [
        "schema",
        "plan_id",
        "created_at",
        "mode",
        "approval_status",
        "project_dir",
        "goal",
        "matched_workflow",
        "analysis",
        "project_index_summary",
        "planner_telemetry",
        "execution_policy",
        "topology",
        "tasks",
    ],
    "properties": {
        "schema": {"type": "string", "const": PLAN_SCHEMA},
        "plan_id": {"type": "string", "minLength": 1},
        "created_at": {"type": "string", "minLength": 1},
        "mode": {"type": "string", "enum": ["review_first", "auto_execute"]},
        "approval_status": {
            "type": "string",
            "enum": ["PENDING_APPROVAL", "APPROVED", "AUTO_APPROVED", "EXECUTED"],
        },
        "project_dir": {"type": "string", "minLength": 1},
        "goal": {"type": "string", "minLength": 1},
        "matched_workflow": {
            "type": "object",
            "required": ["template_id", "title", "match_score", "match_reasons", "adaptations"],
            "properties": {
                "template_id": {"type": "string"},
                "title": {"type": "string"},
                "match_score": {"type": "number"},
                "match_reasons": {"type": "array", "items": {"type": "string"}},
                "adaptations": {
                    "type": "object",
                    "required": ["added_steps", "removed_steps", "modified_steps"],
                },
            },
        },
        "analysis": {"type": "object"},
        "project_index_summary": {"type": "object"},
        "planner_telemetry": {"type": "object"},
        "execution_policy": {
            "type": "object",
            "required": [
                "max_parallel",
                "total_launch_budget",
                "default_timeout_seconds",
                "paid_overage_enabled",
            ],
            "properties": {
                "max_parallel": {"type": "integer", "minimum": 1, "maximum": 4},
                "total_launch_budget": {"type": "integer", "minimum": 1},
                "default_timeout_seconds": {"type": "integer", "minimum": 5},
                "paid_overage_enabled": {"type": "boolean", "const": False},
            },
        },
        "topology": {
            "type": "object",
            "required": ["layers", "parallel_groups", "strong_dependencies", "review_steps", "critical_path"],
        },
        "tasks": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": [
                    "step_id",
                    "title",
                    "agent",
                    "role",
                    "task_type",
                    "model",
                    "routing_profile",
                    "prompt",
                    "depends_on",
                    "inputs",
                    "expected_artifacts",
                    "acceptance_criteria",
                    "budget",
                    "timeout_seconds",
                    "parallel_group",
                    "is_review_gate",
                ],
                "properties": {
                    "step_id": {"type": "string", "minLength": 1},
                    "title": {"type": "string", "minLength": 1},
                    "agent": {"type": "string", "enum": ["local", "antigravity", "doubao"]},
                    "role": {"type": "string", "minLength": 1},
                    "task_type": {"type": "string", "minLength": 1},
                    "model": {"type": "string"},
                    "routing_profile": {"type": "string"},
                    "prompt": {"type": "string", "minLength": 1},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "inputs": {"type": "array", "items": {"type": "string"}},
                    "expected_artifacts": {
                        "type": "array",
                        "minItems": 1,
                        "items": {"type": "string"},
                    },
                    "acceptance_criteria": {
                        "type": "array",
                        "minItems": 1,
                        "items": {"type": "string"},
                    },
                    "budget": {
                        "type": "object",
                        "required": ["unit", "max_launches", "cost_tier"],
                    },
                    "timeout_seconds": {"type": "integer", "minimum": 5},
                    "parallel_group": {"type": "string"},
                    "is_review_gate": {"type": "boolean"},
                },
            },
        },
    },
}
