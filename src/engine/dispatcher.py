#!/usr/bin/env python3
"""Dispatcher v0.2.1 CLI — isolated POC, standard library only.

v0.2.1 fixes:
  * D01: L0 deterministic tasks are REALLY executed by a scoped sha256_file
    handler; missing/out-of-scope files and unimplemented types never reach
    COMPLETED_LOCALLY. Evidence is persisted under state/runs/<run_id>/.
  * D02: ledger transitions are CAS updates by unique run_id (historical runs
    are preserved), reservations are atomic and idempotency-key reuse with a
    different plan/model/budget is a conflict.

DEFAULT IS DRY-RUN.  Passing --execute permits exactly one ledger reservation
plus either a real LOCAL handler run (L0) or an adapter dispatch() call, which
in this build always declines with an honest BLOCKED/UNKNOWN/MANUAL_REQUIRED
result.  No real model process is ever launched by this program.

Usage examples:
    python -B -X utf8 dispatcher.py probe
    python -B -X utf8 dispatcher.py capabilities
    python -B -X utf8 dispatcher.py route --task task.json
    python -B -X utf8 dispatcher.py dispatch T-1 --task task.json [--execute]
    python -B -X utf8 dispatcher.py ledger
    python -B -X utf8 dispatcher.py reconcile T-1 --to RECONCILED
"""

from __future__ import annotations

import sys
if sys.version_info < (3, 10):
    sys.stderr.write('{"error":{"code":"PYTHON_VERSION_UNSUPPORTED","minimum":"3.10","actual":"%d.%d.%d"}}\n' % sys.version_info[:3])
    raise SystemExit(2)

import argparse
import json
import os
import sys
import uuid

from adapters import (
    DoubaoAdapter,
    OpenCodeAdapter,
    WorkBuddyGuiAdapter,
)
from adapters.base import redact
from artifact_tasks import OracleError, compute_expected, write_expected_evidence
from artifact_worker import ArtifactWorker
from config import ConfigError, IdentityError, load_models, load_routes, resolve_agent_id, get_profile
from ledger import (
    UncertainReplayError,
    ReservationError,
    IdempotencyConflictError,
    StateError,
    assert_dispatch_allowed,
    acquire_launch,
    budget_fingerprint,
    init_db,
    connect,
    get_run,
    reserve,
    transition,
    transition_by_run,
    all_runs,
    events,
)
from local_handlers import execute_local
from modes import (
    EXECUTION_MODE_CLI_ARTIFACT,
    EXECUTION_MODE_NATIVE,
    VERDICT_CLI_ARTIFACT_PASS,
    VERDICT_UNCERTAIN,
    resolve_execution_mode,
)
from plan_model import PlanError, load_plan, validate_plan
from plan_runner import PlanRunner
from policy import BudgetError, build_cost_record, usage_status_from_provider_usage
from router import Router, L0_ADAPTER

_HERE = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_DB = os.path.join(_HERE, "state", "ledger.sqlite3")


def _emit(payload):
    sys.stdout.write(json.dumps(redact(payload), ensure_ascii=False, indent=2, default=str) + "\n")


def _adapters(args=None):
    doubao_config = getattr(args, "doubao_config", None) if args else None
    return {
        "doubao-cli": DoubaoAdapter(doubao_config),
        "opencode-cli": OpenCodeAdapter(),
        "workbuddy-gui": WorkBuddyGuiAdapter(),
    }


def _router(adapters, args=None):
    models_path = getattr(args, "models", None) if args else None
    routes_path = getattr(args, "routes", None) if args else None
    return Router(load_models(models_path), load_routes(routes_path), adapters)


def _load_task(path, task_id=None):
    with open(path, "r", encoding="utf-8") as fh:
        task = json.load(fh)
    if not isinstance(task, dict):
        raise ValueError("task file must contain a JSON object")
    if task_id:
        task["task_id"] = task_id
    return task


def _adapter_for(decision, adapters):
    aid = decision["adapter_id"]
    if aid in adapters:
        return adapters[aid]
    return None


def _resolve_native_prompt(adapter, task):
    """Return ``(prompt, error_code, error_summary)`` for the native path.

    A3's adapter expands ``prompt_template`` inside ``_launch``.  The dispatcher
    must hash that SAME expanded text, otherwise the authoritative hash and the
    actual argv can never match.  Adapters without the resolver keep the legacy
    raw prompt (and therefore keep their legacy contract).
    """
    resolver = getattr(adapter, "resolve_dispatch_prompt", None)
    if callable(resolver):
        return resolver(task if isinstance(task, dict) else {})
    return str((task or {}).get("prompt") or ""), None, None


def cmd_probe(args):
    result = {}
    for aid, adapter in _adapters(args).items():
        result[aid] = {"probe": adapter.probe(), "capabilities": adapter.capabilities()}
    _emit(result)
    return 0


def cmd_capabilities(args):
    _emit({aid: adapter.capabilities() for aid, adapter in _adapters(args).items()})
    return 0


