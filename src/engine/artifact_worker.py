"""CLI_ARTIFACT_WORKER execution (v0.2.3).

Scope of this worker is deliberately narrow — it is a *controlled model
execution step*, not a task lifecycle:

  1. gate the mode (exe, explicit user allowance, model/effort, budget, scope,
     CLI canary);
  2. build the instruction from pre-generated ids;
  3. start the official CLI exactly once (the launch right is held by the caller;
     nothing is launched when prepare() fails);
  4. take the model output, save the session id, collect raw evidence;
  5. validate the structured artifact against the pre-generated ids;
  6. compare it with the independently computed oracle answer;
  7. hand the validated artifact to the Leader.

It never calls claim_task / report_progress / submit_result, never creates a
Gateway submission_id and never writes a business status.
"""

from __future__ import annotations

import hashlib
import json
import os

from artifact_protocol import (
    ArtifactProtocolError,
    build_instruction,
    compare_result,
    extract_artifact,
    payload_sha256,
    validate_artifact,
)
from modes import (
    EXECUTION_MODE_CLI_ARTIFACT,
    VERDICT_BLOCKED,
    VERDICT_CLI_ARTIFACT_FAIL,
    VERDICT_CLI_ARTIFACT_PASS,
    VERDICT_UNCERTAIN,
)

EVIDENCE_SCHEMA = "ah-cli-artifact-evidence/1"


def _sha256_file(path):
    if not path or not os.path.isfile(path):
        return None
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path, payload):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True, default=str)
    return path


