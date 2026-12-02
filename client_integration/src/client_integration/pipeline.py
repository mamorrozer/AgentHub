# -*- coding: utf-8 -*-
"""Real adapter lifecycle pipeline and artifact verification.

The pipeline calls only the eight TASK28 adapter operations.  Process creation,
launch facts and outcome facts come from the injected TASK27 Host broker.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from client_integration import bootstrap  # noqa: F401

from agenthub_workers.ids import run_dir_name

ARTIFACT_SCHEMA = "agenthub.client-integration.artifact/1"

# Terminal run states that a verified artifact must never overwrite.  A file
# can be present and hash-verified while the run itself was rejected, failed,
# cancelled or timed out; promoting such a run to RESULT_READY would hide the
# real outcome.  A verified artifact may only resolve a still-unresolved run.
HARD_TERMINAL_STATUSES = frozenset({"REJECTED", "FAILED", "CANCELLED", "TIMEOUT"})

AGENT_TEMPLATE = """---
description: AgentHub isolated PERSONAL_LOCAL worker
mode: primary
steps: 6
permissions:
  - action: "*"
    resource: "*"
    effect: deny
  - action: edit
    resource: outputs/*
    effect: allow
---
You are an isolated AgentHub worker running in PERSONAL_LOCAL mode.
Follow the user message exactly. Do not use shell, network, MCP, browser,
subagents or skills. Do not read credentials or account files. The only file
you may write is outputs/artifact.json. Produce the required JSON file, then
repeat the same JSON object as plain text in your final answer.
"""


def make_task(*, task_id, run_id, prompt, answer, client_id="opencode-cli",
              attempt_id=None, plan_id="PL-LOCAL", step_id="ST-1",
              leader_task_id=None):
    return {
        "task_id": task_id,
        "leader_task_id": leader_task_id or task_id,
        "plan_id": plan_id,
        "step_id": step_id,
        "run_id": run_id,
        "attempt_id": attempt_id or (task_id + "-a1"),
        "client_id": client_id,
        "prompt": prompt,
        "inputs": [],
        "expected_artifacts": [{
            "path": "artifact.json",
            "schema": ARTIFACT_SCHEMA,
            "required": True,
        }],
        "real_mode": True,
        "budget": {"unit": "launches", "max_launches": 1},
        "answer": answer,
    }


def artifact_prompt(task) -> str:
    # Single line: the frozen TASK27 argv validator rejects newline characters.
    return (
        "Task %s. %s "
        "Write exactly one file outputs/artifact.json containing only this JSON object "
        "(no markdown fence): "
        '{"schema":"%s","task_id":"%s","run_id":"%s","attempt_id":"%s",'
        '"status":"OK","result":{"answer":%d,"note":"computed by real logged-in client"}}. '
        "Then reply with the same JSON object as plain text."
    ) % (task["task_id"], task["prompt"], ARTIFACT_SCHEMA,
         task["task_id"], task["run_id"], task["attempt_id"], int(task["answer"]))


def install_isolated_agent(adapter, task, agent_name="ah_worker") -> Path:
    """Place a project-local denied-by-default agent inside the run work dir."""
    run_root = adapter.state_root / "runs" / run_dir_name(task)
    work = run_root / "work"
    work.mkdir(parents=True, exist_ok=True)
    agents = work / ".opencode" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    path = agents / (agent_name + ".md")
    path.write_text(AGENT_TEMPLATE, encoding="utf-8")
    return path


def _brief(envelope):
    return {
        "operation": envelope.get("operation"),
        "status": envelope.get("status"),
        "reason_code": envelope.get("reason_code"),
        "adapter_id": envelope.get("adapter_id"),
        "client_id": envelope.get("client_id"),
        "session_id": envelope.get("session_id"),
        "evidence_count": len(envelope.get("evidence") or []),
        "data_keys": sorted((envelope.get("data") or {}).keys()),
    }


def run_task(adapter, task, *, agent_name=None, poll_attempts=3,
             poll_interval=0.5, install_agent=True):
    """Run one attempt end to end and return a machine-readable summary."""
    # The adapter prompt is the real instruction sent to the model.  By default
    # use the artifact-bearing form so the model generates the output file.  A
    # blind task carries its own prompt and external_judgement=True: the answer
    # must NOT be pre-filled, so the custom prompt is preserved verbatim.
    task = dict(task)
    if not task.get("external_judgement"):
        task["prompt"] = artifact_prompt(task)
    started = time.time()
    result = {
        "schema": "agenthub.client-integration.run-result/1",
        "task_id": task["task_id"],
        "run_id": task["run_id"],
        "client_id": adapter.client_id,
        "adapter_id": adapter.adapter_id,
        "operations": [],
        "started_epoch": started,
    }
    doctor = adapter.doctor()
    result["operations"].append(_brief(doctor))
    result["doctor"] = doctor
    if doctor.get("status") in {"BLOCKED", "REJECTED"}:
        result["final_status"] = doctor.get("status")
        return result

    prepared = adapter.prepare(task)
    result["operations"].append(_brief(prepared))
    result["prepare"] = prepared
    if prepared.get("status") in {"BLOCKED", "REJECTED"}:
        result["final_status"] = prepared.get("status")
        return result

    if install_agent:
        result["agent_spec"] = str(install_isolated_agent(
            adapter, task, agent_name or "ah_worker"))

    started_op = adapter.start(task)
    result["operations"].append(_brief(started_op))
    result["start"] = started_op
    if started_op.get("status") in {"BLOCKED", "REJECTED", "FAILED", "UNCERTAIN"}:
        result["final_status"] = started_op.get("status")
        return result

    polls = []
    for _ in range(poll_attempts):
        poll = adapter.poll(task)
        polls.append(_brief(poll))
        if poll.get("status") not in {"RUNNING", "PREPARED"}:
            break
        time.sleep(poll_interval)
    result["polls"] = polls
    result["operations"].extend(polls)
    terminal = polls[-1] if polls else {"status": "UNKNOWN"}
    result["final_status"] = terminal.get("status")

    # A real client can outlive the adapter's first status observation (the
    # Host outcome fact is recorded a moment after the process exits).  When
    # the poll is non-terminal the adapter contract requires an explicit,
    # receipt-bearing reconcile before any result may be accepted.  Never
    # replay the attempt here: the single-use grant stays consumed.
    if result["final_status"] in {"UNCERTAIN", "UNKNOWN", "PREPARED", "RUNNING"}:
        reconciled = adapter.reconcile(
            task, actor="agenthub-client-integration",
            note="automatic status query after non-terminal broker poll")
        result["operations"].append(_brief(reconciled))
        result["reconcile"] = reconciled
        if reconciled.get("status") in {"RESULT_READY", "FAILED", "CANCELLED",
                                        "TIMEOUT", "REJECTED"}:
            result["final_status"] = reconciled.get("status")

    collected = adapter.collect_artifacts(task)
    result["operations"].append(_brief(collected))
    result["collect_artifacts"] = collected
    if (collected.get("status") == "RESULT_READY"
            and result["final_status"] not in HARD_TERMINAL_STATUSES
            and result["final_status"] != "RESULT_READY"):
        result["final_status"] = "RESULT_READY"

    cleaned = adapter.cleanup(task)
    result["operations"].append(_brief(cleaned))
    result["cleanup"] = cleaned
    result["finished_epoch"] = time.time()
    result["duration_seconds"] = round(result["finished_epoch"] - started, 3)
    return result


def run_cancel_demo(adapter, task):
    """Cancel through the real broker and prove no replay is allowed."""
    adapter.prepare(task)
    install_isolated_agent(adapter, task)
    started = adapter.start(task)
    cancelled = adapter.cancel(task)
    polled = adapter.poll(task)
    cleaned = adapter.cleanup(task)
    return {
        "schema": "agenthub.client-integration.cancel-result/1",
        "task_id": task["task_id"],
        "start": _brief(started),
        "cancel": _brief(cancelled),
        "poll": _brief(polled),
        "cleanup": _brief(cleaned),
        "replay_allowed": bool((polled.get("data") or {}).get("replay_allowed")),
    }


def collect_summary(result) -> dict:
    """Flatten the key facts needed by the parallel example and evidence."""
    poll = (result.get("polls") or [{}])[-1]
    if not isinstance(poll, dict):
        poll = {}
    # collect_artifacts.data.artifacts is an envelope carrying the list under
    # its own "artifacts" key.  Accept both wrapped and bare shapes so a
    # summary never mistakes a mapping key for an artifact record.
    data = (result.get("collect_artifacts") or {}).get("data") or {}
    artifacts = data.get("artifacts") or []
    if isinstance(artifacts, dict):
        artifacts = artifacts.get("artifacts") or []
    return {
        "task_id": result.get("task_id"),
        "client_id": result.get("client_id"),
        "adapter_id": result.get("adapter_id"),
        "final_status": result.get("final_status"),
        "reason_code": poll.get("reason_code") or result.get("final_status"),
        "reconcile_status": (result.get("reconcile") or {}).get("status"),
        "reconcile_reason_code": (result.get("reconcile") or {}).get("reason_code"),
        "session_id": result.get("doctor", {}).get("session_id"),
        "artifacts": [{
            "path": item.get("path"),
            "sha256": item.get("sha256"),
            "bytes": item.get("bytes"),
            "verified": item.get("verified"),
            "schema_match": item.get("schema_match"),
        } for item in artifacts if isinstance(item, dict)],
        "duration_seconds": result.get("duration_seconds"),
    }