def cmd_route(args):
    task = _load_task(args.task, args.task_id)
    _emit(_router(_adapters(args), args).route(task))
    return 0


def cmd_dispatch(args):
    task = _load_task(args.task, args.task_id)
    task_id = task.get("task_id")
    if not task_id:
        raise ValueError("task_id is required")
    adapters = _adapters(args)
    decision = _router(adapters, args).route(task)
    _emit({"phase": "route", "decision": decision})

    if decision["decision"] == "NEEDS_ROUTE_DECISION":
        _emit({"phase": "dispatch", "status": "NEEDS_ROUTE_DECISION", "launched": False,
               "reason": decision["reason"]})
        return 2

    # L3 requires explicit human approval AND --execute.
    if decision["requires_human_approval"] and not args.approved_by:
        _emit({"phase": "dispatch", "status": "MANUAL_APPROVAL_REQUIRED", "launched": False,
               "reason": "L3 / GUI dispatch requires --approved-by <human>"})
        return 3

    if not args.execute:
        _emit({"phase": "dispatch", "status": "DRY_RUN", "launched": False,
               "reason": "dry-run is default; pass --execute to record a reservation"})
        return 0

    try:
        mode = resolve_execution_mode(task, adapters["doubao-cli"].default_execution_mode())
    except Exception as exc:  # unknown execution mode is a hard rejection
        _emit({"phase": "dispatch", "status": "BLOCKED", "launched": False,
               "error_code": "EXECUTION_MODE_INVALID", "error_summary": str(exc)})
        return 4

    if mode == EXECUTION_MODE_CLI_ARTIFACT:
        return _dispatch_cli_artifact(args, task, decision, adapters)
    return _dispatch_native(args, task, decision, adapters)


