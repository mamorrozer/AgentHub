# -*- coding: utf-8 -*-
"""WorkBuddy CN Canary A (Model-only) and Canary B (Agent Runtime) runner (R17-A10).

Strict fail-closed execution readiness gate for B02 integration:
* Never launches any real model call without verified Host Trust, Owner
  authorization, explicit execute budget, and explicit ``owner_approved=True``.
* Keeps Canary A (``model_only``, default ``hy4flash``) and Canary B
  (``agent_runtime``, default ``deepseek-v4.1-flash``) strictly separated:
  text-generation success never counts as Agent file-editing success.
* Consumes a durable, atomically-created one-time claim **before** the provider
  process starts.  A crash, a concurrent caller, a repeated provision or a
  failed lease revocation can therefore never reopen the same scope.
* Requires Canary B to load signed Canary A evidence from the explicit data
  root; an in-memory dictionary is never accepted as a prerequisite.
* Records provider request counts and cost as ``UNKNOWN`` instead of inferring
  them from ``--max-turns``, ``num_turns`` or the CLI's hard-coded
  ``total_cost_usd``.

Enforces ``max_launches=1``, ``retry="FORBIDDEN"``, ``paid_fallback=False``,
``zero_cost_assumed=False``, and ``permission_mode="default"``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import canary_gate, host_trust, owner_lease, trust_policy
from .. import cost_boundary as cost_boundary_gate
from ..storage import atomic_write_json, sha256_file, utc_now
from .workbuddy_cn_readiness import build_canary_plan
from .workbuddy_evidence import capture_redacted_evidence_bundle
from .workbuddy_headless import WorkBuddyHeadlessAdapter, discover_workbuddy_cn_cli

CANARY_PREFLIGHT_SCHEMA = "agenthub.workbuddy.cn-canary-preflight/1"
CANARY_RECORD_SCHEMA = "agenthub.workbuddy.cn-canary-record/1"
CANARY_PROVISION_SCHEMA = "agenthub.workbuddy.cn-canary-provision/1"

CANARY_A_KIND = "canary_a_model_only"
CANARY_B_KIND = "canary_b_agent_runtime"

CANARY_EVIDENCE_TTL_HOURS = 24

CANARY_A_OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["answer", "model_note"],
    "properties": {
        "answer": {"type": "integer"},
        "model_note": {"type": "string"},
    },
}

_UNVERIFIED_MODELS = {"", "AUTO", "UNKNOWN"}


def _read_json_safe(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _concrete_model(model_id: str) -> bool:
    return bool(model_id and model_id.strip().upper() not in _UNVERIFIED_MODELS)


def _synthetic_canary_a_ok(record: Any) -> bool:
    """A synthetic test-only record may only satisfy a synthetic Canary B."""
    if not isinstance(record, dict):
        return False
    if record.get("canary_kind") != CANARY_A_KIND:
        return False
    if record.get("passed") is not True or record.get("executed") is not True:
        return False
    if record.get("test_only") is not True:
        return False
    if record.get("acceptance_scope") != "MODEL_ONLY_NOT_AGENT_RUNTIME":
        return False
    verification = record.get("verification")
    return isinstance(verification, dict) and verification.get("model_matched") is True


def _evidence_inputs(
    record: dict[str, Any] | None,
    evidence_path: Any,
    evidence_id: Any,
) -> tuple[Any, Any]:
    if evidence_path or evidence_id:
        return evidence_path, evidence_id
    if isinstance(record, dict):
        signed = record.get("signed_evidence")
        if isinstance(signed, dict):
            return signed.get("path"), signed.get("evidence_id")
    return None, None


def _verify_canary_a_evidence(
    data_root: Path,
    *,
    record: dict[str, Any] | None,
    evidence_path: Any,
    evidence_id: Any,
) -> dict[str, Any]:
    path, eid = _evidence_inputs(record, evidence_path, evidence_id)
    if not path and not eid:
        return {
            "ok": False,
            "code": "CANARY_A_EVIDENCE_MISSING",
            "detail": "Canary B needs signed Canary A evidence from the data root",
            "evidence_id": None,
            "path": None,
        }
    result = canary_gate.verify_canary_evidence(
        data_root=data_root,
        evidence_path=path,
        evidence_id=eid,
        expected_canary_kind=CANARY_A_KIND,
        max_age_hours=CANARY_EVIDENCE_TTL_HOURS,
    )
    if result.get("ok") is not True:
        return {
            "ok": False,
            "code": str(result.get("code") or "CANARY_A_EVIDENCE_INVALID"),
            "detail": result.get("detail"),
            "evidence_id": eid,
            "path": str(path) if path else None,
        }
    document = result.get("evidence") or {}
    verification = document.get("verification")
    reasons: list[str] = []
    if document.get("passed") is not True:
        reasons.append("CANARY_A_NOT_PASSED")
    if document.get("executed") is not True:
        reasons.append("CANARY_A_NOT_EXECUTED")
    if document.get("test_only") is not False:
        reasons.append("CANARY_A_EVIDENCE_IS_SYNTHETIC")
    if document.get("acceptance_scope") != "MODEL_ONLY_NOT_AGENT_RUNTIME":
        reasons.append("CANARY_A_SCOPE_MISMATCH")
    if not isinstance(verification, dict) or verification.get("model_matched") is not True:
        reasons.append("CANARY_A_MODEL_NOT_VERIFIED")
    if reasons:
        return {
            "ok": False,
            "code": "CANARY_A_EVIDENCE_INVALID",
            "detail": ",".join(reasons),
            "evidence_id": document.get("evidence_id") or eid,
            "path": result.get("path"),
        }
    return {
        "ok": True,
        "code": "OK",
        "detail": None,
        "evidence_id": document.get("evidence_id"),
        "path": result.get("path"),
        "sha256": result.get("sha256"),
        "model": document.get("model"),
        "created_at": document.get("created_at"),
        "host_instance_id": document.get("host_instance_id"),
        "authority_key_id": document.get("authority_key_id"),
        "data_root": document.get("data_root"),
    }


def _canary_b_scope(data_root: Path, cwd: Path, model_id: str) -> str:
    return canary_gate.scope_fingerprint(
        data_root=data_root, work_dir=cwd, model=model_id, canary_kind=CANARY_B_KIND
    )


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
canary_a_evidence_path: Path | str | None = None,
    canary_a_evidence_id: str | None = None,
    test_only: bool = False,
    cost_boundary: dict[str, Any] | None = None,
    cost_boundary_path: Path | str | None = None,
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
    model_ok = _concrete_model(model_id)
    if not model_ok:
        blockers.append("MODEL_UNSPECIFIED")

    cwd = Path(project_root).resolve() if project_root else Path.cwd().resolve()

    # 2. Explicit data root and Host Trust
    resolved_data: Path | None = None
    trust_check: dict[str, Any] = {
        "ok": False, "code": "DATA_ROOT_UNSET", "provider_allowed": False,
    }
    if data_root is None:
        blockers.append("DATA_ROOT_UNSET")
    else:
        resolved_data = Path(data_root).resolve()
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
            "authority_key_id": trust.get("authority_key_id") if trust.get("ok") else None,
            "allowed_providers": allowed_providers,
            "provider_allowed": provider_allowed,
        }
        if not trust_check["ok"]:
            blockers.append("HOST_TRUST_NOT_PROVISIONED")
        elif not provider_allowed:
            blockers.append("HOST_TRUST_PROVIDER_NOT_ALLOWED")

    # 3. Canary B prerequisite: signed, durable, scope-matched Canary A evidence.
    canary_a_ok = True
    canary_a_info: dict[str, Any] | None = None
    if canary_kind == CANARY_B_KIND:
        canary_a_ok = False
        if test_only and _synthetic_canary_a_ok(canary_a_record):
            canary_a_ok = True
            canary_a_info = {
                "mode": "SYNTHETIC_TEST_ONLY",
                "evidence_id": None,
                "path": None,
            }
        elif resolved_data is not None:
            evidence = _verify_canary_a_evidence(
                resolved_data,
                record=canary_a_record,
                evidence_path=canary_a_evidence_path,
                evidence_id=canary_a_evidence_id,
            )
            canary_a_info = evidence
            canary_a_ok = evidence.get("ok") is True
            if canary_a_ok:
                scope = _canary_b_scope(resolved_data, cwd, model_id)
                binding = canary_gate.read_evidence_binding(
                    resolved_data, str(evidence.get("evidence_id"))
                )
                if isinstance(binding, dict) and binding.get("scope") != scope:
                    canary_a_ok = False
                    canary_a_info = dict(
                        evidence,
                        ok=False,
                        code="CANARY_A_EVIDENCE_ALREADY_BOUND",
                        detail="this Canary A evidence already authorized another scope",
                    )
        if not canary_a_ok:
            blockers.append("CANARY_A_PREREQUISITE_NOT_PASSED")

    # 4. Owner Lease / Signed Trust Root / durable one-time claim
    lease_ok = False
    lease_record: dict[str, Any] | None = None
    trust_root_ok = False
    matched_root: dict[str, Any] | None = None
    daily_budget_info: dict[str, Any] | None = None
    claim_record: dict[str, Any] | None = None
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
        claim_record = canary_gate.read_claim(
            data_root=resolved_data,
            work_dir=cwd,
            model=model_id,
            canary_kind=canary_kind,
        )
        if claim_record is not None:
            blockers.append("CANARY_ALREADY_CONSUMED")
    if not (lease_ok or trust_root_ok):
        blockers.append("OWNER_LEASE_OR_TRUST_ROOT_MISSING")
    elif not trust_root_ok:
        # A lease alone has no durable one-time debit and never authorizes a
        # Canary by itself.
        blockers.append("OWNER_TRUST_ROOT_REQUIRED")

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
        else ((repo_root / "adapters" / "client_integration" / "configs" / "personal_local.json")
              if (repo_root / "adapters" / "client_integration" / "configs" / "personal_local.json").is_file()
              else (repo_root / "client_integration" / "configs" / "personal_local.json"))
    )
    pl_doc = _read_json_safe(pl_path)
    allowed_adapters = set(pl_doc.get("allowed_adapters") or [])
    pl_allowed = "workbuddy-cn" in allowed_adapters
    if not pl_allowed:
        blockers.append("PERSONAL_LOCAL_ADAPTER_NOT_ALLOWED")

    # 7. Explicit Owner Approval flag
    if not owner_approved:
        blockers.append("OWNER_EXPLICIT_APPROVAL_REQUIRED")

    # 8. Cost boundary: only a signed authority approval counts.
    # A caller-supplied dict is a *claim*; its booleans are never trusted.  The
    # approval has to be loaded from the explicit data root, verified against the
    # sealed authority key, and bound to this channel/client/model.
    cost_boundary_info: dict[str, Any] | None = None
    cb_claim: Any = cost_boundary
    if cb_claim is None and cost_boundary_path is not None:
        cb_claim = _read_json_safe(Path(cost_boundary_path))
    if enforce_cost_boundary or cb_claim is not None:
        cost_boundary_info = cost_boundary_gate.resolve_cost_boundary(
            data_root=resolved_data,
            # Both Canary kinds execute through the official Headless CLI, so the
            # approval is bound to the CLI route and to the exact execution form.
            channel=cost_boundary_gate.CHANNEL_AGENT_RUNTIME_CLI,
            claim=cb_claim,
            client_id="workbuddy-cn",
            model=model_id or None,
            execution_form=execution_form,
        )
        if cost_boundary_info.get("ok") is not True:
            cb_code = str(cost_boundary_info.get("code") or "COST_BOUNDARY_UNKNOWN")
            blockers.append("COST_BOUNDARY_UNKNOWN")
            if cb_code != "COST_BOUNDARY_UNKNOWN":
                blockers.append(cb_code)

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
            "canary_a_evidence": canary_a_info,
            "host_trust": trust_check,
            "owner_lease_active": lease_ok,
            "trust_root_matched": trust_root_ok,
            "daily_budget": daily_budget_info,
            "one_time_claim": {
                "consumed": claim_record is not None,
                "claim_id": (claim_record or {}).get("claim_id"),
                "claimed_at": (claim_record or {}).get("claimed_at"),
            },
            "authoritative_facts": {
                "host_instance_id": trust_check.get("host_instance_id"),
                "authority_key_id": trust_check.get("authority_key_id"),
                "lease_id": lease_record.get("lease_id") if isinstance(lease_record, dict) else None,
                "lease_expires_at": lease_record.get("expires_at") if isinstance(lease_record, dict) else None,
                "lease_project_root": lease_record.get("project_root") if isinstance(lease_record, dict) else None,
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
            "cost_boundary": cost_boundary_info,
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
            "turn_cap_semantics": "CLI_AGENTIC_TURNS_NOT_PROVIDER_REQUESTS",
            "provider_request_count_proof": "UNKNOWN",
            "cost_proof": "UNKNOWN",
            "budget_enforcement": "process_launch_limit_and_cli_agentic_turn_cap_only",
            "permission_mode": "default",
            "auto_escalation": False,
            "cost_boundary_mode": (cost_boundary_info or {}).get("mode", "NOT_EVALUATED"),
            "cost_boundary_approval_id": (cost_boundary_info or {}).get("approval_id"),
            "cost_boundary_verified": (cost_boundary_info or {}).get("ok", False),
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

    Re-provisioning the same ``data_root``/``work_dir``/model does not reopen a
    consumed scope: the durable claim under the data root is left untouched.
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
    claim = canary_gate.read_claim(
        data_root=resolved_data,
        work_dir=resolved_work,
        model=model,
        canary_kind=canary_kind,
    )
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
        "one_time_claim": {
            "consumed": claim is not None,
            "claim_id": (claim or {}).get("claim_id"),
            "claimed_at": (claim or {}).get("claimed_at"),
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
    if not _concrete_model(str(reported_model or "")):
        # "auto"/"UNKNOWN"/None are absence of evidence, not a mismatch.
        reported_model = None
    expected = str(expected_model or "").strip()
    model_matched = bool(
        _concrete_model(expected)
        and reported_model
        and str(reported_model) == expected
    )
    model_status = "MATCHED" if model_matched else (
        "UNKNOWN" if not reported_model else "MISMATCH"
    )
    # Neither a CLI turn nor a credit accounting turn counts transport requests.
    observation = (collect.get("data") or {}).get("process_observation")
    credit_status = (
        (credits_info or {}).get("credit_status", "unknown")
        if isinstance(credits_info, dict) else "unknown"
    )
    credits_value = None
    if credit_status == "known" and isinstance(credits_info, dict):
        credits_value = credits_info.get("credits")
    return {
        "task_status": final_status,
        "reason_code": reason_code,
        "reported_model": reported_model,
        "model_matched": model_matched,
        "model_status": model_status,
        "structured_output": structured_output,
        "num_turns": num_turns,
        "agentic_turns": num_turns,
        "actual_model_requests": None,
        "request_count_status": "UNKNOWN",
        "num_turns_is_provider_request_count": False,
        "process_observation": observation,
        "parsed_reason_code": (client_report or {}).get("parsed_reason_code"),
        "total_cost_usd": total_cost_usd,
        "actual_cost_usd": None,
        "cost_status": (
            "CLIENT_REPORTED_UNVERIFIED" if total_cost_usd is not None else "UNKNOWN"
        ),
        "tools_advertised": tools_advertised,
        "tool_calls": tool_calls,
        "usage": usage,
        "credits": credits_value,
        "credits_reported": credits_info,
        "credit_status": credit_status,
        "zero_cost_assumed": False,
    }


def _revoke_canary(
    *,
    data_root: Path,
    project_root: Path,
    quota_policy_path: Path | str | None,
    lease_id: str | None,
) -> dict[str, Any]:
    """Revoke the exact lease that authorized the run, then zero the policy.

    The return value is the *verified* result.  A caller-supplied success flag
    or a swallowed exception is never enough.
    """
    lease_result: dict[str, Any] | None = None
    lease_error: str | None = None
    try:
        lease_result = owner_lease.revoke_lease(
            project_root,
            data_root=data_root,
            lease_id=lease_id,
        )
    except Exception as exc:  # noqa: BLE001 - recorded, never treated as success
        lease_error = "%s: %s" % (type(exc).__name__, exc)

    policy_zeroed = False
    policy_error: str | None = None
    policy_path = Path(quota_policy_path) if quota_policy_path else None
    if policy_path is not None:
        try:
            doc = _read_json_safe(policy_path)
            budgets = doc.get("budgets")
            if isinstance(budgets, dict) and isinstance(budgets.get("workbuddy-cn"), dict):
                budgets["workbuddy-cn"]["execute"] = 0
                atomic_write_json(policy_path, doc)
                readback = _read_json_safe(policy_path)
                policy_zeroed = (
                    int(((readback.get("budgets") or {}).get("workbuddy-cn") or {})
                        .get("execute", -1)) == 0
                )
            else:
                policy_error = "policy has no workbuddy-cn execute budget"
        except Exception as exc:  # noqa: BLE001
            policy_error = "%s: %s" % (type(exc).__name__, exc)

    lease_after: dict[str, Any] | None = None
    verify_error: str | None = None
    try:
        lease_after = owner_lease.verify_active_lease(
            cwd=project_root,
            provider="workbuddy-cn",
            data_root=data_root,
        )
    except Exception as exc:  # noqa: BLE001
        verify_error = "%s: %s" % (type(exc).__name__, exc)

    revoked = 0
    if isinstance(lease_result, dict):
        try:
            revoked = int(lease_result.get("revoked") or 0)
        except (TypeError, ValueError):
            revoked = 0
    verified = bool(
        lease_result is not None
        and lease_result.get("ok") is True
        and revoked > 0
        and lease_after is None
        and policy_zeroed
    )
    return {
        "ok": verified,
        "verified": verified,
        "lease_id": lease_id,
        "lease_result": lease_result,
        "lease_error": lease_error,
        "lease_still_active": lease_after is not None,
        "lease_verify_error": verify_error,
        "policy_path": str(policy_path) if policy_path else None,
        "policy_zeroed": policy_zeroed,
        "policy_error": policy_error,
    }


def _close_claim(
    *,
    data_root: Path,
    cwd: Path,
    model: str,
    canary_kind: str,
    status: str,
    outcome: dict[str, Any],
) -> bool:
    try:
        return canary_gate.update_claim(
            data_root=data_root,
            work_dir=cwd,
            model=model,
            canary_kind=canary_kind,
            status=status,
            outcome=outcome,
        )
    except Exception:  # noqa: BLE001 - the claim file itself still blocks reuse
        return False


def _blocked_record(
    *,
    canary_kind: str,
    execution_form: str,
    acceptance_scope: str,
    model: str,
    status: str,
    blockers: list[str],
    preflight: dict[str, Any],
    evidence_path: Path | str | None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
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
        "status": status,
        "blockers": blockers,
        "preflight": preflight,
        "zero_cost_assumed": False,
    }
    if extra:
        record.update(extra)
    if evidence_path:
        atomic_write_json(Path(evidence_path), record)
    return record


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
    canary_a_evidence_path: Path | str | None = None,
    canary_a_evidence_id: str | None = None,
    dry_run: bool = True,
    test_only: bool = False,
    evidence_path: Path | str | None = None,
    failure_evidence_path: Path | str | None = None,
    cost_boundary: dict[str, Any] | None = None,
    cost_boundary_path: Path | str | None = None,
    enforce_cost_boundary: bool = False,
) -> dict[str, Any]:
    """Run one bounded WorkBuddy CN Canary (A: Model-only, B: Agent Runtime).

    Fails closed without launching whenever ``dry_run=True`` or any real-mode
    preflight check is unsatisfied.  In real mode the one-time claim is written
    before the provider process starts, so no later crash or duplicate
    provision can reopen this scope.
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
canary_a_evidence_path=canary_a_evidence_path,
        canary_a_evidence_id=canary_a_evidence_id,
        test_only=test_only,
        cost_boundary=cost_boundary,
        cost_boundary_path=cost_boundary_path,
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
        return _blocked_record(
            canary_kind=canary_kind,
            execution_form=execution_form,
            acceptance_scope=acceptance_scope,
            model=model,
            status="BLOCKED",
            blockers=["CANARY_A_PREREQUISITE_NOT_PASSED"],
            preflight=preflight,
            evidence_path=evidence_path,
        )

    if broker is None or state_root is None:
        raise ValueError("broker and state_root are required to execute a canary")

    from client_integration.pipeline import ARTIFACT_SCHEMA, make_task, run_task

    model_id = str(model or "").strip()
    cwd = Path(project_root).resolve() if project_root else Path.cwd().resolve()
    resolved_data = Path(data_root).resolve() if data_root is not None else None
    facts = preflight["checks"].get("authoritative_facts") or {}
    lease_id = facts.get("lease_id")
    root_id = facts.get("trust_root_id")

    evidence_binding: dict[str, Any] | None = None
    claim: dict[str, Any] | None = None
    claim_record: dict[str, Any] | None = None
    if not test_only and resolved_data is not None:
        if canary_kind == CANARY_B_KIND:
            evidence_info = preflight["checks"].get("canary_a_evidence") or {}
            evidence_id = evidence_info.get("evidence_id")
            if not evidence_id:
                return _blocked_record(
                    canary_kind=canary_kind,
                    execution_form=execution_form,
                    acceptance_scope=acceptance_scope,
                    model=model,
                    status="BLOCKED",
                    blockers=["CANARY_A_EVIDENCE_MISSING"],
                    preflight=preflight,
                    evidence_path=evidence_path,
                )
            evidence_binding = canary_gate.bind_canary_evidence(
                data_root=resolved_data,
                evidence_id=str(evidence_id),
                scope=_canary_b_scope(resolved_data, cwd, model_id),
                bound_by=approval_ref,
            )
            if evidence_binding.get("ok") is not True:
                return _blocked_record(
                    canary_kind=canary_kind,
                    execution_form=execution_form,
                    acceptance_scope=acceptance_scope,
                    model=model,
                    status="BLOCKED",
                    blockers=[str(evidence_binding.get("code")
                                  or "CANARY_A_EVIDENCE_ALREADY_BOUND")],
                    preflight=preflight,
                    evidence_path=evidence_path,
                    extra={"evidence_binding": evidence_binding},
                )
        claim = canary_gate.claim_execution(
            data_root=resolved_data,
            work_dir=cwd,
            model=model_id,
            canary_kind=canary_kind,
            approval_ref=approval_ref,
            host_instance_id=facts.get("host_instance_id"),
            authority_key_id=facts.get("authority_key_id"),
            lease_id=lease_id,
            trust_root_id=root_id,
        )
        claim_record = claim.get("claim") if isinstance(claim, dict) else None
        if not isinstance(claim, dict) or claim.get("ok") is not True:
            return _blocked_record(
                canary_kind=canary_kind,
                execution_form=execution_form,
                acceptance_scope=acceptance_scope,
                model=model,
                status="BLOCKED",
                blockers=[str((claim or {}).get("code") or "CANARY_ALREADY_CONSUMED")],
                preflight=preflight,
                evidence_path=evidence_path,
                extra={
                    "one_time_claim": claim,
                    "evidence_binding": evidence_binding,
                },
            )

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
    if not test_only and resolved_data is not None and root_id:
        daily_limit = int((preflight["checks"].get("daily_budget") or {}).get("limit") or 1)
        try:
            daily_debit = trust_policy.consume_daily_budget(
                str(root_id),
                daily_limit,
                project=cwd,
                provider="workbuddy-cn",
                model=model_id,
                tier=trust_policy.TIER_0 if canary_kind == CANARY_A_KIND else trust_policy.TIER_1,
                operation_kind="execute",
                data_root=resolved_data,
            )
        except Exception as exc:  # noqa: BLE001 - concurrency may exhaust the last slot
            _close_claim(
                data_root=resolved_data,
                cwd=cwd,
                model=model_id,
                canary_kind=canary_kind,
                status=canary_gate.CLAIM_STATUS_REJECTED,
                outcome={"reason": "DAILY_ADMISSION_DENIED",
                         "detail": "%s: %s" % (type(exc).__name__, exc)},
            )
            return _blocked_record(
                canary_kind=canary_kind,
                execution_form=execution_form,
                acceptance_scope=acceptance_scope,
                model=model,
                status="BLOCKED",
                blockers=["DAILY_ADMISSION_DENIED"],
                preflight=preflight,
                evidence_path=evidence_path,
                extra={"daily_debit": None, "one_time_claim": claim},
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

    revocation: dict[str, Any] = {
        "ok": False,
        "verified": False,
        "test_only": bool(test_only),
        "lease_id": lease_id,
        "policy_zeroed": False,
    }
    task_error: str | None = None
    summary: dict[str, Any] = {}
    failure_evidence: dict[str, Any] | None = None

    def _persist_redacted_evidence(run_summary: dict[str, Any]) -> dict[str, Any] | None:
        """Snapshot redacted diagnostics before the caller removes temp dirs.

        Runs on the success and the failure path, and never raises: a broken
        evidence capture must not turn a real failure into a crash the caller
        cannot classify.
        """
        try:
            run_root = adapter._run_root(task)
        except Exception:  # noqa: BLE001 - evidence capture is best effort
            run_root = None
        state_doc: dict[str, Any] = {}
        try:
            state_doc = adapter._state_for(task).get()
        except Exception:  # noqa: BLE001 - absent/partial state is normal on failure
            state_doc = {}
        broker_roots: list[Path | str] = []
        for attr in ("root", "state_root"):
            val = getattr(broker, attr, None)
            if val is not None:
                broker_roots.append(val)
        target = failure_evidence_path
        if target is None and evidence_path is not None:
            ep = Path(evidence_path)
            target = ep.with_name(ep.stem + ".failure_evidence.json")
        try:
            return capture_redacted_evidence_bundle(
                route="official_headless_cli",
                client_id="workbuddy-cn",
                adapter_id=adapter.adapter_id,
                execution_form=execution_form,
                requested_model=model,
                state_document=state_doc,
                run_summary=run_summary,
                run_root=run_root,
                broker_roots=broker_roots,
                evidence_path=target,
            )
        except Exception as exc:  # noqa: BLE001 - never mask the canary outcome
            return {
                "ok": False,
                "code": "FAILURE_EVIDENCE_CAPTURE_FAILED",
                "detail": "%s: %s" % (type(exc).__name__, exc),
            }

    if not test_only and resolved_data is not None:
        try:
            summary = run_task(adapter, task, install_agent=False,
                               poll_attempts=5, poll_interval=0.05)
        except BaseException as exc:
            task_error = "%s: %s" % (type(exc).__name__, exc)
            failure_evidence = _persist_redacted_evidence({})
            revocation = _revoke_canary(
                data_root=resolved_data,
                project_root=cwd,
                quota_policy_path=quota_policy_path,
                lease_id=lease_id,
            )
            _close_claim(
                data_root=resolved_data,
                cwd=cwd,
                model=model_id,
                canary_kind=canary_kind,
                status=canary_gate.CLAIM_STATUS_REJECTED,
                outcome={
                    "task_error": task_error,
                    "revocation": revocation,
                    "failure_evidence_sha256": (failure_evidence or {}).get("bundle_sha256"),
                },
            )
            raise
        failure_evidence = _persist_redacted_evidence(summary)
        revocation = _revoke_canary(
            data_root=resolved_data,
            project_root=cwd,
            quota_policy_path=quota_policy_path,
            lease_id=lease_id,
        )
    else:
        try:
            summary = run_task(adapter, task, install_agent=False,
                               poll_attempts=5, poll_interval=0.05)
        finally:
            failure_evidence = _persist_redacted_evidence(summary)
    extracted = _extract_acceptance_fields(summary, expected_model=model)
    task_ok = (
        extracted["task_status"] == "RESULT_READY"
        and (summary.get("collect_artifacts") or {}).get("status") == "RESULT_READY"
    )
    model_ok = extracted["model_matched"]
    shape_ok = extracted["structured_output"] if canary_kind == CANARY_A_KIND else True
    # Canary A is launched with an empty tool set.  If the CLI reports that it
    # actually had tools available, the "model-only" claim is false: fail closed
    # instead of counting a file-editing capable run as a text-only success.
    advertised_tools = extracted.get("tools_advertised")
    tool_capability_conflict = bool(
        canary_kind == CANARY_A_KIND
        and isinstance(advertised_tools, list)
        and len(advertised_tools) > 0
    )
    if tool_capability_conflict:
        shape_ok = False
    extracted["tool_capability_conflict"] = tool_capability_conflict
    extracted["tool_capability_status"] = (
        "CONFLICT_TOOLS_ADVERTISED" if tool_capability_conflict
        else ("NO_TOOLS_ADVERTISED" if isinstance(advertised_tools, list)
              else "UNREPORTED")
    )
    if test_only:
        passed = bool(task_ok and model_ok and shape_ok)
    else:
        passed = bool(
            task_ok
            and model_ok
            and shape_ok
            and revocation.get("verified") is True
            and isinstance(claim, dict)
            and claim.get("ok") is True
        )

    signed_evidence: dict[str, Any] | None = None
    if not test_only and resolved_data is not None and canary_kind == CANARY_A_KIND:
        if passed:
            try:
                signed = canary_gate.write_canary_evidence(
                    data_root=resolved_data,
                    body={
                        "canary_kind": CANARY_A_KIND,
                        "acceptance_scope": acceptance_scope,
                        "execution_form": execution_form,
                        "model": model_id,
                        "work_dir": str(cwd),
                        "approval_ref": approval_ref,
                        "executed": True,
                        "passed": True,
                        "test_only": False,
                        "verification": {
                            "task_status": extracted["task_status"],
                            "reason_code": extracted["reason_code"],
                            "reported_model": extracted["reported_model"],
                            "model_matched": extracted["model_matched"],
                            "model_status": extracted["model_status"],
                            "structured_output": extracted["structured_output"],
                            "num_turns": extracted["num_turns"],
                            "actual_model_requests": None,
                            "request_count_status": "UNKNOWN",
                            "total_cost_usd": extracted["total_cost_usd"],
                            "cost_status": extracted["cost_status"],
                            "credit_status": extracted["credit_status"],
                        },
                        "claim_id": (claim_record or {}).get("claim_id"),
                    },
                )
                signed_evidence = {
                    "ok": True,
                    "evidence_id": signed.get("evidence_id"),
                    "path": signed.get("path"),
                    "sha256": signed.get("sha256"),
                }
            except Exception as exc:  # noqa: BLE001 - no evidence means no Canary B
                signed_evidence = {
                    "ok": False,
                    "code": "CANARY_A_EVIDENCE_WRITE_FAILED",
                    "detail": "%s: %s" % (type(exc).__name__, exc),
                }
                passed = False
        else:
            signed_evidence = {
                "ok": False,
                "code": "CANARY_A_NOT_PASSED",
                "detail": "a failed Canary A produces no usable evidence",
            }

    claim_closed = False
    if not test_only and resolved_data is not None and isinstance(claim, dict) and claim.get("ok"):
        claim_closed = _close_claim(
            data_root=resolved_data,
            cwd=cwd,
            model=model_id,
            canary_kind=canary_kind,
            status=(canary_gate.CLAIM_STATUS_CLOSED if passed
                    else canary_gate.CLAIM_STATUS_REJECTED),
            outcome={
                "task_status": extracted["task_status"],
                "model_matched": model_ok,
                "structured_output": extracted["structured_output"],
                "one_time_revoked": bool(revocation.get("verified")),
                "signed_evidence_id": (signed_evidence or {}).get("evidence_id"),
                "task_error": task_error,
            },
        )

    if passed:
        acceptance_status = "PASS_MODEL_AND_EXECUTION"
    elif not model_ok:
        acceptance_status = "NOT_PROVEN_MODEL_UNVERIFIED"
    elif not task_ok:
        acceptance_status = "NOT_PROVEN_EXECUTION"
    elif tool_capability_conflict:
        acceptance_status = "NOT_PROVEN_TOOL_CAPABILITY_CONFLICT"
    else:
        acceptance_status = "NOT_PROVEN_AUTHORIZATION_OR_EVIDENCE"
    proof = {
        "model_identity": "VERIFIED" if model_ok else "UNKNOWN",
        "execution": "VERIFIED" if task_ok else "UNVERIFIED",
        "one_time_authorization": (
            "CONSUMED_AND_REVOKED"
            if (not test_only and revocation.get("verified") is True
                and isinstance(claim, dict) and claim.get("ok") is True)
            else ("SYNTHETIC_TEST_ONLY" if test_only else "NOT_PROVEN")
        ),
        "provider_request_count": "UNKNOWN",
        "cost": "UNKNOWN",
        "cli_tool_capability": extracted["tool_capability_status"],
        "overall": "NOT_PROVEN" if (not test_only) else "SYNTHETIC_ONLY",
    }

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
        "acceptance_status": acceptance_status,
        "status": extracted["task_status"],
        "verification": extracted,
        "authoritative_facts": preflight["checks"].get("authoritative_facts"),
        "one_time_revoked": bool(revocation.get("verified")) if not test_only else False,
        "revocation": revocation,
        "one_time_claim": {
            **(claim_record or {}),
            "closed": claim_closed,
        } if not test_only else None,
        "evidence_binding": evidence_binding,
        "signed_evidence": signed_evidence,
        "daily_debit": daily_debit,
        "request_and_cost": {
            "actual_model_requests": None,
            "provider_request_count_status": "UNKNOWN",
            "agentic_turns": extracted["num_turns"],
            "agentic_turns_is_provider_request_count": False,
            "cli_total_cost_usd": extracted["total_cost_usd"],
            "actual_cost_usd": None,
            "cost_status": extracted["cost_status"],
            "credit_status": extracted["credit_status"],
        },
        "proof": proof,
        "task_error": task_error,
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
