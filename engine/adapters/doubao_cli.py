"""Doubao CLI adapter — two explicitly separated execution modes (v0.2.3).

  NATIVE_MCP_WORKER
      The model itself holds the AgentHub Worker MCP connector.  The gate keeps
      every v0.2.2 requirement (official executable, explicit enable, identity
      ``doubao``, CLI canary, supported MCP entry) and NO LONGER requires
      per-task submission evidence before the first launch.  MCP capability is
      verified once, at client level, from a capability evidence file; the
      business result is verified afterwards by the Leader's MCP readback.
      That removes the former circular dependency ("prove this task was
      submitted before you may start the task").

  CLI_ARTIFACT_WORKER
      No native MCP is available.  A separate, stricter gate is used: official
      executable present, explicit user allowance file for this task id,
      model/effort allowlist, budget caps, legal work directory and a basic CLI
      canary.  It does NOT require MCP evidence.  The adapter never calls
      claim_task / submit_result and never fabricates a Gateway id.

Nothing here is a model verdict.  The process outcome and raw stdout are
evidence; only the artifact protocol or the Leader MCP readback can close a run.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid

from modes import (
    EXECUTION_MODE_CLI_ARTIFACT,
    EXECUTION_MODE_NATIVE,
    resolve_execution_mode,
)
from supervision import ProcessSupervisor
from dispatch_authority import DispatchAuthority, authorize_process_start
from scope import ScopeError, validate_work_root

from .base import AgentAdapter
from .cli_output import parse_cli_output
from .client_integration import client_env
try:
    from isolation import probe_capability as _isolation_probe_capability
except Exception:  # integration: missing adapter => fail closed, never claim enforcement
    _isolation_probe_capability = None

_HERE = os.path.dirname(os.path.abspath(__file__))
_CONFIG_PATH = os.path.normpath(os.path.join(_HERE, "..", "configs", "doubao_cli.json"))
_SESSION_RE = re.compile(r"(?i)\b(session_id|sessionId|conversationId)\b\s*[:=]\s*\"?([A-Za-z0-9_.:-]{8,})\"?")
_DEFAULT_ARTIFACT_PERMISSION = "ask_risky"
TOOL_RESTRICTION_NOT_ENFORCED = "TOOL_RESTRICTION_NOT_ENFORCED"
FILESYSTEM_SANDBOX_ABSENT = "ABSENT"


def _probe_isolation_capability():
    """Call the A2 capability probe safely. Never raises, never mutates state."""
    if _isolation_probe_capability is None:
        return None
    try:
        return _isolation_probe_capability()
    except Exception:
        return None


def _filesystem_isolation_from_probe():
    """Dynamic filesystem_isolation value derived from probe_capability().

    Stays "ABSENT" when the probe reports no OS enforcement, which preserves
    the honest baseline string consumed by plan_runner.py and existing tests.
    """
    cap = _probe_isolation_capability()
    if cap is not None and cap.enforced:
        return "%s:ENFORCED" % cap.level
    return FILESYSTEM_SANDBOX_ABSENT


def _isolation_capability_view():
    """Full, JSON-serialisable probe view for transparency in reports."""
    cap = _probe_isolation_capability()
    if cap is None:
        return {
            "level": "UNKNOWN", "enforced": False,
            "code": "ISOLATION_MODULE_UNAVAILABLE",
        }
    return {
        "level": cap.level,
        "enforced": cap.enforced,
        "code": cap.evidence.get("code"),
        "detail": cap.evidence.get("detail"),
        "limitations": list(cap.limitations),
    }


class LaunchAuthorityRefused(RuntimeError):
    """Internal signal: caught at the adapter boundary, returned as BLOCKED.

    It is deliberately a distinct type so that ``_launch`` never swallows an
    unrelated exception (e.g. a post-spawn disk failure), which would otherwise
    overwrite an UNCERTAIN process outcome with a decisive status.
    """


def _load_config(path=None):
    with open(path or _CONFIG_PATH, "r", encoding="utf-8") as fh:
        config = json.load(fh)
    if not isinstance(config, dict):
        raise ValueError("doubao_cli config must be a JSON object")
    return config


def _find_session_id(text):
    if not text:
        return None
    match = _SESSION_RE.search(text)
    return match.group(2) if match else None


def _deep_find_session(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key.lower() in ("session_id", "sessionid", "conversationid") and value:
                return str(value)
            found = _deep_find_session(value)
            if found:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _deep_find_session(value)
            if found:
                return found
    return None


def _sha256_file(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class DoubaoAdapter(AgentAdapter):
    adapter_id = "doubao-cli"
    client_version = "2.38.2"
    capability_status = "BLOCKED"
    # v0.2.7: the L1 parallel scheduling interface exists, but the real CLI
    # concurrency stays closed until the official CLI is proven safe to run
    # multiple concurrent processes (shared state/session and gateway risk).
    l1_parallel_capable = False
    requires_dispatch_authority = True

    def __init__(self, config_path=None):
        self.config_path = config_path or _CONFIG_PATH
        self._config = _load_config(self.config_path)
        self._runs = {}
        self._supervisors = {}
        self._dispatch_authority_database = None
        native_ok = self.gate_native_mcp()[0]
        self.capability_status = "READY" if native_ok else "BLOCKED"

    def _bind_dispatch_authority(self, authority):
        if type(authority) is not DispatchAuthority:
            raise ValueError("DoubaoAdapter requires a concrete Leader DispatchAuthority")
        path = os.path.realpath(authority.database)
        if (self._dispatch_authority_database is not None
                and self._dispatch_authority_database != path):
            raise ValueError("DoubaoAdapter authority database is already bound")
        self._dispatch_authority_database = path

    # ---------------------------------------------------------------- helpers
    def _artifact_cfg(self):
        cfg = self._config.get("artifact_worker")
        return cfg if isinstance(cfg, dict) else {}

    def _default_mode(self):
        return str(self._config.get("default_execution_mode") or EXECUTION_MODE_NATIVE)

    def default_execution_mode(self):
        """Public, read-only view of the configured default mode."""
        return self._default_mode()

    def artifact_limits(self):
        """Read-only copy of the artifact-worker limits used by the dispatcher."""
        acfg = self._artifact_cfg()
        return {
            "allowed_work_roots": list(acfg.get("allowed_work_roots") or []),
            "allowed_models": list(acfg.get("allowed_models") or []),
            "allowed_efforts": list(acfg.get("allowed_efforts") or []),
            "max_timeout_seconds": acfg.get("max_timeout_seconds"),
            "max_prompt_chars": acfg.get("max_prompt_chars"),
            "permission_mode": acfg.get("permission_mode") or _DEFAULT_ARTIFACT_PERMISSION,
        }

    def permission_boundary(self):
        """Honest description of the CLI's actual enforcement boundary.

        The official CLI 2.38.2 has no documented per-tool allowlist flag.  The
        prompt asks the model not to use tools; ``--permission-mode`` is an
        approval policy, not a tool whitelist.  ``ProcessSupervisor.allowed_tools``
        is only an output parser filter (it inspects reported tool calls after
        the process exited), never a CLI/OS enforcement mechanism.
        """
        return {
            "prompt_tool_request": "PROMPT_ONLY_NOT_ENFORCED",
            "cli_tool_permission_control": TOOL_RESTRICTION_NOT_ENFORCED,
            "process_supervisor_allowed_tools": "POST_HOC_OUTPUT_FILTER_ONLY",
            "filesystem_isolation": _filesystem_isolation_from_probe(),
            "filesystem_isolation_capability": _isolation_capability_view(),
            "permission_mode": self._artifact_cfg().get("permission_mode")
                               or _DEFAULT_ARTIFACT_PERMISSION,
            "permission_mode_meaning": "CLI approval policy, not a tool allowlist",
            "sensitive_real_project_files_allowed": False,
            "allowed_data_classes": ["FICTIONAL_TEXT", "SYNTHETIC_TEXT"],
        }

    def _exe(self):
        exe = self._config.get("executable")
        if not exe or not os.path.isabs(exe) or not os.path.isfile(exe):
            return None
        return exe

    def _canary(self, path, marker, model_id, effort):
        """Structural CLI canary check.  Provenance is recorded, not hidden."""
        if not path or not os.path.isfile(path):
            return False, "CANARY_EVIDENCE_MISSING", (
                "no CLI canary output found at %r" % path
            ), {}
        try:
            with open(path, "r", encoding="utf-8") as fh:
                canary = json.load(fh)
        except (OSError, ValueError) as exc:
            return False, "CANARY_EVIDENCE_INVALID", "cannot parse canary evidence: %s" % exc, {}
        detail = {
            "path": path,
            "provenance": canary.get("provenance"),
            "evidence_kind": canary.get("evidence_kind"),
            "session_id": canary.get("session_id"),
            "raw_stdout_path": canary.get("raw_stdout_path"),
        }
        raw_path = canary.get("raw_stdout_path")
        raw_sha = str(canary.get("raw_stdout_sha256") or "").lower()
        if raw_sha:
            if not raw_path or not os.path.isfile(raw_path):
                return False, "CANARY_RAW_STDOUT_MISSING", (
                    "canary declares a raw stdout hash but the file is absent"
                ), detail
            actual = _sha256_file(raw_path)
            detail["raw_stdout_sha256"] = actual
            if actual != raw_sha:
                return False, "CANARY_RAW_STDOUT_SHA_MISMATCH", (
                    "canary raw stdout hash mismatch"
                ), detail
        if str(canary.get("marker") or "") != str(marker or ""):
            return False, "CANARY_MARKER_MISMATCH", "canary marker does not match", detail
        if canary.get("model_id") != model_id or canary.get("effort") != effort:
            return False, "CANARY_MODEL_MISMATCH", "canary model/effort does not match config", detail
        if not canary.get("session_id"):
            return False, "CANARY_SESSION_MISSING", "canary has no real session id", detail
        exit_code = canary.get("exit_code")
        success_json = (
            exit_code is None
            and canary.get("is_error") is False
            and str(canary.get("subtype") or "") == "success"
        )
        if exit_code != 0 and not success_json:
            return False, "CANARY_EXIT_NONZERO", (
                "canary exit_code=%r and final JSON does not report is_error=false/subtype=success"
                % (exit_code,)
            ), detail
        return True, None, None, detail

    # ------------------------------------------------------------- native gate
    def _mcp_capability_gate(self):
        """Client-level MCP capability, never per-task submission evidence.

        A supported CLI MCP config entry satisfies this directly.  Otherwise an
        on-disk capability record is required: verified, five worker tools seen,
        raw stdout present and hashed.  It carries NO task_id requirement, which
        is exactly what removes the old circular dependency.
        """
        entry = self._config.get("mcp_config_entry") or "NONE"
        if entry != "NONE":
            return True, None, None, {"mcp_config_entry": entry, "source": "config_entry"}
        path = self._config.get("mcp_capability_evidence")
        if not path:
            return False, "NO_SUPPORTED_MCP_ENTRY", (
                "Doubao CLI 2.38.2 exposes no supported CLI/project-level MCP "
                "configuration entry and no client capability evidence is on file; "
                "a per-task submission record is NOT required and is NOT a substitute"
            ), {"mcp_config_entry": entry}
        if not os.path.isfile(path):
            return False, "MCP_CAPABILITY_EVIDENCE_MISSING", (
                "MCP capability evidence file not found: %r" % path
            ), {"mcp_config_entry": entry, "path": path}
        try:
            with open(path, "r", encoding="utf-8") as fh:
                evidence = json.load(fh)
        except (OSError, ValueError) as exc:
            return False, "MCP_CAPABILITY_EVIDENCE_INVALID", (
                "cannot parse MCP capability evidence: %s" % exc
            ), {"mcp_config_entry": entry, "path": path}
        if evidence.get("verified") is not True:
            return False, "MCP_CAPABILITY_UNVERIFIED", "capability evidence is not verified", {}
        required = set(self._config.get("mcp_required_tools") or ())
        observed = set(evidence.get("tool_names") or ())
        if not required.issubset(observed):
            return False, "MCP_CAPABILITY_TOOLS_INCOMPLETE", (
                "missing worker tools: %s" % sorted(required - observed)
            ), {}
        raw_path = evidence.get("raw_stdout_path")
        if not raw_path or not os.path.isfile(raw_path):
            return False, "MCP_CAPABILITY_RAW_MISSING", "raw CLI stdout evidence is absent", {}
        expected = str(evidence.get("raw_stdout_sha256") or "").lower()
        if expected != _sha256_file(raw_path):
            return False, "MCP_CAPABILITY_RAW_SHA_MISMATCH", "raw stdout SHA-256 mismatch", {}
        return True, None, None, {
            "mcp_config_entry": entry, "source": "capability_evidence", "path": path,
        }

    def gate_native_mcp(self, task=None):
        """Return (ok, error_code, error_summary, detail).  Read-only."""
        cfg = self._config
        detail = {"mode": EXECUTION_MODE_NATIVE, "mcp_config_entry": cfg.get("mcp_config_entry") or "NONE"}
        if cfg.get("enabled") is not True:
            return False, "REAL_ADAPTER_DISABLED", (
                "configs/doubao_cli.json enabled=false; explicit enable required"
            ), detail
        env_var = cfg.get("enable_env_var")
        if env_var and os.environ.get(env_var) != "1":
            return False, "REAL_ENABLE_ENV_MISSING", (
                "%s must be set to 1 for a real model launch" % env_var
            ), detail
        exe = self._exe()
        if not exe:
            return False, "OFFICIAL_CLI_NOT_FOUND", (
                "configured absolute CLI executable does not exist: %r" % cfg.get("executable")
            ), detail
        detail["executable"] = exe
        if cfg.get("identity_agent_id") != "doubao":
            return False, "IDENTITY_MISMATCH", (
                "configured identity must equal Gateway worker 'doubao'"
            ), detail
        ok, code, summary, canary_detail = self._canary(
            cfg.get("canary_evidence"), cfg.get("canary_marker"),
            cfg.get("model_id"), cfg.get("effort"),
        )
        detail["canary"] = canary_detail
        if not ok:
            return False, code, summary, detail
        ok, code, summary, mcp_detail = self._mcp_capability_gate()
        detail.update(mcp_detail)
        if not ok:
            return False, code, summary, detail
        return True, None, None, detail

    # ------------------------------------------------ CLI artifact worker gate
    def _allowance_gate(self, task):
        cfg = self._artifact_cfg()
        path = cfg.get("user_allowance_file")
        detail = {"allowance_path": path}
        if not path or not os.path.isfile(path):
            return False, "CLI_ARTIFACT_ALLOWANCE_MISSING", (
                "no explicit user allowance file for CLI_ARTIFACT_WORKER"
            ), detail
        try:
            with open(path, "r", encoding="utf-8") as fh:
                allowance = json.load(fh)
        except (OSError, ValueError) as exc:
            return False, "CLI_ARTIFACT_ALLOWANCE_INVALID", (
                "cannot parse user allowance: %s" % exc
            ), detail
        detail["granted_by"] = allowance.get("granted_by")
        detail["allowance_reference"] = allowance.get("reference")
        if allowance.get("allow") is not True:
            return False, "CLI_ARTIFACT_NOT_ALLOWED", "user allowance does not grant allow=true", detail
        if str(allowance.get("scope") or "") != EXECUTION_MODE_CLI_ARTIFACT:
            return False, "CLI_ARTIFACT_ALLOWANCE_SCOPE", (
                "allowance scope must be %s" % EXECUTION_MODE_CLI_ARTIFACT
            ), detail
        task_ids = allowance.get("task_ids")
        plan_scope = allowance.get("plan")
        task_id = str((task or {}).get("task_id") or "")
        if isinstance(plan_scope, dict):
            # Plan-scoped authorisation: binds plan revision, exact step and
            # persisted per-step run cap.  No wildcard of any kind is allowed.
            for label, value in (("plan_id", plan_scope.get("plan_id")),
                                 ("plan_version", plan_scope.get("plan_version")),
                                 ("plan_sha256", plan_scope.get("plan_sha256"))):
                if not value or "*" in str(value):
                    return False, "CLI_ARTIFACT_ALLOWANCE_SCOPE", (
                        "plan allowance %s is missing or contains a wildcard" % label
                    ), detail
            task_plan_id = str((task or {}).get("plan_id") or "")
            task_plan_version = str((task or {}).get("plan_version") or "")
            task_plan_sha = str((task or {}).get("plan_sha256") or "")
            task_step = str((task or {}).get("plan_step") or "")
            if task_plan_id != str(plan_scope.get("plan_id")):
                return False, "CLI_ARTIFACT_PLAN_NOT_ALLOWED", (
                    "task plan_id %r is not the authorised plan" % task_plan_id
                ), detail
            if task_plan_version != str(plan_scope.get("plan_version")):
                return False, "CLI_ARTIFACT_PLAN_VERSION", (
                    "task plan_version %r != authorised %r"
                    % (task_plan_version, plan_scope.get("plan_version"))
                ), detail
            if task_plan_sha.lower() != str(plan_scope.get("plan_sha256")).lower():
                return False, "CLI_ARTIFACT_PLAN_SHA", (
                    "task plan_sha256 does not match the authorised plan revision"
                ), detail
            steps = plan_scope.get("steps")
            if not isinstance(steps, dict) or not steps:
                return False, "CLI_ARTIFACT_ALLOWANCE_SCOPE", (
                    "plan allowance must name explicit steps"
                ), detail
            if "*" in steps or task_step not in steps:
                return False, "CLI_ARTIFACT_TASK_NOT_ALLOWED", (
                    "step %r is not explicitly covered by the plan allowance" % task_step
                ), detail
            step_allowance = steps[task_step]
            if not isinstance(step_allowance, dict):
                return False, "CLI_ARTIFACT_ALLOWANCE_INVALID", (
                    "step allowance must be an object"
                ), detail
            max_runs = int(step_allowance.get("max_runs", 1))
            if max_runs < 1:
                return False, "CLI_ARTIFACT_ALLOWANCE_EXHAUSTED", (
                    "allowance grants no runs for %s" % task_step
                ), detail
            detail.update({
                "plan_id": task_plan_id,
                "plan_version": task_plan_version,
                "plan_sha256": task_plan_sha,
                "plan_step": task_step,
                "max_runs": max_runs,
                "total_model_launches": allowance.get("total_model_launches"),
                "task_id": task_id,
            })
            return True, None, None, detail
        if not isinstance(task_ids, list) or not task_ids:
            return False, "CLI_ARTIFACT_ALLOWANCE_SCOPE", (
                "allowance must name at least one task id"
            ), detail
        if any("*" in str(t) for t in task_ids):
            return False, "CLI_ARTIFACT_ALLOWANCE_SCOPE", (
                "wildcard task ids are forbidden; name exact task ids"
            ), detail
        if task_id not in [str(t) for t in task_ids]:
            return False, "CLI_ARTIFACT_TASK_NOT_ALLOWED", (
                "task %r is not covered by the user allowance" % task_id
            ), detail
        if int(allowance.get("max_runs", 1)) < 1:
            return False, "CLI_ARTIFACT_ALLOWANCE_EXHAUSTED", (
                "allowance grants no runs"
            ), detail
        detail["max_runs"] = int(allowance.get("max_runs", 1))
        return True, None, None, detail

    def gate_cli_artifact(self, task=None, budget=None):
        """Return (ok, error_code, error_summary, detail).  Read-only.

        Requires: official executable, explicit user allowance, model/effort
        allowlist, budget caps, legal work directory and CLI canary.
        Explicitly does NOT require any MCP tool-call evidence.
        """
        cfg = self._config
        acfg = self._artifact_cfg()
        detail = {
            "mode": EXECUTION_MODE_CLI_ARTIFACT,
            "mcp_config_entry": cfg.get("mcp_config_entry") or "NONE",
            "mcp_required": False,
            "permission_mode": acfg.get("permission_mode") or _DEFAULT_ARTIFACT_PERMISSION,
            "allowed_models": list(acfg.get("allowed_models") or []),
            "allowed_efforts": list(acfg.get("allowed_efforts") or []),
            "max_timeout_seconds": acfg.get("max_timeout_seconds"),
            "max_prompt_chars": acfg.get("max_prompt_chars"),
            "tool_restriction": TOOL_RESTRICTION_NOT_ENFORCED,
            "filesystem_isolation": _filesystem_isolation_from_probe(),
            "filesystem_isolation_capability": _isolation_capability_view(),
            "permission_boundary": self.permission_boundary(),
        }
        if acfg.get("enabled") is not True:
            return False, "CLI_ARTIFACT_DISABLED", (
                "artifact_worker.enabled=false; CLI_ARTIFACT_WORKER is off by default"
            ), detail
        env_var = acfg.get("enable_env_var")
        if env_var and os.environ.get(env_var) != "1":
            return False, "CLI_ARTIFACT_ENV_MISSING", (
                "%s must be set to 1 for a CLI artifact launch" % env_var
            ), detail
        exe = self._exe()
        if not exe:
            return False, "OFFICIAL_CLI_NOT_FOUND", (
                "configured absolute CLI executable does not exist: %r" % cfg.get("executable")
            ), detail
        detail["executable"] = exe
        ok, code, summary, allowance_detail = self._allowance_gate(task)
        detail.update(allowance_detail)
        if not ok:
            return False, code, summary, detail
        if cfg.get("identity_agent_id") != "doubao":
            return False, "IDENTITY_MISMATCH", (
                "configured identity must equal Gateway worker 'doubao'"
            ), detail

        model = acfg.get("model_id") or cfg.get("model_id")
        effort = acfg.get("effort") or cfg.get("effort")
        detail["model_id"] = model
        detail["effort"] = effort
        if model not in (acfg.get("allowed_models") or []):
            return False, "CLI_ARTIFACT_MODEL_NOT_ALLOWED", (
                "model %r is not in allowed_models" % model
            ), detail
        if effort not in (acfg.get("allowed_efforts") or []):
            return False, "CLI_ARTIFACT_EFFORT_NOT_ALLOWED", (
                "effort %r is not in allowed_efforts" % effort
            ), detail

        task_budget = budget if isinstance(budget, dict) else {}
        timeout = task_budget.get("timeout_seconds")
        cap = acfg.get("max_timeout_seconds")
        if timeout is not None and cap is not None and int(timeout) > int(cap):
            return False, "CLI_ARTIFACT_BUDGET_INVALID", (
                "timeout_seconds=%r exceeds cap %r" % (timeout, cap)
            ), detail
        if task_budget.get("max_launches") not in (None, 1):
            return False, "CLI_ARTIFACT_BUDGET_INVALID", "max_launches must be 1", detail

        try:
            work_dir = validate_work_root((task or {}).get("work_dir"), acfg.get("allowed_work_roots"))
        except ScopeError as exc:
            return False, "CLI_ARTIFACT_WORK_DIR_INVALID", str(exc), detail
        detail["work_dir"] = work_dir

        ok, code, summary, canary_detail = self._canary(
            acfg.get("canary_evidence") or cfg.get("canary_evidence"),
            acfg.get("canary_marker") or cfg.get("canary_marker"),
            model, effort,
        )
        detail["canary"] = canary_detail
        if not ok:
            return False, code, summary, detail
        return True, None, None, detail

    def readiness_for(self, task, budget=None):
        mode = resolve_execution_mode(task, self._default_mode())
        if mode == EXECUTION_MODE_CLI_ARTIFACT:
            ok, code, summary, detail = self.gate_cli_artifact(task, budget=budget)
        else:
            ok, code, summary, detail = self.gate_native_mcp(task)
        return {
            "execution_mode": mode,
            "status": "READY" if ok else "BLOCKED",
            "error_code": code,
            "error_summary": summary,
            "detail": detail,
        }

    # ---------------------------------------------------------------- contract
    def probe(self) -> dict:
        native = self.gate_native_mcp()
        if native[0]:
            return self._result(status="READY", model_id=self._config.get("model_id"))
        artifact = self.gate_cli_artifact()
        if artifact[0]:
            return self._result(status="READY", model_id=self._config.get("model_id"))
        return self._result(status="BLOCKED", error_code=native[1],
                            error_summary="probe: %s" % native[2])

    def capabilities(self) -> dict:
        native = self.gate_native_mcp()
        artifact = self.gate_cli_artifact()
        ok = native[0] or artifact[0]
        support = {
            "probe": "READY" if ok else "BLOCKED",
            "capabilities": "READY" if ok else "BLOCKED",
            "ensure_session": "READY" if ok else "BLOCKED",
            "dispatch": "READY" if native[0] else "BLOCKED",
            "dispatch_artifact": "READY" if artifact[0] else "BLOCKED",
            "watch": "READY" if ok else "UNSUPPORTED",
            "status": "READY" if ok else "UNSUPPORTED",
            "cancel": "READY" if ok else "UNSUPPORTED",
            "transcript": "READY" if ok else "UNSUPPORTED",
        }
        payload = {
            "adapter_id": self.adapter_id,
            "client_version": self.client_version,
            "status": "READY" if ok else "BLOCKED",
            "support": support,
            "model_id": self._config.get("model_id"),
            "effort": self._config.get("effort"),
            "mcp_config_entry": self._config.get("mcp_config_entry") or "NONE",
            "permission_boundary": self.permission_boundary(),
            "execution_modes": {
                EXECUTION_MODE_NATIVE: {
                    "status": "READY" if native[0] else "BLOCKED",
                    "error_code": native[1],
                },
                EXECUTION_MODE_CLI_ARTIFACT: {
                    "status": "READY" if artifact[0] else "BLOCKED",
                    "error_code": artifact[1],
                },
            },
        }
        if not ok:
            payload.update({"error_code": native[1], "error_summary": native[2]})
        return payload

    def ensure_session(self, task: dict) -> dict:
        if not (self.gate_native_mcp(task)[0] or self.gate_cli_artifact(task)[0]):
            gate = self.gate_native_mcp(task)
            return self._result(status="BLOCKED", error_code=gate[1],
                                error_summary="ensure_session: %s" % gate[2])
        return self._result(
            status="UNKNOWN",
            session_id=None,
            error_code="SESSION_LAZY",
            error_summary="the official CLI creates the session during dispatch; no session was created here",
        )

    def _resolve_actual_prompt(self, task, prompt):
        """Resolve the exact CLI input text and the dispatch kind.

        Returns ``(actual_prompt, is_resume, error_code, error_summary)``.
        On success ``error_code`` is None and ``actual_prompt`` is the final
        text (after template expansion) that MUST be used for both ``build_argv``
        and the SHA-256 authority check.  On failure ``actual_prompt`` is None
        and the reason is a structured error code, never an exception.

        New task: ``prompt`` must be a non-empty string.
        Resume is unsupported until the session binding and CLI protocol are
        established by an authority independent of caller-supplied fields.
        """
        resume_id = task.get("resume_session_id")
        if resume_id is not None or task.get("resume_authorization") is not None:
            if not isinstance(resume_id, str) or not resume_id.strip():
                return None, False, "RESUME_SESSION_ID_INVALID", "resume session id must be a non-empty string"
            grant = task.get("resume_authorization")
            if (not isinstance(grant, dict) or grant.get("authorized") is not True
                    or grant.get("resume_session_id") != resume_id
                    or not isinstance(grant.get("granted_by"), str)
                    or not grant["granted_by"].strip()):
                return None, False, "RESUME_AUTHORIZATION_REQUIRED", "resume grant fields are invalid"
            if prompt is not None and not isinstance(prompt, str):
                return None, False, "PROMPT_INVALID_TYPE", "resume prompt must be a string or None"
            return None, False, "RESUME_UNSUPPORTED", (
                "resume requires authoritative session binding and a verified CLI protocol"
            )
        if prompt is None:
            return None, False, "PROMPT_REQUIRED", (
                "a new task requires a non-empty string prompt; resume requires "
                "resume_session_id and resume_authorization"
            )
        if not isinstance(prompt, str):
            return None, False, "PROMPT_INVALID_TYPE", (
                "a new task prompt must be a string; resume requires "
                "resume_session_id and resume_authorization"
            )
        if not prompt.strip():
            return None, False, "PROMPT_REQUIRED", (
                "a new task requires a non-empty string prompt; resume requires "
                "resume_session_id and resume_authorization"
            )
        template = self._config.get("prompt_template", "{prompt}")
        if not isinstance(template, str):
            return None, False, "PROMPT_TEMPLATE_INVALID", (
                "prompt_template must be a string"
            )
        try:
            expanded = template.format(
                task_id=task.get("task_id", "unknown"),
                prompt=prompt,
            )
        except (KeyError, ValueError, IndexError) as exc:
            return None, False, "PROMPT_TEMPLATE_INVALID", (
                "prompt_template expansion failed: %s" % exc
            )
        return expanded, False, None, None

    def resolve_dispatch_prompt(self, task):
        """Public tuple form used by the CLI dispatcher (single data source).

        Returns ``(actual_prompt, error_code, error_summary)``.  The dispatcher
        MUST hash the returned prompt, never the raw task prompt, because
        ``_launch`` later expands the same template before the authority check.
        """
        actual, _is_resume, code, summary = self._resolve_actual_prompt(
            task if isinstance(task, dict) else {}, (task or {}).get("prompt"))
        return actual, code, summary

    def build_argv(self, task, work_dir, prompt=None, execution_mode=None):
        """Build the launch command.  Never grants a launch right itself.

        ``prompt`` is the already-resolved ``actual_prompt`` on the launch path;
        the ``None`` fallback below only serves direct read-only callers and is
        never used by ``_launch`` (which resolves it once via
        ``_resolve_actual_prompt`` and hashes that same string).
        """
        cfg = self._config
        mode = execution_mode or resolve_execution_mode(task, self._default_mode())
        if mode == EXECUTION_MODE_CLI_ARTIFACT:
            acfg = self._artifact_cfg()
            model = acfg.get("model_id") or cfg.get("model_id")
            effort = acfg.get("effort") or cfg.get("effort")
            permission = acfg.get("permission_mode") or _DEFAULT_ARTIFACT_PERMISSION
        else:
            model = cfg.get("model_id")
            effort = cfg.get("effort")
            permission = cfg.get("permission_mode") or _DEFAULT_ARTIFACT_PERMISSION
        if prompt is None:
            prompt = cfg.get("prompt_template", "{prompt}").format(
                task_id=task.get("task_id", "unknown"),
                prompt=str(task.get("prompt") or ""),
            )
        return [
            cfg["executable"],
            "-C", work_dir,
            "-p", prompt,
            "--model", model,
            "--effort", effort,
            "--permission-mode", permission,
            "--output-format", "json",
        ]

    # ----------------------------------------------------------------- native
    def _dispatch_native(self, task):
        ok, code, summary, _detail = self.gate_native_mcp(task)
        if not ok:
            return self._result(status="BLOCKED", error_code=code,
                                error_summary="dispatch: %s" % summary)
        return self._launch(task, work_dir=os.path.abspath(self._config.get("work_dir") or os.getcwd()),
                            prompt=task.get("prompt"),
                            execution_mode=EXECUTION_MODE_NATIVE)

    def _isolation_launch_gate(self):
        """Fail-closed gate (A2/P0-01): a real CLI process starts only with OS isolation.

        Deliberately separate from A3's prompt/resume lifecycle
        (``checked_authority``) so both fixes remain independently auditable.
        """
        cap = _probe_isolation_capability()
        if cap is None or not cap.enforced:
            code = (cap.evidence.get("code") if cap is not None
                    else "ISOLATION_MODULE_UNAVAILABLE")
            return False, "OS_ISOLATION_NOT_ENFORCED", (
                "real CLI launch blocked: OS isolation not enforced (probe=%s)" % code
            )
        return True, None, None

    # --------------------------------------------------------------- artifact
    def dispatch_artifact(self, task, run_id, prompt, timeout=None):
        """Start ONE CLI process for the artifact protocol.  No MCP involved."""
        ok, code, summary, _detail = self.gate_cli_artifact(task)
        if not ok:
            return self._result(status="BLOCKED", error_code=code,
                                error_summary="dispatch_artifact: %s" % summary)
        work_dir = task.get("work_dir")
        try:
            work_dir = validate_work_root(work_dir, self._artifact_cfg().get("allowed_work_roots"))
        except ScopeError as exc:
            return self._result(status="BLOCKED", error_code="CLI_ARTIFACT_WORK_DIR_INVALID",
                                error_summary=str(exc))
        return self._launch(task, work_dir=work_dir, prompt=prompt,
                            execution_mode=EXECUTION_MODE_CLI_ARTIFACT,
                            run_id=run_id, timeout=timeout)

    def dispatch(self, task: dict) -> dict:
        mode = resolve_execution_mode(task, self._default_mode())
        if mode == EXECUTION_MODE_NATIVE:
            return self._dispatch_native(task)
        return self._result(
            status="BLOCKED",
            error_code="CLI_ARTIFACT_REQUIRES_PROTOCOL",
            error_summary=(
                "CLI_ARTIFACT_WORKER must be started through ArtifactWorker so the pre-"
                "generated ids and the structured artifact are enforced"
            ),
        )

    def _launch(self, task, work_dir, prompt, execution_mode, run_id=None, timeout=None):
        run_id = str(run_id or task.get("run_id") or "")
        authority = task.get("dispatch_authority")
        if (type(authority) is not DispatchAuthority
                or self._dispatch_authority_database is None
                or os.path.realpath(authority.database) != self._dispatch_authority_database
                or not run_id
                or any(not isinstance(task.get(key), str) or not task[key].strip()
                       for key in ("plan_id", "step_id", "attempt_id"))):
            return self._result(status="BLOCKED", error_code="LEADER_AUTHORITY_REQUIRED",
                                error_summary="real CLI launch requires a full plan tuple and Leader authority")
        # Resolve the exact CLI input ONCE.  This single string is used for
        # argv and for the SHA-256 authority check: no argv/hash divergence.
        # Input validation runs BEFORE the environment gate so prompt/resume
        # boundary errors remain observable and independently testable.
        actual_prompt, is_resume, code, summary = self._resolve_actual_prompt(task, prompt)
        if code is not None:
            return self._result(status="BLOCKED", error_code=code,
                                error_summary=summary, run_id=run_id)
        # A2/P0-01 fail-closed gate: no OS enforcement => no real process.
        # Placed after input validation but before any argv/Popen side effects.
        iso_ok, iso_code, iso_summary = self._isolation_launch_gate()
        if not iso_ok:
            return self._result(status="BLOCKED", error_code=iso_code,
                                error_summary=iso_summary)
        cfg = self._config
        acfg = self._artifact_cfg()
        os.makedirs(work_dir, exist_ok=True)
        run_id = str(run_id or task.get("dispatch_run_id") or task.get("run_id") or uuid.uuid4().hex)
        run_dir = os.path.join(work_dir, ".dispatcher-runs", run_id)
        default_timeout = (acfg.get("timeout_seconds") if execution_mode == EXECUTION_MODE_CLI_ARTIFACT
                           else cfg.get("timeout_seconds")) or 300
        timeout = int(timeout or task.get("timeout_seconds") or default_timeout)
        # ProcessSupervisor.allowed_tools is used ONLY to annotate/parse the
        # model's reported tool calls after the process exits.  It is NOT a CLI
        # flag, NOT an OS sandbox and NOT a tool whitelist.  The current CLI
        # provides no reliable per-tool disable flag (TOOL_RESTRICTION_NOT_ENFORCED).
        allowed_tools = tuple(cfg.get("allowed_tools") or ())
        supervisor = ProcessSupervisor(run_dir, timeout=timeout, allowed_tools=allowed_tools,
                                       run_id=run_id,
                                       attempt_id=task.get("attempt_id"),
                                       evidence_dir=task.get("dispatcher_evidence_dir"))
        self._supervisors[run_id] = supervisor
        # A2-04/P2-10 (additional fix): allowlist env instead of full inheritance,
        # so tokens/credentials in the host environment are not leaked to the CLI.
        env = client_env()
        env["AH_DISPATCHER_RUN_ID"] = run_id
        env["PYTHONUTF8"] = "1"
        if is_resume:
            # Observable resume binding without inventing an unverified CLI flag.
            env["AH_DISPATCHER_RESUME_SESSION_ID"] = task["resume_session_id"]
        argv = self.build_argv(task, work_dir, prompt=actual_prompt, execution_mode=execution_mode)
        def checked_authority():
            # Runs immediately before Popen.  Every refusal is a dedicated
            # exception so the adapter boundary can return structured BLOCKED
            # instead of leaking AttributeError/ValueError/RuntimeError.
            try:
                actual_sha256 = hashlib.sha256(actual_prompt.encode("utf-8")).hexdigest()
                if actual_sha256 != task.get("prompt_sha256"):
                    raise LaunchAuthorityRefused(
                        "actual CLI input does not match the authoritative prompt hash")
                receipt = authorize_process_start(authority, task, client_id=self.adapter_id,
                                                   model_id=argv[argv.index("--model") + 1])
                expected = {"plan_id": task["plan_id"], "step_id": task["step_id"],
                            "attempt_id": task["attempt_id"], "run_id": run_id,
                            "state": "START_GRANTED"}
                if not isinstance(receipt, dict) or any(receipt.get(k) != v for k, v in expected.items()):
                    raise LaunchAuthorityRefused(
                        "Leader launch authority receipt does not match the task tuple")
                return receipt
            except LaunchAuthorityRefused:
                raise
            except Exception as exc:
                raise LaunchAuthorityRefused(
                    "process start authority verification failed: %s" % type(exc).__name__) from exc
        launch_options = {"before_spawn": checked_authority}
        try:
            pid, outcome = supervisor.launch(argv, cwd=work_dir, env=env, run_id=run_id,
                                             attempt_id=task.get("attempt_id"),
                                             **launch_options)
        except LaunchAuthorityRefused as exc:
            # No process was started.  Return a decisive gate result; do NOT
            # catch unrelated exceptions (they must stay UNCERTAIN upstream).
            return self._result(
                status="BLOCKED", error_code="LAUNCH_AUTHORITY_REFUSED",
                error_summary=str(exc), run_id=run_id,
                evidence_paths=[supervisor.stdout_path, supervisor.stderr_path],
            )
        if outcome.get("reason") == "OS_ISOLATION_UNAVAILABLE":
            return self._result(status="BLOCKED", run_id=run_id,
                                error_code="OS_ISOLATION_UNAVAILABLE")
        stdout_text, stderr_text = "", ""
        for path, target in ((supervisor.stdout_path, "out"), (supervisor.stderr_path, "err")):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    if target == "out":
                        stdout_text = fh.read()
                    else:
                        stderr_text = fh.read()
            except OSError:
                pass
        exit_code = outcome.get("exit_code") if isinstance(outcome, dict) else None
        parsed = parse_cli_output(
            stdout_text, stderr_text, exit_code,
            task_id=task.get("task_id"), allowed_tools=allowed_tools,
        )
        parsed_path = os.path.join(run_dir, "cli_result.json")
        try:
            with open(parsed_path, "w", encoding="utf-8") as fh:
                json.dump(parsed, fh, ensure_ascii=False, indent=2, sort_keys=True, default=str)
        except OSError:
            parsed_path = None
        session_id = parsed["session_id"]  # final JSON only; logs' root id is never used
        record = {
            "run_id": run_id, "pid": pid, "outcome": outcome, "argv": argv,
            "execution_mode": execution_mode,
            "model_id": (acfg.get("model_id") if execution_mode == EXECUTION_MODE_CLI_ARTIFACT
                         else cfg.get("model_id")),
            "effort": (acfg.get("effort") if execution_mode == EXECUTION_MODE_CLI_ARTIFACT
                       else cfg.get("effort")),
            "session_id": session_id, "supervisor": supervisor, "parsed": parsed,
            "parsed_path": parsed_path, "stdout_path": supervisor.stdout_path,
            "stderr_path": supervisor.stderr_path, "cancel_path": supervisor.cancel_path,
            "launch_path": supervisor.launch_path,
            "outcome_path": supervisor.outcome_path,
            "launch_sha256": (outcome.get("launch_sha256")
                              if isinstance(outcome, dict) else None),
            "started_at": (outcome.get("started_at")
                           if isinstance(outcome, dict) else None),
            "started_at_epoch": (outcome.get("started_at_epoch")
                                 if isinstance(outcome, dict) else None),
            "usage_status": "UNKNOWN", "provider_usage": None,
            "is_resume": is_resume,
            "resume_session_id": task["resume_session_id"] if is_resume else None,
        }
        self._runs[run_id] = record
        run_record_path = os.path.join(run_dir, "run.json")
        try:
            with open(run_record_path, "w", encoding="utf-8") as fh:
                json.dump({
                    "run_id": run_id, "pid": pid, "outcome": outcome, "argv": argv,
                    "execution_mode": execution_mode,
                    "model_id": record["model_id"], "effort": record["effort"],
                    "session_id": session_id, "parsed": parsed,
                    "parsed_path": parsed_path,
                    "stdout_path": supervisor.stdout_path,
                    "stderr_path": supervisor.stderr_path,
                    "cancel_path": supervisor.cancel_path,
                    "launch_path": supervisor.launch_path,
                    "outcome_path": supervisor.outcome_path,
                    "launch_sha256": (outcome.get("launch_sha256")
                                      if isinstance(outcome, dict) else None),
                    "started_at": (outcome.get("started_at")
                                   if isinstance(outcome, dict) else None),
                    "started_at_epoch": (outcome.get("started_at_epoch")
                                         if isinstance(outcome, dict) else None),
                    "timeout": timeout,
                    "is_resume": is_resume,
                    "resume_session_id": record["resume_session_id"],
                }, fh, ensure_ascii=False, indent=2, sort_keys=True, default=str)
        except OSError:
            run_record_path = None
        record["run_record_path"] = run_record_path
        evidence = [supervisor.stdout_path, supervisor.stderr_path]
        if parsed_path:
            evidence.append(parsed_path)
        if pid is None:
            return self._result(
                status="BLOCKED", model_id=record["model_id"], run_id=run_id,
                evidence_paths=evidence, error_code="PROCESS_NOT_STARTED",
                error_summary=str(outcome),
            )
        verdict = parsed["verdict"]
        summary = (
            "mode=%s; verdict=%s; session_id=%s; root_session_id=%s; tool_calls=%d; "
            "truncated=%s; is_error=%s; subtype=%s; exit_code=%s"
            % (
                execution_mode, verdict, session_id, parsed["root_session_id"],
                parsed["tool_call_count"], parsed["tool_calls_truncated"],
                parsed["is_error"], parsed["subtype"], exit_code,
            )
        )
        if execution_mode == EXECUTION_MODE_CLI_ARTIFACT:
            # No business verdict exists in this mode; the worker validates the
            # artifact and the Leader decides.  Never map this to a submission.
            status, code = ("UNKNOWN", "ARTIFACT_VALIDATION_PENDING")
            if verdict in ("PARSE_FAILED", "EXIT_NONZERO", "CLI_REPORTED_ERROR"):
                status, code = "UNKNOWN", "CLI_EXECUTION_INCONCLUSIVE"
        else:
            mapping = {
                "PARSE_FAILED": ("UNKNOWN", "CLI_OUTPUT_UNPARSEABLE"),
                "EXIT_NONZERO": ("BLOCKED", "CLI_EXECUTION_FAILED"),
                "CLI_REPORTED_ERROR": ("BLOCKED", "CLI_EXECUTION_FAILED"),
                "CLI_SUCCESS_NO_TOOL_CALLS": ("UNKNOWN", "MODEL_TOOL_CALL_NOT_OBSERVED"),
                "CLI_TOOL_CALLS_OBSERVED": ("UNKNOWN", "LEADER_RECONCILE_REQUIRED"),
            }
            status, code = mapping.get(verdict, ("UNKNOWN", "CLI_VERDICT_UNKNOWN"))
        return self._result(
            status=status, model_id=record["model_id"], session_id=session_id,
            run_id=run_id, evidence_paths=evidence, error_code=code,
            error_summary=summary,
        )

    def _record(self, run_id):
        """Load a run record from memory or from the persisted run directory."""
        record = self._runs.get(run_id)
        if record:
            return record
        acfg = self._artifact_cfg()
        bases = [acfg.get("work_dir_default"), self._config.get("work_dir")]
        bases += list(acfg.get("allowed_work_roots") or [])
        candidates = []
        for base in [b for b in bases if b]:
            base = os.path.abspath(base)
            candidates.append(os.path.join(base, ".dispatcher-runs", str(run_id), "run.json"))
            # Artifact runs live one directory deeper (one per task).
            try:
                for name in os.listdir(base):
                    candidates.append(os.path.join(
                        base, name, ".dispatcher-runs", str(run_id), "run.json"))
            except OSError:
                continue
        for path in candidates:
            if not os.path.isfile(path):
                continue
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    saved = json.load(fh)
            except (OSError, ValueError):
                continue
            if saved.get("run_id") != str(run_id):
                continue
            saved["supervisor"] = None
            saved.setdefault("stdout_path", os.path.join(os.path.dirname(path), "stdout.jsonl"))
            saved.setdefault("stderr_path", os.path.join(os.path.dirname(path), "stderr.log"))
            saved.setdefault("cancel_path", os.path.join(os.path.dirname(path), "cancel.request"))
            saved.setdefault("execution_mode", EXECUTION_MODE_NATIVE)
            self._runs[str(run_id)] = saved
            return saved
        return None

    def run_detail(self, run_id: str):
        """Non-contract detail for ledger/cost accounting; never a verdict."""
        record = self._record(run_id)
        if not record:
            return None
        return {
            "run_id": run_id,
            "pid": record.get("pid"),
            "outcome": record.get("outcome"),
            "session_id": record.get("session_id"),
            "parsed": record.get("parsed"),
            "execution_mode": record.get("execution_mode"),
            "evidence_paths": [
                record.get("stdout_path"), record.get("stderr_path"),
                record.get("parsed_path"), record.get("run_record_path"),
                record.get("launch_path"), record.get("outcome_path"),
            ],
            "launch_evidence": self.launch_evidence(run_id),
            "process_started": bool(
                isinstance(record.get("pid"), int) and record.get("pid") > 0
                and not isinstance(record.get("pid"), bool)),
        }

    def process_start_fact(self, run_id: str):
        """Parent-observed launch state, including failure before CLI parsing."""
        supervisor = self._supervisors.get(str(run_id))
        return dict(supervisor.start_fact or {}) if supervisor else {}

    def launch_evidence(self, run_id: str):
        """Verify the on-disk snapshot against the in-process Popen record."""
        fact = self.process_start_fact(run_id)
        if fact.get("process_started") is not True:
            return None
        launch_path = fact.get("launch_record_path")
        expected = fact.get("launch_sha256")
        if not launch_path or not expected:
            return None
        try:
            with open(launch_path, "rb") as fh:
                raw = fh.read(65537)
            if len(raw) > 65536 or hashlib.sha256(raw).hexdigest() != expected:
                return None
            launch = json.loads(raw)
        except (OSError, ValueError):
            return None
        if (not isinstance(launch, dict) or launch.get("run_id") != str(run_id)
                or launch.get("attempt_id") != fact.get("attempt_id")):
            return None
        pid = launch.get("pid")
        if type(pid) is not int or pid != fact["pid"]:
            return None
        return {
            "trusted": True,
            "schema": "ah-process-launch-evidence/1",
            "source": "ProcessSupervisor.launch.json",
            "adapter_class": type(self).__name__,
            "run_id": str(run_id),
            "attempt_id": fact.get("attempt_id"),
            "pid": pid,
            "started_at": fact["started_at"],
            "started_at_epoch": fact["started_at_epoch"],
            "argv": launch.get("argv"),
            "cwd": launch.get("cwd"),
            "launch_record_path": launch_path,
            "launch_sha256": expected,
        }

    def parsed_result(self, run_id: str):
        record = self._record(run_id)
        return dict(record.get("parsed") or {}) if record else None

    def _readback_gate(self, run_id):
        """Read-only ops on an existing local record need no launch gate.

        With no local record the mode gate still applies, so a disabled
        adapter keeps returning BLOCKED instead of fabricating state.
        """
        record = self._record(run_id) if run_id else None
        if record:
            return True, None, None, {"source": "local_run_record"}
        mode = self._default_mode()
        if mode == EXECUTION_MODE_CLI_ARTIFACT:
            return self.gate_cli_artifact({})
        return self.gate_native_mcp({})

    def watch(self, run_id: str) -> dict:
        gate = self._readback_gate(run_id)
        if not gate[0]:
            return self._result(status="BLOCKED", error_code=gate[1],
                                error_summary="watch: %s" % gate[2])
        record = self._record(run_id)
        if not record:
            return self._unsupported("watch", "no supervised run for %s" % run_id)
        return self._result(
            status="UNKNOWN", run_id=run_id,
            evidence_paths=[record.get("stdout_path"), record.get("stderr_path")],
            error_code="READBACK_PENDING",
            error_summary="process outcome=%s is not a submission verdict" % record.get("outcome"),
        )

    def status(self, run_id: str) -> dict:
        gate = self._readback_gate(run_id)
        if not gate[0]:
            return self._result(status="BLOCKED", error_code=gate[1],
                                error_summary="status: %s" % gate[2])
        record = self._record(run_id)
        if not record:
            return self._unsupported("status", "no supervised run for %s" % run_id)
        parsed = record.get("parsed") or {}
        return self._result(
            status="UNKNOWN", run_id=run_id,
            session_id=record.get("session_id"),
            evidence_paths=[record.get("stdout_path"), record.get("stderr_path"),
                            record.get("parsed_path")],
            error_code="READBACK_PENDING",
            error_summary=(
                "mode=%s; outcome=%s; verdict=%s; tool_calls=%s; is_error=%s"
                % (record.get("execution_mode"), record.get("outcome"), parsed.get("verdict"),
                   parsed.get("tool_call_count"), parsed.get("is_error"))
            ),
        )

    def cancel(self, run_id: str) -> dict:
        gate = self._readback_gate(run_id)
        if not gate[0]:
            return self._result(status="BLOCKED", error_code=gate[1],
                                error_summary="cancel: %s" % gate[2])
        record = self._record(run_id)
        if not record:
            return self._unsupported("cancel", "no supervised run for %s" % run_id)
        cancel_path = record.get("cancel_path")
        if record.get("supervisor") is not None:
            record["supervisor"].request_cancel()
        elif cancel_path:
            with open(cancel_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("cancel requested by dispatcher\n")
        else:
            return self._unsupported("cancel", "no dedicated cancel path in run record")
        return self._result(
            status="UNKNOWN", run_id=run_id, evidence_paths=[cancel_path],
            error_code="CANCEL_REQUESTED",
            error_summary="cancel.request written for this run only",
        )

    def transcript(self, run_id: str) -> dict:
        gate = self._readback_gate(run_id)
        if not gate[0]:
            return self._result(status="BLOCKED", error_code=gate[1],
                                error_summary="transcript: %s" % gate[2])
        record = self._record(run_id)
        if not record:
            return self._unsupported("transcript", "no supervised run for %s" % run_id)
        return self._result(
            status="UNKNOWN", run_id=run_id,
            evidence_paths=[record.get("stdout_path"), record.get("stderr_path"),
                            record.get("parsed_path")],
            error_code="TRANSCRIPT_PENDING",
            error_summary="raw stdout/stderr and parsed CLI fields returned; no verdict inferred",
        )


# Spec-facing alias (older name used in the implementation notes).
DoubaoCliAdapter = DoubaoAdapter