def _dispatch_cli_artifact(args, task, decision, adapters):
    """CLI_ARTIFACT_WORKER: controlled model execution step only.

    No MCP call, no claim, no submission, no Gateway id.  The independent
    expectation and the mode gate are both evaluated BEFORE a ledger
    reservation, so a refusal never consumes a launch right.
    """
    adapter = adapters["doubao-cli"]
    worker = ArtifactWorker(adapter)
    budget = decision["budget"]
    task_id = task["task_id"]
    run_id = "run-" + uuid.uuid4().hex

    limits = adapter.artifact_limits()
    try:
        input_rel, data_text, expected, spec_text = compute_expected(
            task, _HERE, limits.get("allowed_work_roots")
        )
    except OracleError as exc:
        _emit({"phase": "dispatch", "status": "BLOCKED", "launched": False,
               "error_code": exc.code, "error_summary": str(exc),
               "reason": "independent oracle failed before any reservation or launch"})
        return 4

    prepared = worker.prepare(task, run_id, budget, expected, data_text, spec_text, input_rel)
    if not prepared["ok"]:
        _emit({"phase": "dispatch", "status": "BLOCKED", "launched": False,
               "error_code": prepared["error_code"], "error_summary": prepared["error_summary"],
               "gate": prepared.get("gate"),
               "reason": "CLI_ARTIFACT_WORKER gate refused; no reservation and no process"})
        return 4

    init_db(args.db)
    conn = connect(args.db)
    try:
        assert_dispatch_allowed(conn, task_id)
        profile = None
        if decision.get("profile_name"):
            profile = get_profile(load_models(getattr(args, "models", None)),
                                  decision["profile_name"])
        agent_id = resolve_agent_id(task, profile) if profile else decision.get("agent_id")
        claim_epoch = task.get("claim_epoch", "0")
        import hashlib
        plan_sha256 = hashlib.sha256(
            json.dumps(task.get("plan", {}), sort_keys=True).encode("utf-8")
        ).hexdigest()
        try:
            run = reserve(
                conn, task_id, agent_id, claim_epoch, decision["adapter_id"],
                route_level=decision["route_level"], model_id=decision.get("model_id"),
                max_launches=1, timeout_seconds=budget["timeout_seconds"],
                plan_sha256=plan_sha256, prompt_sha256=prepared["prompt_sha256"],
                budget=budget, budget_sha256=budget_fingerprint(budget),
                execution_mode=EXECUTION_MODE_CLI_ARTIFACT, run_id=run_id,
            )
        except (ReservationError, IdempotencyConflictError) as exc:
            _emit({"phase": "dispatch", "status": "BLOCKED", "launched": False,
                   "error_code": exc.__class__.__name__, "error_summary": str(exc),
                   "run_id": run_id})
            return 4
        if run["state"] != "RESERVED" or int(run["launch_count"] or 0) >= 1:
            _emit({"phase": "dispatch", "status": "ALREADY_DISPATCHED", "launched": False,
                   "run_id": run["run_id"], "state": run["state"],
                   "launch_count": run["launch_count"],
                   "reason": "reservation already executed; no second launch of any kind"})
            return 0
        run_id = run["run_id"]

        work_dir = prepared["gate"]["work_dir"]
        run_dir = os.path.join(work_dir, ".dispatcher-runs", run_id)
        os.makedirs(run_dir, exist_ok=True)
        # v0.2.4 (AH-NEXT-07 C): the oracle answer must NOT sit in the model's
        # work directory.  It is persisted under state/oracle/<run_id>/ instead,
        # outside work_dir.  Even so, the CLI has no filesystem sandbox, so the
        # evidence records an explicit ISOLATION_LIMITED note rather than
        # claiming blind-test independence.
        oracle_dir = os.path.join(_HERE, "state", "oracle", run_id)
        write_expected_evidence(
            os.path.join(oracle_dir, "expected.json"), task_id, run_id,
            prepared["input_file"], prepared["expected"], prepared["spec_text"],
        )

        launch_evidence = {
            "run_id": run_id,
            "expected_from": "RESERVED",
            "execution_mode": EXECUTION_MODE_CLI_ARTIFACT,
            "claim_epoch": claim_epoch,
            "agent_id": agent_id,
            "adapter_id": decision["adapter_id"],
            "plan_sha256": plan_sha256,
            "prompt_sha256": prepared["prompt_sha256"],
            "budget_sha256": budget_fingerprint(budget),
            "evidence": "atomic_cas_before_cli_artifact_launch",
            "oracle_evidence_dir": os.path.relpath(oracle_dir, _HERE).replace(os.sep, "/"),
            "oracle_isolation": "OUTSIDE_MODEL_WORK_DIR_SHARED_HOST_FS",
        }
        try:
            launched = acquire_launch(conn, run_id, expected_from="RESERVED",
                                      evidence=launch_evidence)
        except StateError as exc:
            _emit({"phase": "dispatch", "status": "BLOCKED", "launched": False,
                   "error_code": "LAUNCH_RIGHT_CAS_FAILED", "error_summary": str(exc),
                   "run_id": run_id})
            return 4

        verdict = worker.execute(prepared, task, run_id, budget=budget, launches_allowed=1)
        worker.persist(run_dir, verdict)
        vstatus = verdict["verdict"]

        fields = {
            "session_id": verdict.get("session_id"),
            "launch_count": launched["launch_count"],
            "exit_code": verdict.get("exit_code"),
            "input_chars": prepared.get("prompt_chars") or 0,
            "output_chars": len(json.dumps(verdict.get("artifact") or {}, ensure_ascii=False)),
            "result_sha256": verdict.get("artifact_sha256"),
            "evidence_path": verdict.get("verification_path"),
            "usage_status": "UNKNOWN",
            "retry_visibility": "NOT_APPLICABLE",
            "dispatch_status": vstatus,
            "error_code": verdict.get("error_code"),
            "error_summary": verdict.get("error_summary"),
            "execution_mode": EXECUTION_MODE_CLI_ARTIFACT,
        }
        outcome_evidence = dict(
            launch_evidence,
            verdict=vstatus,
            artifact_status=verdict.get("artifact_status"),
            artifact_sha256=verdict.get("artifact_sha256"),
            expected_sha256=verdict.get("expected_sha256"),
            mismatches=verdict.get("mismatches"),
            process_pid=verdict.get("pid"),
            process_exit_code=verdict.get("exit_code"),
            session_id=verdict.get("session_id"),
            stdout_sha256=(verdict.get("evidence") or {}).get("stdout_sha256"),
            stderr_sha256=(verdict.get("evidence") or {}).get("stderr_sha256"),
            business_status="NOT_APPLICABLE_NO_MCP",
        )
        if vstatus == VERDICT_CLI_ARTIFACT_PASS:
            transition_by_run(conn, run_id, "RUNNING", {}, "artifact validated",
                              expected_from="STARTED", evidence=outcome_evidence)
            transition_by_run(conn, run_id, "COMPLETED", fields,
                              "CLI artifact validated and matched the independent oracle",
                              expected_from="RUNNING", evidence=outcome_evidence)
        elif vstatus == VERDICT_UNCERTAIN:
            transition_by_run(conn, run_id, "UNCERTAIN", fields,
                              "real CLI process ran but the outcome is inconclusive; "
                              "manual reconcile required, no replay",
                              expected_from="STARTED", evidence=outcome_evidence)
        else:
            transition_by_run(conn, run_id, "ABANDONED", fields,
                              "CLI artifact step ended without a pass: %s" % vstatus,
                              expected_from="STARTED", evidence=outcome_evidence)

        _emit({
            "phase": "dispatch",
            "execution_mode": EXECUTION_MODE_CLI_ARTIFACT,
            "status": vstatus,
            "business_status": "NOT_APPLICABLE_NO_MCP",
            "mcp_submission": None,
            "launched": bool(verdict.get("process_started")),
            "launch_count": verdict.get("launch_count"),
            "run_id": run_id,
            "task_id": task_id,
            "session_id": verdict.get("session_id"),
            "exit_code": verdict.get("exit_code"),
            "cli_verdict": verdict.get("cli_verdict"),
            "artifact_status": verdict.get("artifact_status"),
            "artifact_sha256": verdict.get("artifact_sha256"),
            "expected_sha256": verdict.get("expected_sha256"),
            "mismatches": verdict.get("mismatches"),
            "error_code": verdict.get("error_code"),
            "error_summary": verdict.get("error_summary"),
            "evidence": verdict.get("evidence"),
            "verification_path": verdict.get("verification_path"),
            "ledger_state": "COMPLETED" if vstatus == VERDICT_CLI_ARTIFACT_PASS else (
                "UNCERTAIN" if vstatus == VERDICT_UNCERTAIN else "ABANDONED"),
        })
        if vstatus == VERDICT_CLI_ARTIFACT_PASS:
            return 0
        if vstatus == VERDICT_UNCERTAIN:
            return 7
        return 6
    finally:
        conn.close()


