"""Drive a real adapter through the baseline eight-operation contract.

The runner reuses the existing pieces instead of inventing a new worker path:

* ``agenthub_workers.adapters.create_adapter``  - the real adapters
* ``personal.workers.broker.PersonalLocalHostBroker`` - the PERSONAL_LOCAL
  launch broker that spawns, watches and terminates the process
* the adapter's own ``prepare/start/poll/collect_artifacts`` operations

The runner only orchestrates and measures.  It never edits client output and
never retries automatically.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from . import config as policy_config
from . import discovery as discovery_mod
from .paths import baseline_root, ensure_baseline_on_path, state_root as default_state_root

TERMINAL = {"RESULT_READY", "FAILED", "REJECTED", "CANCELLED", "TIMEOUT",
            "UNCERTAIN", "BLOCKED", "MANUAL_REQUIRED", "CLEANED"}
RUN_SCHEMA = "agenthub.external-workers.run-evidence/1"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def make_task(client_id, prompt, *, expected_artifacts, counter, session_id=None,
              budget=None):
    return {
        "task_id": "t46-%s-%03d" % (client_id.replace("-", ""), counter),
        "leader_task_id": "t46-lead",
        "plan_id": "t46-plan",
        "step_id": "s1",
        "run_id": "r%03d" % counter,
        "attempt_id": "a01",
        "client_id": client_id,
        "prompt": prompt,
        "inputs": [],
        "expected_artifacts": list(expected_artifacts),
        "session_id": session_id,
        "budget": budget or {"max_launches": 1},
    }


def build_adapter(client, *, project="agenthub", discovery=None, config=None,
                  root=None, model=None):
    ensure_baseline_on_path()
    from agenthub_workers.adapters import create_adapter  # noqa: WPS433
    from personal.workers.broker import PersonalLocalHostBroker  # noqa: WPS433

    discovery = discovery or discovery_mod.discover(with_codex_schema=False)
    config = config or policy_config.load()
    root = Path(root or default_state_root())
    root.mkdir(parents=True, exist_ok=True)
    config_key = {"codex": "codex", "workbuddy": "workbuddy", "doubao": "doubao"}
    base_client = next((key for key in config_key if client.startswith(key)), client)
    adapter_cfg = policy_config.adapter_config(config, project, config_key.get(base_client, base_client),
                                               discovery, model=model)
    adapter_cfg["project_enabled"] = (policy_config.codex_gate(config, project)["enabled"]
                                      if base_client == "codex" else True)
    broker = PersonalLocalHostBroker(root / "broker")
    adapter = create_adapter(client, adapter_cfg, broker, root / "workers")
    return adapter, adapter_cfg, root


def run(client, task, *, adapter=None, project="agenthub", discovery=None,
        config=None, root=None, poll_interval=0.3, deadline_seconds=600,
        collect=True):
    owns_adapter = adapter is None
    adapter_cfg = {}
    if owns_adapter:
        adapter, adapter_cfg, root = build_adapter(
            client, project=project, discovery=discovery, config=config, root=root)
    started = time.monotonic()
    record = {
        "schema": RUN_SCHEMA,
        "client_id": task["client_id"],
        "adapter_id": getattr(adapter, "adapter_id", None),
        "project": project,
        "at": _now(),
        "status": None, "reason_code": None, "reason_detail": None,
        "queue_seconds": None, "exec_seconds": None, "total_seconds": None,
        "session_id": None, "model_id": None, "usage": None,
        "artifacts": None, "run_root": None, "operation_status": {},
        "host_fact_verification": None,
    }
    try:
        prepared = adapter.prepare(task)
        record["operation_status"]["prepare"] = prepared.get("status")
        record["host_fact_verification"] = (
            (prepared.get("data") or {}).get("prepared") or {}).get("host_fact_verification")
        if prepared.get("status") != "PREPARED":
            record.update({
                "status": prepared.get("status"),
                "reason_code": prepared.get("reason_code"),
                "reason_detail": prepared.get("reason_detail"),
                "total_seconds": round(time.monotonic() - started, 2),
            })
            return record
        launch = prepared.get("data", {}).get("launch") or {}
        record["run_root"] = str(getattr(adapter, "state_root", root or "") / "runs")
        record["launch"] = launch.get("argv_sha256")
        record["queue_seconds"] = round(time.monotonic() - started, 2)

        exec_started = time.monotonic()
        started_envelope = adapter.start(task)
        record["operation_status"]["start"] = started_envelope.get("status")
        record["session_id"] = started_envelope.get("session_id")

        deadline = time.monotonic() + deadline_seconds
        envelope = started_envelope
        while time.monotonic() < deadline:
            status = envelope.get("status")
            if status not in {"NEW", "PREPARED", "RUNNING"}:
                break
            time.sleep(poll_interval)
            envelope = adapter.poll(task)
            record["operation_status"]["poll"] = envelope.get("status")
            record["session_id"] = envelope.get("session_id") or record["session_id"]
        record["exec_seconds"] = round(time.monotonic() - exec_started, 2)
        record["status"] = envelope.get("status")
        record["reason_code"] = envelope.get("reason_code")
        record["reason_detail"] = envelope.get("reason_detail")
        data = envelope.get("data") or {}
        report = data.get("client_report") or {}
        record["model_id"] = (adapter_cfg.get("model") or getattr(adapter, "model_id", None)
                              or report.get("model") or "client-default")
        record["usage"] = (report.get("usage") if isinstance(report, dict) else None)
        if record["status"] == "RESULT_READY" and collect:
            collected = adapter.collect_artifacts(task)
            record["operation_status"]["collect_artifacts"] = collected.get("status")
            record["artifacts"] = (collected.get("data") or {}).get("artifacts")
        record["evidence"] = envelope.get("evidence")
        record["launch"] = data.get("launch")
    except Exception as exc:  # noqa: BLE001 - evidence must capture the failure
        record["status"] = "ERROR"
        record["reason_code"] = type(exc).__name__
        record["reason_detail"] = str(exc)[:400]
    finally:
        record["total_seconds"] = round(time.monotonic() - started, 2)
    return record


def evidence_path(record):
    if not record.get("run_root"):
        return None
    return record["run_root"]


def save(record, path):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return target
