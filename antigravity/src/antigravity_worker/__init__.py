# -*- coding: utf-8 -*-
"""Antigravity Native Worker adapter package for AgentHub V1.2."""
from __future__ import annotations

from .adapter import AntigravityCliWorkerAdapter, AntigravityLocalSessionAdapter
from .broker_integration import (
    ARTIFACT_SCHEMA,
    build_antigravity_config,
    build_personal_registry_entry,
    create_antigravity_adapter,
    run_antigravity_task,
    verify_workspace_with_broker,
)
from .commands import (
    build_agentapi_metadata_argv,
    build_agentapi_new_conversation_argv,
    build_agy_cli_argv,
    build_antigravity_environment,
    sanitize_single_line_prompt,
)
from .discovery import DEFAULT_STANDALONE_AGY, discover_antigravity, locate_agy_cli
from .models import AntigravityModelCatalog, DEFAULT_NATIVE_MODEL, KNOWN_MODELS, resolve_model_config
from .parsers import (
    classify_cli_error,
    parse_agentapi_response,
    parse_agy_json,
    parse_agy_stdout,
    parse_agy_stream_json,
    parse_conversation_state,
)
from .routing import (
    ModelRouter,
    ROLE_TO_PROFILE,
    ROUTING_PROFILES,
    build_model_telemetry,
    resolve_route,
)
from .workflows import (
    build_bug_repro_tasks,
    build_embedded_ai_tasks,
    build_embedded_testing_tasks,
    build_implement_task,
    build_review_task,
    build_test_task,
    build_workflow_tasks,
    make_artifact_ref,
    run_three_stage_workflow,
)

SCHEMA = "agenthub.antigravity-worker/2"

__all__ = [
    "ARTIFACT_SCHEMA",
    "AntigravityCliWorkerAdapter",
    "AntigravityLocalSessionAdapter",
    "AntigravityModelCatalog",
    "DEFAULT_NATIVE_MODEL",
    "DEFAULT_STANDALONE_AGY",
    "KNOWN_MODELS",
    "ModelRouter",
    "ROLE_TO_PROFILE",
    "ROUTING_PROFILES",
    "SCHEMA",
    "build_agentapi_metadata_argv",
    "build_agentapi_new_conversation_argv",
    "build_agy_cli_argv",
    "build_antigravity_config",
    "build_antigravity_environment",
    "build_bug_repro_tasks",
    "build_embedded_ai_tasks",
    "build_embedded_testing_tasks",
    "build_implement_task",
    "build_model_telemetry",
    "build_personal_registry_entry",
    "build_review_task",
    "build_test_task",
    "build_workflow_tasks",
    "classify_cli_error",
    "create_antigravity_adapter",
    "discover_antigravity",
    "locate_agy_cli",
    "make_artifact_ref",
    "parse_agentapi_response",
    "parse_agy_json",
    "parse_agy_stdout",
    "parse_agy_stream_json",
    "parse_conversation_state",
    "resolve_model_config",
    "resolve_route",
    "run_antigravity_task",
    "run_three_stage_workflow",
    "sanitize_single_line_prompt",
    "verify_workspace_with_broker",
]
