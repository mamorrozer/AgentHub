# -*- coding: utf-8 -*-
"""WorkBuddy CN Canary A (Model-only) and Canary B (Agent Runtime) runner (R17-A10).

Strict fail-closed execution readiness gate for B02 integration:
* Never launches any real model call without verified Host Trust, Owner
  authorization, explicit execute budget, and explicit ``owner_approved=True``.
* Keeps Canary A (``model_only``, default ``hy4flash``) and Canary B
  (``agent_runtime``, default ``deepseek-v4.1-flash``) strictly separated:
  text-generation success never counts as Agent file-editing success.
* Enforces ``max_launches=1``, ``retry="FORBIDDEN"``, ``paid_fallback=False``,
  ``zero_cost_assumed=False``, and ``permission_mode="default"``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import host_trust, owner_lease, trust_policy
from ..storage import atomic_write_json, sha256_file, utc_now
from .workbuddy_cn_readiness import build_canary_plan
from .workbuddy_evidence import capture_redacted_evidence_bundle
from .workbuddy_headless import WorkBuddyHeadlessAdapter, discover_workbuddy_cn_cli

CANARY_PREFLIGHT_SCHEMA = "agenthub.workbuddy.cn-canary-preflight/1"
CANARY_RECORD_SCHEMA = "agenthub.workbuddy.cn-canary-record/1"
CANARY_PROVISION_SCHEMA = "agenthub.workbuddy.cn-canary-provision/1"

CANARY_A_KIND = "canary_a_model_only"
CANARY_B_KIND = "canary_b_agent_runtime"

CANARY_A_OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["answer", "model_note"],
    "properties": {
        "answer": {"type": "integer"},
        "model_note": {"type": "string"},
    },
}


def _read_json_safe(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def check_canary_preflight(
    *,
    canary_kind: str = CANARY_A_KIND,
    model: str = "hy4flash",
    project_root: Path | str | None = None,
    data_root: Path | str | None = None,
    quota_policy_path: Path | str | None = None,
    personal_local_policy_path: Path | str | None = None,
    owner_approved: bool = False,
    approval_ref: str | None = None,
    canary_a_record: dict[str, Any] | None = None,
    cost_boundary: dict[str, Any] | None = None,
    enforce_cost_boundary: bool = False,
) -> dict[str, Any]:
    """Check Host Trust, Owner authorization, model, budget, and cost gates.

    100% read-only; never reads credentials and never launches a process.
    """
    if canary_kind not in {CANARY_A_KIND, CANARY_B_KIND}:
        raise ValueError("unsupported canary_kind: %r" % canary_kind)
    execution_form = "model_only" if canary_kind == CANARY_A_KIND else "agent_runtime"
    model_id = str(model or "").strip()
    blockers: list[str] = []

    # 1. Model check
    model_ok = bool(model_id and model_id.upper() != "UNKNOWN")
    if not model_ok:
        blockers.append("MODEL_UNSPECIFIED")

    # 2. Canary B prerequisite: Canary A must have passed first
    canary_a_ok = True
    if canary_kind == CANARY_B_KIND:
        canary_a_ok = bool(
            isinstance(canary_a_record, dict)
            and canary_a_record.get("canary_kind") == CANARY_A_KIND
            and canary_a_record.get("passed") is True
        )
        if not canary_a_ok:
            blockers.append("CANARY_A_PREREQUISITE_NOT_PASSED")

    # 3. Host Trust check
    trust_check: dict[str, Any] = {"ok": False, "code": "DATA_ROOT_UNSET", "provider_allowed": False}
    try:
        resolved_data = host_trust._resolve_data_root(data_root)
    except Exception as exc:
        resolved_data = None
        trust_check["detail"] = str(exc)
        blockers.append("DATA_ROOT_UNSET")
    if resolved_data is not None:
        trust = host_trust.verify_host_trust(resolved_data)
        allowed_providers = [
            owner_lease.canonical_provider(p)
            for p in (trust.get("allowed_providers") or [])
        ]
        provider_allowed = "workbuddy-cn" in allowed_providers
        trust_check = {
            "ok": bool(trust.get("ok")),
            "code": trust.get("code"),
            "trust_profile": trust.get("trust_profile"),
            "backend_id": trust.get("backend_id"),
            "host_instance_id": trust.get("host_instance_id"),
            "allowed_providers": allowed_providers,
            "provider_allowed": provider_allowed,
        }
        if not trust_check["ok"]:
            blockers.append("HOST_TRUST_NOT_PROVISIONED")
        elif not provider_allowed:
            blockers.append("HOST_TRUST_PROVIDER_NOT_ALLOWED")

    # 4. Owner Lease / Signed Trust Root check
    cwd = Path(project_root).resolve() if project_root else Path.cwd().resolve()
    lease_ok = False
    lease_record: dict[str, Any] | None = None
    trust_root_ok = False
    matched_root: dict[str, Any] | None = None
    daily_budget_info: dict[str, Any] | None = None
    if resolved_data is not None:
        lease_record = owner_lease.verify_active_lease(
            cwd=cwd, provider="workbuddy-cn", data_root=resolved_data,
        )
        lease_ok = lease_record is not None
        matched_root, escape_err = trust_policy.match_trust_root(
            cwd, provider="workbuddy-cn", data_root=resolved_data,
        )
        if escape_err:
            blockers.append(escape_err)
        elif isinstance(matched_root, dict):
            models = set(matched_root.get("auto_allow_models") or [])
            if model_id in models:
                trust_root_ok = True
                daily_limit = int(matched_root.get("daily_auto_limit") or 1)
                root_id = str(matched_root.get("root_id") or "")
                daily_budget_info = trust_policy.inspect_daily_budget(
                    root_id,
                    daily_limit,
                    data_root=resolved_data,
                )
                if int(daily_budget_info.get("remaining", 0)) < 1:
                    blockers.append("DAILY_AUTO_BUDGET_EXHAUSTED")
    if not (lease_ok or trust_root_ok):
        blockers.append("OWNER_LEASE_OR_TRUST_ROOT_MISSING")

    # 5. Quota & Budget Policy check
    repo_root = Path(__file__).resolve().parents[2]
    qp_path = Path(quota_policy_path) if quota_policy_path else (repo_root / "config" / "quota_policy.json")
    qp_doc = _read_json_safe(qp_path)
    budgets = qp_doc.get("budgets") if isinstance(qp_doc.get("budgets"), dict) else {}
    wb_cn_budget = budgets.get("workbuddy-cn") if isinstance(budgets.get("workbuddy-cn"), dict) else None
    wb_budget = budgets.get("workbuddy") if isinstance(budgets.get("workbuddy"), dict) else None
    exec_budget = (
        int(wb_cn_budget.get("execute", 0)) if wb_cn_budget is not None
        else (int(wb_budget.get("execute", 0)) if wb_budget is not None else 0)
    )
    catalog = qp_doc.get("model_catalog") if isinstance(qp_doc.get("model_catalog"), dict) else {}
    cn_models = list(catalog.get("workbuddy-cn") or [])
    model_in_catalog = model_id in cn_models
    # A shared/default policy cannot be consumed and revoked as a one-time grant.
    if (not data_root or not quota_policy_path or wb_cn_budget is None
            or not qp_path.resolve().is_relative_to(Path(data_root).resolve())):
        blockers.append("CANARY_SCOPED_EXECUTE_POLICY_REQUIRED")
    if exec_budget < 1:
        blockers.append("QUOTA_POLICY_EXECUTE_BUDGET_ZERO")
    if not model_in_catalog:
        blockers.append("QUOTA_POLICY_MODEL_UNDECLARED")

    # 6. PERSONAL_LOCAL Policy check
    pl_path = (
        Path(personal_local_policy_path)
        if personal_local_policy_path
        else (repo_root / "client_integration" / "configs" / "personal_local.json")
    )
    pl_doc = _read_json_safe(pl_path)
    allowed_adapters = set(pl_doc.get("allowed_adapters") or [])
    pl_allowed = "workbuddy-cn" in allowed_adapters
    if not pl_allowed:
        blockers.append("PERSONAL_LOCAL_ADAPTER_NOT_ALLOWED")

    # 7. Explicit Owner Approval flag
    if not owner_approved:
        blockers.append("OWNER_EXPLICIT_APPROVAL_REQUIRED")

    # 8. Optional hard cost boundary gate (fail-closed when enforced or explicitly declared)
    cb_doc = cost_boundary if isinstance(cost_boundary, dict) else {}
    if enforce_cost_boundary or isinstance(cost_boundary, dict):
        cap_ok = cb_doc.get("server_side_cap_verified") is True
        waiver_ok = (
            cb_doc.get("owner_accepted_unbounded_risk") is True
            and bool(str(cb_doc.get("approval_ref") or approval_ref or "").strip())
        )
        if not (cap_ok or waiver_ok):
            blockers.append("COST_BOUNDARY_UNKNOWN")

    plan = build_canary_plan(model=model_id or "hy4flash", execution_form=execution_form)
    plan["approved"] = bool(owner_approved and not blockers)
    if approval_ref:
        plan["approval_ref"] = str(approval_ref)

    return {
        "schema": CANARY_PREFLIGHT_SCHEMA,
        "checked_at": utc_now(),
        "canary_kind": canary_kind,
        "execution_form": execution_form,
        "client_id": "workbuddy-cn",
        "model": model_id,
        "ready_to_launch": len(blockers) == 0,
        "blockers": blockers,
        "checks": {
            "model_specified": model_ok,
            "canary_a_prerequisite_passed": canary_a_ok,
            "host_trust": trust_check,
            "owner_lease_active": lease_ok,
            "trust_root_matched": trust_root_ok,
            "daily_budget": daily_budget_info,
            "authoritative_facts": {
                "host_instance_id": trust_check.get("host_instance_id"),
                "authority_key_id": trust_check.get("authority_key_id") if trust_check.get("ok") else None,
                "lease_id": lease_record.get("lease_id") if isinstance(lease_record, dict) else None,
                "lease_expires_at": lease_record.get("expires_at") if isinstance(lease_record, dict) else None,
                "trust_root_id": matched_root.get("root_id") if isinstance(matched_root, dict) else None,
                "trust_root_dir": matched_root.get("root_dir") if isinstance(matched_root, dict) else None,
                "approval_ref": str(approval_ref) if approval_ref else None,
            },
            "quota_policy": {
                "path": str(qp_path),
                "workbuddy_cn_execute_budget": exec_budget,
                "model_declared_in_catalog": model_in_catalog,
            },
            "personal_local_allowed": pl_allowed,
            "owner_approved_flag": bool(owner_approved),
        },
        "cost_and_safety": {
            "max_launches": 1,
            "max_turns": 1 if canary_kind == CANARY_A_KIND else None,
            "tools": "" if canary_kind == CANARY_A_KIND else "Read,Edit,Write",
            "strict_mcp_config": canary_kind == CANARY_A_KIND,
            "no_session_persistence": canary_kind == CANARY_A_KIND,
            "auto_update": False,
            "retry": "FORBIDDEN",
            "paid_fallback": False,
            "zero_cost_assumed": False,
            "cli_budget_cap_supported": False,
            "budget_enforcement": "process_launch_and_turn_cap_plus_daily_quota",
            "permission_mode": "default",
            "auto_escalation": False,
        },
        "approval_request": plan,
    }


def provision_canary_sandbox(
    *,
    data_root: Path | str,
    work_dir: Path | str,
    model: str = "hy4flash",
    canary_kind: str = CANARY_A_KIND,
    lease_hours: int = 1,
    daily_auto_limit: int = 1,
    backend: str | None = None,
) -> dict[str, Any]:
    """Provision an isolated, one-time, signed Canary data root and policies.

    Uses only existing official mechanisms (Host Trust + DPAPI-sealed Ed25519
    keys, signed Owner Lease, signed Trust Root, and isolated quota/policy
    files). Never modifies R14/R15 data roots or default public configs.
    """
    resolved_data = Path(data_root).resolve()
    resolved_work = Path(work_dir).resolve()
    resolved_data.mkdir(parents=True, exist_ok=True)
    resolved_work.mkdir(parents=True, exist_ok=True)

    import os
    backend_name = backend or ("windows-job" if os.name == "nt" else "posix-process-group")
    ack = host_trust.expected_acknowledgement(backend_name)
    trust = host_trust.provision_local_owner_trust(
        resolved_data,
        backend=backend_name,
        allowed_providers=("workbuddy-cn",),
        acknowledgement=ack,
    )
    lease = owner_lease.grant_lease(
        resolved_work,
        providers=("workbuddy-cn",),
        hours=int(lease_hours),
        data_root=resolved_data,
    )
    allow_tier1 = canary_kind == CANARY_B_KIND
    trust_root = trust_policy.add_trust_root(
        resolved_work,
        providers=("workbuddy-cn",),
        auto_allow_models=(model,),
        daily_auto_limit=int(daily_auto_limit),
        allow_tier0_readonly_review=True,
        allow_tier1_coding=allow_tier1,
        data_root=resolved_data,
    )
    qp_path = resolved_data / "config" / "quota_policy.json"
    atomic_write_json(qp_path, {
        "schema": "agenthub.personal.quota/1",
        "updated_at": utc_now()[:10],
        "offline": False,
        "project_allowlist": [str(resolved_work)],
        "model_catalog": {
            "workbuddy-cn": [model],
        },
        "budgets": {
            "workbuddy-cn": {
                "execute": 1,
                "plan": 0,
                "review": 0,
            },
        },
        "approvals": [],
    })
    pl_path = resolved_data / "config" / "personal_local.json"
    atomic_write_json(pl_path, {
        "schema": "agenthub.personal-local-policy/1",
        "mode": "PERSONAL_LOCAL",
        "authorization": "Isolated one-time Canary sandbox; no existing R14/R15 data root or global config modified.",
        "client_session": {
            "uses_existing_login": True,
            "reads_credentials": False,
            "modifies_system_permissions": False,
            "network_scope": "client's own approved model endpoint only",
            "filesystem_scope": "isolated canary work and outputs directories only",
        },
        "dispatch": {
            "requires_host_launch_broker": True,
            "requires_verified_host_launch_fact": True,
            "max_launches_per_attempt": 1,
            "automatic_replay": "FORBIDDEN",
            "uncertain_retry": "FORBIDDEN",
        },
        "allowed_adapters": ["workbuddy-cn"],
        "reserved_adapters": [],
        "manual_handoff_adapters": [],
        "forbidden": [
            "codex",
            "competition_platform",
            "credential_read",
            "system_permission_change",
            "cross_account_access",
        ],
        "isolation_claim": "PROCESS_LIFECYCLE_ONLY_NOT_A_SANDBOX",
    })
    return {
        "schema": CANARY_PROVISION_SCHEMA,
        "provisioned_at": utc_now(),
        "canary_kind": canary_kind,
        "data_root": str(resolved_data),
        "work_dir": str(resolved_work),
        "quota_policy_path": str(qp_path),
        "personal_local_policy_path": str(pl_path),
        "host_trust": {
            "ok": bool(trust.get("ok")),
            "host_instance_id": trust.get("host_instance_id"),
            "authority_key_id": trust.get("authority_key_id"),
            "host_key_id": trust.get("host_key_id"),
            "allowed_providers": trust.get("allowed_providers"),
        },
        "owner_lease": {
            "lease_id": lease.get("lease_id"),
            "expires_at": lease.get("expires_at"),
            "allowed_providers": lease.get("allowed_providers"),
            "project_root": lease.get("project_root"),
        },
        "trust_root": {
            "root_id": trust_root.get("root_id"),
            "root_dir": trust_root.get("root_dir"),
            "auto_allow_models": trust_root.get("auto_allow_models"),
            "daily_auto_limit": trust_root.get("daily_auto_limit"),
            "allow_tier1_coding": trust_root.get("allow_tier1_coding"),
        },
    }


def _extract_acceptance_fields(summary: dict[str, Any], *, expected_model: str) -> dict[str, Any]:
    collect = summary.get("collect_artifacts") or {}
    polls = summary.get("polls") or []
    last_poll = summary.get("reconcile") or (polls[-1] if polls else {})
    final_status = str(summary.get("final_status") or "UNKNOWN")
    reason_code = str(last_poll.get("reason_code") or collect.get("reason_code") or "UNKNOWN")
    client_report = (
        (collect.get("data") or {}).get("client_report")
        or (summary.get("start") or {}).get("data", {}).get("client_report")
    )
    reported_model = None
    structured_output = False
    usage = None
    credits_info = None
    num_turns = None
    total_cost_usd = None
    tools_advertised = None
    tool_calls = None
    if isinstance(client_report, dict):
        reported_model = client_report.get("model_id")
        structured_output = bool(client_report.get("structured_output"))
        usage = client_report.get("usage")
        credits_info = client_report.get("credits")
        num_turns = client_report.get("num_turns")
        total_cost_usd = client_report.get("total_cost_usd")
        tools_advertised = client_report.get("tools_advertised")
        tool_calls = client_report.get("tool_calls")
    if not reported_model:
        reported_model = last_poll.get("model_id") or summary.get("model_id")
    model_matched = bool(reported_model and str(reported_model) == str(expected_model))
    # Neither a CLI turn nor a credit accounting turn counts transport requests.
    observation = (collect.get("data") or {}).get("process_observation")
    return {
        "task_status": final_status,
        "reason_code": reason_code,
        "reported_model": reported_model,
        "model_matched": model_matched,
        "structured_output": structured_output,
        "num_turns": num_turns,
        "actual_model_requests": None,
        "process_observation": observation,
        "parsed_reason_code": (client_report or {}).get("parsed_reason_code"),
        "total_cost_usd": total_cost_usd,
        "tools_advertised": tools_advertised,
        "tool_calls": tool_calls,
        "usage": usage,
        "credits": credits_info,
        "credit_status": (credits_info or {}).get("credit_status", "unknown") if isinstance(credits_info, dict) else "unknown",
        "zero_cost_assumed": False,
    }


def run_workbuddy_cn_canary(
    *,
    canary_kind: str = CANARY_A_KIND,
    model: str = "hy4flash",
    broker=None,
    state_root: Path | str | None = None,
    adapter_config: dict[str, Any] | None = None,
    project_root: Path | str | None = None,
    data_root: Path | str | None = None,
    quota_policy_path: Path | str | None = None,
    personal_local_policy_path: Path | str | None = None,
    owner_approved: bool = False,
    approval_ref: str | None = None,
    canary_a_record: dict[str, Any] | None = None,
    dry_run: bool = True,
    test_only: bool = False,
    evidence_path: Path | str | None = None,
    failure_evidence_path: Path | str | None = None,
    cost_boundary: dict[str, Any] | None = None,
    enforce_cost_boundary: bool = False,
) -> dict[str, Any]:
    """Run one bounded WorkBuddy CN Canary (A: Model-only, B: Agent Runtime).

    Fails closed without launching whenever ``dry_run=True`` or any real-mode
    preflight check is unsatisfied.
    """
    execution_form = "model_only" if canary_kind == CANARY_A_KIND else "agent_runtime"
    acceptance_scope = (
        "MODEL_ONLY_NOT_AGENT_RUNTIME"
        if canary_kind == CANARY_A_KIND
        else "AGENT_RUNTIME_FILE_EDIT"
    )
    preflight = check_canary_preflight(
        canary_kind=canary_kind,
        model=model,
        project_root=project_root,
        data_root=data_root,
        quota_policy_path=quota_policy_path,
        personal_local_policy_path=personal_local_policy_path,
        owner_approved=owner_approved,
        approval_ref=approval_ref,
        canary_a_record=canary_a_record,
        cost_boundary=cost_boundary,
        enforce_cost_boundary=enforce_cost_boundary,
    )

    if dry_run or (not test_only and not preflight["ready_to_launch"]):
        record = {
            "schema": CANARY_RECORD_SCHEMA,
            "recorded_at": utc_now(),
            "canary_kind": canary_kind,
            "execution_form": execution_form,
            "acceptance_scope": acceptance_scope,
            "client_id": "workbuddy-cn",
            "model": model,
            "executed": False,
            "passed": False,
            "status": "APPROVAL_REQUIRED" if preflight["blockers"] else "DRY_RUN_READY",
            "blockers": preflight["blockers"],
            "preflight": preflight,
            "zero_cost_assumed": False,
        }
        if evidence_path:
            atomic_write_json(Path(evidence_path), record)
        return record

    if canary_kind == CANARY_B_KIND and not preflight["checks"]["canary_a_prerequisite_passed"]:
        record = {
            "schema": CANARY_RECORD_SCHEMA,
            "recorded_at": utc_now(),
            "canary_kind": canary_kind,
            "execution_form": execution_form,
            "acceptance_scope": acceptance_scope,
            "client_id": "workbuddy-cn",
            "model": model,
            "executed": False,
            "passed": False,
            "status": "BLOCKED",
            "blockers": ["CANARY_A_PREREQUISITE_NOT_PASSED"],
            "preflight": preflight,
            "zero_cost_assumed": False,
        }
        if evidence_path:
            atomic_write_json(Path(evidence_path), record)
        return record

    if broker is None or state_root is None:
        raise ValueError("broker and state_root are required to execute a canary")

    from client_integration.pipeline import ARTIFACT_SCHEMA, make_task, run_task

    cfg = dict(adapter_config or {})
    cfg.setdefault("client_id", "workbuddy-cn")
    cfg.setdefault("adapter_id", "workbuddy-cn-headless-adapter")
    cfg["enabled"] = True
    cfg["model"] = model
    cfg["execution_mode"] = execution_form
    cfg["permission_mode"] = "default"
    cfg["max_launches"] = 1
    cfg["retry"] = "FORBIDDEN"
    cfg["paid_fallback"] = False
    cfg.setdefault("env_allowlist", [
        "PATH", "SystemRoot", "WINDIR", "TEMP", "TMP",
        "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "COMSPEC",
    ])
    env_extra = dict(cfg.get("env_extra") or {})
    env_extra.setdefault("CODEBUDDY_DISABLE_AUTOUPDATE", "1")
    env_extra.setdefault("NO_COLOR", "1")
    cfg["env_extra"] = env_extra
    if canary_kind == CANARY_A_KIND:
        cfg["tools"] = ""
        cfg["max_turns"] = 1
        cfg["strict_mcp_config"] = True
        cfg["no_session_persistence"] = True
        cfg.setdefault("output_schema", CANARY_A_OUTPUT_SCHEMA)
        cfg.setdefault("timeout_seconds", 60)
    else:
        cfg.setdefault("tools", "Read,Edit,Write")
        cfg.setdefault("timeout_seconds", 90)
    if test_only:
        cfg["test_only"] = True
        cfg["real_mode"] = False
        cfg["preflight_approved"] = True
    else:
        cfg["test_only"] = False
        cfg["real_mode"] = True
        cfg["real_preflight_approved"] = True
        cfg.setdefault("execution_tier", "LOCAL_TRUSTED_OWNER")
        if not cfg.get("executable") or not cfg.get("argv_prefix"):
            disc = discover_workbuddy_cn_cli(
                install_root=cfg.get("install_root"),
                node_executable=cfg.get("executable"),
            )
            if not disc.get("available"):
                raise RuntimeError("WorkBuddy CN CLI unavailable: %s" % disc.get("reason_code"))
            cfg["executable"] = cfg.get("executable") or disc["node_executable"]
            cfg["argv_prefix"] = cfg.get("argv_prefix") or [disc["cli_entry"]]
            cfg.setdefault("product_identity", disc["product_identity"])
        if not cfg.get("executable_sha256") and cfg.get("executable"):
            cfg["executable_sha256"] = sha256_file(cfg["executable"])

    daily_debit = None
    root_id = (preflight["checks"].get("authoritative_facts") or {}).get("trust_root_id")
    if not test_only and data_root is not None and root_id:
        daily_limit = int((preflight["checks"].get("daily_budget") or {}).get("limit") or 1)
        daily_debit = trust_policy.consume_daily_budget(
            str(root_id),
            daily_limit,
            project=project_root or Path.cwd(),
            provider="workbuddy-cn",
            model=model,
            tier=trust_policy.TIER_0 if canary_kind == CANARY_A_KIND else trust_policy.TIER_1,
            operation_kind="execute",
            data_root=data_root,
        )

    adapter = WorkBuddyHeadlessAdapter(cfg, broker, Path(state_root))
    if canary_kind == CANARY_A_KIND:
        task = make_task(
            task_id="T-WB-CN-CANARY-A",
            run_id="R-WB-CN-CANARY-A",
            prompt='Compute 19+23 and reply ONLY with JSON {"answer":42,"model_note":"hy4flash-canary-a"}',
            answer=42,
            client_id="workbuddy-cn",
        )
        task["external_judgement"] = True
        task["expected_artifacts"] = [{
            "path": "client_report.json",
            "schema": "agenthub.client-report/1",
            "required": True,
        }]
    else:
        task = make_task(
            task_id="T-WB-CN-CANARY-B",
            run_id="R-WB-CN-CANARY-B",
            prompt="Compute 20+22 and write outputs/artifact.json inside this isolated work directory.",
            answer=42,
            client_id="workbuddy-cn",
        )
        task["expected_artifacts"] = [{
            "path": "artifact.json",
            "schema": ARTIFACT_SCHEMA,
            "required": True,
        }]
    task["real_mode"] = not test_only

    revoked = False
    failure_evidence: dict[str, Any] | None = None
    try:
        summary = run_task(adapter, task, install_agent=False, poll_attempts=5, poll_interval=0.05)
        # Capture redacted diagnostic evidence BEFORE any caller cleans up temp dirs.
        run_root = adapter._run_root(task)
        state_doc = {}
        try:
            state_doc = adapter._state_for(task).get()
        except FileNotFoundError:
            state_doc = {}
        broker_roots: list[Path | str] = []
        for attr in ("root", "state_root"):
            val = getattr(broker, attr, None)
            if val is not None:
                broker_roots.append(val)
        fe_target = failure_evidence_path
        if fe_target is None and evidence_path is not None:
            ep = Path(evidence_path)
            fe_target = ep.with_name(ep.stem + ".failure_evidence.json")
        failure_evidence = capture_redacted_evidence_bundle(
            route="official_headless_cli",
            client_id="workbuddy-cn",
            adapter_id=adapter.adapter_id,
            execution_form=execution_form,
            requested_model=model,
            state_document=state_doc,
            run_summary=summary,
            run_root=run_root,
            broker_roots=broker_roots,
            evidence_path=fe_target,
        )
    finally:
        if not test_only and data_root is not None:
            try:
                lease = owner_lease.revoke_lease(project_root or Path.cwd(), data_root=data_root)
            finally:
                # Close the execute gate even if lease removal fails. Never reset daily usage.
                policy = Path(quota_policy_path) if quota_policy_path else None
                qp_doc = _read_json_safe(policy)
                budgets = qp_doc.get("budgets")
                if isinstance(budgets, dict) and isinstance(budgets.get("workbuddy-cn"), dict):
                    budgets["workbuddy-cn"]["execute"] = 0
                    atomic_write_json(policy, qp_doc)
                    revoked = _read_json_safe(policy) == qp_doc
            revoked = bool(revoked and lease.get("ok") and lease.get("revoked", 0) > 0)
    extracted = _extract_acceptance_fields(summary, expected_model=model)
    passed = (
        (test_only or revoked)
        and extracted["task_status"] == "RESULT_READY"
        and (summary.get("collect_artifacts") or {}).get("status") == "RESULT_READY"
    )
    record = {
        "schema": CANARY_RECORD_SCHEMA,
        "recorded_at": utc_now(),
        "canary_kind": canary_kind,
        "execution_form": execution_form,
        "acceptance_scope": acceptance_scope,
        "client_id": "workbuddy-cn",
        "model": model,
        "executed": True,
        "test_only": bool(test_only),
        "passed": passed,
        "status": extracted["task_status"],
        "verification": extracted,
        "authoritative_facts": preflight["checks"].get("authoritative_facts"),
        "one_time_revoked": revoked,
        "run_summary": {
            "final_status": summary.get("final_status"),
            "duration_seconds": summary.get("duration_seconds"),
            "collect_status": (summary.get("collect_artifacts") or {}).get("status"),
            "operations": summary.get("operations"),
        },
        "zero_cost_assumed": False,
        "failure_evidence": failure_evidence,
    }
    if evidence_path:
        atomic_write_json(Path(evidence_path), record)
    return record