class ArtifactWorker:
    """Runs one CLI artifact step.  No retry, no model switch, no MCP call."""

    def __init__(self, adapter):
        self.adapter = adapter

    def prepare(self, task, run_id, budget, expected, data_text, spec_text, input_rel):
        """Read-only preparation. Must complete before a launch right is taken."""
        task_id = str(task.get("task_id"))
        ok, code, summary, gate_detail = self.adapter.gate_cli_artifact(task, budget=budget)
        prompt = build_instruction(task_id, run_id, spec_text, data_text)
        actual_prompt = None
        if ok:
            resolver = getattr(self.adapter, "resolve_dispatch_prompt", None)
            if not callable(resolver):
                ok, code, summary = False, "PROMPT_RESOLVER_UNSUPPORTED", "adapter has no prompt resolver"
            else:
                try:
                    actual_prompt, code, summary = resolver({**task, "prompt": prompt})
                except Exception as exc:
                    code, summary = "PROMPT_RESOLUTION_FAILED", type(exc).__name__
                if code is not None or not isinstance(actual_prompt, str) or not actual_prompt.strip():
                    ok = False
                    code = code or "PROMPT_INVALID"
                    summary = summary or "resolved prompt must be a non-empty string"
        max_chars = int(gate_detail.get("max_prompt_chars") or 0)
        if ok and max_chars and len(actual_prompt) > max_chars:
            ok, code, summary = False, "CLI_ARTIFACT_PROMPT_TOO_LONG", (
                "resolved prompt is %d chars, cap is %d" % (len(actual_prompt), max_chars)
            )
        return {
            "ok": bool(ok),
            "error_code": code if not ok else None,
            "error_summary": summary if not ok else None,
            "gate": gate_detail,
            "task_id": task_id,
            "run_id": run_id,
            "prompt": prompt,
            "prompt_sha256": hashlib.sha256(actual_prompt.encode("utf-8")).hexdigest() if ok else None,
            "prompt_chars": len(actual_prompt) if ok else 0,
            "expected": expected,
            "expected_sha256": payload_sha256(expected),
            "data_text": data_text,
            "spec_text": spec_text,
            "input_file": input_rel,
        }

    def execute(self, prepared, task, run_id, budget=None, launches_allowed=1):
        task_id = prepared["task_id"]
        verdict = {
            "schema": EVIDENCE_SCHEMA,
            "execution_mode": EXECUTION_MODE_CLI_ARTIFACT,
            "task_id": task_id,
            "run_id": run_id,
            "verdict": VERDICT_BLOCKED,
            "business_status": "NOT_APPLICABLE_NO_MCP",
            "mcp_submission": None,
            "process_started": False,
            "launch_count": 0,
            "launches_allowed": launches_allowed,
            "session_id": None,
            "artifact_sha256": None,
            "expected_sha256": prepared["expected_sha256"],
            "mismatches": [],
            "error_code": None,
            "error_summary": None,
            "gate": prepared.get("gate"),
            "evidence": {},
            "input_file": prepared.get("input_file"),
            "prompt_sha256": prepared.get("prompt_sha256"),
            "prompt_chars": prepared.get("prompt_chars"),
        }
        if not prepared.get("ok"):
            verdict.update({
                "error_code": prepared.get("error_code"),
                "error_summary": prepared.get("error_summary"),
            })
            return verdict

        result = self.adapter.dispatch_artifact(
            {**task, "prompt_sha256": prepared["prompt_sha256"]}, run_id, prepared["prompt"],
            timeout=(budget or {}).get("timeout_seconds"),
        )
        detail = self.adapter.run_detail(run_id) or {}
        parsed = detail.get("parsed") or {}
        process_started = detail.get("pid") is not None
        exit_code = (detail.get("outcome") or {}).get("exit_code")
        session_id = result.get("session_id") or parsed.get("session_id")

        paths = result.get("evidence_paths") or []
        stdout_path = paths[0] if len(paths) > 0 else None
        stderr_path = paths[1] if len(paths) > 1 else None
        ev_paths = detail.get("evidence_paths") or []
        cli_result_path = ev_paths[2] if len(ev_paths) > 2 else None

        verdict.update({
            "process_started": bool(process_started),
            "launch_count": 1 if process_started else 0,
            "session_id": session_id,
            "pid": detail.get("pid"),
            "exit_code": exit_code,
            "cli_verdict": parsed.get("verdict"),
            "root_session_id": parsed.get("root_session_id"),
            "usage_status": "UNKNOWN",
            "provider_usage": parsed.get("provider_usage"),
            "evidence": {
                "stdout_path": stdout_path,
                "stderr_path": stderr_path,
                "stdout_sha256": _sha256_file(stdout_path),
                "stderr_sha256": _sha256_file(stderr_path),
                "cli_result_path": cli_result_path,
            },
        })

        if not process_started:
            verdict.update({
                "verdict": VERDICT_BLOCKED,
                "error_code": "PROCESS_NOT_STARTED",
                "error_summary": "adapter declined: %s / %s"
                                 % (result.get("error_code"), result.get("error_summary")),
            })
            return verdict

        cli_verdict = parsed.get("verdict")
        if cli_verdict in ("PARSE_FAILED", "EXIT_NONZERO", "CLI_REPORTED_ERROR"):
            verdict.update({
                "verdict": VERDICT_UNCERTAIN,
                "error_code": "CLI_EXECUTION_INCONCLUSIVE_%s" % cli_verdict,
                "error_summary": "a real process ran but produced no trustworthy model text; "
                                 "no retry is permitted",
                "requires_manual_reconcile": True,
            })
            return verdict

        content = parsed.get("result_content")
        artifact, protocol_error = None, None
        try:
            artifact = validate_artifact(extract_artifact(content), task_id, run_id)
        except ArtifactProtocolError as exc:
            protocol_error = exc

        if protocol_error is not None:
            verdict.update({
                "verdict": VERDICT_CLI_ARTIFACT_FAIL,
                "artifact_status": "PROTOCOL_REJECTED",
                "error_code": protocol_error.code,
                "error_summary": str(protocol_error),
            })
            return verdict

        verdict["artifact"] = artifact
        verdict["artifact_sha256"] = payload_sha256(artifact)

        if str(artifact["status"]) != "OK":
            verdict.update({
                "verdict": VERDICT_CLI_ARTIFACT_FAIL,
                "artifact_status": "MODEL_REPORTED_%s" % artifact["status"],
                "error_code": "ARTIFACT_STATUS_NOT_OK",
                "error_summary": "model declared status=%s" % artifact["status"],
            })
            return verdict

        if not session_id:
            verdict.update({
                "verdict": VERDICT_UNCERTAIN,
                "artifact_status": "SESSION_ID_MISSING",
                "error_code": "SESSION_ID_MISSING",
                "error_summary": "artifact was produced but no real session id was captured; "
                                 "the run cannot be tied to a session",
                "requires_manual_reconcile": True,
            })
            return verdict

        mismatches = compare_result(artifact["result"], prepared["expected"])
        verdict["mismatches"] = mismatches
        if mismatches:
            verdict.update({
                "verdict": VERDICT_CLI_ARTIFACT_FAIL,
                "artifact_status": "MISMATCH",
                "error_code": "ARTIFACT_MISMATCH",
                "error_summary": "; ".join(mismatches[:6]),
            })
            return verdict

        verdict.update({
            "verdict": VERDICT_CLI_ARTIFACT_PASS,
            "artifact_status": "VALIDATED_AND_MATCHED",
            "error_code": None,
            "error_summary": None,
        })
        return verdict

    def persist(self, run_dir, verdict):
        """Write artifact + verification evidence; never materialise payload files."""
        os.makedirs(run_dir, exist_ok=True)
        artifact_path = None
        if verdict.get("artifact"):
            artifact_path = _write_json(
                os.path.join(run_dir, "artifact_result.json"), verdict["artifact"]
            )
        verification = {
            "schema": EVIDENCE_SCHEMA,
            "task_id": verdict.get("task_id"),
            "run_id": verdict.get("run_id"),
            "execution_mode": verdict.get("execution_mode"),
            "verdict": verdict.get("verdict"),
            "business_status": verdict.get("business_status"),
            "process_started": verdict.get("process_started"),
            "launch_count": verdict.get("launch_count"),
            "launches_allowed": verdict.get("launches_allowed"),
            "session_id": verdict.get("session_id"),
            "exit_code": verdict.get("exit_code"),
            "cli_verdict": verdict.get("cli_verdict"),
            "artifact_sha256": verdict.get("artifact_sha256"),
            "expected_sha256": verdict.get("expected_sha256"),
            "prompt_sha256": verdict.get("prompt_sha256"),
            "mismatches": verdict.get("mismatches"),
            "artifact_status": verdict.get("artifact_status"),
            "error_code": verdict.get("error_code"),
            "error_summary": verdict.get("error_summary"),
            "evidence": verdict.get("evidence"),
            "gate": verdict.get("gate"),
            "note": "execution-step evidence only; no Gateway submission exists for this run",
        }
        verification_path = _write_json(
            os.path.join(run_dir, "verification.json"), verification
        )
        verdict["verification_path"] = verification_path
        verdict["artifact_path"] = artifact_path
        return verification_path
