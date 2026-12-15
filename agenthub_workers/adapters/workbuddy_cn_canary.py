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
from ..storage import atomic_write_json, utc_now
from .workbuddy_cn_readiness import build_canary_plan
from .workbuddy_headless import WorkBuddyHeadlessAdapter

CANARY_PREFLIGHT_SCHEMA = "agenthub.workbuddy.cn-canary-preflight/1"
CANARY_RECORD_SCHEMA = "agenthub.workbuddy.cn-canary-record/1"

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

    # 4. Owner Lease / Trust Root check
    cwd = Path(project_root).resolve() if project_root else Path.cwd().resolve()
    lease_ok = False
    trust_root_ok = False
    if resolved_data is not None:
        lease = owner_lease.verify_active_lease(
            cwd=cwd, provider="workbuddy-cn", data_root=resolved_data,
        )
        lease_ok = lease is not None
        tr_path = trust_policy.trust_roots_path(resolved_data)
        tr_doc = _read_json_safe(tr_path)
        for root in tr_doc.get("roots") or []:
            if not isinstance(root, dict):
                continue
            provs = {owner_lease.canonical_provider(p) for p in (root.get("allowed_providers") or [])}
            models = set(root.get("auto_allow_models") or [])
            root_dir = str(root.get("root_dir") or "")
            try:
                in_root = bool(root_dir) and cwd.is_relative_to(Path(root_dir).resolve())
            except OSError:
                in_root = False
            if in_root and "workbuddy-cn" in provs and model_id in models:
                trust_root_ok = True
                break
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
            "retry": "FORBIDDEN",
            "paid_fallback": False,
            "zero_cost_assumed": False,
            "permission_mode": "default",
            "auto_escalation": False,
        },
        "approval_request": plan,
    }


def _extract_acceptance_fields(summary: dict[str, Any], *, expected_model: str) -> dict[str, Any]:
    collect = summary.get("collect_artifacts") or {}
    polls = summary.get("polls") or []
    last_poll = polls[-1] if polls else {}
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
    if isinstance(client_report, dict):
        reported_model = client_report.get("model_id")
        structured_output = bool(client_report.get("structured_output"))
        usage = client_report.get("usage")
        credits_info = client_report.get("credits")
    if not reported_model:
        reported_model = last_poll.get("model_id") or summary.get("model_id")
    model_matched = bool(reported_model and str(reported_model) == str(expected_model))
    return {
        "task_status": final_status,
        "reason_code": reason_code,
        "reported_model": reported_model,
        "model_matched": model_matched,
        "structured_output": structured_output,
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
    if canary_kind == CANARY_A_KIND:
        cfg["tools"] = ""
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

    summary = run_task(adapter, task, install_agent=False, poll_attempts=5, poll_interval=0.05)
    extracted = _extract_acceptance_fields(summary, expected_model=model)
    passed = (
        extracted["task_status"] == "RESULT_READY"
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
        "run_summary": {
            "final_status": summary.get("final_status"),
            "duration_seconds": summary.get("duration_seconds"),
            "collect_status": (summary.get("collect_artifacts") or {}).get("status"),
            "operations": summary.get("operations"),
        },
        "zero_cost_assumed": False,
    }
    if evidence_path:
        atomic_write_json(Path(evidence_path), record)
    return record