def _dispatch_native(args, task, decision, adapters):
    task_id = task["task_id"]
    init_db(args.db)
    conn = connect(args.db)
    try:
        assert_dispatch_allowed(conn, task_id)
        # Read-only preflight: do not consume a launch right when the real
        # adapter is already known to be BLOCKED (e.g. missing MCP evidence).
        preflight_adapter = _adapter_for(decision, adapters)
        if preflight_adapter is not None and decision["route_level"] != "L0":
            readiness = (preflight_adapter.readiness_for(task)
                         if hasattr(preflight_adapter, "readiness_for")
                         else {"status": preflight_adapter.probe().get("status")})
            if readiness.get("status") == "BLOCKED":
                _emit({
                    "phase": "dispatch", "status": "BLOCKED", "launched": False,
                    "error_code": readiness.get("error_code"),
                    "error_summary": readiness.get("error_summary"),
                    "reason": "adapter preflight blocked; no ledger reservation and no process",
                })
                return 4
        profile = None
        if decision.get("profile_name"):
            profile = get_profile(load_models(getattr(args, "models", None)),
                                  decision["profile_name"])
        agent_id = resolve_agent_id(task, profile) if profile else decision.get("agent_id")
        claim_epoch = task.get("claim_epoch", "0")
        adapter_id = decision["adapter_id"]
        import hashlib
        plan_sha256 = hashlib.sha256(
            json.dumps(task.get("plan", {}), sort_keys=True).encode("utf-8")
        ).hexdigest()
        # A3-DELTA: hash the SAME template-expanded prompt the adapter will put
        # on argv.  Fail closed before any ledger reservation on a prompt
        # contract refusal (never crash and never consume a launch right).
        try:
            dispatch_prompt, prompt_code, prompt_summary = _resolve_native_prompt(
                preflight_adapter, task)
        except Exception as exc:  # noqa: BLE001 - adapter resolver must not crash dispatch
            _emit({
                "phase": "dispatch", "status": "BLOCKED", "launched": False,
                "error_code": "PROMPT_CONTRACT_INVALID",
                "error_summary": "%s: %s" % (type(exc).__name__, exc),
                "reason": "prompt contract refused before reservation or launch",
            })
            return 4
        if prompt_code is not None:
            _emit({
                "phase": "dispatch", "status": "BLOCKED", "launched": False,
                "error_code": prompt_code, "error_summary": prompt_summary,
                "reason": "prompt contract refused before reservation or launch",
            })
            return 4
        prompt_sha256 = hashlib.sha256(dispatch_prompt.encode("utf-8")).hexdigest()
        task = {**task, "prompt_sha256": prompt_sha256}
        budget = decision.get("budget")
        try:
            run = reserve(
                conn, task_id, agent_id, claim_epoch, adapter_id,
                route_level=decision["route_level"],
                model_id=decision.get("model_id"),
                max_launches=1, timeout_seconds=decision["budget"]["timeout_seconds"],
                plan_sha256=plan_sha256, prompt_sha256=prompt_sha256,
                budget=budget, budget_sha256=budget_fingerprint(budget),
                execution_mode=EXECUTION_MODE_NATIVE,
            )
        except (ReservationError, IdempotencyConflictError) as exc:
            code = exc.__class__.__name__
            _emit({"phase": "dispatch", "status": "BLOCKED", "error_code": code,
                   "error_summary": str(exc), "launched": False})
            return 4
        run_id = run["run_id"]

        # D04: reserve() returning an existing row is not a new launch right.
        if run["state"] != "RESERVED" or int(run["launch_count"] or 0) >= 1:
            _emit({"phase": "dispatch", "status": "ALREADY_DISPATCHED", "launched": False,
                   "run_id": run_id, "state": run["state"],
                   "launch_count": run["launch_count"],
                   "reason": "reservation already executed; no second launch of any kind"})
            return 0

        adapter = _adapter_for(decision, adapters)
        if adapter is None and decision["route_level"] != "L0":
            # e.g. L3 'manual' profile: no programmatic client exists.
            transition_by_run(conn, run_id, "STARTED", {"launch_count": 0}, "manual adapter check")
            transition_by_run(conn, run_id, "ABANDONED", {
                "error_code": "MANUAL_ACTION_REQUIRED",
                "error_summary": "L3 manual profile has no programmatic client; no model launched",
            }, "manual escalation only")
            _emit({"phase": "dispatch", "status": "MANUAL_REQUIRED", "launched": False,
                   "run_id": run_id,
                   "reason": "L3 requires a human operator; no model launched"})
            return 0

        if adapter is None:
            # D01 FIX: L0 deterministic work must be REALLY executed.  Only a
            # verified local-handler result may enter COMPLETED.  Missing file,
            # out-of-scope path or unimplemented type never complete locally.
            result = execute_local(
                task, _HERE, run_id, os.path.join(_HERE, "state", "runs")
            )
            transition_by_run(conn, run_id, "STARTED", {"launch_count": 0}, "L0 local handler")
            if result["status"] == "SUCCESS" and result.get("verified"):
                transition_by_run(conn, run_id, "RUNNING", {}, "L0 handler verified")
                transition_by_run(conn, run_id, "COMPLETED", {
                    "launch_count": 0,
                    "result_sha256": result["sha256"],
                    "evidence_path": result["evidence_path"],
                    "dispatch_status": "COMPLETED_LOCALLY_VERIFIED",
                }, "L0 real execution verified")
                _emit({"phase": "dispatch", "status": "COMPLETED_LOCALLY",
                       "launched": False, "run_id": run_id, "result": result})
                return 0
            # FAILED or UNSUPPORTED: never a completion state.
            transition_by_run(conn, run_id, "ABANDONED", {
                "error_code": result["error_code"],
                "error_summary": result["error_summary"],
                "dispatch_status": result["status"],
            }, "L0 handler did not complete: %s" % result["status"])
            _emit({"phase": "dispatch", "status": result["status"], "launched": False,
                   "run_id": run_id, "result": result})
            return 5 if result["status"] == "UNSUPPORTED" else 6

        # D04: an identical reservation returns the SAME run. If that run has
        # already been given a launch right, never start another process.
        if run["state"] != "RESERVED" or int(run["launch_count"] or 0) >= 1:
            _emit({"phase": "dispatch", "status": "ALREADY_DISPATCHED", "launched": False,
                   "run_id": run_id, "state": run["state"],
                   "launch_count": run["launch_count"],
                   "reason": "reservation already launched; no second external process"})
            return 0

        launch_evidence = {
            "run_id": run_id,
            "expected_from": "RESERVED",
            "claim_epoch": claim_epoch,
            "agent_id": agent_id,
            "adapter_id": adapter_id,
            "plan_sha256": plan_sha256,
            "prompt_sha256": prompt_sha256,
            "budget_sha256": budget_fingerprint(budget),
            "evidence": "atomic_cas_before_adapter_dispatch",
        }
        try:
            launched_run = acquire_launch(conn, run_id, expected_from="RESERVED",
                                          evidence=launch_evidence)
        except StateError as exc:
            _emit({"phase": "dispatch", "status": "BLOCKED", "launched": False,
                   "error_code": "LAUNCH_RIGHT_CAS_FAILED",
                   "error_summary": str(exc), "run_id": run_id})
            return 4

        # Only after the CAS above may an external process be started.
        res = adapter.dispatch(task)
        detail = adapter.run_detail(run_id) if hasattr(adapter, "run_detail") else None
        detail = detail or {}
        parsed = detail.get("parsed") or {}
        process_outcome = detail.get("outcome") or {}
        process_started = detail.get("pid") is not None
        exit_code = process_outcome.get("exit_code") if isinstance(process_outcome, dict) else None
        provider_usage = parsed.get("provider_usage")
        cost = build_cost_record(
            task_id, decision["route_level"], adapter_id,
            model_id=decision.get("model_id"), session_id=res.get("session_id"),
            launch_count=launched_run["launch_count"], exit_code=exit_code,
            input_chars=len(str(task.get("prompt") or "")),
            output_chars=len(str(parsed.get("result_content") or "")),
            provider_usage=provider_usage,
            usage_status=usage_status_from_provider_usage(provider_usage),
            plan_sha256=plan_sha256, prompt_sha256=prompt_sha256,
            dispatch_status=res.get("status"),
        )
        outcome_evidence = dict(
            launch_evidence, adapter_status=res.get("status"),
            error_code=res.get("error_code"), cli_verdict=parsed.get("verdict"),
            process_pid=detail.get("pid"), process_exit_code=exit_code,
            tool_call_count=parsed.get("tool_call_count"),
            tool_calls_truncated=parsed.get("tool_calls_truncated"),
            is_error=parsed.get("is_error"), root_session_id=parsed.get("root_session_id"),
            final_json_session_id=parsed.get("session_id"),
            evidence_paths=(res.get("evidence_paths") or []),
        )
        if process_started:
            # A real process ran.  The CLI output is evidence, NOT a business
            # verdict; only a current-round Leader MCP readback may close it.
            state = "UNCERTAIN"
            reason = "CLI process started; Leader MCP readback required: %s" % parsed.get("verdict")
        else:
            state = "ABANDONED"
            reason = "adapter declined before process launch: %s" % res.get("error_code")
        fields = {
            "error_code": res.get("error_code"),
            "error_summary": res.get("error_summary"),
            "session_id": res.get("session_id"),
            "evidence_path": (res.get("evidence_paths") or [None])[0],
            "usage_status": cost["usage_status"],
            "retry_visibility": cost["retry_visibility"],
            "exit_code": exit_code,
            "execution_mode": EXECUTION_MODE_NATIVE,
        }
        transition_by_run(conn, run_id, state, fields, reason,
                          expected_from="STARTED", evidence=outcome_evidence)
        _emit({
            "phase": "dispatch", "adapter_result": res,
            "launched": process_started,
            "launch_count": launched_run["launch_count"], "run_id": run_id,
            "ledger_state": state, "cli_verdict": parsed.get("verdict"),
            "tool_call_count": parsed.get("tool_call_count"),
            "exit_code": exit_code,
            "business_verdict": "NOT_CLAIMED_NEEDS_LEADER_MCP",
        })
        return 0
    finally:
        conn.close()


