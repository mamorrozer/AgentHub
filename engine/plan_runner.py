"""Plan executor (Dispatcher v0.2.8).

A plan is a small DAG of explicit steps.  The executor:

  * reads and validates PLAN.md + PLAN.json (hash-linked);
  * dry-runs the order, the projected model launches and the gates;
  * executes ready steps through a bounded parallel DAG scheduler
    (default concurrency 1 = the previous serial behaviour);
  * keeps unmet steps waiting, blocks the downstream subtree of any
    failure/UNCERTAIN while unrelated branches keep running;
  * never relaunches a completed step and never retries automatically;
  * reserves the plan budget atomically before any model launch;
  * writes per-step evidence plus PLAN_RESULT.json / PLAN_RESULT.md.

L0 steps are deterministic local handlers and consume zero model launches and
may run in parallel.  L1 steps use the existing CLI_ARTIFACT_WORKER gate; the
parallel scheduling interface exists but real CLI concurrency is closed unless
the adapter declares ``l1_parallel_capable`` and the caller passes
``l1_parallel=True``.  There is still no MCP claim/submit anywhere in this path.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone

from acceptance_auth import AcceptanceAuthority, AcceptanceRequest
from trusted_acceptance import (EnvelopeError, TrustedAcceptanceGate,
                                verify_test_only_outbox)
from trust_boundary import (ENTRY_LEGACY, ENTRY_PRODUCTION, ENTRY_TEST_ONLY,
                            require_production_token)
from observation_integration import CONSUMER_ID
from artifact_protocol import (
    ArtifactProtocolError,
    extract_artifact,
    payload_sha256,
    validate_generic_artifact,
)
from review_credential import CREDENTIAL_SCHEMA
from config import load_models, get_profile
from os_identity.errors import A6Error
from ledger import (
    ReservationError,
    IdempotencyConflictError,
    StateError,
    UncertainReplayError,
    assert_dispatch_allowed,
    acquire_launch,
    budget_fingerprint,
    connect as ledger_connect,
    count_runs,
    init_db as init_ledger,
    reserve,
    transition_by_run,
)
from modes import (
    EXECUTION_MODE_CLI_ARTIFACT,
    VERDICT_CLI_ARTIFACT_PASS,
    VERDICT_UNCERTAIN,
)
from plan_handlers import LOCAL_HANDLER_FUNCTIONS, HandlerFailure, sha256_file, write_json
from plan_model import (
    EXECUTION_MODE_CLI,
    EXECUTION_MODE_LOCAL,
    PlanError,
    dependency_closure,
    load_plan,
    validate_plan,
)
from plan_scheduler import (
    DEFAULT_CONCURRENCY,
    MAX_CONCURRENCY,
    BoundedDagExecutor,
    SchedulerConfigError,
    validate_concurrency,
)
from plan_store import (
    SATISFIED_STATUSES,
    FenceViolation,
    PlanBudgetExhausted,
    PlanLeaseConflict,
    PlanStateError,
    StepCasConflict,
    acquire_plan_lease,
    all_steps,
    begin_running,
    PlanQuarantined,
    authorize_process_start,
    bind_fence,
    block_pending_step,
    budget_invariants,
    budget_report,
    clear_fence,
    confirm_launch,
    create_or_get_plan,
    current_fence,
    get_plan,
    get_step,
    human_review_result,
    init_plan_db,
    read_launch_confirmation,
    reconcile_launch_budget,
    record_event,
    record_launch_intent,
    record_manual_result,
    project_trusted_review_outbox,
    recover_stale_step,
    release_launch,
    release_plan_lease,
    renew_plan_lease,
    reserve_launch,
    reset_step_for_retry,
    revise_plan,
    set_plan_status,
    set_step_status,
    stale_running_steps,
    try_start_step,
    connect as plan_connect,
    events as plan_events,
)
from scope import ScopeError, validate_work_root
from adapters.unified import UnifiedAdapter
from dispatch_authority import DispatchAuthority, leader_database_path
from task_protocol import (
    build_instruction,
    classify,
    run_acceptance_checks,
    schema_as_text,
    validate_output_schema,
)

RESULT_SCHEMA = "ah-plan-result/1"
STEP_EVIDENCE_SCHEMA = "ah-plan-step-evidence/1"
REVIEW_EVIDENCE_SCHEMA = "ah-plan-review-evidence/1"
ATTEMPT_SCHEMA = "ah-plan-step-attempt/1"

DEFAULT_LEASE_SECONDS = 900.0
MIN_LEASE_SECONDS = 0.05


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _rel(path, root):
    return os.path.relpath(path, root).replace(os.sep, "/")


def _review_envelope_purpose(raw):
    """Routing-only peek at the envelope purpose.

    The gate still performs strict duplicate-key/canonical parsing. This
    helper only decides whether a production SealedConfig is mandatory.
    """
    if not isinstance(raw, (bytes, bytearray)):
        return None
    try:
        doc = json.loads(bytes(raw).decode("utf-8"))
    except (UnicodeError, ValueError, TypeError):
        return None
    return doc.get("purpose") if isinstance(doc, dict) else None


class PlanRunner:
    def __init__(self, spec, *, root, adapter, models_path=None,
                 ledger_db=None, plan_state_db=None,
                 leader_db=None,
                 max_concurrency=DEFAULT_CONCURRENCY, l1_parallel=False,
                 lease_seconds=DEFAULT_LEASE_SECONDS,
                 production_launch_facts=False, host_public_key=None,
                 sealed_config=None, production_accept_mode=False,
                 test_only_config=None, legacy_regression=False,
                 production_only=False, launch_grant=None, host_authority=None,
                 legacy_fixture=False):
        self.spec = spec
        self.legacy_fixture = bool(legacy_fixture)
        self.root = os.path.abspath(root)
        # A6.1-R2 entry classification. A runner bound to a sealed config is a
        # production runtime; it can never fall back to the legacy TEST_ONLY
        # acceptance path. `production_only=True` asks for the production
        # entry without a config and therefore stays BLOCKED.
        if sealed_config is not None:
            from gate_config import SealedConfig
            if not isinstance(sealed_config, SealedConfig):
                raise PlanError("ACCEPTANCE_BLOCKED [SEALED_CONFIG_REQUIRED]: "
                                "sealed_config must be a SealedConfig object")
        if sealed_config is not None and test_only_config is not None:
            raise PlanError("ACCEPTANCE_BLOCKED [SEALED_CONFIG_NOT_ALLOWED]: "
                            "one runner cannot be both production and TEST_ONLY")
        self.test_only_config = test_only_config
        self.legacy_regression = bool(legacy_regression)
        self.production_only = bool(production_only)
        if sealed_config is not None:
            self.entry_kind = ENTRY_PRODUCTION
        elif test_only_config is not None:
            self.entry_kind = ENTRY_TEST_ONLY
        elif self.legacy_regression:
            self.entry_kind = ENTRY_LEGACY
        elif self.production_only:
            self.entry_kind = ENTRY_PRODUCTION
        else:
            self.entry_kind = "UNCLASSIFIED_LEGACY"
        eligible = bool(getattr(sealed_config, "production_eligible", False))
        production_runtime = self.entry_kind == ENTRY_PRODUCTION
        if self.entry_kind == ENTRY_TEST_ONLY and (
                production_launch_facts or production_accept_mode):
            raise PlanError(
                "SYNTHETIC_PRODUCTION_FACT_FORBIDDEN: a TEST_ONLY runner cannot "
                "issue production launch/accept facts")
        self.production_launch_facts = bool(production_launch_facts or eligible
                                           or production_runtime)
        self.production_accept_mode = bool(production_accept_mode or eligible
                                           or production_runtime)
        self.sealed_config = sealed_config
        self.launch_grant = launch_grant
        self.host_authority = host_authority
        # A6.1-R2: a production runner takes the Host key from the sealed pin.
        if sealed_config is not None or test_only_config is not None:
            from gate_config import derive_trust_anchors
            config = sealed_config or test_only_config
            anchors = derive_trust_anchors(config, host_public_key=host_public_key)
            self.host_key_id = anchors["host_key_id"]
            self.host_public_key = config.host_public_key()
        else:
            self.host_key_id = None
            self.host_public_key = host_public_key
        self._last_launch_fact_error = None
        # The same v0.3 result facade is used at the PlanRunner process boundary.
        # Plan-specific gate/evidence hooks are delegated without changing their
        # independent storage or lease authority.
        self.adapter = UnifiedAdapter(adapter)
        self.models = load_models(models_path)
        self.ledger_db = ledger_db or os.path.join(self.root, "state", "ledger.sqlite3")
        self.plan_state_db = plan_state_db or os.path.join(
            self.root, "state", "plans", "plan_state.sqlite3"
        )
        self.leader_db = leader_database_path(self.root, leader_db)
        self.dispatch_authority = DispatchAuthority(self.leader_db)
        binder = getattr(self.adapter, "_bind_dispatch_authority", None)
        if callable(binder):
            binder(self.dispatch_authority)
        self.plan_dir = os.path.join(self.root, "state", "plans", spec.plan_id)
        self.artifacts_dir = os.path.join(self.plan_dir, "artifacts")
        self.runs_dir = os.path.join(self.root, "state", "plan_runs", spec.plan_id)
        self.work_root = os.path.join(self.root, "state", "cli_work", spec.plan_id)
        self.max_concurrency = max_concurrency
        self.l1_parallel = bool(l1_parallel)
        self.lease_seconds = lease_seconds
        self._owner_token = None
        self._execution = None

    # ------------------------------------------------------------- reporting
    def _status(self):
        return {
            "plan_id": self.spec.plan_id,
            "plan_version": self.spec.version,
            "plan_sha256": self.spec.fingerprint,
            "plan_md_sha256": self.spec.md_sha256,
            "plan_md_semantic_sha256": self.spec.md_semantic_sha256,
            "steps_declared": len(self.spec.steps),
            "total_launches": int(self.spec.budget["total_launches"]),
        }

    def _profile(self, step):
        name = step.get("model_profile")
        if not name:
            raise PlanError("%s has no model_profile" % step["step_id"])
        profile = get_profile(self.models, name)
        if not profile.get("enabled"):
            raise PlanError("model profile %r is disabled" % name)
        supported = ("doubao-cli", "opencode-cli")
        if profile.get("adapter") not in supported:
            raise PlanError(
                "model profile %r uses adapter %r; only approved CLI "
                "profile is executable by this plan runner"
                % (name, profile.get("adapter"))
            )
        if (getattr(self.adapter, "requires_dispatch_authority", False)
                and profile.get("adapter") != getattr(self.adapter, "adapter_id", None)):
            raise PlanError("model profile adapter does not match the actual launch adapter")
        step_route = step.get("route_level")
        if step_route != "L1":
            raise PlanError(
                "%s route_level %r is not executable by this plan runner; "
                "only L1 CLI profiles are currently supported"
                % (step.get("step_id"), step_route)
            )
        profile_route = profile.get("route_level")
        if profile_route != step_route:
            raise PlanError(
                "model profile %r route_level %r does not match step %s route_level %r"
                % (name, profile_route, step.get("step_id"), step_route)
            )
        model_id = profile.get("model_id")
        if not isinstance(model_id, str) or not model_id.strip():
            raise PlanError("model profile %r must declare a non-empty model_id" % name)
        return name, profile

    def _task(self, step, work_dir=None):
        return {
            "task_id": step["task_id"],
            "execution_mode": EXECUTION_MODE_CLI_ARTIFACT,
            "work_dir": work_dir,
            "plan_id": self.spec.plan_id,
            "plan_version": self.spec.version,
            "plan_sha256": self.spec.fingerprint,
            "plan_step": step["step_id"],
            "task_type": step["task_type"],
            "data_class": self.spec.data_class,
        }

    # --------------------------------------------------------------- dry-run
    def dry_run(self):
        order = validate_plan(self.spec)
        steps = {step["step_id"]: step for step in self.spec.steps}
        rows, projected = [], 0
        for step_id in order:
            step = steps[step_id]
            launches = int(step["budget"]["max_launches"])
            projected += launches
            row = {
                "step_id": step_id,
                "seq": step["seq"],
                "task_id": step["task_id"],
                "route_level": step["route_level"],
                "execution_mode": step["execution_mode"],
                "task_type": step["task_type"],
                "dependencies": list(step["dependencies"]),
                "planned_model_launches": launches,
                "acceptance_checks": list(step["acceptance_checks"]),
            }
            if launches:
                try:
                    profile_name, profile = self._profile(step)
                    row["model_profile"] = profile_name
                    row["model_id"] = profile.get("model_id")
                    row["gate"] = self._gate(step, dry=True, profile=profile)
                except PlanError as exc:
                    row["gate"] = {"status": "BLOCKED", "error_code": "PROFILE_INVALID",
                                   "error_summary": str(exc)}
            else:
                row["handler"] = step.get("handler")
                row["gate"] = {"status": "NOT_APPLICABLE_LOCAL"}
            rows.append(row)
        return {
            "phase": "plan_dry_run",
            "status": "VALIDATED",
            "plan": self._status(),
            "order": order,
            "steps": rows,
            "budget_projection": {
                "total_launches": int(self.spec.budget["total_launches"]),
                "projected_launches": projected,
                "within_budget": projected <= int(self.spec.budget["total_launches"]),
            },
            "note": "dry-run only: no plan state was created and no process was launched",
        }

    def _gate(self, step, dry=False, profile=None):
        """Read-only gate call for dry-run; returns a compact status."""
        work_dir = os.path.join(self.work_root, step["step_id"])
        task = self._task(step, work_dir)
        budget = {
            # One planned launch per dispatch; the plan cap is checked by the store.
            "max_launches": 1,
            "timeout_seconds": int(step["budget"]["timeout_seconds"]),
        }
        try:
            ok, code, summary, detail = self.adapter.gate_cli_artifact(task, budget=budget)
        except Exception as exc:  # adapter config errors must not crash a dry-run
            return {"status": "BLOCKED", "error_code": "GATE_ERROR",
                    "error_summary": str(exc)}
        if ok and profile is not None and detail.get("model_id") != profile.get("model_id"):
            return {
                "status": "BLOCKED",
                "error_code": "MODEL_PROFILE_MISMATCH",
                "error_summary": (
                    "CLI gate model_id %r does not match model profile %r model_id %r"
                    % (detail.get("model_id"), step.get("model_profile"), profile.get("model_id"))
                ),
                "model_id": detail.get("model_id"),
            }
        status = {
            "status": "READY" if ok else "BLOCKED",
            "error_code": code,
            "error_summary": summary,
            "model_id": detail.get("model_id"),
            "effort": detail.get("effort"),
            "permission_mode": detail.get("permission_mode"),
            "work_dir": detail.get("work_dir"),
            "allowance_reference": detail.get("allowance_reference"),
            "tool_restriction": detail.get("tool_restriction", "TOOL_RESTRICTION_NOT_ENFORCED"),
            "filesystem_isolation": detail.get("filesystem_isolation", "ABSENT"),
            "permission_boundary": detail.get("permission_boundary"),
        }
        return status

    # -------------------------------------------------------------- execution
    def execute(self):
        """Run the plan DAG with a bounded ready queue (default: 1 worker)."""
        order = validate_plan(self.spec)
        try:
            validate_concurrency(self.max_concurrency)
        except SchedulerConfigError as exc:
            raise PlanError(str(exc)) from exc
        if self.l1_parallel and not bool(getattr(self.adapter, "l1_parallel_capable", False)):
            raise PlanError(
                "L1 parallel execution is not enabled by this adapter; real CLI "
                "concurrency stays closed until the adapter declares "
                "l1_parallel_capable (TOOL_RESTRICTION_NOT_ENFORCED persists)"
            )
        try:
            lease_seconds = float(self.lease_seconds)
        except (TypeError, ValueError) as exc:
            raise PlanError("lease_seconds must be numeric") from exc
        if lease_seconds < MIN_LEASE_SECONDS:
            raise PlanError("lease_seconds must be >= %.2f" % MIN_LEASE_SECONDS)

        init_ledger(self.ledger_db)
        init_plan_db(self.plan_state_db)
        os.makedirs(self.artifacts_dir, exist_ok=True)
        os.makedirs(self.runs_dir, exist_ok=True)

        ledger = ledger_connect(self.ledger_db)
        store = plan_connect(self.plan_state_db)
        self._owner_token = "sched-" + uuid.uuid4().hex
        self._lease_epoch = 0
        try:
            create_or_get_plan(store, self.spec, artifact_root=self.root)
            self.dispatch_authority.register_stores(
                self.spec.plan_id, self.plan_state_db, self.ledger_db, self.runs_dir)
            try:
                lease = acquire_plan_lease(store, self.spec.plan_id, self._owner_token,
                                           lease_seconds)
                self._lease_epoch = int(lease["epoch"])
            except PlanLeaseConflict as exc:
                return {
                    "phase": "plan_execute",
                    "status": "PLAN_LOCKED",
                    "error_code": "PLAN_LOCKED_BY_ANOTHER_SCHEDULER",
                    "error_summary": str(exc),
                    "plan": self._status(),
                    "steps": [self._step_view(row, "LOCKED")
                              for row in all_steps(store, self.spec.plan_id)],
                    "budget": budget_report(store, self.spec.plan_id),
                    "note": "this scheduler wrote no step state; another live "
                            "scheduler owns the plan lease",
                }
            try:
                return self._execute_locked(store, order, lease_seconds)
            finally:
                release_plan_lease(store, self.spec.plan_id, self._owner_token,
                                   self._lease_epoch)
        finally:
            ledger.close()
            store.close()

    def _fence(self, attempt_id=None):
        """Current scheduler fence; workers also bind an exact attempt."""
        return {
            "owner_token": self._owner_token,
            "epoch": int(self._lease_epoch),
            "attempt_id": attempt_id,
        }

    def _execute_locked(self, store, order, lease_seconds):
        plan_id = self.spec.plan_id
        # R17-C01: atomically enter RUNNING only when the plan is not held by
        # a recovery quarantine.  A quarantined plan is never relaunched by a
        # new scheduler generation simply because it acquired a lease.
        try:
            begin_running(store, plan_id, {
                "order": order,
                "max_concurrency": self.max_concurrency,
                "l1_parallel": self.l1_parallel,
                "owner_token": self._owner_token,
                "lease_epoch": self._lease_epoch,
                "lease_seconds": lease_seconds,
            }, fence=self._fence())
        except PlanQuarantined as exc:
            return {
                "phase": "plan_execute",
                "status": "RECOVERY_REQUIRED",
                "error_code": "PLAN_QUARANTINED",
                "error_summary": str(exc),
                "requires_manual_reconcile": True,
                "plan": self._status(),
                "budget": budget_report(store, plan_id),
                "steps": [self._step_view(row, "QUARANTINED")
                          for row in all_steps(store, plan_id)],
                "note": "no step was started by this scheduler; quarantine gate held",
            }

        orphans = stale_running_steps(store, plan_id)
        if orphans:
            # A previous scheduler process ended while steps were RUNNING.
            # Never replay: stop and require explicit human reconciliation.
            record_event(store, plan_id, None, "ORPHANED_RUNNING_STEP", {
                "steps": [{"step_id": row["step_id"],
                           "start_token": row["start_token"],
                           "started_at": row["started_at"],
                           "attempt_count": int(row["attempt_count"])}
                          for row in orphans],
                "policy": "NO_AUTOMATIC_REPLAY",
            }, fence=self._fence())
            results = [self._step_view(row, "RECOVERY")
                       for row in all_steps(store, plan_id)]
            set_plan_status(store, plan_id, "RECOVERY_REQUIRED", {
                "steps": [row["step_id"] for row in orphans],
                "policy": "NO_AUTOMATIC_REPLAY",
                "lease_epoch": self._lease_epoch,
            }, fence=self._fence())
            return {
                "phase": "plan_execute",
                "status": "RECOVERY_REQUIRED",
                "error_code": "ORPHANED_RUNNING_STEP",
                "error_summary": "step(s) %s were RUNNING when the previous "
                                 "scheduler ended; manual reconcile required and "
                                 "automatic replay is forbidden"
                                 % [row["step_id"] for row in orphans],
                "requires_manual_reconcile": True,
                "plan": self._status(),
                "budget": budget_report(store, plan_id),
                "steps": results,
                "note": "no step was started by this scheduler",
            }

        executor = BoundedDagExecutor(
            self.spec,
            max_concurrency=self.max_concurrency,
            l1_parallel=self.l1_parallel,
            read_status=lambda sid: self._read_step_status(store, sid),
            run_step=self._run_step_isolated,
            mark_blocked=lambda sid, blockers: self._mark_blocked(store, sid, blockers),
            on_skip=lambda sid, status: record_event(
                store, plan_id, sid, "SKIPPED_ALREADY_COMPLETED", {"status": status},
                fence=self._fence()),
            on_no_retry=lambda sid, status: record_event(
                store, plan_id, sid, "NO_AUTOMATIC_RETRY", {"status": status},
                fence=self._fence()),
            heartbeat=lambda: renew_plan_lease(
                store, plan_id, self._owner_token, lease_seconds, self._lease_epoch),
        )
        executor.set_heartbeat_interval(max(0.05, lease_seconds / 3.0))
        stats = executor.run()
        self._execution = dict(stats)
        self._execution["adapter_id"] = getattr(self.adapter, "adapter_id", "unknown")
        self._execution["adapter_class"] = type(self.adapter).__name__
        # adapter_id is self-reported and is never used as a trust signal.
        self._execution["provenance"] = (
            "MOCK_TEST_ADAPTER"
            if bool(getattr(self.adapter, "is_mock_adapter", False))
            or type(self.adapter).__name__.startswith(("Fake", "Mock"))
            else "REAL_ADAPTER"
        )
        self._execution["lease_epoch"] = self._lease_epoch
        self._execution["completed_at"] = _now()
        self._execution["budget_invariants"] = budget_invariants(store, plan_id)
        if stats.get("lease_lost"):
            return {
                "phase": "plan_execute",
                "status": "PLAN_LEASE_LOST",
                "error_code": "PLAN_LEASE_LOST_DURING_EXECUTION",
                "error_summary": "the scheduler lease expired or was taken over; "
                                 "no new step was dispatched after that",
                "plan": self._status(),
                "budget": budget_report(store, plan_id),
                "execution": self._execution,
                "steps": [self._step_view(row, "LEASE_LOST")
                          for row in all_steps(store, plan_id)],
                "note": "in-flight steps were allowed to finish; plan status was "
                        "not overwritten because another scheduler may own it",
            }
        execution_path = write_json(
            os.path.join(self.plan_dir, "EXECUTION.json"), self._execution)
        self._execution["path"] = _rel(execution_path, self.root)

        results = [self._step_view(row, "FINAL")
                   for row in all_steps(store, plan_id)]
        overall = self._overall_status(results)
        try:
            set_plan_status(store, plan_id, overall,
                            {"steps": {r["step_id"]: r["status"] for r in results}},
                            fence=self._fence())
        except FenceViolation:
            return {
                "phase": "plan_execute",
                "status": "PLAN_LEASE_LOST",
                "error_code": "PLAN_LEASE_LOST_DURING_EXECUTION",
                "error_summary": "the lease epoch changed before final status write; "
                                 "this scheduler did not overwrite the new owner",
                "plan": self._status(),
                "budget": budget_report(store, plan_id),
                "execution": self._execution,
                "steps": [self._step_view(row, "LEASE_LOST")
                          for row in all_steps(store, plan_id)],
            }
        return {
            "phase": "plan_execute",
            "status": overall,
            "plan": self._status(),
            "budget": budget_report(store, plan_id),
            "execution": self._execution,
            "steps": results,
            "plan_result_json": self.export(store),
        }

    def _read_step_status(self, store, step_id):
        row = get_step(store, self.spec.plan_id, step_id)
        return row["status"] if row else "MISSING"

    def _mark_blocked(self, store, step_id, blockers):
        try:
            return block_pending_step(store, self.spec.plan_id, step_id, blockers,
                                      fence=self._fence())
        except FenceViolation:
            return False

    def _run_step_isolated(self, step):
        """Execute one step with its own DB connections and fenced attempt.

        The lease epoch and a unique attempt_id are bound before the worker
        touches step state.  Every write done on this thread is checked against
        that epoch/attempt, so a worker from an older lease can never overwrite
        a newer scheduler or a human UNCERTAIN recovery.
        """
        plan_id = self.spec.plan_id
        step_id = step["step_id"]
        store = plan_connect(self.plan_state_db)
        ledger = ledger_connect(self.ledger_db)
        attempt_id = None
        try:
            try:
                attempt_id = "att-" + uuid.uuid4().hex
                row = try_start_step(
                    store, plan_id, step_id, self._owner_token,
                    epoch=self._lease_epoch, attempt_id=attempt_id)
            except StepCasConflict as exc:
                record_event(store, plan_id, step_id, "STEP_START_REFUSED_CAS", {
                    "owner_token": self._owner_token,
                    "lease_epoch": self._lease_epoch,
                    "reason": str(exc),
                    "policy": "EXACTLY_ONE_START",
                }, fence=self._fence())
                current = get_step(store, plan_id, step_id)
                return current["status"] if current else "BLOCKED"
            except FenceViolation:
                return "FENCE_LOST"
            attempt = int(row["attempt_count"])
            attempt_id = row["attempt_id"]
            bind_fence(self._owner_token, self._lease_epoch, attempt_id)
            self._write_attempt(step, attempt, "STARTED", "started", row)
            error = None
            try:
                if step["execution_mode"] == EXECUTION_MODE_LOCAL:
                    self._run_local(store, step)
                else:
                    self._run_cli(store, ledger, step)
            except FenceViolation as exc:
                # The lease/epoch or attempt changed underneath this worker.
                # Preserve local evidence, but never touch the new DB state.
                error = exc
                self._write_attempt(step, attempt, "FENCE_REJECTED", "fence-rejected",
                                    row, {"error": str(exc)})
                return "FENCE_LOST"
            except Exception as exc:  # last-resort worker guard
                error = exc
                try:
                    latest = get_step(store, plan_id, step_id)
                    if latest["status"] != "RUNNING":
                        return latest["status"] if latest["attempt_id"] == attempt_id else "FENCE_LOST"
                    if latest["launch_phase"] == "RESERVED":
                        release_launch(store, plan_id, step_id, "exception before launch intent",
                                       run_id=latest["launch_run_id"])
                        latest = get_step(store, plan_id, step_id)
                    launched_or_unresolved = (
                        latest["launches_reserved"] or latest["launch_phase"] == "CONFIRMED")
                    status = "UNCERTAIN" if launched_or_unresolved else "FAILED"
                    set_step_status(
                        store, plan_id, step_id, status,
                        verdict="UNCERTAIN" if launched_or_unresolved
                                else "SCHEDULER_WORKER_EXCEPTION",
                        error_code="SCHEDULER_WORKER_EXCEPTION",
                        error_summary=str(exc),
                        run_id=latest["launch_run_id"],
                        review_status="NOT_APPLICABLE",
                    )
                    record_event(store, plan_id, step_id, "STEP_WORKER_EXCEPTION", {
                        "exception": type(exc).__name__, "summary": str(exc),
                        "policy": "NO_AUTOMATIC_RETRY",
                    })
                except FenceViolation:
                    self._write_attempt(step, attempt, "FENCE_REJECTED",
                                        "fence-rejected", row,
                                        {"error": "stale fence after worker exception"})
                    return "FENCE_LOST"
            row = get_step(store, plan_id, step_id)
            self._write_attempt(step, attempt, row["status"], "ended", row,
                                {"error": str(error)} if error else None)
            return row["status"]
        finally:
            clear_fence()
            ledger.close()
            store.close()

    def _write_attempt(self, step, attempt, status, phase, row, detail=None):
        """One execution record per step attempt phase (workspace-isolated)."""
        step_runs = os.path.join(self.runs_dir, step["step_id"])
        os.makedirs(step_runs, exist_ok=True)
        path = os.path.join(step_runs, "attempt-%02d-%s.json" % (int(attempt), phase))
        if step["execution_mode"] == EXECUTION_MODE_LOCAL:
            work_dir = os.path.join(self.artifacts_dir, step["step_id"], row["attempt_id"])
        else:
            work_dir = os.path.join(self.work_root, step["step_id"])
        payload = {
            "schema": ATTEMPT_SCHEMA,
            "plan_id": self.spec.plan_id,
            "plan_version": self.spec.version,
            "plan_sha256": self.spec.fingerprint,
            "step_id": step["step_id"],
            "task_id": step["task_id"],
            "attempt": int(attempt),
            "phase": phase,
            "start_token": row["start_token"] if row else None,
            "attempt_id": row["attempt_id"] if row else None,
            "owner_token": self._owner_token,
            "lease_epoch": int(self._lease_epoch),
            "execution_mode": step["execution_mode"],
            "route_level": step["route_level"],
            "work_dir": _rel(work_dir, self.root),
            "thread": threading.current_thread().name,
            "status": status,
            "detail": detail,
            "recorded_at": _now(),
        }
        write_json(path, payload)
        return path

    def _ledger(self):
        return None

    def _store(self):
        return None

    def _blocking_dependencies(self, store, step):
        from plan_store import dependency_satisfied
        blockers = []
        for dep_id in step["dependencies"]:
            row = get_step(store, self.spec.plan_id, dep_id)
            if row is None or not dependency_satisfied(step, dep_id, row["status"]):
                blockers.append("%s=%s" % (dep_id, row["status"] if row else "MISSING"))
        return blockers

    def _step_view(self, row, phase):
        return {
            "step_id": row["step_id"],
            "seq": row["seq"],
            "route_level": row["route_level"],
            "execution_mode": row["execution_mode"],
            "task_type": row["task_type"],
            "status": row["status"],
            "verdict": row["verdict"],
            "run_id": row["run_id"],
            "attempt_id": row["attempt_id"],
            "attempt_count": int(row["attempt_count"]),
            "artifact_path": row["artifact_path"],
            "artifact_sha256": row["artifact_sha256"],
            "review_status": row["review_status"],
            "review_evidence_path": row["review_evidence_path"],
            "review_evidence_sha256": row["review_evidence_sha256"],
            "reviewer": row["reviewer"],
            "reviewer_authentication": row["reviewer_authentication"],
            "error_code": row["error_code"],
            "error_summary": row["error_summary"],
            "launches_used": int(row["launches_used"]),
            "phase": phase,
        }

    def _overall_status(self, results):
        statuses = [r["status"] for r in results]
        if any(s == "RUNNING" for s in statuses):
            return "RECOVERY_REQUIRED"
        if all(s in SATISFIED_STATUSES for s in statuses):
            if any(r["review_status"] == "REVIEW_REQUIRED" for r in results):
                return "COMPLETED_WITH_REVIEW_REQUIRED"
            return "COMPLETED"
        if any(s == "UNCERTAIN" for s in statuses):
            return "PARTIAL_UNCERTAIN"
        if any(s in ("FAILED", "BLOCKED", "BLOCKED_BY_DEPENDENCY") for s in statuses):
            return "PARTIAL_BLOCKED"
        return "INCOMPLETE"

    # ------------------------------------------------------------------ L0
    def _run_local(self, store, step):
        step_dir = os.path.join(self.artifacts_dir, step["step_id"], current_fence()["attempt_id"])
        os.makedirs(step_dir, exist_ok=True)
        handler = LOCAL_HANDLER_FUNCTIONS[step["handler"]]
        try:
            if step["handler"] == "case_validation":
                context = self._validation_context(store, step)
                payload = handler(self.spec, step, step_dir, **context)
            else:
                payload = handler(self.spec, step, step_dir)
        except HandlerFailure as exc:
            set_step_status(
                store, self.spec.plan_id, step["step_id"], "FAILED",
                verdict="L0_FAILED", error_code=exc.code, error_summary=str(exc),
                review_status="NOT_APPLICABLE",
            )
            record_event(store, self.spec.plan_id, step["step_id"], "STEP_FAILED",
                         {"code": exc.code, "summary": str(exc)})
            return
        except (PlanError, ScopeError, OSError, ValueError) as exc:
            set_step_status(
                store, self.spec.plan_id, step["step_id"], "FAILED",
                verdict="L0_FAILED", error_code="LOCAL_HANDLER_ERROR",
                error_summary=str(exc), review_status="NOT_APPLICABLE",
            )
            return

        review = str(payload.get("content_review_status") or "NOT_APPLICABLE")
        all_ok = payload.get("all_checks_passed", True)
        if not all_ok:
            status = "FAILED"
            verdict = "L0_CHECKS_FAILED"
            error_code = "L0_OBJECTIVE_CHECKS_FAILED"
            error_summary = "failed checks: %s" % payload.get("failed_checks")
        else:
            verdict = "L0_VERIFIED"
            status = "COMPLETED_REVIEW_REQUIRED" if review == "REVIEW_REQUIRED" else "COMPLETED"
            error_code = None
            error_summary = None
        set_step_status(
            store, self.spec.plan_id, step["step_id"], status,
            artifact_path=_rel(payload["artifact_path"], self.root),
            artifact_sha256=payload["artifact_sha256"],
            verdict=verdict,
            checks_json=payload.get("checks"),
            review_status=review,
            error_code=error_code,
            error_summary=error_summary,
        )
        record_event(store, self.spec.plan_id, step["step_id"], "STEP_COMPLETED",
                     {"status": status, "artifact_sha256": payload["artifact_sha256"],
                      "launches_used": 0, "failed_checks": payload.get("failed_checks")})

    def _validation_context(self, store, step):
        model_artifact = None
        requirements = None
        for dep_id in step["dependencies"]:
            row = get_step(store, self.spec.plan_id, dep_id)
            if not row or not row["artifact_path"]:
                raise HandlerFailure("DEPENDENCY_ARTIFACT_MISSING",
                                     "dependency %s has no artifact" % dep_id)
            path = os.path.join(self.root, *row["artifact_path"].split("/"))
            try:
                root = os.path.realpath(self.root)
                if (os.path.commonpath([root, os.path.realpath(path)]) != root
                        or os.path.islink(path) or not os.path.isfile(path)):
                    raise PlanError("dependency artifact path invalid")
                with open(path, "rb") as fh:
                    content = fh.read()
                payload = json.loads(content.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise PlanError("dependency artifact must be a JSON object")
                digest = hashlib.sha256(content).hexdigest()
                if digest != row["artifact_sha256"]:
                    expected = os.path.realpath(os.path.join(self.runs_dir, dep_id,
                                              str(row.get("run_id")), "artifact_result.json"))
                    if not (row.get("execution_mode") == EXECUTION_MODE_CLI_ARTIFACT
                            and os.path.realpath(path) == expected
                            and payload.get("schema_version") == "ah-cli-artifact/1"
                            and payload.get("task_id") == "%s.%s" % (self.spec.plan_id, dep_id)
                            and payload.get("run_id") == row.get("run_id")
                            and payload_sha256(payload) == row["artifact_sha256"]):
                        raise PlanError("dependency artifact content changed")
            except (OSError, ValueError, TypeError, PlanError) as exc:
                raise HandlerFailure("DEPENDENCY_ARTIFACT_INVALID", str(exc)) from exc
            if payload.get("artifact_kind") == "requirement_digest":
                requirements = payload
            elif payload.get("schema_version") == "ah-cli-artifact/1":
                payload["_payload_sha256"] = payload_sha256(payload)
                model_artifact = payload
        if requirements is None:
            raise HandlerFailure("DEPENDENCY_ARTIFACT_MISSING", "no requirement digest found")
        if model_artifact is None:
            raise HandlerFailure("DEPENDENCY_ARTIFACT_MISSING", "no model artifact found")
        return {"model_artifact": model_artifact, "requirements": requirements}

    # ------------------------------------------------------------------ L1
    def _run_cli(self, store, ledger, step):
        task_id = step["task_id"]
        step_id = step["step_id"]
        try:
            profile_name, profile = self._profile(step)
        except Exception as exc:
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED",
                            verdict="BLOCKED", error_code="MODEL_PROFILE_INVALID",
                            error_summary=str(exc), review_status="NOT_APPLICABLE")
            return
        budget = {
            # The adapter gate is per launch; the persistent plan cap is enforced
            # by plan_store.reserve_launch, not by this dict.
            "max_launches": 1,
            "timeout_seconds": int(step["budget"]["timeout_seconds"]),
        }
        work_dir = os.path.join(self.work_root, step_id)
        try:
            validate_work_root(work_dir, self.adapter.artifact_limits().get("allowed_work_roots"))
        except ScopeError as exc:
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED",
                            verdict="BLOCKED", error_code="PLAN_WORK_DIR_INVALID",
                            error_summary=str(exc), review_status="NOT_APPLICABLE")
            return

        try:
            blocks = self._stage_inputs(step, work_dir)
        except (HandlerFailure, OSError, ValueError) as exc:
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED",
                            verdict="BLOCKED", error_code="PLAN_INPUT_STAGING_FAILED",
                            error_summary=str(exc), review_status="NOT_APPLICABLE")
            return
        run_id = "run-" + uuid.uuid4().hex
        prompt = build_instruction(
            {"task_id": task_id, "task_type": step["task_type"],
             "objective": step["objective"]},
            run_id, blocks, schema_as_text(step["output_schema"]),
            extra_rules="结果中的每条用例或发现都必须能追溯到输入的需求编号。",
        )
        task = self._task(step, work_dir)
        current_step = get_step(store, self.spec.plan_id, step_id) or {}
        attempt_id = current_step.get("attempt_id")
        if not attempt_id:
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED",
                            verdict="BLOCKED", error_code="STEP_ATTEMPT_ID_MISSING",
                            error_summary="running step has no attempt_id; refusing CLI launch",
                            review_status="NOT_APPLICABLE")
            return
        task["attempt_id"] = attempt_id
        ok, code, summary, gate = self.adapter.gate_cli_artifact(task, budget=budget)
        if not ok:
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED",
                            verdict="BLOCKED", error_code=code, error_summary=summary,
                            review_status="NOT_APPLICABLE")
            record_event(store, self.spec.plan_id, step_id, "GATE_REFUSED",
                         {"code": code, "summary": summary})
            return
        if gate.get("model_id") != profile.get("model_id"):
            mismatch = (
                "CLI gate model_id %r does not match model profile %r model_id %r"
                % (gate.get("model_id"), step.get("model_profile"), profile.get("model_id"))
            )
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED",
                            verdict="BLOCKED", error_code="MODEL_PROFILE_MISMATCH",
                            error_summary=mismatch, review_status="NOT_APPLICABLE")
            record_event(store, self.spec.plan_id, step_id, "MODEL_PROFILE_MISMATCH",
                         {"profile_model_id": profile.get("model_id"),
                          "gate_model_id": gate.get("model_id")})
            return

        try:
            resolver = getattr(self.adapter, "resolve_dispatch_prompt", None)
            if not callable(resolver):
                actual_prompt, code, summary = None, "PROMPT_RESOLVER_UNSUPPORTED", "adapter has no prompt resolver"
            else:
                actual_prompt, code, summary = resolver({**task, "prompt": prompt})
        except Exception as exc:
            actual_prompt, code, summary = None, "PROMPT_RESOLUTION_FAILED", type(exc).__name__
        if code is not None or not isinstance(actual_prompt, str) or not actual_prompt.strip():
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED", verdict="BLOCKED",
                            error_code=code or "PROMPT_INVALID",
                            error_summary=summary or "resolved prompt must be non-empty",
                            review_status="NOT_APPLICABLE")
            return
        max_chars = int((self.adapter.artifact_limits() or {}).get("max_prompt_chars") or 0)
        if max_chars and len(actual_prompt) > max_chars:
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED", verdict="BLOCKED",
                            error_code="PLAN_PROMPT_TOO_LONG",
                            error_summary="resolved prompt %d > cap %d" % (len(actual_prompt), max_chars),
                            review_status="NOT_APPLICABLE")
            return
        prompt_sha256 = sha256_file_digest(actual_prompt)
        attempt = count_runs(ledger, task_id)
        try:
            assert_dispatch_allowed(ledger, task_id)
            run = reserve(
                ledger, task_id, profile.get("agent_id") or "doubao", str(attempt),
                getattr(self.adapter, "adapter_id", "doubao-cli"),
                route_level=step["route_level"], model_id=profile.get("model_id"),
                max_launches=1, timeout_seconds=budget["timeout_seconds"],
                plan_sha256=self.spec.fingerprint, prompt_sha256=prompt_sha256,
                budget=budget, budget_sha256=budget_fingerprint(budget),
                execution_mode=EXECUTION_MODE_CLI_ARTIFACT, run_id=run_id,
            )
        except (UncertainReplayError, ReservationError, IdempotencyConflictError, StateError) as exc:
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED",
                            verdict="BLOCKED",
                            error_code=exc.__class__.__name__, error_summary=str(exc),
                            review_status="NOT_APPLICABLE")
            return
        if run["state"] != "RESERVED" or int(run["launch_count"] or 0) >= 1:
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED",
                            verdict="ALREADY_DISPATCHED",
                            error_code="ALREADY_DISPATCHED",
                            error_summary="ledger already has a launched reservation",
                            review_status="NOT_APPLICABLE")
            return
        run_id = run["run_id"]

        try:
            budget_reservation = reserve_launch(store, self.spec.plan_id, step_id, run_id=run_id)
        except PlanBudgetExhausted as exc:
            transition_by_run(ledger, run_id, "ABANDONED", {
                "error_code": "PLAN_BUDGET_EXHAUSTED",
                "error_summary": str(exc),
                "dispatch_status": "BLOCKED_BUDGET",
            }, "plan budget refused before launch", expected_from="RESERVED")
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED",
                            verdict="BLOCKED", error_code="PLAN_BUDGET_EXHAUSTED",
                            error_summary=str(exc), review_status="NOT_APPLICABLE")
            record_event(store, self.spec.plan_id, step_id, "BUDGET_REFUSED", {"summary": str(exc)})
            return

        try:
            launched = acquire_launch(ledger, run_id, expected_from="RESERVED", evidence={
                "run_id": run_id,
                "plan_id": self.spec.plan_id,
                "plan_sha256": self.spec.fingerprint,
                "step_id": step_id,
                "prompt_sha256": prompt_sha256,
                "budget_reservation": budget_reservation,
                "evidence": "atomic_cas_before_plan_cli_launch",
            })
        except StateError as exc:
            release_launch(store, self.spec.plan_id, step_id, "launch_cas_failed",
                           run_id=run_id)
            transition_by_run(ledger, run_id, "ABANDONED", {
                "error_code": "LAUNCH_RIGHT_CAS_FAILED", "error_summary": str(exc),
            }, "launch CAS failed", expected_from="RESERVED")
            set_step_status(store, self.spec.plan_id, step_id, "BLOCKED",
                            verdict="BLOCKED", error_code="LAUNCH_RIGHT_CAS_FAILED",
                            error_summary=str(exc), review_status="NOT_APPLICABLE")
            return

        record_launch_intent(store, self.spec.plan_id, step_id, run_id)
        task.update({"leader_task_id": "%s:%s" % (task_id, attempt_id),
                     "step_id": step_id, "run_id": run_id,
                     "client_id": getattr(self.adapter, "adapter_id", "unknown"),
                     "model_id": profile["model_id"],
                     "prompt_sha256": prompt_sha256, "session_id": None})
        authority_args = {
            "plan_id": self.spec.plan_id,
            "step_id": step_id,
            "attempt_id": attempt_id,
            "run_id": run_id,
            "actor": "scheduler:%s" % getattr(self.adapter, "adapter_id", "unknown"),
            "reason": "authorize the exact plan step before process start",
        }
        requires_dispatch_authority = bool(
            getattr(self.adapter, "requires_dispatch_authority", False))
        if requires_dispatch_authority:
            try:
                from leader import Leader
                Leader(self.root, {}, database=self.leader_db).register_plan_launch(task)
                self.dispatch_authority.prepare(**authority_args)
            except Exception as exc:
                # A prepared/consumed right is never silently replayed. Preserve
                # the ledger and budget records for explicit recovery.
                set_step_status(store, self.spec.plan_id, step_id, "UNCERTAIN",
                                verdict="UNCERTAIN", error_code="LEADER_AUTHORITY_REFUSED",
                                error_summary=str(exc), review_status="NOT_APPLICABLE")
                transition_by_run(ledger, run_id, "UNCERTAIN", {
                    "error_code": "LEADER_AUTHORITY_REFUSED", "error_summary": str(exc),
                }, "Leader dispatch authority refused", expected_from="STARTED")
                return
        task = {
            **task,
            "leader_task_id": task.get("leader_task_id"),
            "step_id": step_id,
            "run_id": run_id,
            "attempt_id": (current_fence() or {}).get("attempt_id"),
            "dispatcher_evidence_dir": os.path.join(self.runs_dir, step_id, run_id, "supervisor"),
        }
        has_process_boundary = (requires_dispatch_authority and
                                callable(getattr(self.adapter, "process_start_fact", None)))
        if has_process_boundary:
            task["dispatch_authority"] = self.dispatch_authority
        authorize_process_start(store, self.spec.plan_id, step_id, run_id)
        if requires_dispatch_authority and not has_process_boundary:
            self.dispatch_authority.authorize(**authority_args)
        outcome = self._dispatch_and_validate(
            ledger, store, step, task, run_id, prompt, budget, gate,
            blocks, budget_reservation, int(launched["launch_count"]), actual_prompt,
        )
        if requires_dispatch_authority:
            Leader(self.root, {}, database=self.leader_db).observe_plan_launch(task)
        return outcome

    def _dispatch_and_validate(self, ledger, store, step, task, run_id, prompt, budget,
                               gate, blocks, budget_reservation, launch_count, actual_prompt):
        task_id = step["task_id"]
        step_id = step["step_id"]
        current_step = get_step(store, self.spec.plan_id, step_id) or {}
        expected_attempt_id = current_step.get("attempt_id")
        adapter_error = None
        try:
            adapter_envelope = self.adapter.dispatch_artifact(
                task, run_id, prompt, timeout=budget["timeout_seconds"]
            )
            result = adapter_envelope.get("data") or {}
        except Exception as exc:  # a crashed adapter is an inconclusive run
            adapter_error = exc
            adapter_envelope = {
                "schema": "agenthub.adapter-result/1", "operation": "dispatch",
                "status": "ERROR", "error_code": "ADAPTER_EXCEPTION",
                "error_summary": str(exc), "evidence": [],
            }
            result = {"status": "UNKNOWN", "error_code": "ADAPTER_EXCEPTION",
                      "error_summary": str(exc), "evidence_paths": []}
        try:
            detail = self.adapter.run_detail(run_id) or {}
        except Exception as exc:
            detail = {}
            adapter_error = adapter_error or exc
        try:
            trusted_launch = self.adapter.launch_evidence(run_id)
        except Exception:
            trusted_launch = None

        try:
            fact_reader = getattr(self.adapter, "process_start_fact", None)
            fact = (fact_reader(run_id) or {}) if callable(fact_reader) else {}
        except Exception as exc:
            fact = {}
            adapter_error = adapter_error or exc
        if (fact.get("run_id") != run_id
                or fact.get("attempt_id") != expected_attempt_id):
            fact = {}
        if detail.get("run_id") != run_id:
            detail = {}
        if self.production_launch_facts:
            # A6.1-R2: never accept adapter.launch_evidence or an unsigned
            # process_start_fact as Supervisor proof. Only a Host-signed fact
            # that binds this run/attempt (and grant, when one exists) counts.
            trusted_launch = None
            verified_fact = {}
            self._last_launch_fact_error = None
            if self.host_public_key is None:
                self._last_launch_fact_error = "HOST_KEY_NOT_PINNED"
            else:
                try:
                    from launch_protocol import verify_host_launch_fact
                    verified_fact = verify_host_launch_fact(
                        fact, self.host_public_key, run_id=run_id,
                        attempt_id=expected_attempt_id,
                        grant_body=self.launch_grant)
                except A6Error as exc:
                    self._last_launch_fact_error = exc.code
                    verified_fact = {}
                except Exception:
                    self._last_launch_fact_error = "HOST_FACT_UNVERIFIED"
                    verified_fact = {}
            fact = verified_fact
        else:
            if (fact.get("run_id") != run_id
                    or fact.get("attempt_id") != expected_attempt_id):
                fact = {}
            if trusted_launch and (trusted_launch.get("trusted") is not True
                                   or trusted_launch.get("run_id") != run_id
                                   or trusted_launch.get("attempt_id") != expected_attempt_id):
                trusted_launch = None
        parsed = detail.get("parsed") or {}
        outcome = detail.get("outcome") or {}
        if self.production_launch_facts:
            pid = fact.get("executor_pid")
            process_started = type(pid) is int and pid > 0
            from launch_protocol import is_not_started
            supervisor_not_started = bool(
                fact and not process_started and is_not_started(fact))
        else:
            pid = (fact.get("pid") or ((trusted_launch or {}).get("pid"))
                   or (detail.get("pid") if not fact else None))
            process_started = type(pid) is int and pid > 0
            # A5.3: only a Supervisor-sourced start fact can prove NOT_STARTED.
            # An adapter's self-reported process_started=False is a claim, not
            # evidence; treating it as NOT_STARTED released budget and hid an
            # uncertain execution (A3.1 attack A20).
            supervisor_not_started = bool(
                trusted_launch
                and trusted_launch.get("trusted") is True
                and trusted_launch.get("process_started") is False
                and str(trusted_launch.get("evidence_type") or "") in
                ("PROCESS_START_FACT", "SUPERVISOR_START_FACT")
                and str(trusted_launch.get("source") or "") in
                ("SUPERVISOR", "ProcessSupervisor"))
        start_prevented = not process_started and supervisor_not_started
        launch_state = ("STARTED" if process_started else
                        "NOT_STARTED" if start_prevented else "UNKNOWN")
        monitor_uncertain = bool(
            process_started and str(outcome.get("reason") or "").upper()
            in ("MONITOR_EXCEPTION", "UNKNOWN", "LAUNCH_RECORD_WRITE_FAILED",
                "OUTCOME_RECORD_WRITE_FAILED", "TIMED_OUT", "CANCELLED",
                "PROVIDER_LIMIT", "PROVIDER_STREAM_ERROR"))
        exit_code = outcome.get("exit_code")
        session_id = result.get("session_id") or parsed.get("session_id") or detail.get("session_id")
        evidence_paths = result.get("evidence_paths") or []
        stdout_path = evidence_paths[0] if len(evidence_paths) > 0 else detail.get("stdout_path")
        stderr_path = evidence_paths[1] if len(evidence_paths) > 1 else detail.get("stderr_path")

        if process_started:
            source = ("SUPERVISOR_POPEN" if fact.get("process_started") is True else
                      "MOCK_ADAPTER" if getattr(self.adapter, "is_mock_adapter", False) else
                      "ADAPTER_REPORTED_PID")
            confirm_launch(store, self.spec.plan_id, step_id, run_id=run_id, pid=pid,
                           source=source, proof=trusted_launch)
        elif start_prevented:
            release_launch(store, self.spec.plan_id, step_id,
                           fact.get("reason") or "process_not_started", run_id=run_id,
                           start_prevented=True)

        evidence = {
            "adapter_result": adapter_envelope,
            "stdout_path": stdout_path,
            "stderr_path": stderr_path,
            "stdout_sha256": sha256_file(stdout_path) if stdout_path and os.path.isfile(stdout_path) else None,
            "stderr_sha256": sha256_file(stderr_path) if stderr_path and os.path.isfile(stderr_path) else None,
            "cli_result_path": (detail.get("evidence_paths") or [None, None, None])[2]
                               if len(detail.get("evidence_paths") or []) > 2 else None,
            "launch": trusted_launch,
        }

        verdict = "BLOCKED"
        artifact_status = "NOT_VALIDATED"
        schema_ok = False
        schema_errors = []
        checks = []
        review_status = "NOT_APPLICABLE"
        artifact = None
        artifact_sha = None
        envelope_defaults = []
        error_code, error_summary = None, None

        if start_prevented:
            verdict = "BLOCKED"
            error_code = "PROCESS_NOT_STARTED"
            error_summary = "adapter declined: %s / %s" % (
                fact.get("reason") or result.get("error_code"), result.get("error_summary"))
        elif not process_started:
            verdict = "UNCERTAIN"
            artifact_status = "PROCESS_START_UNKNOWN"
            error_code = "PROCESS_START_UNKNOWN"
            error_summary = "start could not be established; reservation retained for reconciliation"
            if self.production_launch_facts and self._last_launch_fact_error:
                error_summary += " (launch fact: %s)" % self._last_launch_fact_error
        elif monitor_uncertain or adapter_error is not None:
            # The process DID start; a monitor/adapter failure after Popen is
            # UNCERTAIN.  The reservation stays consumed and there is no replay.
            reason = str(outcome.get("reason") or "").upper()
            verdict = "UNCERTAIN"
            artifact_status = "PROCESS_STARTED_RESULT_UNKNOWN"
            error_code = ("CLI_LAUNCH_RECORD_WRITE_FAILED"
                          if reason == "LAUNCH_RECORD_WRITE_FAILED" else
                          "CLI_OUTCOME_RECORD_WRITE_FAILED" if reason == "OUTCOME_RECORD_WRITE_FAILED"
                          else "CLI_PROVIDER_LIMIT" if reason == "PROVIDER_LIMIT"
                          else "CLI_PROVIDER_STREAM_ERROR" if reason == "PROVIDER_STREAM_ERROR"
                          else "CLI_MONITOR_EXCEPTION" if monitor_uncertain else
                          "ADAPTER_EXCEPTION_AFTER_START")
            error_summary = (
                "process started but its outcome could not be determined; "
                "budget remains consumed and no automatic replay is allowed")
        elif parsed.get("verdict") in ("PARSE_FAILED", "EXIT_NONZERO", "CLI_REPORTED_ERROR"):
            verdict = "UNCERTAIN"
            error_code = "CLI_EXECUTION_INCONCLUSIVE_%s" % parsed.get("verdict")
            error_summary = "real process ran but model text is not trustworthy; no retry"
        else:
            content = parsed.get("result_content")
            try:
                artifact, envelope_defaults = validate_generic_artifact(
                    extract_artifact(content), task_id, run_id)
            except ArtifactProtocolError as exc:
                verdict = "CLI_ARTIFACT_FAIL"
                artifact_status = "PROTOCOL_REJECTED"
                error_code = exc.code
                error_summary = str(exc)
            if artifact is not None:
                artifact_sha = payload_sha256(artifact)
                if str(artifact["status"]) != "OK":
                    verdict = "CLI_ARTIFACT_FAIL"
                    artifact_status = "MODEL_REPORTED_%s" % artifact["status"]
                    error_code = "ARTIFACT_STATUS_NOT_OK"
                    error_summary = "model declared status=%s" % artifact["status"]
                elif not session_id:
                    verdict = "UNCERTAIN"
                    artifact_status = "SESSION_ID_MISSING"
                    error_code = "SESSION_ID_MISSING"
                    error_summary = "no real session id captured; cannot tie the run"
                else:
                    try:
                        validate_output_schema(step["task_type"], step["output_schema"],
                                               artifact["result"])
                        schema_ok = True
                    except Exception as exc:
                        schema_errors = str(exc).split("; ")
                        verdict = "CLI_ARTIFACT_FAIL"
                        artifact_status = "OUTPUT_SCHEMA_INVALID"
                        error_code = "OUTPUT_SCHEMA_INVALID"
                        error_summary = str(exc)
                    if schema_ok:
                        context = self._check_context(store, step)
                        checks = run_acceptance_checks(
                            step["task_type"], step["acceptance_checks"],
                            artifact["result"], context)
                        artifact_status, verdict, review_required, reason = classify(
                            step["task_type"], True, checks)
                        if verdict == VERDICT_CLI_ARTIFACT_PASS:
                            review_status = "REVIEW_REQUIRED" if review_required else "NOT_APPLICABLE"
                        else:
                            error_code = ("ARTIFACT_CHECKS_FAILED"
                                          if artifact_status == "ARTIFACT_CHECKS_FAILED"
                                          else "ARTIFACT_NOT_VALIDATED")
                            error_summary = reason

        run_dir = os.path.join(self.runs_dir, step_id, run_id)
        os.makedirs(run_dir, exist_ok=True)
        if artifact is not None:
            artifact_path = write_json(os.path.join(run_dir, "artifact_result.json"), artifact)
            artifact_sha = sha256_file(artifact_path)
        else:
            artifact_path = None

        verification = {
            "schema": STEP_EVIDENCE_SCHEMA,
            "plan_id": self.spec.plan_id,
            "plan_version": self.spec.version,
            "plan_sha256": self.spec.fingerprint,
            "step_id": step_id,
            "task_id": task_id,
            "run_id": run_id,
            "execution_mode": EXECUTION_MODE_CLI_ARTIFACT,
            "route_level": step["route_level"],
            "model_profile": step.get("model_profile"),
            "model_id": gate.get("model_id"),
            "effort": gate.get("effort"),
            "permission_mode": gate.get("permission_mode"),
            "process_started": process_started,
            "launch_state": launch_state,
            "process_start_evidence": trusted_launch,
            "launch_fact_error_code": (self._last_launch_fact_error
                                       if self.production_launch_facts else None),
            "monitor_uncertain": monitor_uncertain,
            "adapter_error": (str(adapter_error) if adapter_error is not None else None),
            "adapter_id": getattr(self.adapter, "adapter_id", "unknown"),
            "adapter_class": type(self.adapter).__name__,
            "adapter_is_mock": bool(getattr(self.adapter, "is_mock_adapter", False)),
            "launch_count": launch_count if process_started else 0,
            "session_id": session_id,
            "exit_code": exit_code,
            "cli_verdict": parsed.get("verdict"),
            "artifact_status": artifact_status,
            "artifact_sha256": artifact_sha,
            "artifact_payload_sha256": payload_sha256(artifact) if artifact is not None else None,
            "envelope_metadata_defaulted": envelope_defaults,
            "schema_ok": schema_ok,
            "schema_errors": schema_errors[:8],
            "checks": checks,
            "review_status": review_status,
            "error_code": error_code,
            "error_summary": error_summary,
            "prompt_sha256": sha256_file_digest(actual_prompt),
            "prompt_chars": len(actual_prompt),
            "input_hashes": [{"path": b["path"], "sha256": b["sha256"]} for b in blocks],
            "budget": {
                "reservation": budget_reservation,
                "plan_total": int(self.spec.budget["total_launches"]),
                "step_cap": int(step["budget"]["max_launches"]),
            },
            "isolation": {
                "model_work_dir": work_dir_rel(work_dir_of(task), self.root),
                "acceptance_rules_in_work_dir": False,
                "expected_answer_in_work_dir": False,
                "filesystem_sandbox": "ABSENT",
                "tool_restriction": gate.get("tool_restriction",
                                             "TOOL_RESTRICTION_NOT_ENFORCED"),
                "permission_boundary": gate.get("permission_boundary"),
                "note": "the official CLI is not filesystem-sandboxed and does not "
                        "enforce a per-tool allowlist; the executor never places "
                        "plan/validation files in the model work dir but cannot "
                        "prove the model did not read other host files or use tools",
            },
            "business_status": "NOT_APPLICABLE_NO_MCP",
            "mcp_submission": None,
            "note": "execution-step evidence only; no Gateway claim/submission exists",
        }
        verification["evidence"] = evidence
        if stdout_path and os.path.isfile(stdout_path):
            try:
                copy_path = os.path.join(run_dir, "stdout.jsonl")
                shutil.copyfile(stdout_path, copy_path)
                verification["evidence"]["copied_stdout_sha256"] = sha256_file(copy_path)
            except OSError:
                pass
        if stderr_path and os.path.isfile(stderr_path):
            try:
                shutil.copyfile(stderr_path, os.path.join(run_dir, "stderr.log"))
            except OSError:
                pass
        verification_path = write_json(os.path.join(run_dir, "verification.json"), verification)

        fields = {
            "session_id": session_id,
            "launch_count": launch_count if process_started else 0,
            "exit_code": exit_code,
            "input_chars": len(actual_prompt),
            "output_chars": len(json.dumps((artifact or {}).get("result") or {},
                                           ensure_ascii=False)),
            "result_sha256": artifact_sha,
            "evidence_path": _rel(verification_path, self.root),
            "usage_status": "UNKNOWN",
            "retry_visibility": "NOT_APPLICABLE",
            "dispatch_status": verdict,
            "error_code": error_code,
            "error_summary": error_summary,
            "execution_mode": EXECUTION_MODE_CLI_ARTIFACT,
        }
        outcome_evidence = {
            "run_id": run_id, "plan_id": self.spec.plan_id,
            "plan_sha256": self.spec.fingerprint, "step_id": step_id,
            "verdict": verdict, "artifact_status": artifact_status,
            "artifact_sha256": artifact_sha, "session_id": session_id,
            "process_exit_code": exit_code,
            "checks": checks,
            "business_status": "NOT_APPLICABLE_NO_MCP",
        }
        if verdict == VERDICT_CLI_ARTIFACT_PASS:
            status = ("COMPLETED_REVIEW_REQUIRED" if review_status == "REVIEW_REQUIRED"
                      else "COMPLETED")
        elif verdict == VERDICT_UNCERTAIN:
            status = "UNCERTAIN"
        else:
            status = "BLOCKED" if verdict == "BLOCKED" else "FAILED"

        set_step_status(
            store, self.spec.plan_id, step_id, status,
            run_id=run_id,
            artifact_path=_rel(artifact_path or verification_path, self.root),
            artifact_sha256=artifact_sha,
            verdict=verdict,
            checks_json=checks or None,
            review_status=review_status,
            error_code=error_code,
            error_summary=error_summary,
        )
        # The fenced plan store commits before the separate execution ledger can
        # publish an outcome. A stale attempt cannot publish a successful run.
        if verdict == VERDICT_CLI_ARTIFACT_PASS:
            transition_by_run(ledger, run_id, "RUNNING", {}, "plan artifact validated",
                              expected_from="STARTED", evidence=outcome_evidence)
            transition_by_run(ledger, run_id, "COMPLETED", fields,
                              "plan CLI step validated against schema and objective checks",
                              expected_from="RUNNING", evidence=outcome_evidence)
        elif verdict == VERDICT_UNCERTAIN:
            transition_by_run(ledger, run_id, "UNCERTAIN", fields,
                              "plan launch or result is inconclusive; no replay",
                              expected_from="STARTED", evidence=outcome_evidence)
        else:
            transition_by_run(ledger, run_id, "ABANDONED", fields,
                              "plan CLI step did not validate: %s" % verdict,
                              expected_from="STARTED", evidence=outcome_evidence)
        record_event(store, self.spec.plan_id, step_id, "STEP_COMPLETED", {
            "status": status, "verdict": verdict, "artifact_status": artifact_status,
            "session_id": session_id, "run_id": run_id,
        })
        return status

    def _check_context(self, store, step):
        context = {}
        for dep_id in step["dependencies"]:
            row = get_step(store, self.spec.plan_id, dep_id)
            if not row or not row["artifact_path"]:
                continue
            path = os.path.join(self.root, *row["artifact_path"].split("/"))
            if not os.path.isfile(path):
                continue
            payload = _read_json(path)
            if payload.get("artifact_kind") == "requirement_digest":
                context["requirement_ids"] = payload.get("requirement_ids") or []
                context["ambiguity_ids"] = [a["requirement_id"]
                                            for a in payload.get("ambiguities") or []]
        return context

    def _stage_inputs(self, step, work_dir):
        # The work dir itself must be a real directory path, not a symlink or
        # junction that resolves elsewhere.  Re-check after creation as well.
        if os.path.islink(work_dir) or os.path.realpath(work_dir) != os.path.abspath(work_dir):
            raise HandlerFailure("WORKDIR_SYMLINK",
                                 "work dir %r resolves through a link" % work_dir)
        os.makedirs(work_dir, exist_ok=True)
        if os.path.islink(work_dir) or os.path.realpath(work_dir) != os.path.abspath(work_dir):
            raise HandlerFailure("WORKDIR_SYMLINK",
                                 "work dir %r became a link during staging" % work_dir)
        blocks = []
        for item in step["input_files"]:
            data = self._read_verified_input(step, item)
            digest = hashlib.sha256(data).hexdigest()
            if digest != item["sha256"]:
                raise HandlerFailure("INPUT_COPY_MISMATCH",
                                     "staged input %r hash changed" % item["path"])
            self._write_staged_input(work_dir, item["path"], data)
            blocks.append({"path": item["path"], "sha256": digest,
                           "text": data.decode("utf-8")})
        return blocks

    def _read_verified_input(self, step, item):
        """Read one declared input from an already-open regular file.

        The path is re-resolved and every component is checked for symlinks.
        The opened descriptor is compared with the path's inode afterwards, so
        swapping the path between resolution and read is detected (TOCTOU).
        """
        rel = item["path"]
        base = os.path.realpath(self.spec.base_dir)
        raw = os.path.join(base, *rel.split("/"))
        current = base
        for part in rel.split("/"):
            current = os.path.join(current, part)
            if os.path.islink(current):
                raise HandlerFailure("INPUT_PATH_SYMLINK",
                                     "input %r traverses a symlink component" % rel)
        real = os.path.realpath(raw)
        try:
            if os.path.commonpath([base, real]) != base:
                raise HandlerFailure("INPUT_PATH_ESCAPE",
                                     "input %r resolves outside plan dir" % rel)
        except ValueError:
            raise HandlerFailure("INPUT_PATH_ESCAPE",
                                 "input %r has no common base with plan dir" % rel)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        fd = os.open(real, flags)
        try:
            st_fd = os.fstat(fd)
            if not stat.S_ISREG(st_fd.st_mode):
                raise HandlerFailure("INPUT_PATH_NOT_REGULAR",
                                     "input %r is not a regular file" % rel)
            st_path = os.stat(real)
            if (st_fd.st_dev, st_fd.st_ino) != (st_path.st_dev, st_path.st_ino):
                raise HandlerFailure("INPUT_PATH_TOCTOU",
                                     "input %r changed between resolve and open" % rel)
            if os.path.realpath(raw) != real:
                raise HandlerFailure("INPUT_PATH_TOCTOU",
                                     "input %r was re-pointed during open" % rel)
            chunks = []
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)

    def _write_staged_input(self, work_dir, rel, data):
        """Write staged bytes without following a pre-existing symlink target."""
        work_real = os.path.realpath(work_dir)
        target = os.path.join(work_real, *rel.split("/"))
        parts = rel.split("/")
        current = work_real
        for part in parts[:-1]:
            current = os.path.join(current, part)
            if os.path.islink(current):
                raise HandlerFailure("WORKDIR_SYMLINK",
                                     "staging path %r traverses a symlink" % rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        parent_real = os.path.realpath(os.path.dirname(target))
        try:
            if os.path.commonpath([work_real, parent_real]) != work_real:
                raise HandlerFailure("WORKDIR_ESCAPE",
                                     "staging parent %r escapes the work dir" % rel)
        except ValueError:
            raise HandlerFailure("WORKDIR_ESCAPE",
                                 "staging parent %r has no common work dir" % rel)
        if os.path.islink(target):
            raise HandlerFailure("WORKDIR_SYMLINK",
                                 "staging target %r is a symlink" % rel)
        fd, tmp = tempfile.mkstemp(prefix=".stage-", dir=parent_real)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            if os.path.islink(target):
                raise HandlerFailure("WORKDIR_SYMLINK",
                                     "staging target %r became a symlink" % rel)
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        staged_real = os.path.realpath(target)
        if os.path.commonpath([work_real, staged_real]) != work_real:
            raise HandlerFailure("WORKDIR_ESCAPE",
                                 "staged file %r escaped the work dir" % rel)

    # ------------------------------------------------------------- retry/accept
    def revalidate_run(self, step_id, run_id, by, reason):
        raise PlanError("INDEPENDENT_REINSPECTION_UNAVAILABLE: saved run cannot establish a fresh independent review")
        """Fresh verification: a NEW run_id, NEW artifact hash and NEW evidence.

        The prior run is read as an immutable reference only; it is never
        renamed into a "revalidation succeeded" record.  A remediation plan
        carrying ``requires_run_and_fresh_review`` can only be satisfied by
        this fresh-verification path (the flag is consumed here, not dead).

        No real model CLI is started: the fresh verification is a local
        deterministic process executed in this call and is labelled MOCK_PASS.
        """
        if not by or not reason:
            raise PlanError("revalidation requires --by and --reason")
        init_plan_db(self.plan_state_db)
        store = plan_connect(self.plan_state_db)
        try:
            create_or_get_plan(store, self.spec)
            step = get_step(store, self.spec.plan_id, step_id)
            if step is None:
                raise PlanError("unknown step %r" % step_id)
            spec_step = self.spec.step_by_id(step_id)
            if step["run_id"] != run_id:
                raise PlanError("revalidation requires the exact run bound to this step")
            if step["status"] not in ("FAILED", "BLOCKED",
                                      "COMPLETED", "COMPLETED_REVIEW_REQUIRED"):
                raise PlanError(
                    "revalidation is only allowed for a failed/blocked/completed step, current=%s"
                    % step["status"]
                )
            if int(step["launches_used"]) < 1:
                raise PlanError("step has no real launch to revalidate")
            run_dir = os.path.join(self.work_root, step_id, ".dispatcher-runs", run_id)
            cli_path = os.path.join(run_dir, "cli_result.json")
            run_path = os.path.join(run_dir, "run.json")
            for path in (cli_path, run_path):
                if not os.path.isfile(path):
                    raise PlanError("missing saved evidence: %s" % path)
            parsed = _read_json(cli_path)
            run_record = _read_json(run_path)
            if run_record.get("pid") is None:
                raise PlanError("saved run has no pid; it never started")
            outcome = run_record.get("outcome") or {}
            exit_code = outcome.get("exit_code")
            if exit_code != 0:
                raise PlanError("saved run exit_code=%r; not eligible" % exit_code)
            session_id = parsed.get("session_id") or run_record.get("session_id")
            if not session_id:
                raise PlanError("saved run has no real session id")
            content = parsed.get("result_content")
            try:
                artifact, envelope_defaults = validate_generic_artifact(
                    extract_artifact(content), spec_step["task_id"], run_id)
            except ArtifactProtocolError as exc:
                raise PlanError("revalidation failed: %s" % exc)
            if str(artifact["status"]) != "OK":
                raise PlanError("model status=%s; not eligible" % artifact["status"])
            validate_output_schema(spec_step["task_type"], spec_step["output_schema"],
                                   artifact["result"])
            checks = run_acceptance_checks(
                spec_step["task_type"], spec_step["acceptance_checks"], artifact["result"],
                self._check_context(store, spec_step))
            artifact_status, verdict, review_required, detail_reason = classify(
                spec_step["task_type"], True, checks)
            if verdict != VERDICT_CLI_ARTIFACT_PASS:
                raise PlanError("revalidation did not pass objective checks: %s"
                                % detail_reason)

            # ---- fresh verification: never reuses the old run identity -------
            fresh_run_id = "REVAL-" + uuid.uuid4().hex
            revalidation_dir = os.path.join(self.runs_dir, step_id, fresh_run_id)
            os.makedirs(revalidation_dir, exist_ok=True)

            fresh_evidence = {
                "schema": "ah-fresh-verification-evidence/1",
                "kind": "FRESH_RUN",
                "fresh_run_id": fresh_run_id,
                "source_run_id": run_id,
                "plan_id": self.spec.plan_id,
                "plan_sha256": self.spec.fingerprint,
                "step_id": step_id,
                "attempt_id": step["attempt_id"],
                "verification_kind": "FRESH_RUN",
                "checks": checks,
                "verdict": verdict,
                "verified_at": _now(),
                "process_kind": "LOCAL_DETERMINISTIC_FRESH_VERIFICATION",
                "process_started": False,
                "evidence_level": "MOCK_PASS",
                "note": "new independent verification record; old run evidence left unchanged",
            }
            evidence_path = write_json(
                os.path.join(revalidation_dir, "fresh_evidence.json"), fresh_evidence)
            evidence_sha = sha256_file(evidence_path)

            fresh_artifact = {
                "schema": "ah-fresh-verification-artifact/1",
                "plan_id": self.spec.plan_id,
                "step_id": step_id,
                "task_id": spec_step["task_id"],
                "source_run_id": run_id,
                "fresh_run_id": fresh_run_id,
                "verification_kind": "FRESH_RUN",
                "artifact_status": artifact_status,
                "verdict": verdict,
                "checks": checks,
                "evidence_sha256": evidence_sha,
                "generated_at": _now(),
                "evidence_level": "MOCK_PASS",
            }
            artifact_path = write_json(
                os.path.join(revalidation_dir, "artifact_result.json"), fresh_artifact)
            artifact_sha = sha256_file(artifact_path)

            revalidation = {
                "schema": "ah-plan-fresh-revalidation/1",
                "plan_id": self.spec.plan_id,
                "plan_version": self.spec.version,
                "plan_sha256": self.spec.fingerprint,
                "step_id": step_id,
                "task_id": spec_step["task_id"],
                "run_id": fresh_run_id,
                "old_run_id": run_id,
                "process_kind": "LOCAL_DETERMINISTIC_FRESH_VERIFICATION",
                "process_started": False,
                "launch_count": 0,
                "exit_code": exit_code,
                "session_id": session_id,
                "previous_status": step["status"],
                "previous_error_code": step["error_code"],
                "by": by,
                "reason": reason,
                "envelope_metadata_defaulted": envelope_defaults,
                "artifact_status": artifact_status,
                "verdict": verdict,
                "review_status": "REVIEW_REQUIRED" if review_required else "NOT_APPLICABLE",
                "checks": checks,
                "requires_run_and_fresh_review": True,
                "verification": {
                    "kind": "FRESH_RUN",
                    "run_id": fresh_run_id,
                    "artifact_sha256": artifact_sha,
                    "evidence_sha256": evidence_sha,
                },
                "evidence_level": "MOCK_PASS",
            }
            revalidation_path = write_json(
                os.path.join(revalidation_dir, "revalidation.json"), revalidation)
            new_status = ("COMPLETED_REVIEW_REQUIRED" if review_required else "COMPLETED")
            record_manual_result(
                store, self.spec.plan_id, step_id, expected_step=step,
                expected_plan_sha256=self.spec.fingerprint, status=new_status,
                event="REVALIDATED_EXISTING_EVIDENCE", by=by, reason=reason,
                detail={
                    "run_id": fresh_run_id,
                    "old_run_id": run_id,
                    "verification_kind": "FRESH_RUN",
                    "requires_run_and_fresh_review": True,
                    "fresh_evidence_path": _rel(evidence_path, self.root),
                    "evidence_sha256": evidence_sha,
                    "revalidation_path": _rel(revalidation_path, self.root),
                    "previous_status": step["status"],
                    "previous_error_code": step["error_code"],
                    "envelope_metadata_defaulted": envelope_defaults,
                    "artifact_sha256": artifact_sha,
                    "evidence_level": "MOCK_PASS",
                },
                run_id=fresh_run_id, artifact_path=_rel(artifact_path, self.root),
                artifact_sha256=artifact_sha, verdict=verdict, checks_json=checks,
                review_status="REVIEW_REQUIRED" if review_required else "NOT_APPLICABLE",
                error_code=None, error_summary=None)
            return {
                "status": new_status, "step_id": step_id,
                "run_id": fresh_run_id, "old_run_id": run_id,
                "artifact_sha256": artifact_sha,
                "verification": revalidation["verification"],
                "requires_run_and_fresh_review": True,
                "review_status": revalidation["review_status"],
                "checks": checks,
                "evidence_level": "MOCK_PASS",
                "budget": budget_report(store, self.spec.plan_id),
                "note": "fresh verification produced a new run_id and new artifact hash; "
                        "the old run record was not renamed or reused",
            }
        finally:
            store.close()

    def retry_step(self, step_id, by, reason):
        if not by or not reason:
            raise PlanError("manual retry requires --by and --reason")
        if self.spec.raw.get("remediation"):
            raise PlanError("Remediation attempt limit is one; retry is forbidden")
        init_plan_db(self.plan_state_db)
        store = plan_connect(self.plan_state_db)
        try:
            try:
                create_or_get_plan(store, self.spec)
            except PlanStateError:
                # Explicit manual retry may apply one audited revision that keeps
                # the same plan_id and total budget, so spent launches persist.
                revise_plan(store, self.spec, by, reason)
            row = get_step(store, self.spec.plan_id, step_id)
            if row is None:
                raise PlanError("unknown step %r" % step_id)
            if row.get("review_status") == "REJECTED" or row.get("error_code") == "CONTENT_REJECTED":
                raise PlanError("Content rejection requires a separate bounded remediation plan")
            if row["status"] not in ("FAILED", "BLOCKED"):
                raise PlanError(
                    "manual retry is only allowed for a FAILED or explicitly BLOCKED step, "
                    "current=%s (UNCERTAIN must be reconciled by a human, never replayed)"
                    % row["status"]
                )
            budget = budget_report(store, self.spec.plan_id)
            if int(row["launches_cap"]) > 0 and budget["remaining"] < 1:
                raise PlanError("no launch budget remains; retry would exceed the plan cap")
            reset_step_for_retry(store, self.spec.plan_id, step_id, by, reason)
            return {"status": "PENDING", "step_id": step_id, "by": by, "reason": reason,
                    "budget": budget}
        finally:
            store.close()

    def recover_orphaned_step(self, step_id, by, reason):
        """Explicit human recovery of a RUNNING step left by a dead scheduler.

        This never relaunches the step: it becomes UNCERTAIN and its pre-crash
        reservation stays reserved until a human reconciles the spend.
        """
        if not by or not reason:
            raise PlanError("orphaned-step recovery requires --by and --reason")
        init_plan_db(self.plan_state_db)
        store = plan_connect(self.plan_state_db)
        try:
            create_or_get_plan(store, self.spec)
            plan = get_plan(store, self.spec.plan_id)
            owner = plan["owner_token"] if plan else None
            expiry = float(plan["lease_expires_at"] or 0.0) if plan else 0.0
            if owner and expiry > time.time():
                raise PlanError(
                    "plan %s is owned by a live scheduler (%s); wait for it to "
                    "finish or expire before recovering a step"
                    % (self.spec.plan_id, owner)
                )
            row = get_step(store, self.spec.plan_id, step_id)
            if row is None:
                raise PlanError("unknown step %r" % step_id)
            if row["status"] != "RUNNING":
                raise PlanError("step %s is %s; only an orphaned RUNNING step can "
                                "be recovered" % (step_id, row["status"]))
            recovered = recover_stale_step(store, self.spec.plan_id, step_id, by, reason)
            return {
                "status": recovered["status"], "step_id": step_id, "by": by,
                "reason": reason,
                "start_token": recovered["start_token"],
                "launches_reserved": int(recovered["launches_reserved"]),
                "launches_used": int(recovered["launches_used"]),
                "budget": budget_report(store, self.spec.plan_id),
                "note": "orphaned RUNNING marked UNCERTAIN; no replay and the "
                        "pre-crash reservation is kept for human reconciliation",
            }
        finally:
            store.close()

    def clear_quarantine(self, *, by, reason):
        """Explicit human reconciliation that lifts a recovery quarantine.

        Never-started steps (BLOCKED with PLAN_QUARANTINED_UNSTARTED) are
        restored to PENDING; UNCERTAIN steps are left for budget settlement and
        are never replayed.  Only after this succeeds may a scheduler run the
        plan again under a fresh lease epoch.
        """
        from _orphan_recovery import clear_quarantine as _clear

        if not by or not reason:
            raise PlanError("clearing a quarantine requires --by and --reason")
        init_plan_db(self.plan_state_db)
        store = plan_connect(self.plan_state_db)
        try:
            restored = _clear(store, self.spec.plan_id, by=by, reason=reason)
            return {
                "status": "QUARANTINE_CLEARED",
                "plan_id": self.spec.plan_id,
                "restored_steps": restored,
                "by": by,
                "reason": reason,
                "budget": budget_report(store, self.spec.plan_id),
                "note": "never-started steps restored to PENDING; UNCERTAIN "
                        "steps require separate budget reconciliation and are "
                        "never replayed",
            }
        finally:
            store.close()

    def reconcile_budget(self, step_id, *, attempt_id, run_id, started, by, reason,
                         evidence, pid=None):
        """Settle budget after human evidence review without relaunching."""
        init_plan_db(self.plan_state_db)
        store = plan_connect(self.plan_state_db)
        try:
            create_or_get_plan(store, self.spec)
            budget = reconcile_launch_budget(
                store, self.spec.plan_id, step_id, attempt_id=attempt_id,
                run_id=run_id, started=started, by=by, reason=reason,
                evidence=evidence, pid=pid)
            row = get_step(store, self.spec.plan_id, step_id)
            return {
                "status": row["status"], "step_id": step_id, "run_id": run_id,
                "attempt_id": attempt_id, "budget": budget,
                "disposition": "CONFIRMED" if started else "RELEASED",
                "source": "OPERATOR_ATTESTATION",
            }
        finally:
            store.close()

    def _load_and_bind_review_evidence(self, path, *, step_id, by, plan_sha256,
                                       artifact_sha256, conclusion=None):
        """Load a *signed* credential and bind it to this exact artifact.

        The identity in the credential is not trusted because it is a string;
        it is trusted only after ``AcceptanceAuthority`` verifies the HMAC.
        Unsigned legacy evidence is rejected here (no string-match fallback).
        """
        if not path or not os.path.isfile(path):
            raise PlanError("signed review credential file is required and must exist")
        if not conclusion:
            raise PlanError("review credential must carry an explicit signed conclusion")
        try:
            credential = _read_json(path)
        except ValueError as exc:
            raise PlanError("review credential is not valid JSON: %s" % exc) from exc
        if not isinstance(credential, dict):
            raise PlanError("review credential must be one JSON object")
        if credential.get("schema") != CREDENTIAL_SCHEMA:
            raise PlanError(
                "review credential schema must be %r (self-declared review evidence "
                "is no longer an ACCEPT basis)" % CREDENTIAL_SCHEMA
            )
        for key, wanted in (("plan_id", self.spec.plan_id),
                            ("plan_sha256", plan_sha256),
                            ("step_id", step_id),
                            ("artifact_sha256", artifact_sha256)):
            actual = credential.get(key)
            if key in ("plan_sha256", "artifact_sha256"):
                actual = str(actual or "").lower()
                wanted = str(wanted or "").lower()
            if actual != wanted:
                raise PlanError(
                    "review credential %s mismatch: credential=%r expected=%r"
                    % (key, actual, wanted))
        if credential.get("conclusion") != conclusion:
            raise PlanError("review credential conclusion must be %s" % conclusion)
        reviewer = {
            "id": credential.get("reviewer_id"),
            "display_name": credential.get("reviewer_id"),
            "kind": "SIGNED_REVIEWER",
            "relationship": "HMAC_VERIFIED",
        }
        return credential, reviewer

    def verify_step_artifact(self, row):
        """Rehash persisted bytes, with a narrow pre-v0.3.2 CLI digest fallback.

        Old CLI records used canonical JSON hashes. New records use file hashes.
        Legacy fallback verifies semantic identity, and reports that distinction;
        it is never available for local artifacts or arbitrary file types.
        """
        rel = row.get("artifact_path")
        if not isinstance(rel, str) or not row.get("artifact_sha256"):
            raise PlanError("step has no bound artifact")
        path = os.path.abspath(os.path.join(self.root, rel))
        root = os.path.realpath(self.root)
        real = os.path.realpath(path)
        if os.path.commonpath([root, real]) != root or os.path.islink(path) or not os.path.isfile(path):
            raise PlanError("artifact path escaped or is unavailable")
        actual = sha256_file(path)
        if actual == row["artifact_sha256"]:
            return {"file_sha256": actual, "binding_sha256": actual, "hash_kind": "FILE_SHA256"}
        declared = next((s for s in self.spec.steps if s["step_id"] == row["step_id"]), {})
        expected_path = os.path.realpath(os.path.join(self.runs_dir, row["step_id"],
                                                     str(row.get("run_id")), "artifact_result.json"))
        if (declared.get("execution_mode") == EXECUTION_MODE_CLI_ARTIFACT
                and row.get("execution_mode") == EXECUTION_MODE_CLI_ARTIFACT
                and real == expected_path):
            artifact = _read_json(path)
            expected_task = "%s.%s" % (self.spec.plan_id, row["step_id"])
            if (artifact.get("schema_version") == "ah-cli-artifact/1"
                    and artifact.get("task_id") == expected_task
                    and artifact.get("run_id") == row.get("run_id")
                    and payload_sha256(artifact) == row["artifact_sha256"]):
                return {"file_sha256": actual, "binding_sha256": row["artifact_sha256"],
                        "payload_sha256": row["artifact_sha256"],
                        "hash_kind": "LEGACY_CANONICAL_JSON_SHA256"}
        raise PlanError("artifact bytes or bound content changed before review")

    def _sync_review_observation(self, row, by, reason):
        if getattr(self.adapter, "requires_dispatch_authority", False):
            from leader import Leader
            task_id = "%s.%s:%s" % (self.spec.plan_id, row["step_id"], row["attempt_id"])
            return Leader(self.root, {}, database=self.leader_db).sync_plan_review(
                task_id, actor=by, reason=reason)
        return None

    def human_review_step(self, step_id, by, reason, decision, review_evidence):
        """Record an explicit local operator decision; identity is not verified."""
        if self.spec.raw.get("remediation"):
            raise PlanError("manual remediation acceptance requires a bound revalidation chain")
        init_plan_db(self.plan_state_db)
        store = plan_connect(self.plan_state_db)
        try:
            row = get_step(store, self.spec.plan_id, step_id)
            if row is None:
                raise PlanError("unknown step")
            if not review_evidence or not os.path.isfile(review_evidence):
                raise PlanError("explicit bound review evidence JSON is required")
            evidence = _read_json(review_evidence)
            self.verify_step_artifact(row)
            result = human_review_result(store, self.spec.plan_id, step_id,
                expected_step=row, expected_plan_sha256=self.spec.fingerprint,
                artifact_root=self.root, decision=decision, by=by, reason=reason,
                source="LOCAL_CLI", confirmation_id="human-" + uuid.uuid4().hex,
                evidence=evidence)
            return {"status": result["status"], "step_id": step_id,
                    "attempt_id": result["attempt_id"], "artifact_sha256": result["artifact_sha256"],
                    "operator": by, "confirmation_source": "LOCAL_CLI",
                    "identity": "IDENTITY_NOT_VERIFIED", "independent_agent_accepted": False}
        finally:
            store.close()

    def accept_step(self, step_id, by, note, review_evidence=None, credential=None,
                   *, review_envelope=None, reviewer_config=None, acceptance_now=None,
                   sealed_config=None, attestation_bytes=None, attestation_verifier=None,
                   test_only_config=None, crash_hook=None,
                   reviewer_evidence_bytes=None, reviewer_evidence_pin=None,
                   reviewer_evidence_audience=None,
                   require_reviewer_evidence=None):
        """Accept ONLY through a signed independent-reviewer-service envelope.

        A6.1-R1 guard: a production ACCEPT requires a production-eligible
        SealedConfig.  ``sealed_config=None`` is retained only for explicit
        TEST_ONLY legacy tests; it is rejected before the gate for every
        non-TEST_ONLY purpose.

        The old Leader-signed HMAC credential is retired for production: it is
        never evidence of an independent reviewer identity.  When no reviewer
        service is configured the operation is BLOCKED with an explicit reason
        code and identity evidence level NOT_VERIFIED; tests may pass a
        TEST_ONLY gate explicitly, which is recorded as ED25519_TEST_ONLY.
        """
        if credential is not None:
            raise PlanError("ACCEPTANCE_BLOCKED [LEGACY_HMAC_RETIRED]: the Leader-signed "
                            "HMAC credential is no longer a trusted acceptance basis")
        if review_envelope is None:
            raise PlanError("ACCEPTANCE_BLOCKED [AUTHORITY_EVIDENCE_UNAVAILABLE]: an "
                            "independent reviewer service envelope is required; "
                            "identity_evidence_level=NOT_VERIFIED")
        if not isinstance(note, str) or not note.strip():
            raise PlanError("acceptance note is required")
        purpose = _review_envelope_purpose(review_envelope)
        if self.production_accept_mode and purpose == "TEST_ONLY":
            raise PlanError("ACCEPTANCE_BLOCKED [TEST_ONLY_REJECTED]: "
                            "production runner cannot project TEST_ONLY envelopes")
        if reviewer_config is None:
            if purpose == "TEST_ONLY" and (test_only_config is None
                                           and self.test_only_config is None):
                raise PlanError("ACCEPTANCE_BLOCKED [AUTHORITY_EVIDENCE_UNAVAILABLE]: an "
                                "independent reviewer service envelope is required; "
                                "identity_evidence_level=NOT_VERIFIED")
            reviewer_config = {}
        init_plan_db(self.plan_state_db)
        store = plan_connect(self.plan_state_db)
        try:
            plan = get_plan(store, self.spec.plan_id)
            row = get_step(store, self.spec.plan_id, step_id)
            if plan is None or plan["plan_sha256"] != self.spec.fingerprint:
                raise PlanError("plan has no matching local execution state")
            if row is None or row["status"] != "COMPLETED_REVIEW_REQUIRED":
                raise PlanError("only COMPLETED_REVIEW_REQUIRED can be accepted")
            before = dict(row)
        finally:
            store.close()

        from gate_config import (SealedConfig, TestOnlyConfig,
                                 derive_trust_anchors)
        from trust_boundary import assert_config_isolation
        if purpose != "TEST_ONLY":
            # A6.1-R2: a production ACCEPT cannot be routed through caller
            # supplied reviewer_config paths, a caller verifier or an
            # unverifiable anchor set. Fail closed before any gate.
            sealed_config = sealed_config or self.sealed_config
            if sealed_config is None:
                raise PlanError("ACCEPTANCE_BLOCKED [SEALED_CONFIG_REQUIRED]: "
                                "production accept_step requires a SealedConfig")
            if self.entry_kind != ENTRY_PRODUCTION:
                raise PlanError("ACCEPTANCE_BLOCKED [PRODUCTION_ENTRY_BLOCKED]: "
                                "production acceptance requires the production entry")
            if not isinstance(sealed_config, SealedConfig):
                raise PlanError("ACCEPTANCE_BLOCKED [SEALED_CONFIG_REQUIRED]: "
                                "accept_step requires a SealedConfig object")
            if not sealed_config.production_eligible:
                raise PlanError("ACCEPTANCE_BLOCKED [PRODUCTION_NOT_ELIGIBLE]: "
                                "A6.1-R2 configuration is not production eligible")
            if attestation_verifier is not None:
                raise PlanError("ACCEPTANCE_BLOCKED [VERIFIER_INJECTION_REJECTED]: "
                                "the production verifier is built by the Authority")
            if reviewer_config:
                caller_keys = ("reviewer_db", "pinned_service_key_path",
                               "pinned_service_key_id", "inbox_db", "copy_store")
                if any(reviewer_config.get(key) for key in caller_keys):
                    raise PlanError("ACCEPTANCE_BLOCKED "
                                    "[TRUST_ANCHOR_OVERRIDE_REJECTED]: production "
                                    "anchors come from the sealed config only")
            anchors = derive_trust_anchors(sealed_config, require_verified=True)
            from os_identity import fs_identity
            for name, actual in (("plan_db", self.plan_state_db),
                                 ("ledger_db", self.ledger_db),
                                 ("artifact_store", self.root)):
                if not fs_identity.same_file(anchors[name], actual):
                    raise PlanError("ACCEPTANCE_BLOCKED "
                                    "[TRUST_ANCHOR_OVERRIDE_REJECTED]: runner %s is "
                                    "outside the sealed anchor set" % name)
            config = {
                "sealed_config": sealed_config,
                "allow_test_only": False,
                "plan_db": anchors["plan_db"],
                "ledger_db": anchors["ledger_db"],
                "artifact_root": anchors["artifact_store"],
                "evidence_root": anchors["evidence_root"],
                "reviewer_db": anchors["reviewer_db"],
                "pinned_service_key_path": anchors["reviewer_key_path"],
                "pinned_service_key_id": anchors["reviewer_service_key_id"],
                "inbox_db": anchors["inbox_db"],
                "copy_store": anchors["copy_store"],
            }
        else:
            test_config = test_only_config or self.test_only_config
            if isinstance(test_config, TestOnlyConfig):
                if sealed_config is not None and sealed_config is not test_config:
                    raise PlanError("ACCEPTANCE_BLOCKED [SEALED_CONFIG_NOT_ALLOWED]: "
                                    "production config cannot verify a TEST_ONLY envelope")
                if self.sealed_config is not None:
                    try:
                        assert_config_isolation(self.sealed_config, test_config)
                    except Exception as exc:
                        raise PlanError("ACCEPTANCE_BLOCKED [%s]: %s"
                                        % (getattr(exc, "code", "TEST_ONLY_RESOURCE_REUSE"),
                                           exc)) from exc
                anchors = derive_trust_anchors(
                    test_config, plan_db=self.plan_state_db,
                    ledger_db=self.ledger_db, artifact_store=self.root,
                    evidence_root=self.root)
                config = {
                    "test_only_config": test_config,
                    "attestation_verifier": attestation_verifier,
                    "allow_test_only": True,
                    "legacy_fixture": bool(self.legacy_fixture),
                    "reviewer_db": anchors["reviewer_db"],
                    "pinned_service_key_path": anchors["reviewer_key_path"],
                    "pinned_service_key_id": anchors["reviewer_service_key_id"],
                    "inbox_db": anchors["inbox_db"],
                    "copy_store": anchors["copy_store"],
                }
            else:
                if sealed_config is not None:
                    raise PlanError("ACCEPTANCE_BLOCKED [SEALED_CONFIG_NOT_ALLOWED]: "
                                    "production config cannot verify a TEST_ONLY envelope")
                if self.entry_kind == ENTRY_PRODUCTION:
                    raise PlanError("ACCEPTANCE_BLOCKED [LEGACY_ENTRY_FORBIDDEN]: "
                                    "production runtime cannot use the legacy path")
                config = dict(reviewer_config)
                config["legacy_fixture"] = True
        # Authoritative paths come from the runner, never from the caller.
        config.update({
            "plan_db": self.plan_state_db,
            "ledger_db": self.ledger_db,
            "artifact_root": self.root,
            "evidence_root": self.root,
        })
        if "allow_test_only" not in config:
            config["allow_test_only"] = bool(
                reviewer_config.get("allow_test_only", False))
        if attestation_verifier is not None and "attestation_verifier" not in config:
            config["attestation_verifier"] = attestation_verifier
        if self.host_authority is not None:
            config["host_authority"] = self.host_authority
        try:
            gate = TrustedAcceptanceGate(**config)
            verified = gate.verify(review_envelope, now=acceptance_now,
                                   attestation_bytes=attestation_bytes,
                                   reviewer_evidence_bytes=reviewer_evidence_bytes,
                                   reviewer_evidence_pin=reviewer_evidence_pin,
                                   reviewer_evidence_audience=reviewer_evidence_audience,
                                   require_reviewer_evidence=require_reviewer_evidence)
        except EnvelopeError as exc:
            raise PlanError("ACCEPTANCE_BLOCKED [%s]: %s" % (exc.code, exc)) from exc
        decision = verified.get("review_decision")
        if decision is not None and decision != "ACCEPT":
            # A signed rejection / incomplete review is a business "do not
            # submit" decision, never an ACCEPT.  No PlanStore write happens.
            reason = ", ".join(verified.get("review_conclusion", {}).get(
                "reason_codes", [])) or "SIGNED_REVIEW_DECISION"
            if decision == "REJECT":
                raise PlanError("REVIEW_REJECTED [SIGNED_REJECT]: %s" % reason)
            if decision == "REVIEW_REQUIRED":
                raise PlanError("REVIEW_REQUIRED [INCOMPLETE_REVIEW]: %s" % reason)
            raise PlanError("REVIEW_DECISION_INVALID: %r" % decision)
        token = verified["token"]
        # SF-10 hardening: OS_VERIFIED is a production-only identity claim.  It
        # is credible only when the Authority derived it from a detached
        # attestation under a production-eligible SealedConfig and this runner
        # entered through the production path.  A TEST_ONLY or legacy envelope
        # that merely self-reports OS_VERIFIED under a service signature is
        # never proof: fail closed before any projection/reporting.
        effective_identity = (getattr(token, "identity_level", None)
                              or verified.get("identity_level"))
        if effective_identity == "OS_VERIFIED":
            gate_sealed = getattr(gate, "sealed_config", None)
            sealed_ok = (isinstance(gate_sealed, SealedConfig)
                         and bool(getattr(gate_sealed, "production_eligible", False))
                         and not bool(getattr(gate_sealed, "test_only", False)))
            attested_ok = (bool(attestation_bytes)
                           and bool(verified.get("attestation_sha256")))
            if (self.entry_kind != ENTRY_PRODUCTION
                    or not sealed_ok
                    or not attested_ok):
                raise PlanError(
                    "ACCEPTANCE_BLOCKED [OS_IDENTITY_UNPROVEN]: "
                    "OS_VERIFIED identity requires the production entry with a "
                    "production-eligible SealedConfig and a detached, "
                    "independently-verified attestation")
        if self.entry_kind == ENTRY_PRODUCTION:
            # A TEST_ONLY token can never be projected by the production entry.
            # The production entry passes the trusted expected config, consumer,
            # gate identity and durable state version; it never accepts a token
            # merely because the token says so.
            sealed = self.sealed_config
            expected_gate = ""
            if isinstance(sealed, SealedConfig):
                expected_gate = hashlib.sha256(
                    ("AH-GATE:%s:%s" % (
                        sealed.config_sha256,
                        sealed.pins.reviewer_service_key_id
                        if hasattr(sealed, "pins") else
                        getattr(sealed, "reviewer_service_key_id", "")
                    )).encode("utf-8")).hexdigest()
            try:
                require_production_token(
                    token,
                    expected_config_sha256=(sealed.config_sha256
                                            if isinstance(sealed, SealedConfig) else None),
                    expected_consumer_id=CONSUMER_ID,
                    expected_gate_id=expected_gate or None,
                    expected_state_version=int(row.get("fence_epoch") or 0) or None)
            except A6Error as exc:
                raise PlanError("ACCEPTANCE_BLOCKED [%s]: %s"
                                % (exc.code, exc.message)) from exc
        if token.conclusion != "ACCEPTED":
            raise PlanError("ACCEPTANCE_BLOCKED [NOT_ACCEPTANCE_ENVELOPE]: envelope "
                            "conclusion is %r" % token.conclusion)
        if token.plan_id != self.spec.plan_id or token.step_id != step_id:
            raise PlanError("ACCEPTANCE_BLOCKED [PLAN_BINDING_MISMATCH]: envelope "
                            "belongs to another plan/step")
        if token.attempt_id != str(before["attempt_id"]):
            raise PlanError("ACCEPTANCE_BLOCKED [ATTEMPT_BINDING_MISMATCH]: envelope "
                            "binds another attempt")
        from observation_integration import (
            OBSERVED as ACCEPTED_AND_OBSERVED,
            PENDING as ACCEPTED_PENDING_OBSERVATION,
            UNKNOWN as OBS_UNKNOWN,
            ProjectionOutcomeUnknown, recover_acceptance, consume_observation)
        try:
            row = gate.project(verified, by=by, reason=note, crash_hook=crash_hook)
        except ProjectionOutcomeUnknown as exc:
            # The COMMIT already returned before the hook fired.  Never report
            # a clean failure, never retry the original review/launch, and
            # recover the committed receipt read-only from disk.
            recovery = recover_acceptance(self.plan_state_db, token.outbox_id)
            # The response was lost, so the observation outcome is UNKNOWN.
            # The step status follows the committed fact: ACCEPTED only when
            # a receipt is actually on disk, otherwise UNKNOWN.
            committed = (isinstance(recovery, dict)
                         and recovery.get("receipt") is not None)
            return {
                "status": ("ACCEPTED" if committed else OBS_UNKNOWN),
                "step_id": step_id, "by": by,
                "observation_status": OBS_UNKNOWN, "recovery": recovery,
                "error": "ACCEPTANCE_OUTCOME_UNKNOWN: %s" % exc,
                "artifact_sha256": token.artifact_sha256,
                "envelope_sha256": token.envelope_sha256,
            }
        except Exception as exc:
            raise PlanError("ACCEPTANCE_BLOCKED [PROJECTION_FAILED]: %s" % exc) from exc
        # The business commit is durable by now.  Observation is a separate,
        # idempotent Leader-side effect: a Leader outage must never roll it
        # back or turn it into a retryable failure.
        observation_id = getattr(gate, "last_observation_id", None)
        observation_status = ACCEPTED_PENDING_OBSERVATION
        leader_observation = None
        if observation_id and getattr(self.adapter, "requires_dispatch_authority", False):
            from leader import Leader
            try:
                leader_observation = consume_observation(
                    Leader(self.root, {}, database=self.leader_db), observation_id,
                    actor=by, reason=note)
                if (isinstance(leader_observation, dict)
                        and leader_observation.get("observation_status")
                        == ACCEPTED_AND_OBSERVED):
                    observation_status = ACCEPTED_AND_OBSERVED
                elif leader_observation is None:
                    observation_status = OBS_UNKNOWN
            except Exception:
                # Leader offline / store unavailable: the committed step stays
                # ACCEPTED and its observation remains pending.
                observation_status = ACCEPTED_PENDING_OBSERVATION
        return {
            "status": "ACCEPTED", "step_id": step_id, "by": by,
            "observation_status": observation_status,
            "observation_id": observation_id,
            "leader_observation": leader_observation,
            "artifact_sha256": token.artifact_sha256,
            "artifact_copy_path": token.artifact_copy_path,
            "review_evidence_path": verified["projection"]["review_evidence_path"],
            "review_evidence_sha256": token.review_evidence_sha256,
            "reviewer": token.reviewer_subject,
            "reviewer_authentication": (
                "ED25519_OS_VERIFIED" if token.identity_level == "OS_VERIFIED"
                else "ED25519_TEST_ONLY"),
            "identity_evidence_level": token.identity_level,
            "authority_basis": "SIGNED_SERVICE_ENVELOPE_AND_INDEPENDENT_AUTHORITY_READ",
            "envelope_sha256": token.envelope_sha256,
            "note": "acceptance projected from a signed reviewer-service envelope; "
                    "TEST_ONLY evidence is MOCK_PASS, never REAL_PASS",
        }

    def _review_bindings(self, row, reviewer_service, reviewer_subject, evidence_path,
                         evidence, reason):
        """Build review bindings from current PlanStore, Ledger, and evidence bytes."""
        root = os.path.realpath(self.root)
        absolute = os.path.abspath(evidence_path)
        real = os.path.realpath(absolute)
        if (os.path.commonpath([root, real]) != root or os.path.islink(absolute)
                or not os.path.isfile(real)):
            raise PlanError("review evidence path escaped the project or is unavailable")
        with open(real, "rb") as evidence_stream:
            raw_evidence = evidence_stream.read()
        evidence_sha = hashlib.sha256(raw_evidence).hexdigest()
        try:
            evidence_doc = json.loads(raw_evidence.decode("utf-8"))
        except (UnicodeError, ValueError) as exc:
            raise PlanError("review evidence is not valid UTF-8 JSON") from exc
        findings = evidence_doc.get("findings") if isinstance(evidence_doc, dict) else None
        if (not isinstance(findings, list) or not findings
                or any(not isinstance(item, str) or not item.strip() for item in findings)
                or findings != sorted(set(findings))):
            raise PlanError("review evidence must contain a sorted, unique finding set")
        artifact_binding = self.verify_step_artifact(row)
        identity_run_id = (str(row["run_id"]) if row["run_id"] is not None else
                           "TEST_ONLY-LOCAL-" + str(row["attempt_id"]))
        ledger = ledger_connect(self.ledger_db)
        try:
            run = ledger.execute("SELECT * FROM runs WHERE run_id=?", (row["run_id"],)).fetchone()
        finally:
            ledger.close()
        if run and run["prompt_sha256"] and run["adapter_id"]:
            prompt_sha256 = run["prompt_sha256"]
            producer = "producer:" + run["adapter_id"]
        elif getattr(reviewer_service, "test_only", False):
            # Pure local fixture plans have no model prompt or Ledger launch.
            # Bind an explicit synthetic context; never report it as REAL_PASS.
            context = {"plan_id": self.spec.plan_id, "step_id": row["step_id"],
                       "attempt_id": str(row["attempt_id"]), "run_id": identity_run_id,
                       "plan_sha256": self.spec.fingerprint, "kind": "TEST_ONLY_LOCAL_HANDLER"}
            prompt_sha256 = hashlib.sha256(json.dumps(
                context, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")).hexdigest()
            producer = "producer:TEST_ONLY_LOCAL_HANDLER"
        else:
            raise PlanError("authoritative Ledger prompt and producer identity are unavailable")
        finding_hash = hashlib.sha256(json.dumps(
            findings, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        evidence_bindings = {
            "plan_id": self.spec.plan_id, "step_id": row["step_id"],
            "attempt_id": str(row["attempt_id"]), "run_id": identity_run_id,
            "plan_sha256": self.spec.fingerprint,
            "prompt_sha256": prompt_sha256,
            "artifact_sha256": artifact_binding["binding_sha256"],
            "conclusion": "REJECTED", "findings": findings,
        }
        if any(evidence_doc.get(key) != value for key, value in evidence_bindings.items()):
            raise PlanError("review evidence differs from authoritative task or artifact bindings")
        expected = {
            "schema": "ah-trusted-review/1", "issuer": reviewer_service.issuer,
            "reviewer_subject": reviewer_subject, "producer_subject": producer,
            "plan_id": self.spec.plan_id, "step_id": row["step_id"],
            "attempt_id": str(row["attempt_id"]), "run_id": identity_run_id,
            "plan_sha256": self.spec.fingerprint, "prompt_sha256": prompt_sha256,
            "artifact_sha256": artifact_binding["binding_sha256"],
            "review_evidence_sha256": evidence_sha, "finding_set_sha256": finding_hash,
            "remediation_sha256": None, "revalidation_evidence_sha256": None,
            "conclusion": "REJECTED", "audience": reviewer_service.audience,
        }
        credential_nonce = evidence.get("nonce") if isinstance(evidence, dict) else None
        projection = {**{k: expected[k] for k in (
            "plan_id", "step_id", "attempt_id", "run_id", "plan_sha256",
            "prompt_sha256", "artifact_sha256", "conclusion", "reviewer_subject",
            "producer_subject", "finding_set_sha256", "review_evidence_sha256")},
            "finding_ids": findings, "nonce": credential_nonce,
            "synthetic_run": row["run_id"] is None,
            "review_evidence_path": _rel(real, self.root), "reason": reason}
        return expected, projection, raw_evidence

    def reconcile_reviewer_outbox(self, reviewer_service):
        """Replay TEST_ONLY service outbox records idempotently into PlanStore.

        Every record is re-verified (reviewer signature, consumed nonce, service
        record, PlanStore/Ledger/file bindings) and copied into an immutable
        store before a TEST_ONLY projection token is minted.  Production must
        use the signed envelope path in ``accept_step``.
        """
        if not getattr(reviewer_service, "test_only", False):
            raise PlanError("trusted review projection is unavailable outside TEST_ONLY")
        projected = []
        for record in reviewer_service.pending_outbox():
            projection = record.get("projection")
            if not isinstance(projection, dict) or projection.get("plan_id") != self.spec.plan_id:
                continue
            # Idempotent inbox replay: a committed PlanStore receipt proves this
            # exact outbox id was already verified and projected before a crash.
            conn = plan_connect(self.plan_state_db)
            try:
                receipt = conn.execute(
                    "SELECT * FROM trusted_review_projection_receipts WHERE outbox_id=?",
                    (record["outbox_id"],)).fetchone()
                if receipt is not None and receipt["plan_id"] == self.spec.plan_id:
                    row = get_step(conn, receipt["plan_id"], receipt["step_id"])
                    if row is None:
                        raise PlanError("projection receipt has no plan step")
                    reviewer_service.acknowledge_outbox(record["outbox_id"])
                    projected.append(row)
                    continue
            finally:
                conn.close()
            try:
                verified = verify_test_only_outbox(
                    record, reviewer_db=reviewer_service.database,
                    plan_db=self.plan_state_db, ledger_db=self.ledger_db,
                    artifact_root=os.path.realpath(self.root),
                    evidence_root=os.path.realpath(self.root),
                    copy_store=os.path.join(self.root, "state", "review_store"))
            except EnvelopeError as exc:
                raise PlanError("trusted outbox projection refused [%s]: %s"
                                % (exc.code, exc)) from exc
            token = verified["token"]
            store = plan_connect(self.plan_state_db)
            try:
                row = project_trusted_review_outbox(
                    store, {
                        "outbox_id": token.outbox_id, "review_id": token.review_id,
                        "conclusion": token.conclusion,
                        "reviewer_subject": token.reviewer_subject,
                        "producer_subject": token.producer_subject,
                        "plan_id": token.plan_id, "step_id": token.step_id,
                        "attempt_id": token.attempt_id, "run_id": token.run_id,
                        "plan_sha256": token.plan_sha256,
                        "artifact_sha256": token.artifact_sha256,
                        "finding_set_sha256": token.finding_set_sha256,
                        "projection": verified["projection"],
                        "envelope_sha256": token.envelope_sha256,
                        "identity_level": token.identity_level,
                    },
                    token=token,
                    by=projection["reviewer_subject"], reason=projection["reason"])
            finally:
                store.close()
            reviewer_service.acknowledge_outbox(record["outbox_id"])
            projected.append(row)
        return projected

    def reject_step(self, step_id, by, reason, review_evidence=None, credential=None,
                    *, reviewer_service=None):
        """Reject only through the TEST_ONLY Ed25519 authority in this candidate."""
        if (reviewer_service is None or not getattr(reviewer_service, "test_only", False)
                or os.environ.get("AH_REVIEWER_TEST_ONLY") != "1"):
            raise PlanError("rejection BLOCKED [AUTHORITY_EVIDENCE_UNAVAILABLE]: "
                            "independent reviewer service and OS isolation are unavailable")
        init_plan_db(self.plan_state_db)
        store = plan_connect(self.plan_state_db)
        try:
            plan = get_plan(store, self.spec.plan_id)
            if not plan or plan["plan_sha256"] != self.spec.fingerprint:
                raise PlanError("plan has no matching local execution state")
            row = get_step(store, self.spec.plan_id, step_id)
            if row is None or row["status"] != "COMPLETED_REVIEW_REQUIRED":
                raise PlanError("only COMPLETED_REVIEW_REQUIRED can be rejected")
            if not reason or not row["artifact_sha256"]:
                raise PlanError("reason and artifact hash are required")
            if not reason or not isinstance(by, str) or not by.strip():
                raise PlanError("reviewer and rejection reason are required")
            if not review_evidence or not os.path.isfile(review_evidence):
                raise PlanError("independent signed review evidence file is required")
            expected, projection, evidence_bytes = self._review_bindings(
                row, reviewer_service, by, review_evidence, credential, reason)
            if isinstance(credential, dict):
                from trusted_reviewer import canonical_json_bytes
                raw_credential = canonical_json_bytes(credential)
            elif isinstance(review_evidence, (str, os.PathLike)) and credential is not None:
                raw_credential = open(credential, "rb").read()
            elif isinstance(credential, (str, os.PathLike)):
                raw_credential = open(credential, "rb").read()
            else:
                raise PlanError("canonical Ed25519 review credential is required")
            reviewer_service.submit(raw_credential, expected,
                                    review_evidence_bytes=evidence_bytes,
                                    projection=projection)
            store.close()
            store = None
            projected = self.reconcile_reviewer_outbox(reviewer_service)
            if not projected:
                raise PlanError("trusted reviewer outbox has no projectable record")
            leader_observation = self._sync_review_observation(row, by, reason)
            return {"status": "REJECTED", "step_id": step_id, "by": by,
                    "leader_observation": leader_observation,
                    "artifact_sha256": row["artifact_sha256"],
                    "review_evidence_sha256": projection["review_evidence_sha256"],
                    "automatic_replay": False,
                    "reviewer_authentication": "ED25519_TEST_ONLY",
                    "finding_ids": projection["finding_ids"]}
        finally:
            if store is not None:
                store.close()

    # ------------------------------------------------------------------- read
    def status(self):
        if not os.path.isfile(self.plan_state_db):
            return {"phase": "plan_status", "status": "NOT_STARTED",
                    "plan": self._status(), "steps": [], "budget": None}
        store = plan_connect(self.plan_state_db)
        try:
            plan = get_plan(store, self.spec.plan_id)
            if plan is None:
                return {"phase": "plan_status", "status": "NOT_STARTED",
                        "plan": self._status(), "steps": [], "budget": None}
            rows = all_steps(store, self.spec.plan_id)
            return {
                "phase": "plan_status",
                "status": plan["status"],
                "plan": self._status(),
                "budget": budget_report(store, self.spec.plan_id),
                "steps": [self._step_view(row, "STATUS") for row in rows],
                "events_tail": plan_events(store, self.spec.plan_id)[-10:],
            }
        finally:
            store.close()

    # ------------------------------------------------------------------ export
    def _verified_real_cli_pass(self, store, row):
        """True only for a real adapter + trusted launch evidence + this run.

        Exit code 0, a self-reported adapter_id or a model verdict alone is
        never sufficient.  Mock adapters always return False.
        """
        if row.get("verdict") != VERDICT_CLI_ARTIFACT_PASS:
            return False
        if bool(getattr(self.adapter, "is_mock_adapter", False)):
            return False
        if type(self.adapter).__name__.startswith(("Fake", "Mock")):
            return False
        run_id = row.get("run_id")
        if (not run_id or row.get("launch_run_id") != run_id
                or row.get("launch_phase") != "CONFIRMED"):
            return False
        path = os.path.join(self.runs_dir, row["step_id"], str(run_id),
                            "verification.json")
        if not os.path.isfile(path):
            return False
        confirmed = read_launch_confirmation(
            store, self.spec.plan_id, row["step_id"], row["attempt_id"], run_id)
        if not confirmed or confirmed.get("source") != "SUPERVISOR_POPEN":
            return False
        try:
            verification = _read_json(path)
        except (OSError, ValueError):
            return False
        if verification.get("run_id") != run_id:
            return False
        if verification.get("process_started") is not True:
            return False
        if verification.get("adapter_is_mock") is True:
            return False
        if verification.get("adapter_class") != type(self.adapter).__name__:
            return False
        if verification.get("cli_verdict") in (
                "PARSE_FAILED", "EXIT_NONZERO", "CLI_REPORTED_ERROR"):
            return False
        evidence = verification.get("process_start_evidence") or {}
        if evidence.get("trusted") is not True:
            return False
        if str(evidence.get("run_id")) != str(run_id):
            return False
        pid = evidence.get("pid")
        if type(pid) is not int or pid <= 0 or pid != row.get("launch_pid"):
            return False
        started = evidence.get("started_at_epoch")
        if not isinstance(started, (int, float)) or started <= 0:
            return False
        launch_path = evidence.get("launch_record_path")
        if not launch_path or not os.path.isfile(launch_path):
            return False
        try:
            digest = sha256_file(launch_path)
        except OSError:
            return False
        proof = confirmed.get("proof") or {}
        return (confirmed["pid"] == pid and proof.get("launch_record_path") == launch_path
                and proof.get("launch_sha256") == evidence.get("launch_sha256") == digest)

    def export(self, store=None):
        own = store is None
        if own:
            if not os.path.isfile(self.plan_state_db):
                raise PlanError("plan has no execution state to export")
            store = plan_connect(self.plan_state_db)
        try:
            plan = get_plan(store, self.spec.plan_id) if store else None
            if plan is None:
                raise PlanError("plan has no execution state to export")
            rows = all_steps(store, self.spec.plan_id)
            budget = budget_report(store, self.spec.plan_id)
            results = [self._step_view(row, "EXPORT") for row in rows]
            overall = plan["status"]
            satisfied = all(r["status"] in SATISFIED_STATUSES for r in results)
            review_statuses = [r["review_status"] for r in results
                               if r["review_status"] and r["review_status"] != "NOT_APPLICABLE"]
            review = ("REJECTED" if "REJECTED" in review_statuses
                      else "ACCEPTED" if review_statuses and all(s == "ACCEPTED" for s in review_statuses)
                      else "REVIEW_REQUIRED" if "REVIEW_REQUIRED" in review_statuses
                      else "HUMAN_ACCEPTED" if "HUMAN_ACCEPTED" in review_statuses
                      else "NOT_APPLICABLE")
            cli_pass = any(r["verdict"] == VERDICT_CLI_ARTIFACT_PASS for r in results)
            verified_cli = any(self._verified_real_cli_pass(store, row) for row in rows)
            adapter_mock = bool(getattr(self.adapter, "is_mock_adapter", False)) or \
                type(self.adapter).__name__.startswith(("Fake", "Mock"))
            if verified_cli:
                real_cli_status = "PASS"
            elif cli_pass and not adapter_mock:
                real_cli_status = "FAIL"
            else:
                real_cli_status = "NOT_RUN"
            plan_exec_status = ("MOCK_PASS" if adapter_mock
                                else "PASS" if satisfied and overall.startswith("COMPLETED")
                                else "FAIL")
            budget_ok = budget_invariants(store, self.spec.plan_id)["ok"]
            unit = self._unit_test_status()
            execution = self._execution
            if execution is None:
                execution_path = os.path.join(self.plan_dir, "EXECUTION.json")
                if os.path.isfile(execution_path):
                    try:
                        execution = _read_json(execution_path)
                    except ValueError:
                        execution = None
            parallel_ok = bool(
                execution
                and not execution.get("lease_lost")
                and execution.get("peak_in_flight", 0) <= execution.get("max_concurrency", 1)
                and (execution.get("budget_invariants") or {}).get("ok", False)
                and not execution.get("leftover_open_steps")
            )
            if execution is None:
                parallel_status = "NOT_RUN"
                parallel_note = "no scheduler execution record exists for this plan"
            elif parallel_ok:
                parallel_status = "PASS"
                parallel_note = (
                    "scheduler-level bound only: peak in-flight <= max_concurrency, "
                    "budget invariants held and no step left open; this is not a "
                    "real-model pass")
            else:
                parallel_status = "FAIL"
                parallel_note = (
                    "scheduler bound was violated or the lease was lost; inspect "
                    "execution.peak_in_flight / budget_invariants / leftover_open_steps")
            revalidations = []
            for event in plan_events(store, self.spec.plan_id):
                if event["event"] != "REVALIDATED_EXISTING_EVIDENCE":
                    continue
                try:
                    detail = json.loads(event["detail"] or "{}")
                except ValueError:
                    detail = {}
                revalidations.append({
                    "step_id": event["step_id"],
                    "run_id": detail.get("run_id"),
                    "reason": detail.get("reason"),
                    "by": detail.get("by"),
                    "envelope_metadata_defaulted": detail.get("envelope_metadata_defaulted"),
                    # Legacy event payloads are not protected execution proof;
                    # do not infer either the original or the reinspection launch.
                    "original_execution_origin": "UNVERIFIED",
                    "original_launch_count": "UNKNOWN",
                    "reinspection_process_started": "UNKNOWN",
                    "reinspection_launch_count": "UNKNOWN",
                    "reinspection_type": "HISTORICAL_UNVERIFIED",
                    "source_evidence": "UNVERIFIED",
                })

            payload = {
                "schema": RESULT_SCHEMA,
                "generated_at": _now(),
                "plan": {
                    "plan_id": self.spec.plan_id,
                    "plan_version": self.spec.version,
                    "plan_sha256": self.spec.fingerprint,
                    "plan_md_sha256": self.spec.md_sha256,
                    "objective": self.spec.objective,
                    "data_class": self.spec.data_class,
                    "status": overall,
                },
                "statuses": {
                    "UNIT_TEST_PASS": unit["status"],
                    "REAL_CLI_ARTIFACT_PASS": real_cli_status,
                    "PLAN_EXECUTION_PASS": plan_exec_status,
                    "MOCK_PASS": "PASS" if adapter_mock and satisfied else "NOT_RUN",
                    "EXECUTION_PROVENANCE": "MOCK" if adapter_mock else "REAL_OR_UNVERIFIED",
                    "CONTENT_REVIEW_STATUS": review,
                    "BUDGET_ENFORCEMENT_PASS": "PASS" if budget_ok else "FAIL",
                    "PARALLEL_BOUND_PASS": parallel_status,
                },
                "status_notes": {
                    "UNIT_TEST_PASS": unit["note"],
                    "PARALLEL_BOUND_PASS": parallel_note,
                    "REAL_CLI_ARTIFACT_PASS": (
                        "verified real process launch + CLI result + current run_id"
                        if real_cli_status == "PASS" else
                        "REAL CLI evidence is missing/untrusted; mock results never count"
                        if real_cli_status == "FAIL" else
                        "no real CLI artifact pass; mock-only execution cannot set REAL_PASS"),
                    "CONTENT_REVIEW_STATUS": (
                        "local operator confirmation recorded; identity not verified; not independent Agent acceptance"
                        if review == "HUMAN_ACCEPTED" else
                        "content quality was accepted through evidence-bound review, but "
                        "reviewer identity remains NOT_VERIFIED (self-declared string)"
                        if review == "ACCEPTED" else
                        "content quality was not accepted by an independent reviewer; "
                        "ARTIFACT_VALIDATED is not ACCEPTED"),
                    "BUDGET_ENFORCEMENT_PASS": (
                        "persisted plan/step budget held; used=%d total=%d"
                        % (budget["used"], budget["total_launches"])),
                },
                "budget": budget,
                "execution": execution or {
                    "status": "NOT_RECORDED",
                    "note": "no scheduler execution record exists for this plan",
                },
                "steps": results,
                "revalidations": revalidations,
                "limitations": [
                    "The official CLI is not filesystem-sandboxed; the model work dir "
                    "contains only declared inputs, but host files are not provably unreadable.",
                    "The official CLI provides no reliable per-tool disable mechanism; "
                    "TOOL_RESTRICTION_NOT_ENFORCED. ProcessSupervisor.allowed_tools is only "
                    "a post-hoc output filter, not a CLI/OS whitelist.",
                    "Provider token usage is not reported by the CLI; usage is UNKNOWN.",
                    "NATIVE_MCP_WORKER real dispatch is NOT_RUN in this plan.",
                    "Content review is required and has not been performed by an independent "
                    "reviewer in this round.",
                ] + ([
                    "Historical revalidation records do not establish original execution "
                    "origin, source integrity, or whether a reinspection process was launched."
                ] if revalidations else []),
            }
            json_path = write_json(os.path.join(self.plan_dir, "PLAN_RESULT.json"), payload)
            md_path = os.path.join(self.plan_dir, "PLAN_RESULT.md")
            with open(md_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(self._result_markdown(payload))
            payload["files"] = {"json": json_path, "md": md_path}
            return payload
        finally:
            if own:
                store.close()

    def _unit_test_status(self):
        path = os.path.join(self.root, "TEST_RESULTS.json")
        if not os.path.isfile(path):
            return {"status": "NOT_RUN", "note": "TEST_RESULTS.json is absent"}
        try:
            data = _read_json(path)
        except ValueError:
            return {"status": "NOT_RUN", "note": "TEST_RESULTS.json is unreadable"}
        summary = data.get("summary") or {}
        ok = (int(summary.get("failures") or 0) == 0
              and int(summary.get("errors") or 0) == 0
              and int(summary.get("tests_run") or 0) > 0)
        return {"status": "PASS" if ok else "FAIL",
                "note": "unit scope only: %d tests, MOCK_PASS; not a real-client pass"
                        % int(summary.get("tests_run") or 0)}

    def _result_markdown(self, payload):
        lines = [
            "# PLAN_RESULT — %s (%s)" % (payload["plan"]["plan_id"],
                                          payload["plan"]["plan_version"]),
            "",
            "plan_sha256: %s" % payload["plan"]["plan_sha256"],
            "plan_md_sha256: %s" % payload["plan"]["plan_md_sha256"],
            "generated_at: %s" % payload["generated_at"],
            "overall_status: %s" % payload["plan"]["status"],
            "",
            "## 状态",
            "",
        ]
        for key, value in payload["statuses"].items():
            lines.append("- **%s**: %s" % (key, value))
        lines += ["", "## 步骤", "",
                  "| step | route | mode | status | verdict | launches | artifact sha256 |",
                  "|---|---|---|---|---|---|---|"]
        for step in payload["steps"]:
            lines.append("| %s | %s | %s | %s | %s | %d | `%s` |" % (
                step["step_id"], step["route_level"], step["execution_mode"],
                step["status"], step["verdict"], step["launches_used"],
                (step["artifact_sha256"] or "-")[:16]))
        budget = payload["budget"]
        lines += ["", "## 预算", "",
                  "- total_launches: %d" % budget["total_launches"],
                  "- used: %d" % budget["used"],
                  "- remaining: %d" % budget["remaining"]]
        for step in budget["steps"]:
            lines.append("- %s: used %d / cap %d" % (step["step_id"], step["used"], step["cap"]))
        execution = payload.get("execution") or {}
        lines += ["", "## 调度", ""]
        if execution.get("status") == "NOT_RECORDED":
            lines.append("- 无调度执行记录")
        else:
            lines.append("- max_concurrency: %s" % execution.get("max_concurrency"))
            lines.append("- l1_parallel: %s" % execution.get("l1_parallel"))
            lines.append("- peak_in_flight: %s" % execution.get("peak_in_flight"))
            lines.append("- steps_executed: %s" % execution.get("steps_executed"))
            lines.append("- deterministic_order: %s" % execution.get("deterministic_order"))
            lines.append("- adapter: %s (%s)" % (execution.get("adapter_id"),
                                                 execution.get("adapter_class")))
            invariants = execution.get("budget_invariants") or {}
            lines.append("- budget_invariants: %s" % ("OK" if invariants.get("ok") else "VIOLATED"))
        if payload.get("revalidations"):
            lines += ["", "## 历史复验记录（来源与进程未核实）", ""]
            for item in payload["revalidations"]:
                lines.append("- %s / %s: %s（by=%s；默认可选元数据=%s）" % (
                    item["step_id"], item["run_id"], item.get("reason"),
                    item.get("by"), item.get("envelope_metadata_defaulted")))
        lines += ["", "## 限制", ""]
        for item in payload["limitations"]:
            lines.append("- %s" % item)
        if payload["statuses"]["CONTENT_REVIEW_STATUS"] == "REVIEW_REQUIRED":
            lines += ["", "## 待人工审查", "",
                      "ARTIFACT_VALIDATED 只代表结构与客观规则通过；内容质量需要独立审查者，"
                      "当前未标记为 ACCEPTED。"]
        lines.append("")
        return "\n".join(lines)


def sha256_file_digest(text):
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def work_dir_of(task):
    return task.get("work_dir")


def work_dir_rel(path, root):
    try:
        return os.path.relpath(path, root).replace(os.sep, "/")
    except ValueError:
        return path
