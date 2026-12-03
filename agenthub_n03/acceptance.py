# -*- coding: utf-8 -*-
"""The only path to a real model request — and it cannot self-approve.

A plan prints an ``approval_token`` derived from the exact argv, model, effort
and prompt.  Execution requires a separate JSON approval file that carries that
token, a named approver, a one-request budget and an expiry.  Without it the
entry point returns ``APPROVAL_REQUIRED`` and launches nothing.

P02 hardening: ``execute`` no longer spawns a client process.  A direct spawn
would bypass the AgentHub Controller, L01 and the existing authorization budget,
so the route is fail-closed and the approved step must be dispatched through
``agenthub-controller``.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .inventory import record_index, scan
from .policy import model_choice
from .util import sha256_text, stable_json, utc_now

PROMPT = "Reply with exactly N03_OK and nothing else."
PROMPT_ID = "N03_ACCEPTANCE_PROBE_V1"


def _base_plan(client: str) -> dict:
    return {
        "schema": "agenthub.n03.acceptance-plan/1",
        "client": client,
        "prompt_id": PROMPT_ID,
        "prompt_sha256": sha256_text(PROMPT),
        "model_requests": 0,
        "executed": False,
        "global_config_touched": False,
        "credentials_printed": False,
    }


def _blocked(plan: dict, code: str, detail: str, fix: str = "") -> dict:
    return {**plan, "status": "BLOCKED", "blocked_reason": code,
            "detail": detail, "fix": fix, "runnable": False,
            "approval_required": True}


def plan(client_key: str, *, task: str = "text", model: str | None = None,
         reasoning: str | None = None, confirm_expensive: bool = False,
         confirm_high: bool = False, scan_document: dict | None = None,
         argv_verified: bool = False, probe_help: bool = False) -> dict:
    document = scan_document or scan(probe=False)
    index = record_index(document)
    item = index.get(client_key)
    plan_doc = _base_plan(client_key)
    if not item:
        return _blocked(plan_doc, "UNKNOWN_CLIENT", "client is not in the N03 catalog")
    if client_key == "local":
        return _blocked(plan_doc, "LOCAL_HAS_NO_MODEL", "Local is deterministic; no acceptance run is applicable")
    if client_key == "workbuddy":
        return _blocked(plan_doc, "MANUAL_ONLY", "WorkBuddy has no verified headless path",
                        "Use a manual handoff card.")
    if client_key == "opencode":
        return _blocked(plan_doc, "K03_COOLDOWN", "OpenCode is in K03 cooldown",
                        "Wait for quota recovery or choose another worker.")
    if not item.get("installed") or not item.get("selected"):
        return _blocked(plan_doc, "CLIENT_NOT_USABLE",
                        "no usable executable entry was resolved",
                        "Repair the client or rerun scan.")
    gates = item.get("gates") or {}
    if client_key == "doubao":
        if task == "file_write":
            return _blocked(plan_doc, "DOUBAO_FILE_WRITE_GATE_CLOSED",
                            "file write is advertised but not verified",
                            "Keep the gate closed until real evidence exists.")
        return _blocked(plan_doc, "CLI_ARGS_UNVERIFIED",
                        "no verified headless argv for the Doubao CLI",
                        "A separate CLI capability probe is required first.")
    if client_key == "codex" and gates.get("billing") == "UNKNOWN_BLOCKED":
        return _blocked(plan_doc, "CODEX_BILLING_UNKNOWN",
                        "third-party billing source is unknown; Codex is not auto-started",
                        "Confirm the billing account and record billing_acknowledged in the approval file.")
    if client_key == "deepseek" and item.get("auth_state") != "PRESENT_UNVERIFIED":
        return _blocked(plan_doc, "CREDENTIAL_MISSING",
                        "DeepSeek host credential is missing: %s"
                        % ", ".join((item.get("provider") or {}).get("missing") or []),
                        "python -m agenthub_n03 credentials show --client deepseek")

    choice = model_choice(item, model=model, reasoning=reasoning,
                          confirm_expensive=confirm_expensive,
                          confirm_high_effort=confirm_high)
    if not choice["allowed"]:
        return _blocked(plan_doc, "MODEL_POLICY_REJECTED", ", ".join(choice["errors"]),
                        "Choose an allowed model or leave the client default untouched.")
    caps = item.get("capability_declared") or {}
    for capability in (("text",) if task != "file_write" else ("text", "file_write")):
        state = str((caps.get(capability) or {}).get("state") or "UNKNOWN")
        if state not in {"DECLARED", "AVAILABLE"}:
            return _blocked(plan_doc, "CAPABILITY_%s_%s" % (capability.upper(), state),
                            "%s is not declared for this client" % capability)

    if client_key == "claude-code" or client_key == "deepseek":
        argv = ["claude", "-p", PROMPT, "--output-format", "json"]
        family = "claude_code"
    elif client_key == "codex":
        argv = ["codex", "exec", "--skip-git-repo-check", "--sandbox", "read-only",
                "--output-last-message", "<temp-file>", PROMPT]
        family = "codex"
    else:
        return _blocked(plan_doc, "CLI_ARGS_UNVERIFIED", "no argv template for this client")
    if choice["model"]:
        argv.extend(["--model", choice["model"]] if family == "claude_code"
                    else ["--model", choice["model"]])
    implemented = item.get("selected") or {}
    executable = item.get("selected_entry_path_raw") or ""
    entry_kind = item.get("selected_entry_kind") or implemented.get("entry_kind", "exe")
    interpreter = item.get("selected_interpreter_raw") or implemented.get("interpreter_path", "")
    if not executable:
        return _blocked(plan_doc, "CLIENT_NOT_USABLE", "selected entry path is empty")
    if entry_kind == "script":
        if not interpreter:
            return _blocked(plan_doc, "CLIENT_NOT_USABLE", "script entry has no interpreter")
        argv = [str(interpreter), str(executable)] + argv[1:]
    else:
        argv[0] = str(executable)
    chosen = {
        **plan_doc,
        "status": "PLAN_ONLY",
        "runnable": True,
        "approval_required": True,
        "argv": argv,
        "argv_verified": bool(argv_verified),
        "executable": executable,
        "entry_kind": entry_kind,
        "interpreter": interpreter,
        "model_choice": choice,
        "task": task,
        "gates": gates,
        "max_model_requests": 1,
        "expiry_minutes": 15,
        "execution_route": "CONTROLLER_L01",
        "route_bypass_forbidden": True,
        "route_contract": [
            "Real runs must be dispatched through the AgentHub Controller MCP (agenthub-controller).",
            "The Controller owns authorization.decide(...) and the L01 budget/reservation ledger.",
            "N03 must never spawn the client CLI directly; a direct spawn bypasses L01 and the budget.",
            "Controller tools: agenthub_create_task -> agenthub_dispatch_batch -> agenthub_get_status.",
        ],
        "billing_acknowledged_required": client_key == "codex",
        "credentials_acknowledged_required": client_key == "deepseek",
    }
    if probe_help:
        probe = probe_argv(chosen, client_key)
        chosen["argv_probe"] = probe
        chosen["argv_verified"] = bool(probe.get("ok"))
        if not probe.get("ok"):
            chosen["status"] = "BLOCKED"
            chosen["blocked_reason"] = "CLI_ARGS_UNVERIFIED"
            chosen["detail"] = probe.get("detail") or "required argv tokens were not observed"
            chosen["runnable"] = False
    token = sha256_text(stable_json({
        "client": client_key, "argv": argv, "prompt": PROMPT,
        "model": choice["model"], "reasoning": choice["reasoning"],
        "executable_sha256": implemented.get("sha256", ""),
    }))[:24]
    chosen["approval_token"] = token
    chosen["approval_template"] = {
        "schema": "agenthub.n03.real-run-approval/1",
        "approval_token": token,
        "approved_by": "",
        "approved_at": "",
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat(timespec="seconds"),
        "scope": "REAL_MODEL_REQUEST",
        "max_model_requests": 1,
        "independent_approval": True,
        "billing_acknowledged": False if client_key == "codex" else None,
        "credentials_acknowledged": False if client_key == "deepseek" else None,
        "notes": "Fill approved_by in a separate review step; the wizard will not fill it for you.",
    }
    chosen["instructions"] = [
        "1. Review the argv and the gates above.",
        "2. A different human fills approval_template into a JSON file and sets approved_by.",
        "3. python -m agenthub_n03 verify run --client %s --approval-file <path> --execute --i-understand-this-spends-tokens" % client_key,
        "4. The run is one request with a 15-minute approval window; evidence is written locally.",
    ]
    return chosen


def probe_argv(plan_doc: dict, client_key: str) -> dict:
    """Verify the argv tokens against ``--help``; no prompt, no model request."""
    executable = plan_doc.get("executable")
    if not executable:
        return {"ok": False, "detail": "no executable"}
    if plan_doc.get("entry_kind") == "script":
        base = [str(plan_doc.get("interpreter") or "node"), str(executable)]
    else:
        base = [str(executable)]
    if client_key in {"claude-code", "deepseek"}:
        argv = base + ["--help"]
        required = ["--print", "--output-format"]
    elif client_key == "codex":
        argv = base + ["exec", "--help"]
        required = ["--sandbox", "--skip-git-repo-check", "--output-last-message"]
    else:
        return {"ok": False, "detail": "no help probe for this client"}
    env = {key: os.environ.get(key, "") for key in
           ("PATH", "SystemRoot", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
            "TEMP", "TMP", "HOME") if os.environ.get(key)}
    env["PYTHONUTF8"] = "1"
    try:
        completed = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                                   env=env, timeout=25, check=False,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "detail": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
                "model_requests": 0}
    text = ((completed.stdout or b"").decode("utf-8", "replace")
            + (completed.stderr or b"").decode("utf-8", "replace"))
    missing = [token for token in required if token not in text]
    return {
        "ok": completed.returncode == 0 and not missing,
        "exit_code": int(completed.returncode),
        "missing": missing,
        "detail": None if not missing else "unobserved tokens: %s" % ", ".join(missing),
        "help_sha256": sha256_text(text),
        "model_requests": 0,
    }


def _parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def validate_approval(plan_doc: dict, approval: dict) -> tuple[bool, list[str]]:
    errors = []
    if approval.get("schema") != "agenthub.n03.real-run-approval/1":
        errors.append("APPROVAL_SCHEMA_MISMATCH")
    if str(approval.get("approval_token")) != str(plan_doc.get("approval_token")):
        errors.append("APPROVAL_TOKEN_MISMATCH")
    approved_by = str(approval.get("approved_by") or "").strip()
    if not approved_by:
        errors.append("APPROVER_NAME_REQUIRED")
    if approved_by.lower() in {"n03-wizard", "wizard", "agent", "assistant"}:
        errors.append("APPROVER_MUST_BE_INDEPENDENT")
    if approval.get("scope") != "REAL_MODEL_REQUEST":
        errors.append("APPROVAL_SCOPE_MISMATCH")
    try:
        budget = int(approval.get("max_model_requests"))
    except (TypeError, ValueError):
        budget = 0
    if budget != 1:
        errors.append("APPROVAL_BUDGET_MUST_BE_ONE")
    if approval.get("independent_approval") is not True:
        errors.append("INDEPENDENT_APPROVAL_FLAG_REQUIRED")
    expires = _parse_time(approval.get("expires_at"))
    if not expires:
        errors.append("APPROVAL_EXPIRY_REQUIRED")
    else:
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) > expires:
            errors.append("APPROVAL_EXPIRED")
    if plan_doc.get("billing_acknowledged_required") and approval.get("billing_acknowledged") is not True:
        errors.append("BILLING_ACKNOWLEDGEMENT_REQUIRED")
    if plan_doc.get("credentials_acknowledged_required") and approval.get("credentials_acknowledged") is not True:
        errors.append("CREDENTIAL_ACKNOWLEDGEMENT_REQUIRED")
    return (not errors), errors


def execute(plan_doc: dict, approval: dict, *, timeout: float = 120.0) -> dict:
    """Execute exactly one approved request.  Not called by this task."""
    if plan_doc.get("status") != "PLAN_ONLY":
        return {"ok": False, "code": "PLAN_NOT_RUNNABLE",
                "status": plan_doc.get("status"), "model_requests": 0}
    if not plan_doc.get("argv_verified"):
        return {"ok": False, "code": "CLI_ARGS_UNVERIFIED",
                "detail": "run `verify plan ... --probe-help` and review the observed argv first",
                "model_requests": 0, "executed": False}
    ok, errors = validate_approval(plan_doc, approval)
    if not ok:
        return {"ok": False, "code": "APPROVAL_REQUIRED", "errors": errors,
                "model_requests": 0, "executed": False}
    route = str(plan_doc.get("execution_route") or "")
    if route != "CONTROLLER_L01":
        return {"ok": False, "code": "ROUTE_BYPASS_FORBIDDEN",
                "detail": "a real run must not spawn the client directly; route it through agenthub-controller",
                "model_requests": 0, "executed": False}
    return {
        "ok": False,
        "code": "CONTROLLER_ROUTE_REQUIRED",
        "detail": ("N03 no longer launches a client process. Dispatch the approved step through "
                   "agenthub-controller (agenthub_create_task / agenthub_dispatch_batch) so that "
                   "L01 and the existing authorization budget stay in the path."),
        "plan_argv": [str(item) for item in plan_doc.get("argv") or []],
        "route_contract": plan_doc.get("route_contract"),
        "approved_by": approval.get("approved_by"),
        "model_requests": 0,
        "executed": False,
        "execution_verified": False,
    }