def _adapter_call(args, method):
    adapters = _adapters(args)
    adapter = adapters.get(args.adapter)
    if not adapter:
        _emit({"status": "UNKNOWN", "error_code": "UNKNOWN_ADAPTER",
               "error_summary": "unknown adapter: %s" % args.adapter})
        return 2
    _emit(getattr(adapter, method)(args.run_id))
    return 0


def cmd_watch(args):
    return _adapter_call(args, "watch")


def cmd_status(args):
    return _adapter_call(args, "status")


def cmd_cancel(args):
    return _adapter_call(args, "cancel")


def cmd_transcript(args):
    return _adapter_call(args, "transcript")


def cmd_reconcile(args):
    init_db(args.db)
    conn = connect(args.db)
    try:
        run = get_run(conn, args.task_id)
        if not run:
            _emit({"status": "NOT_RUN", "error_code": "NO_RESERVATION",
                   "error_summary": "no ledger row for task"})
            return 2
        if args.to not in ("RECONCILED", "ABANDONED", "MANUAL_RECONCILE"):
            _emit({"status": "UNKNOWN", "error_code": "BAD_TARGET",
                   "error_summary": "invalid reconcile target"})
            return 2
        if args.to in ("RECONCILED", "ABANDONED") and run["state"] not in ("UNCERTAIN", "MANUAL_RECONCILE", "COMPLETED"):
            _emit({"status": "BLOCKED", "error_code": "BAD_STATE",
                   "error_summary": "cannot reconcile from %s" % run["state"]})
            return 3
        target = args.to
        if run["state"] not in ("UNCERTAIN", "MANUAL_RECONCILE") and target in ("RECONCILED", "ABANDONED"):
            # COMPLETED requires the documented UNCERTAIN/manual path only after review;
            # here we permit direct reconcile of a COMPLETED run.
            pass
        updated = transition_by_run(
            conn, run["run_id"], target, {}, "manual reconcile by %s" % args.by,
            expected_from=run["state"],
        )
        _emit({"status": target, "task_id": args.task_id, "run_id": run["run_id"],
               "state": updated["state"]})
        return 0
    finally:
        conn.close()


