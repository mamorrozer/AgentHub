# -*- coding: utf-8 -*-
"""Reusable AgentHub workflow & artifact-reference handoff builders.

Covers all five everyday engineering workflows:
1. Embedded software testing (``embedded_testing``)
2. Python & general software development (``python_general``)
3. Bug reproduction & regression testing (``bug_repro``)
4. Code review & repair (``code_review_repair``)
5. Embedded AI projects (``embedded_ai``)

Plus backward-compatible TASK33 stage builders (``build_implement_task``,
``build_test_task``, ``build_review_task``, ``build_workflow_tasks``,
``run_three_stage_workflow``).
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .broker_integration import ARTIFACT_SCHEMA, run_antigravity_task
from .routing import resolve_route


def make_artifact_ref(path: str | Path, summary: str, *, role: str = "artifact") -> dict[str, Any]:
    """Create a compact artifact-reference handoff descriptor instead of passing full histories."""
    p = Path(path)
    sha256 = None
    size_bytes = None
    if p.is_file():
        h = hashlib.sha256()
        with p.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                h.update(chunk)
        sha256 = h.hexdigest()
        size_bytes = p.stat().st_size
    return {
        "schema": "agenthub.artifact-ref/1",
        "role": role,
        "path": p.as_posix(),
        "sha256": sha256,
        "bytes": size_bytes,
        "summary": str(summary).strip()[:400],
    }


def _make_stage_task(
    *,
    role: str,
    task_id: str,
    run_id: str,
    step_id: str,
    client_id: str,
    prompt: str,
    expected_artifacts: list[dict[str, Any]],
    routing_profile: str,
    model: str | None = None,
    effort: str | None = None,
    plan_id: str = "PL-ANTIGRAVITY-NATIVE-WF",
    leader_task_id: str | None = None,
    inputs: list[Any] | None = None,
    artifact_refs: list[dict[str, Any]] | None = None,
    mode: str | None = "accept-edits",
    timeout_seconds: int = 120,
    implemented_by_family: str | None = None,
) -> dict[str, Any]:
    resolved = resolve_route(
        routing_profile,
        task={"model": model, "effort": effort} if (model or effort) else None,
        implemented_by_family=implemented_by_family,
    )
    ref_suffix = ""
    if artifact_refs:
        compact = "; ".join(f"{r['role']}:{r['path']} ({r.get('summary','')})" for r in artifact_refs)
        ref_suffix = f" Artifact refs: [{compact}]."
    task: dict[str, Any] = {
        "task_id": task_id,
        "leader_task_id": leader_task_id or task_id,
        "plan_id": plan_id,
        "step_id": step_id,
        "run_id": run_id,
        "attempt_id": f"{task_id}-a1",
        "client_id": client_id,
        "role": role,
        "routing_profile": resolved["routing_profile"],
        "model": resolved["model_id"],
        "prompt": (prompt + ref_suffix).strip(),
        "inputs": list(inputs or []),
        "expected_artifacts": expected_artifacts,
        "real_mode": True,
        "budget": {"unit": "launches", "max_launches": 1},
        "timeout_seconds": int(timeout_seconds),
    }
    if mode and client_id == "antigravity-cli":
        task["mode"] = mode
    if resolved.get("effort"):
        task["effort"] = resolved["effort"]
    return task


def build_implement_task(
    *,
    task_id: str,
    run_id: str,
    specification: str,
    target_module: str = "module.py",
    client_id: str = "antigravity-cli",
    model: str | None = None,
    effort: str | None = None,
    complex_task: bool = False,
    inputs: list[Any] | None = None,
    artifact_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    profile = "complex_coding" if complex_task else "fast_implementation"
    prompt = (
        f"Implementation task {task_id}. Specification: {specification} "
        f"Write clean, well-typed code to outputs/{target_module} and write JSON metadata "
        f"to outputs/artifact.json with schema={ARTIFACT_SCHEMA}, task_id={task_id}, "
        f"run_id={run_id}, attempt_id={task_id}-a1, status=OK."
    )
    return _make_stage_task(
        role="implement",
        task_id=task_id,
        run_id=run_id,
        step_id="STEP-IMPLEMENT",
        client_id=client_id,
        prompt=prompt,
        expected_artifacts=[
            {"path": target_module, "required": True},
            {"path": "artifact.json", "schema": ARTIFACT_SCHEMA, "required": True},
        ],
        routing_profile=profile,
        model=model,
        effort=effort,
        inputs=inputs,
        artifact_refs=artifact_refs,
    )


def build_test_task(
    *,
    task_id: str,
    run_id: str,
    target_module: str = "module.py",
    test_file: str = "test_module.py",
    client_id: str = "antigravity-cli",
    model: str | None = None,
    effort: str | None = None,
    inputs: list[Any] | None = None,
    artifact_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    prompt = (
        f"Testing task {task_id}. Write thorough stdlib unittest cases for {target_module} "
        f"into outputs/{test_file}, execute them, and write JSON report to outputs/artifact.json "
        f"with schema={ARTIFACT_SCHEMA}, task_id={task_id}, run_id={run_id}, "
        f"attempt_id={task_id}-a1, status=OK."
    )
    return _make_stage_task(
        role="test",
        task_id=task_id,
        run_id=run_id,
        step_id="STEP-TEST",
        client_id=client_id,
        prompt=prompt,
        expected_artifacts=[
            {"path": test_file, "required": True},
            {"path": "artifact.json", "schema": ARTIFACT_SCHEMA, "required": True},
        ],
        routing_profile="testing_and_repair",
        model=model,
        effort=effort,
        inputs=inputs,
        artifact_refs=artifact_refs,
    )


def build_review_task(
    *,
    task_id: str,
    run_id: str,
    target_files: list[str],
    client_id: str = "antigravity-cli",
    model: str | None = None,
    effort: str | None = None,
    implemented_by_family: str = "gemini",
    inputs: list[Any] | None = None,
    artifact_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    joined = ", ".join(target_files)
    prompt = (
        f"Independent code review task {task_id}. Review files [{joined}] for correctness, edge cases, "
        f"security hygiene, and test coverage. Write structured JSON findings to "
        f"outputs/review.json and summary to outputs/artifact.json with schema={ARTIFACT_SCHEMA}, "
        f"task_id={task_id}, run_id={run_id}, attempt_id={task_id}-a1, status=OK."
    )
    return _make_stage_task(
        role="review",
        task_id=task_id,
        run_id=run_id,
        step_id="STEP-REVIEW",
        client_id=client_id,
        prompt=prompt,
        expected_artifacts=[
            {"path": "review.json", "required": True},
            {"path": "artifact.json", "schema": ARTIFACT_SCHEMA, "required": True},
        ],
        routing_profile="independent_review",
        model=model,
        effort=effort,
        implemented_by_family=implemented_by_family,
        inputs=inputs,
        artifact_refs=artifact_refs,
        mode="plan" if client_id == "antigravity-cli" else None,
    )


def build_embedded_testing_tasks(
    *,
    run_id: str,
    target_mcu: str,
    source_files: list[str],
    client_id: str = "antigravity-cli",
) -> list[dict[str, Any]]:
    """Template 1: Embedded software host-side unit/HIL-stub testing workflow."""
    joined = ", ".join(source_files)
    return [
        _make_stage_task(
            role="test",
            task_id=f"{run_id}-EMB-HARNESS",
            run_id=run_id,
            step_id="STEP-EMB-HARNESS",
            client_id=client_id,
            routing_profile="testing_and_repair",
            prompt=(
                f"Embedded software testing ({target_mcu}) for [{joined}]. "
                "Generate host-side C/Unity or Python ctypes/mock register harness under outputs/emb_test_harness.py "
                "covering ISR boundary, ring-buffer/DMA bounds, and hardware fault injection; write outputs/artifact.json."
            ),
            expected_artifacts=[
                {"path": "emb_test_harness.py", "required": True},
                {"path": "artifact.json", "schema": ARTIFACT_SCHEMA, "required": True},
            ],
        ),
        build_review_task(
            task_id=f"{run_id}-EMB-REV",
            run_id=run_id,
            target_files=["emb_test_harness.py", *source_files],
            client_id=client_id,
        ),
    ]


def build_bug_repro_tasks(
    *,
    run_id: str,
    bug_summary: str,
    target_module: str = "module.py",
    client_id: str = "antigravity-cli",
) -> list[dict[str, Any]]:
    """Template 3: Bug reproduction -> minimal fix -> regression test."""
    return [
        _make_stage_task(
            role="test",
            task_id=f"{run_id}-REPRO",
            run_id=run_id,
            step_id="STEP-REPRO",
            client_id=client_id,
            routing_profile="testing_and_repair",
            prompt=(
                f"Bug reproduction for {target_module}: {bug_summary}. "
                "Write failing reproduction test outputs/repro_test.py and outputs/artifact.json."
            ),
            expected_artifacts=[
                {"path": "repro_test.py", "required": True},
                {"path": "artifact.json", "schema": ARTIFACT_SCHEMA, "required": True},
            ],
        ),
        _make_stage_task(
            role="repair",
            task_id=f"{run_id}-REPAIR",
            run_id=run_id,
            step_id="STEP-REPAIR",
            client_id=client_id,
            routing_profile="testing_and_repair",
            prompt=(
                f"Repair bug in {target_module} verified by repro_test.py. "
                "Write patched module to outputs/{target_module}, regression report to outputs/regression.json, and outputs/artifact.json."
            ).format(target_module=target_module),
            expected_artifacts=[
                {"path": target_module, "required": True},
                {"path": "regression.json", "required": True},
                {"path": "artifact.json", "schema": ARTIFACT_SCHEMA, "required": True},
            ],
        ),
    ]


def build_embedded_ai_tasks(
    *,
    run_id: str,
    model_spec: str,
    target_mcu: str = "Cortex-M55 / K230",
    client_id: str = "antigravity-cli",
) -> list[dict[str, Any]]:
    """Template 5: Embedded AI quantization, memory-budget check, and inference verification."""
    return [
        _make_stage_task(
            role="complex_coding",
            task_id=f"{run_id}-EMBAI-PLAN",
            run_id=run_id,
            step_id="STEP-EMBAI-EVAL",
            client_id=client_id,
            routing_profile="complex_coding",
            prompt=(
                f"Embedded AI task on {target_mcu}: {model_spec}. "
                "Compute tensor arena RAM/Flash budget and write quantized inference wrapper to outputs/infer_pipeline.py "
                "plus outputs/budget_report.json and outputs/artifact.json."
            ),
            expected_artifacts=[
                {"path": "infer_pipeline.py", "required": True},
                {"path": "budget_report.json", "required": True},
                {"path": "artifact.json", "schema": ARTIFACT_SCHEMA, "required": True},
            ],
        ),
        build_test_task(
            task_id=f"{run_id}-EMBAI-TEST",
            run_id=run_id,
            target_module="infer_pipeline.py",
            test_file="test_infer_pipeline.py",
            client_id=client_id,
        ),
    ]


def build_workflow_tasks(
    *,
    run_id: str,
    specification: str,
    target_module: str = "module.py",
    test_file: str = "test_module.py",
    client_id: str = "antigravity-cli",
    implement_model: str | None = None,
    test_model: str | None = None,
    review_model: str | None = None,
    complex_task: bool = False,
) -> list[dict[str, Any]]:
    """Build the 3-stage implement -> test -> review task sequence using everyday routing."""
    return [
        build_implement_task(
            task_id=f"{run_id}-IMPL",
            run_id=run_id,
            specification=specification,
            target_module=target_module,
            client_id=client_id,
            model=implement_model,
            complex_task=complex_task,
        ),
        build_test_task(
            task_id=f"{run_id}-TEST",
            run_id=run_id,
            target_module=target_module,
            test_file=test_file,
            client_id=client_id,
            model=test_model,
        ),
        build_review_task(
            task_id=f"{run_id}-REV",
            run_id=run_id,
            target_files=[target_module, test_file],
            client_id=client_id,
            model=review_model,
        ),
    ]


def run_three_stage_workflow(
    adapter_factory: Any,
    *,
    run_id: str,
    specification: str,
    target_module: str = "module.py",
    test_file: str = "test_module.py",
    implement_model: str | None = None,
    test_model: str | None = None,
    review_model: str | None = None,
    poll_attempts: int = 10,
    poll_interval: float = 0.05,
) -> dict[str, Any]:
    """Execute implement -> test -> review sequentially, stopping cleanly on non-RESULT_READY."""
    tasks = build_workflow_tasks(
        run_id=run_id,
        specification=specification,
        target_module=target_module,
        test_file=test_file,
        implement_model=implement_model,
        test_model=test_model,
        review_model=review_model,
    )
    stages: list[dict[str, Any]] = []
    overall_status = "RESULT_READY"
    for task in tasks:
        adapter = adapter_factory(task)
        stage_result = run_antigravity_task(
            adapter, task, poll_attempts=poll_attempts, poll_interval=poll_interval,
        )
        stages.append({
            "role": task["role"],
            "routing_profile": task.get("routing_profile"),
            "task_id": task["task_id"],
            "requested_model": task["model"],
            "final_status": stage_result.get("final_status"),
            "result": stage_result,
        })
        if stage_result.get("final_status") != "RESULT_READY":
            overall_status = str(stage_result.get("final_status") or "BLOCKED")
            break
    return {
        "schema": "agenthub.antigravity.workflow-run/2",
        "run_id": run_id,
        "final_status": overall_status,
        "stages": stages,
    }


__all__ = [
    "build_bug_repro_tasks",
    "build_embedded_ai_tasks",
    "build_embedded_testing_tasks",
    "build_implement_task",
    "build_review_task",
    "build_test_task",
    "build_workflow_tasks",
    "make_artifact_ref",
    "run_three_stage_workflow",
]
