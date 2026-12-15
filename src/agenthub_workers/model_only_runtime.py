"""WorkBuddy CN HTTP model-only host port (R17-E02).

This port is the only bridge between the orchestration model-only executor and
the loopback HTTP adapter.  It never claims file editing, never touches the
project tree, and preserves ``outputs/client_report.json`` as evidence.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from agenthub_workers.adapters.workbuddy_http import WorkBuddyHttpModelAdapter

PORT_SCHEMA = "agenthub.model-only-result/1"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _usage(raw):
    if not isinstance(raw, dict):
        return None
    inp = raw.get("input_tokens", raw.get("prompt_tokens"))
    out = raw.get("output_tokens", raw.get("completion_tokens"))
    total = raw.get("total_tokens")
    mapped = {}
    for key, value in (("input_tokens", inp), ("output_tokens", out), ("total_tokens", total)):
        if type(value) is int and value >= 0:
            mapped[key] = value
    return mapped or None


def _structured(text, schema):
    if isinstance(schema, dict) or not isinstance(text, str):
        try:
            return json.loads(text) if isinstance(text, str) else None
        except ValueError:
            return None
    stripped = text.strip()
    if stripped[:1] in ("{", "["):
        try:
            return json.loads(stripped)
        except ValueError:
            return None
    return None


class WorkBuddyHttpModelOnlyPort:
    """Run one bounded model-only HTTP call and return a verifiable receipt."""

    def __init__(self, project: Path, *, state_root: Path | None = None,
                 adapter_config: dict | None = None):
        self.project = Path(project).resolve()
        self.state_root = Path(state_root or (
            self.project / ".agenthub_personal" / "state" / "model_only"))
        self.config = dict(adapter_config or {})

    def _adapter(self):
        config = dict(self.config)
        config.setdefault("client_id", "workbuddy-cn-http")
        config.setdefault(
            "schema", "agenthub.workbuddy-http.model-only/1")
        config.setdefault("enabled", False)
        config.setdefault("real_mode", False)
        config.setdefault("test_only", True)
        config.setdefault("allow_redirects", False)
        config.setdefault("use_env_proxy", False)
        config.setdefault("max_launches", 1)
        config.setdefault("connect_timeout_seconds", 5)
        config.setdefault("read_timeout_seconds", 60)
        config.setdefault("max_tokens", 512)
        config.setdefault("data_root", str(self.project / ".agenthub_personal"))
        return WorkBuddyHttpModelAdapter(config, None, self.state_root)

    def execute(self, task, binding):
        adapter = self._adapter()
        ident = task["identity"]
        agent_task = dict(
            task_id=ident["task_id"], plan_id=ident.get("plan_id"),
            step_id=ident.get("step_id"), run_id=ident.get("run_id"),
            attempt_id=ident.get("attempt_id"),
            leader_task_id=ident.get("leader_task_id"),
            client_id=task["target"]["client_id"],
            prompt=task["payload"]["prompt"],
            inputs=[],
            # The HTTP adapter always emits its own client_report.json.  It is
            # host evidence, not a project edit; the orchestration task stays
            # empty so MODEL_ONLY can never promise a project artifact.
            expected_artifacts=["client_report.json"],
            execution_form="model_only",
            requires_file_edit=False,
            budget={"unit": "launches", "max_launches": 1},
            output_schema=task["payload"].get("output_schema"),
        )
        test_only = task["authority"]["execution_tier"] == "TEST_ONLY"
        requested = task["target"]["model_id"]

        doctor = adapter.doctor()
        if doctor.get("status") in {"BLOCKED", "REJECTED"}:
            return self._envelope(doctor, agent_task, requested, test_only,
                                  binding=binding)
        prepared = adapter.prepare(agent_task)
        if prepared.get("status") in {"BLOCKED", "REJECTED"}:
            return self._envelope(prepared, agent_task, requested, test_only,
                                  binding=binding)
        started = adapter.start(agent_task)
        if started.get("status") in {"BLOCKED", "REJECTED", "FAILED", "UNCERTAIN"}:
            return self._envelope(started, agent_task, requested, test_only,
                                  binding=binding)

        timeout = float(task["timeout_seconds"] or 60)
        deadline = time.time() + timeout
        poll = None
        while time.time() < deadline:
            poll = adapter.poll(agent_task)
            if poll.get("status") not in {"RUNNING", "PREPARED"}:
                break
            time.sleep(0.05)
        if poll is None or poll.get("status") in {"RUNNING", "PREPARED"}:
            return {
                "schema": PORT_SCHEMA, "status": "UNCERTAIN",
                "reason_code": "UNKNOWN_REQUIRES_RECONCILE",
                "detail": "model-only HTTP call did not reach a terminal state",
                "client_id": agent_task["client_id"], "requested_model": requested,
                "reported_model": "UNKNOWN", "session_id": None, "usage": None,
                "artifacts": [], "test_only": test_only, "model_requests": 0 if test_only else None,
            }
        if poll.get("status") != "RESULT_READY":
            return self._envelope(poll, agent_task, requested, test_only,
                                  binding=binding)

        run_root = adapter._run_root(agent_task)
        report_path = run_root / "outputs" / "client_report.json"
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {
                "schema": PORT_SCHEMA, "status": "FAILED",
                "reason_code": "ARTIFACT_MISSING",
                "detail": "client_report.json is missing or invalid",
                "client_id": agent_task["client_id"], "requested_model": requested,
                "reported_model": "UNKNOWN", "session_id": None, "usage": None,
                "artifacts": [], "test_only": test_only, "model_requests": 0 if test_only else None,
            }
        text = report.get("text")
        structured = _structured(text, agent_task.get("output_schema"))
        artifacts = [{
            "path": str(report_path),
            "sha256": _sha256(report_path),
            "bytes": report_path.stat().st_size,
        }]
        return {
            "schema": PORT_SCHEMA,
            "status": "RESULT_READY",
            "reason_code": "OK",
            "detail": None,
            "client_id": report.get("client_id") or agent_task["client_id"],
            "requested_model": requested,
            "reported_model": report.get("model_id") or "UNKNOWN",
            "session_id": report.get("session_id"),
            "usage": _usage(report.get("usage")),
            "http_observation": (poll.get("data") or {}).get("http_observation"),
            "text": text,
            "structured_output": structured,
            "artifacts": artifacts,
            "test_only": test_only,
            "model_requests": 0 if test_only else None,
            "run_root": str(run_root),
        }

    @staticmethod
    def _envelope(document, agent_task, requested, test_only, *, binding):
        data = document.get("data") if isinstance(document, dict) else {}
        report = (data or {}).get("client_report") if isinstance(data, dict) else None
        return {
            "schema": PORT_SCHEMA,
            "status": str((document or {}).get("status") or "BLOCKED"),
            "reason_code": (document or {}).get("reason_code") or "WORKER_FAILURE",
            "detail": (document or {}).get("reason_detail") or
                      (document or {}).get("detail"),
            "client_id": agent_task["client_id"],
            "requested_model": requested,
            "reported_model": ((report or {}).get("model_id")
                               if isinstance(report, dict) else "UNKNOWN"),
            "session_id": (document or {}).get("session_id"),
            "usage": _usage((report or {}).get("usage") if isinstance(report, dict) else None),
            "artifacts": [],
            "test_only": test_only,
            "model_requests": 0 if test_only else None,
        }


__all__ = ["PORT_SCHEMA", "WorkBuddyHttpModelOnlyPort"]