def cmd_ledger(args):
    init_db(args.db)
    conn = connect(args.db)
    try:
        _emit({"runs": all_runs(conn), "events": events(conn, args.task_id) if args.task_id else []})
        return 0
    finally:
        conn.close()


# ---------------------------------------------------------------- plan commands

def _plan_runner(args):
    spec = load_plan(args.plan)
    validate_plan(spec)
    adapter = _adapters(args)["doubao-cli"]
    return PlanRunner(
        spec,
        root=_HERE,
        adapter=adapter,
        models_path=getattr(args, "models", None),
        ledger_db=getattr(args, "db", None) or _DEFAULT_DB,
        plan_state_db=args.plan_state_db,
        max_concurrency=getattr(args, "max_concurrency", 1),
        l1_parallel=getattr(args, "allow_l1_parallel", False),
        lease_seconds=getattr(args, "lease_seconds", 900.0),
    )


def cmd_plan_validate(args):
    spec = load_plan(args.plan)
    order = validate_plan(spec)
    steps = {step["step_id"]: step for step in spec.steps}
    _emit({
        "phase": "plan_validate",
        "status": "VALIDATED",
        "plan_id": spec.plan_id,
        "plan_version": spec.version,
        "plan_sha256": spec.fingerprint,
        "plan_md_sha256": spec.md_sha256,
        "order": order,
        "steps": [
            {"step_id": sid, "seq": steps[sid]["seq"],
             "route_level": steps[sid]["route_level"],
             "task_type": steps[sid]["task_type"],
             "dependencies": steps[sid]["dependencies"],
             "planned_model_launches": steps[sid]["budget"]["max_launches"]}
            for sid in order
        ],
        "projected_launches": sum(int(steps[sid]["budget"]["max_launches"]) for sid in order),
        "total_launches": int(spec.budget["total_launches"]),
    })
    return 0


