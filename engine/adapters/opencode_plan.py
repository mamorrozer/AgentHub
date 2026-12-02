"""OpenCode artifact adapter on the existing PlanRunner process boundary.

Only the explicitly approved free model is supported. No quota polling,
automatic retry, tool use, or model fallback. Configuration is not success.
The Doubao base supplies the same parent-observed process evidence contract;
this adapter supplies its own gate, argv, environment and terminal parser.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from adapters.doubao_cli import DoubaoAdapter
from adapters.client_integration import (CliClient, MODELS, QUOTA, load_open_code_env,
                                         parse_opencode, read_output)
from dispatch_authority import DispatchAuthority, authorize_process_start
from modes import EXECUTION_MODE_CLI_ARTIFACT
from scope import validate_work_root
from supervision import ProcessSupervisor


class OpenCodePlanAdapter(DoubaoAdapter):
    adapter_id = "opencode-cli"
    client_version = None
    capability_status = "UNKNOWN"

    def __init__(self, config_path=None):
        self.config_path = config_path
        self._config = (json.loads(Path(config_path).read_text(encoding="utf-8"))
                        if config_path else {})
        self.client_version = self._config.get("version")
        self._runs, self._supervisors = {}, {}
        self._dispatch_authority_database = None

    def _artifact_cfg(self):
        return self._config

    def default_execution_mode(self):
        return EXECUTION_MODE_CLI_ARTIFACT

    def permission_boundary(self):
        return {"cli_tool_permission_control": "DENY_ALL_CLIENT_POLICY",
                "filesystem_isolation": "ABSENT", "sensitive_real_project_files_allowed": False,
                "allowed_data_classes": ["FICTIONAL_TEXT", "SYNTHETIC_TEXT"]}

    def probe(self):
        health = CliClient(self.adapter_id, self._config).health_check()
        return self._result(status="UNKNOWN", model_id=MODELS[self.adapter_id],
                            error_code="MODEL_AVAILABILITY_UNKNOWN",
                            error_summary=str(health))

    def capabilities(self):
        return {"adapter_id": self.adapter_id, "status": "UNKNOWN",
                "support": {"probe": "NOT_VERIFIED", "dispatch": "NOT_VERIFIED",
                            "ensure_session": "UNSUPPORTED", "resume": "UNSUPPORTED"},
                "model_id": MODELS[self.adapter_id], "quota": "NOT_VERIFIED"}

    def gate_cli_artifact(self, task, budget=None):
        budget = budget or {}
        cfg = self._config
        detail = {"model_id": MODELS[self.adapter_id], "effort": None,
                  "work_dir": task.get("work_dir"), "max_prompt_chars": cfg.get("max_prompt_chars", 24000),
                  "permission_mode": "deny-all", "permission_boundary": self.permission_boundary(),
                  "tool_restriction": "DENY_ALL_CLIENT_POLICY", "filesystem_isolation": "ABSENT"}
        health = CliClient(self.adapter_id, cfg).health_check()
        reason = None
        if health["status"] != "SUPPORTED":
            reason = health.get("reason", "CLIENT_NOT_READY")
        elif cfg.get("model_id") != MODELS[self.adapter_id]:
            reason = "UNAPPROVED_MODEL"
        elif task.get("data_class") not in ("FICTIONAL_TEXT", "SYNTHETIC_TEXT"):
            reason = "DATA_CLASS_NOT_ALLOWED"
        elif (type(budget.get("max_launches")) is not int or budget["max_launches"] != 1
              or type(budget.get("timeout_seconds")) is not int
              or not 1 <= budget["timeout_seconds"] <= min(cfg.get("max_timeout_seconds", 75), 75)):
            reason = "BUDGET_NOT_BOUNDED"
        elif not any(a.get("task_id") == task.get("task_id")
                     and a.get("plan_sha256") == task.get("plan_sha256")
                     for a in cfg.get("allowances", [])):
            reason = "EXACT_TASK_ALLOWANCE_REQUIRED"
        else:
            try:
                validate_work_root(task.get("work_dir"), cfg.get("allowed_work_roots", []))
            except (ValueError, TypeError, OSError) as exc:
                reason = "WORK_SCOPE_INVALID: " + str(exc)
        return not reason, reason, reason, detail

    def dispatch_artifact(self, task, run_id, prompt, timeout=None):
        ok, code, summary, _ = self.gate_cli_artifact(
            task, {"max_launches": 1, "timeout_seconds": timeout})
        if not ok:
            return self._result(status="BLOCKED", run_id=run_id,
                                error_code=code, error_summary=summary)
        authority = task.get("dispatch_authority")
        if (type(authority) is not DispatchAuthority or self._dispatch_authority_database is None
                or os.path.realpath(authority.database) != self._dispatch_authority_database
                or task.get("run_id") != run_id):
            return self._result(status="BLOCKED", error_code="LEADER_AUTHORITY_REQUIRED")
        if len(prompt) > self._config.get("max_prompt_chars", 24000):
            return self._result(status="BLOCKED", error_code="PROMPT_TOO_LARGE")
        work = Path(task["work_dir"])
        work.mkdir(parents=True, exist_ok=True)
        run_dir = work / ".dispatcher-runs" / run_id
        supervisor = ProcessSupervisor(str(run_dir), timeout=timeout, allowed_tools=(),
            run_id=run_id, attempt_id=task.get("attempt_id"),
            evidence_dir=task.get("dispatcher_evidence_dir"))
        self._supervisors[run_id] = supervisor
        client = CliClient(self.adapter_id, self._config)
        env = load_open_code_env(run_dir / "client-data")
        env.update(AH_DISPATCHER_RUN_ID=run_id, AH_DISPATCHER_ATTEMPT_ID=task["attempt_id"])
        def checked_authority():
            if hashlib.sha256(prompt.encode("utf-8")).hexdigest() != task.get("prompt_sha256"):
                raise ValueError("Prompt differs from the authoritative launch record")
            return authorize_process_start(authority, task, client_id=self.adapter_id,
                                           model_id=client.model)
        argv = client.argv(prompt, work)
        pid, outcome = supervisor.launch(argv, cwd=str(work), env=env, run_id=run_id,
                    attempt_id=task["attempt_id"], before_spawn=checked_authority)
        if outcome.get("reason") == "OS_ISOLATION_UNAVAILABLE":
            return self._result(status="BLOCKED", run_id=run_id,
                                error_code="OS_ISOLATION_UNAVAILABLE")
        stdout, stderr = read_output(supervisor.stdout_path), read_output(supervisor.stderr_path)
        parsed = parse_opencode(stdout)
        if parsed.get("observed_model") not in (None, client.model):
            parsed = {"ok": False, "reason": "MODEL_MISMATCH"}
        quota = bool(QUOTA.search(stderr) or QUOTA.search(stdout))
        good = bool(pid and outcome.get("reason") == "EXITED" and outcome.get("exit_code") == 0
                    and parsed.get("ok") and not quota)
        legacy = {"verdict": "CLI_SUCCESS_NO_TOOL_CALLS" if good else "CLI_REPORTED_ERROR",
                  "session_id": parsed.get("session_id"), "result_content": parsed.get("text") if good else None,
                  "root_session_id": None, "tool_call_count": 0, "tool_calls_truncated": False,
                  "is_error": not good, "subtype": "success" if good else "error",
                  "provider_usage": parsed.get("usage"), "observed_model": parsed.get("observed_model"),
                  "terminal": parsed.get("terminal"), "quota_exhausted": quota,
                  "failure_reason": "BLOCKED_QUOTA" if quota else parsed.get("reason")}
        parsed_path = run_dir / "cli_result.json"
        parsed_path.write_text(json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")
        self._runs[run_id] = {"run_id": run_id, "pid": pid, "outcome": outcome,
            "session_id": parsed.get("session_id"), "parsed": legacy,
            "execution_mode": EXECUTION_MODE_CLI_ARTIFACT, "parsed_path": str(parsed_path),
            "stdout_path": supervisor.stdout_path, "stderr_path": supervisor.stderr_path,
            "launch_path": supervisor.launch_path, "outcome_path": supervisor.outcome_path}
        return self._result(status="UNKNOWN", model_id=client.model,
            session_id=parsed.get("session_id"), run_id=run_id,
            evidence_paths=[supervisor.stdout_path, supervisor.stderr_path, str(parsed_path)],
            error_code="BLOCKED_QUOTA" if quota else "ARTIFACT_VALIDATION_PENDING")