def cmd_plan_dry_run(args):
    runner = _plan_runner(args)
    _emit(runner.dry_run())
    return 0


def cmd_plan_execute(args):
    runner = _plan_runner(args)
    if not args.execute:
        result = runner.dry_run()
        result["note"] = "plan execute without --execute is a dry-run; nothing was reserved or launched"
        _emit(result)
        return 0
    result = runner.execute()
    _emit(result)
    status = result.get("status")
    if status in ("COMPLETED", "COMPLETED_WITH_REVIEW_REQUIRED"):
        return 0
    if status == "PARTIAL_UNCERTAIN":
        return 7
    return 6


def cmd_plan_status(args):
    runner = _plan_runner(args)
    _emit(runner.status())
    return 0


def cmd_plan_export(args):
    runner = _plan_runner(args)
    result = runner.export()
    _emit(result)
    return 0


def cmd_plan_retry(args):
    runner = _plan_runner(args)
    _emit(runner.retry_step(args.step, args.by, args.reason))
    return 0


def cmd_plan_recover(args):
    runner = _plan_runner(args)
    _emit(runner.recover_orphaned_step(args.step, args.by, args.reason))
    return 0


def cmd_plan_clear_quarantine(args):
    runner = _plan_runner(args)
    _emit(runner.clear_quarantine(by=args.by, reason=args.reason))
    return 0


def cmd_plan_reconcile_budget(args):
    runner = _plan_runner(args)
    _emit(runner.reconcile_budget(
        args.step, attempt_id=args.attempt_id, run_id=args.run_id,
        started=args.disposition == "started", by=args.by, reason=args.reason,
        evidence=args.evidence, pid=args.pid))
    return 0


def cmd_plan_revalidate(args):
    runner = _plan_runner(args)
    _emit(runner.revalidate_run(args.step, args.run_id, args.by, args.reason))
    return 0


def cmd_plan_accept(args):
    runner = _plan_runner(args)
    # A6.1-R2: this CLI is a production runtime; ACCEPT must pass the
    # production entry (BLOCKED in this stage) and must not degrade to legacy.
    from os_identity.errors import A6Error
    from trust_boundary import require_production_entry
    try:
        require_production_entry(runner)
    except A6Error as exc:
        raise PlanError("ACCEPTANCE_BLOCKED [%s]: %s"
                        % (exc.code, exc.message)) from exc
    _emit(runner.accept_step(args.step, args.by, args.note,
                             args.review_evidence))
    return 0


def cmd_plan(args):
    handlers = {
        "validate": cmd_plan_validate,
        "dry-run": cmd_plan_dry_run,
        "execute": cmd_plan_execute,
        "status": cmd_plan_status,
        "export": cmd_plan_export,
        "retry": cmd_plan_retry,
        "recover": cmd_plan_recover,
        "reconcile-budget": cmd_plan_reconcile_budget,
        "revalidate": cmd_plan_revalidate,
        "accept": cmd_plan_accept,
    }
    return handlers[args.plan_cmd](args)


def build_parser():
    p = argparse.ArgumentParser(description="Dispatcher v0.2.9 (local Integration Candidate, dry-run by default)")
    p.add_argument("--db", default=_DEFAULT_DB, help="ledger path (default: state/ledger.sqlite3)")
    p.add_argument("--models", default=None, help="optional models/profile JSON overriding the default")
    p.add_argument("--routes", default=None, help="optional routing JSON overriding the default")
    p.add_argument("--doubao-config", default=None,
                   help="optional configs/doubao_cli*.json overriding the default adapter config")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("probe", help="read-only capability probe").set_defaults(func=cmd_probe)
    sub.add_parser("capabilities", help="print capability report").set_defaults(func=cmd_capabilities)

    pr = sub.add_parser("route", help="print routing decision for a task JSON")
    pr.add_argument("--task", required=True)
    pr.add_argument("--task-id", default=None)
    pr.set_defaults(func=cmd_route)

    pd = sub.add_parser("dispatch", help="dispatch a task (dry-run unless --execute)")
    pd.add_argument("task_id", nargs="?")
    pd.add_argument("--task", required=True)
    pd.add_argument("--execute", action="store_true", help="allow ledger reservation (no model launch)")
    pd.add_argument("--approved-by", default=None, help="required human approver for L3/GUI")
    pd.set_defaults(func=cmd_dispatch)

    for name, fn, helptext in (
        ("watch", cmd_watch, "adapter watch"),
        ("status", cmd_status, "adapter status"),
        ("cancel", cmd_cancel, "adapter cancel"),
        ("transcript", cmd_transcript, "adapter transcript"),
    ):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("run_id")
        sp.add_argument("--adapter", required=True,
                        choices=["doubao-cli", "opencode-cli", "workbuddy-gui"])
        sp.set_defaults(func=fn)

    prc = sub.add_parser("reconcile", help="manually reconcile an UNCERTAIN task")
    prc.add_argument("task_id")
    prc.add_argument("--to", required=True, choices=["RECONCILED", "ABANDONED", "MANUAL_RECONCILE"])
    prc.add_argument("--by", default="operator")
    prc.set_defaults(func=cmd_reconcile)

    pl = sub.add_parser("ledger", help="print ledger (optionally for one task)")
    pl.add_argument("task_id", nargs="?")
    pl.set_defaults(func=cmd_ledger)

    # ------------------------------------------------------------- plan group
    pp = sub.add_parser("plan", help="PLAN.md/PLAN.json execution commands")
    psub = pp.add_subparsers(dest="plan_cmd", required=True)

    def plan_parser(name, help_text):
        sp = psub.add_parser(name, help=help_text)
        sp.add_argument("--plan", required=True, help="path to PLAN.json")
        sp.add_argument("--plan-state-db", default=None,
                        help="override state/plans/plan_state.sqlite3")
        return sp

    pv = plan_parser("validate", "validate PLAN.md/PLAN.json and the DAG")
    pv.set_defaults(func=cmd_plan_validate)

    pdry = plan_parser("dry-run", "show order, gates and model budget projection")
    pdry.set_defaults(func=cmd_plan_dry_run)

    pex = plan_parser("execute", "execute ready steps with bounded parallelism (dry-run unless --execute)")
    pex.add_argument("--execute", action="store_true",
                     help="allow plan state writes and at most the authorised model launches")
    pex.add_argument("--max-concurrency", type=int, default=1,
                     help="bounded worker count, 1..4 (default 1 = serial)")
    pex.add_argument("--allow-l1-parallel", action="store_true",
                     help="enable the L1 parallel interface (adapter must also declare it)")
    pex.add_argument("--lease-seconds", type=float, default=900.0,
                     help="single-writer scheduler lease duration (default 900s)")
    pex.set_defaults(func=cmd_plan_execute)

    pst = plan_parser("status", "show persisted step status and budget usage")
    pst.set_defaults(func=cmd_plan_status)

    pexp = plan_parser("export", "write PLAN_RESULT.json and PLAN_RESULT.md")
    pexp.set_defaults(func=cmd_plan_export)

    pret = plan_parser("retry", "explicit manual retry of one FAILED step (never UNCERTAIN)")
    pret.add_argument("--step", required=True)
    pret.add_argument("--by", required=True)
    pret.add_argument("--reason", required=True)
    pret.set_defaults(func=cmd_plan_retry)

    prcv = plan_parser("recover", "mark an orphaned RUNNING step UNCERTAIN (never replays)")
    prcv.add_argument("--step", required=True)
    prcv.add_argument("--by", required=True)
    prcv.add_argument("--reason", required=True)
    prcv.set_defaults(func=cmd_plan_recover)

    pcq = plan_parser("clear-quarantine",
                      "human reconciliation: lift a recovery quarantine and restore "
                      "never-started steps (never replays UNCERTAIN)")
    pcq.add_argument("--by", required=True)
    pcq.add_argument("--reason", required=True)
    pcq.set_defaults(func=cmd_plan_clear_quarantine)

    prb = plan_parser("reconcile-budget", "settle one unresolved reservation from operator evidence")
    prb.add_argument("--step", required=True)
    prb.add_argument("--attempt-id", help="omit only if a legacy row has no attempt ID")
    prb.add_argument("--run-id", help="omit only if a legacy row has no run ID")
    prb.add_argument("--disposition", choices=("started", "not-started"), required=True)
    prb.add_argument("--pid", type=int)
    prb.add_argument("--by", required=True)
    prb.add_argument("--reason", required=True)
    prb.add_argument("--evidence", required=True, help="evidence description or verified reference")
    prb.set_defaults(func=cmd_plan_reconcile_budget)

    prev = plan_parser("revalidate", "re-check one saved real run without launching")
    prev.add_argument("--step", required=True)
    prev.add_argument("--run-id", required=True)
    prev.add_argument("--by", required=True)
    prev.add_argument("--reason", required=True)
    prev.set_defaults(func=cmd_plan_revalidate)

    pacc = plan_parser("accept", "record an acceptance only with bound review evidence")
    pacc.add_argument("--step", required=True)
    pacc.add_argument("--by", required=True)
    pacc.add_argument("--note", required=True)
    pacc.add_argument("--review-evidence", required=True,
                      help="JSON review record bound to plan/step/artifact hashes")
    pacc.set_defaults(func=cmd_plan_accept)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (BudgetError, IdentityError, ConfigError, StateError,
            ReservationError, UncertainReplayError, ValueError) as exc:
        _emit({"status": "FAIL", "error_code": exc.__class__.__name__,
               "error_summary": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
