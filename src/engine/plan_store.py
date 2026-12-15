"""Persistent plan execution state and budget (sqlite3, stdlib only).

This store manages LOCAL EXECUTION STEPS AND EVIDENCE ONLY.  It is not a
second authoritative business task queue: there are no claims, no submissions
and no Gateway ids here.

The launch budget is persisted and reserved atomically BEFORE any adapter
launch:

    plans.total_launches        plan-level cap (operator authorisation)
    plans.launches_reserved     rights handed out but not yet confirmed
    plans.launches_used         launches whose process really started
    plan_steps.launches_cap     per-step cap (from the step budget)
    plan_steps.launches_reserved / launches_used

A reservation is granted only when BOTH
    used + reserved < total_launches
    step_used + step_reserved < launches_cap
hold.  A failed pre-launch step releases its reservation; a started process is
confirmed even if the model output is garbage, because the spend already
happened.  There is no automatic retry path.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
import math
import hashlib
from datetime import datetime, timezone

try:  # imported as engine.plan_store (namespace package: src/engine/ has no __init__.py)
    from .sqlite_init import connect as sqlite_connect
    from .sqlite_init import initialize_database
except ImportError:  # imported with engine/ itself on sys.path (legacy scripts/tests)
    from sqlite_init import connect as sqlite_connect
    from sqlite_init import initialize_database

STEP_STATUSES = (
    "PENDING",
    "RUNNING",
    "COMPLETED",
    "COMPLETED_REVIEW_REQUIRED",
    "ACCEPTED",
    "HUMAN_ACCEPTED",
    "FAILED",
    "BLOCKED",
    "UNCERTAIN",
    "BLOCKED_BY_DEPENDENCY",
)

SATISFIED_STATUSES = ("COMPLETED", "COMPLETED_REVIEW_REQUIRED", "ACCEPTED")

# R17-C01: a plan whose scheduler generation lost its lease is held at the
# plan level until a trusted operator reconciles it.  RECOVERY_REQUIRED is an
# existing plan status; it becomes a durable execution fence, not a display
# value.  A step that had not started when the hold was placed is parked as
# BLOCKED with this error_code so a manual reconcile can restore exactly it.
QUARANTINED_PLAN_STATUS = "RECOVERY_REQUIRED"
QUARANTINE_UNSTARTED_ERROR = "PLAN_QUARANTINED_UNSTARTED"


def is_plan_quarantined(conn, plan_id):
    """True when the plan is held by a recovery quarantine (read-only)."""
    plan = get_plan(conn, plan_id)
    return bool(plan and plan["status"] == QUARANTINED_PLAN_STATUS)


def dependency_satisfied(step, dependency_id, status):
    """A review-pending artifact is readable only by a fixed L0 validator.

    HUMAN_ACCEPTED is deliberately NOT a satisfying status in A5: a local
    operator confirmation has no independent reviewer identity, so it must not
    unlock a dependent step (A3.1 attack A19).
    """
    if status in ("COMPLETED", "ACCEPTED"):
        return True
    return (status == "COMPLETED_REVIEW_REQUIRED"
            and step.get("execution_mode") == "LOCAL_DETERMINISTIC"
            and step.get("handler") == "case_validation"
            and dependency_id in step.get("validation_dependencies", []))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
  plan_id TEXT PRIMARY KEY,
  plan_version TEXT NOT NULL,
  plan_sha256 TEXT NOT NULL,
  plan_md_sha256 TEXT NOT NULL,
  contract_json TEXT,
  artifact_root TEXT,
  total_launches INTEGER NOT NULL,
  launches_reserved INTEGER NOT NULL DEFAULT 0,
  launches_used INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,
  owner_token TEXT,
  lease_expires_at REAL NOT NULL DEFAULT 0,
  lease_epoch INTEGER NOT NULL DEFAULT 0,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS plan_steps (
  plan_id TEXT NOT NULL,
  step_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  route_level TEXT NOT NULL,
  execution_mode TEXT NOT NULL,
  task_type TEXT NOT NULL,
  contract_json TEXT,
  status TEXT NOT NULL,
  run_id TEXT,
  artifact_path TEXT,
  artifact_sha256 TEXT,
  verdict TEXT,
  checks_json TEXT,
  review_status TEXT,
  review_evidence_path TEXT,
  review_evidence_sha256 TEXT,
  reviewer TEXT,
  reviewer_authentication TEXT,
  error_code TEXT,
  error_summary TEXT,
  launches_cap INTEGER NOT NULL,
  launches_reserved INTEGER NOT NULL DEFAULT 0,
  launches_used INTEGER NOT NULL DEFAULT 0,
  start_token TEXT,
  attempt_count INTEGER NOT NULL DEFAULT 0,
  owner_token TEXT,
  fence_epoch INTEGER NOT NULL DEFAULT 0,
  attempt_id TEXT,
  launch_run_id TEXT,
  launch_phase TEXT,
  launch_pid INTEGER,
  started_at TEXT,
  ended_at TEXT,
  PRIMARY KEY (plan_id, step_id)
);
CREATE TABLE IF NOT EXISTS plan_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  plan_id TEXT NOT NULL,
  step_id TEXT,
  event TEXT NOT NULL,
  detail TEXT,
  ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_plan_events ON plan_events(plan_id);
CREATE TABLE IF NOT EXISTS human_confirmations (
  confirmation_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, step_id TEXT NOT NULL,
  attempt_id TEXT NOT NULL, decision TEXT NOT NULL, consumed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trusted_review_projection_receipts (
  outbox_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL, plan_id TEXT NOT NULL,
  step_id TEXT NOT NULL, attempt_id TEXT NOT NULL, run_id TEXT NOT NULL,
  projected_at TEXT NOT NULL, envelope_sha256 TEXT NOT NULL DEFAULT '',
  identity_level TEXT NOT NULL DEFAULT 'TEST_ONLY',
  issuer TEXT NOT NULL DEFAULT '', audience TEXT NOT NULL DEFAULT '',
  consumer_id TEXT NOT NULL DEFAULT '', attestation_sha256 TEXT NOT NULL DEFAULT '',
  launch_fact_sha256 TEXT NOT NULL DEFAULT '', outcome_fact_sha256 TEXT NOT NULL DEFAULT '',
  authority_version INTEGER NOT NULL DEFAULT 0,
  namespace TEXT NOT NULL DEFAULT 'TEST_ONLY',
  protocol_schema_version TEXT NOT NULL DEFAULT '',
  business_revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS trusted_review_observation_outbox (
  observation_id TEXT PRIMARY KEY, outbox_id TEXT NOT NULL UNIQUE,
  idempotency_key TEXT NOT NULL UNIQUE, payload_json TEXT NOT NULL,
  payload_sha256 TEXT NOT NULL, business_state_sha256 TEXT NOT NULL,
  purpose TEXT NOT NULL, namespace TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('PENDING','IN_FLIGHT','ACKNOWLEDGED')),
  lease_owner TEXT, lease_until_ms INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
  ack_id TEXT, receipt_id TEXT, created_at_ms INTEGER NOT NULL, acked_at_ms INTEGER,
  lease_epoch INTEGER NOT NULL DEFAULT 0, last_lease_at_ms INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS trusted_review_observation_acks (
  observation_id TEXT PRIMARY KEY, ack_id TEXT NOT NULL, consumer_id TEXT NOT NULL,
  acknowledged_at_ms INTEGER NOT NULL, lease_epoch INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS trusted_review_nonce_receipts (
  issuer TEXT NOT NULL, audience TEXT NOT NULL, nonce TEXT NOT NULL,
  envelope_sha256 TEXT NOT NULL, outbox_id TEXT NOT NULL,
  consumed_at TEXT NOT NULL, PRIMARY KEY(issuer, audience, nonce)
);
CREATE TRIGGER IF NOT EXISTS trusted_receipts_no_delete
  BEFORE DELETE ON trusted_review_projection_receipts BEGIN
    SELECT RAISE(ABORT, 'trusted projection receipts are permanent');
  END;
CREATE TRIGGER IF NOT EXISTS trusted_receipts_no_update
  BEFORE UPDATE ON trusted_review_projection_receipts BEGIN
    SELECT RAISE(ABORT, 'trusted projection receipts are immutable');
  END;
CREATE TRIGGER IF NOT EXISTS trusted_nonce_receipts_no_delete
  BEFORE DELETE ON trusted_review_nonce_receipts BEGIN
    SELECT RAISE(ABORT, 'trusted nonce receipts are permanent');
  END;
CREATE TRIGGER IF NOT EXISTS trusted_nonce_receipts_no_reissue
  BEFORE UPDATE OF envelope_sha256 ON trusted_review_nonce_receipts BEGIN
    SELECT RAISE(ABORT, 'trusted nonce receipt is immutable');
  END;
"""


class PlanStoreError(ValueError):
    pass


class PlanBudgetExhausted(PlanStoreError):
    """A model launch would exceed the plan or step budget."""


class PlanStateError(PlanStoreError):
    """Illegal step transition or missing row."""


class PlanLeaseConflict(PlanStoreError):
    """A live scheduler already owns this plan."""


class StepCasConflict(PlanStateError):
    """The step was already claimed by another attempt (CAS lost)."""


class PlanQuarantined(PlanStateError):
    """A quarantined plan may not enter RUNNING until manually reconciled."""


class FenceViolation(PlanStateError):
    """A stale scheduler/worker tried to write after losing its lease epoch."""


_FENCE = threading.local()


def bind_fence(owner_token, epoch, attempt_id=None):
    """Bind the current thread to one scheduler lease epoch and attempt."""
    _FENCE.value = {
        "owner_token": owner_token,
        "epoch": int(epoch),
        "attempt_id": attempt_id,
    }


def clear_fence():
    if hasattr(_FENCE, "value"):
        del _FENCE.value


def current_fence():
    return getattr(_FENCE, "value", None)


def _coerce_fence(fence):
    bound = current_fence()
    supplied = bound if fence is None else fence
    if not supplied:
        raise FenceViolation("a scheduler or attempt fence is required")
    try:
        normalized = {
            "owner_token": supplied.get("owner_token"),
            "epoch": int(supplied["epoch"]),
            "attempt_id": supplied.get("attempt_id"),
        }
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise FenceViolation("invalid fence") from exc
    if bound is not None and bound != normalized:
        raise FenceViolation("a worker cannot replace its bound attempt fence")
    return normalized


def _assert_plan_fence(conn, plan_id, fence):
    """Check authority at the locked write, including expiry before takeover."""
    plan = get_plan(conn, plan_id)
    if (plan is None or not fence["owner_token"]
            or plan["owner_token"] != fence["owner_token"]
            or int(plan["lease_epoch"]) != fence["epoch"]
            or float(plan["lease_expires_at"]) <= time.time()):
        raise FenceViolation("missing, stale or expired lease for plan %s" % plan_id)
    return plan


def _assert_scheduler_fence(conn, plan_id, fence):
    if fence["attempt_id"] is not None:
        raise FenceViolation("scheduler operation requires scheduler authority")
    return _assert_plan_fence(conn, plan_id, fence)


def _assert_step_fence(conn, plan_id, step_id, fence, *, running=True):
    """Require the exact attempt in the current unexpired lease."""
    plan = _assert_plan_fence(conn, plan_id, fence)
    row = get_step(conn, plan_id, step_id)
    if (row is None or not fence["attempt_id"]
            or row["attempt_id"] != fence["attempt_id"]
            or row["owner_token"] != fence["owner_token"]
            or row["fence_epoch"] != fence["epoch"]
            or (running and row["status"] != "RUNNING")):
        raise FenceViolation("no matching active attempt for %s/%s" % (plan_id, step_id))
    return plan, row


def _assert_manual(conn, plan_id, by, reason):
    if current_fence() is not None:
        raise FenceViolation("manual operation is separate from a worker attempt")
    if not str(by or "").strip() or not str(reason or "").strip():
        raise PlanStateError("manual operation requires an operator and a reason")
    plan = get_plan(conn, plan_id)
    if plan is None:
        raise PlanStateError("plan %s is not registered" % plan_id)
    if plan["owner_token"] and float(plan["lease_expires_at"]) > time.time():
        raise PlanStateError("plan %s is owned by a live scheduler" % plan_id)
    return plan

def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _canonical(payload):
    """Canonical JSON for the persisted semantic contract."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def plan_semantic_contract(spec):
    """Plan-level fields that may NOT change under the same plan_id.

    Version, raw file hashes and per-step launch caps are deliberately
    excluded because they are revision metadata.  The normalised PLAN.md
    semantic fingerprint is included: only its plan_version header and the
    dedicated 版本修订 changelog section are ignored.  Goals, steps,
    acceptance rules and safety boundaries therefore cannot change while
    retaining completed state under the same plan_id.
    """
    raw = spec.raw
    contract = {
        "plan_id": spec.plan_id,
        "objective": raw.get("objective"),
        "data_class": raw.get("data_class"),
        "plan_md": raw.get("plan_md") or "PLAN.md",
        "plan_md_semantic_sha256": spec.md_semantic_sha256,
        "acceptance_authority": list(raw.get("acceptance_authority") or []),
        "budget": {
            "total_launches": int((raw.get("budget") or {}).get("total_launches", -1)),
            "max_timeout_seconds": int((raw.get("budget") or {}).get("max_timeout_seconds", -1)),
        },
    }
    if raw.get("remediation"):
        contract["remediation"] = raw["remediation"]
    return contract


def step_semantic_contract(step):
    """Step fields that may NOT change under the same plan_id.

    ``budget.max_launches`` is excluded so an explicit, audited retry may widen
    a step cap without discarding historical spend.  ``budget.timeout_seconds``
    is included because changing it changes the execution contract.
    """
    contract = {
        "step_id": step.get("step_id"),
        "seq": step.get("seq"),
        "task_id": step.get("task_id"),
        "execution_mode": step.get("execution_mode"),
        "route_level": step.get("route_level"),
        "task_type": step.get("task_type"),
        "handler": step.get("handler"),
        "input_files": list(step.get("input_files") or []),
        "objective": step.get("objective"),
        "output_schema": step.get("output_schema"),
        "acceptance_checks": list(step.get("acceptance_checks") or []),
        "dependencies": list(step.get("dependencies") or []),
        "model_profile": step.get("model_profile"),
        "budget_timeout_seconds": int((step.get("budget") or {}).get("timeout_seconds", -1)),
        "escalation_conditions": list(step.get("escalation_conditions") or []),
    }
    if step.get("validation_dependencies"):
        contract["validation_dependencies"] = list(step["validation_dependencies"])
    return contract


def plan_contract_json(spec):
    return _canonical(plan_semantic_contract(spec))


def step_contract_json(step):
    return _canonical(step_semantic_contract(step))


def _migrate_schema(conn):
    """Add plan-contract, review-evidence, lease and attempt columns.

    v0.2.6 adds the Markdown semantic digest inside contract_json.  v0.2.7 adds
    the scheduler lease (plans) and the CAS start claim (plan_steps).  All
    migrations are additive and never rewrite historical step results.
    """
    additions = {
        "plans": {
            "contract_json": "TEXT",
            "artifact_root": "TEXT",
            "owner_token": "TEXT",
            "lease_expires_at": "REAL NOT NULL DEFAULT 0",
            "lease_epoch": "INTEGER NOT NULL DEFAULT 0",
        },
        "plan_steps": {
            "contract_json": "TEXT",
            "review_evidence_path": "TEXT",
            "review_evidence_sha256": "TEXT",
            "reviewer": "TEXT",
            "reviewer_authentication": "TEXT",
            "start_token": "TEXT",
            "attempt_count": "INTEGER NOT NULL DEFAULT 0",
            "owner_token": "TEXT",
            "fence_epoch": "INTEGER NOT NULL DEFAULT 0",
            "attempt_id": "TEXT",
            "launch_run_id": "TEXT",
            "launch_phase": "TEXT",
            "launch_pid": "INTEGER",
        },
    }
    for table, columns in additions.items():
        existing = {row[1] for row in conn.execute("PRAGMA table_info(%s)" % table)}
        for column, decl in columns.items():
            if column not in existing:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, decl))
    receipt_columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(trusted_review_projection_receipts)")}
    for column, decl in (("envelope_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("identity_level", "TEXT NOT NULL DEFAULT 'TEST_ONLY'"),
                         ("issuer", "TEXT NOT NULL DEFAULT ''"),
                         ("audience", "TEXT NOT NULL DEFAULT ''"),
                         ("consumer_id", "TEXT NOT NULL DEFAULT ''"),
                         ("attestation_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("launch_fact_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("outcome_fact_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("authority_version", "INTEGER NOT NULL DEFAULT 0"),
                         ("namespace", "TEXT NOT NULL DEFAULT 'TEST_ONLY'"),
                         ("protocol_schema_version", "TEXT NOT NULL DEFAULT ''"),
                         ("business_revision", "INTEGER NOT NULL DEFAULT 0"),
                         # RC1 P0-01: authoritative Host-fact layer.  These
                         # columns must hold Host-signed digests, never a
                         # PlanStore projection digest.
                         ("grant_id", "TEXT NOT NULL DEFAULT ''"),
                         ("grant_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("grant_signed_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("authority_binding_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("host_instance_id", "TEXT NOT NULL DEFAULT ''"),
                         ("host_key_id", "TEXT NOT NULL DEFAULT ''"),
                         ("grant_consumed_at", "TEXT NOT NULL DEFAULT ''"),
                         ("projection_binding_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("launch_projection_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("outcome_projection_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("reviewer_evidence_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("reviewer_evidence_signer_key_id", "TEXT NOT NULL DEFAULT ''"),
                         ("service_instance_sha256", "TEXT NOT NULL DEFAULT ''"),
                         # RC2: bind the complete raw signed evidence, not just
                         # the projection-side digest.
                         ("reviewer_evidence_path", "TEXT NOT NULL DEFAULT ''"),
                         ("reviewer_evidence_size", "INTEGER NOT NULL DEFAULT 0"),
                         ("review_conclusion_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("review_conclusion_path", "TEXT NOT NULL DEFAULT ''"),
                         ("review_policy_sha256", "TEXT NOT NULL DEFAULT ''"),
                         ("review_conclusion_value", "TEXT NOT NULL DEFAULT ''"),
                         ("attestation_copy_path", "TEXT NOT NULL DEFAULT ''"),
                         ("gate_id", "TEXT NOT NULL DEFAULT ''")):
        if column not in receipt_columns:
            conn.execute("ALTER TABLE trusted_review_projection_receipts "
                         "ADD COLUMN %s %s" % (column, decl))
    # The observation outbox shares this database and this transaction with
    # the acceptance/receipt write.  Keep the DDL idempotent so an existing
    # v0.2.x plan DB is upgraded in the same guarded initialization.
    conn.execute("""CREATE TABLE IF NOT EXISTS trusted_review_observation_outbox (
      observation_id TEXT PRIMARY KEY, outbox_id TEXT NOT NULL UNIQUE,
      idempotency_key TEXT NOT NULL UNIQUE, payload_json TEXT NOT NULL,
      payload_sha256 TEXT NOT NULL, business_state_sha256 TEXT NOT NULL,
      purpose TEXT NOT NULL, namespace TEXT NOT NULL,
      state TEXT NOT NULL CHECK(state IN ('PENDING','IN_FLIGHT','ACKNOWLEDGED')),
      lease_owner TEXT, lease_until_ms INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
      ack_id TEXT, receipt_id TEXT, created_at_ms INTEGER NOT NULL, acked_at_ms INTEGER,
      lease_epoch INTEGER NOT NULL DEFAULT 0,
      last_lease_at_ms INTEGER NOT NULL DEFAULT 0)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS trusted_review_observation_acks (
      observation_id TEXT PRIMARY KEY, ack_id TEXT NOT NULL, consumer_id TEXT NOT NULL,
      acknowledged_at_ms INTEGER NOT NULL, lease_epoch INTEGER NOT NULL DEFAULT 0)""")
    for table, columns in (
            ("trusted_review_observation_outbox",
             (("lease_epoch", "INTEGER NOT NULL DEFAULT 0"),
              ("last_lease_at_ms", "INTEGER NOT NULL DEFAULT 0"))),
            ("trusted_review_observation_acks",
             (("lease_epoch", "INTEGER NOT NULL DEFAULT 0"),))):
        existing = {row[1] for row in conn.execute("PRAGMA table_info(%s)" % table)}
        for column, decl in columns:
            if column not in existing:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, decl))


def connect(path):
    # One shared policy: wait for the lock instead of failing on the first
    # concurrent writer, and keep the same busy timeout as schema creation.
    return sqlite_connect(path, timeout=30)


def init_plan_db(path):
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    initialize_database(path, _SCHEMA, _migrate_schema, user_version=2)
    return path


def _row(row):
    return dict(row) if row is not None else None


def get_plan(conn, plan_id):
    return _row(conn.execute("SELECT * FROM plans WHERE plan_id=?", (plan_id,)).fetchone())


def get_step(conn, plan_id, step_id):
    return _row(conn.execute(
        "SELECT * FROM plan_steps WHERE plan_id=? AND step_id=?", (plan_id, step_id)
    ).fetchone())


def all_steps(conn, plan_id):
    return [_row(r) for r in conn.execute(
        "SELECT * FROM plan_steps WHERE plan_id=? ORDER BY seq", (plan_id,)
    ).fetchall()]


def create_or_get_plan(conn, spec, artifact_root=None):
    """Register one plan revision.  A different revision is a hard conflict.

    Editing PLAN.json/PLAN.md therefore invalidates the old execution state and
    the old authorisation instead of silently resuming under a new contract.
    Use ``revise_plan`` only for an explicit, audited revision that keeps the
    same plan_id and the same total launch budget.
    """
    # Check the winning registration under the same write lock as insertion.
    # A competing submission must pass every contract and artifact-root check.
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = _register_plan_locked(conn, spec, artifact_root)
        conn.commit()
        return result
    except BaseException:
        conn.rollback()
        raise


def _register_plan_locked(conn, spec, artifact_root):
    existing = get_plan(conn, spec.plan_id)
    current_contract = plan_contract_json(spec)
    if existing:
        if artifact_root is not None and existing["artifact_root"] and existing["artifact_root"] != os.path.realpath(artifact_root):
            raise PlanStateError("plan artifact root differs; create a new plan")
        if (existing["plan_version"] != spec.version
                or existing["plan_sha256"] != spec.fingerprint
                or existing["plan_md_sha256"] != spec.md_sha256):
            raise PlanStateError(
                "plan %s already has state for version=%s sha=%s; the current files "
                "are version=%s sha=%s. Use a new plan_id or remove the local state "
                "explicitly (never reuse an old authorisation)."
                % (spec.plan_id, existing["plan_version"], existing["plan_sha256"][:12],
                   spec.version, spec.fingerprint[:12])
            )
        stored = existing["contract_json"]
        if stored is None:
            # Same version/hash as the persisted state: the current spec is the
            # only possible source of that state, so backfilling is safe.
            conn.execute("UPDATE plans SET contract_json=?, updated_at=? WHERE plan_id=?",
                         (current_contract, _now(), spec.plan_id))
        elif stored != current_contract:
            # v0.2.5 persisted all previous semantic fields but did not pin the
            # Markdown body.  Backfill the new field only when the exact raw
            # plan and Markdown hashes above still match the registered files.
            try:
                stored_payload = json.loads(stored)
            except (TypeError, ValueError):
                stored_payload = None
            legacy_payload = json.loads(current_contract)
            legacy_payload.pop("plan_md_semantic_sha256", None)
            if stored_payload == legacy_payload:
                conn.execute("UPDATE plans SET contract_json=?, updated_at=? WHERE plan_id=?",
                             (current_contract, _now(), spec.plan_id))
            else:
                raise PlanStateError(
                    "plan %s semantic contract differs from persisted state; use a new "
                    "plan_id instead of revising objective/input/acceptance fields"
                    % spec.plan_id
                )
        _ensure_steps(conn, spec, commit=False)
        return get_plan(conn, spec.plan_id)
    ts = _now()
    conn.execute(
        """INSERT INTO plans (plan_id, plan_version, plan_sha256, plan_md_sha256,
           contract_json, artifact_root, total_launches, launches_reserved, launches_used,
           status, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (spec.plan_id, spec.version, spec.fingerprint, spec.md_sha256,
         current_contract, os.path.realpath(artifact_root) if artifact_root else None,
         int(spec.budget["total_launches"]), 0, 0,
         "VALIDATED", ts, ts),
    )
    _ensure_steps(conn, spec, ts=ts, commit=False)
    _event(conn, spec.plan_id, None, "PLAN_REGISTERED", {
        "plan_version": spec.version, "plan_sha256": spec.fingerprint,
        "total_launches": int(spec.budget["total_launches"]),
    }, ts)
    return get_plan(conn, spec.plan_id)


def revise_plan(conn, spec, by, reason, expected_version=None, expected_sha256=None):
    """Transactional wrapper: validate and write under one write lock.

    The validation reads and the UPDATE/CAS must see the same database snapshot.
    ``BEGIN IMMEDIATE`` is therefore taken before any read, not just before the
    final UPDATE.  Optional expected version/hash values let a caller pin the
    revision base; a concurrent writer that changed it is rejected.
    """
    if not by or not reason:
        raise PlanStateError("plan revision requires by and reason")
    before = get_plan(conn, spec.plan_id)
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = _revise_plan_locked(
            conn, spec, by, reason,
            expected_version=expected_version,
            expected_sha256=expected_sha256,
            observed_before=before,
        )
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise


def _revise_plan_locked(conn, spec, by, reason, expected_version=None,
                        expected_sha256=None, observed_before=None):
    """Apply one explicit, audited budget-only revision without resetting spend.

    Only an increase/decrease of per-step ``max_launches`` (and the version /
    hash binding) is permitted.  Every semantic field - objective, input file
    hashes, dependencies, output schema, acceptance checks, model profile,
    timeout, handler, authority - must be byte-for-byte identical after
    canonicalisation.  A semantic change MUST use a new plan_id; it may never
    inherit a completed step or a downstream artifact.
    """
    existing = get_plan(conn, spec.plan_id)
    if existing:
        if ((expected_version is not None and existing["plan_version"] != str(expected_version))
                or (expected_sha256 is not None
                    and existing["plan_sha256"].lower() != str(expected_sha256).lower())):
            raise PlanStateError(
                "plan %s revision base changed: expected version=%r sha=%r, "
                "current version=%r sha=%r; concurrent revision refused"
                % (spec.plan_id, expected_version, expected_sha256,
                   existing["plan_version"], existing["plan_sha256"])
            )
    if (observed_before and existing
            and (existing["plan_version"] != observed_before["plan_version"]
                 or existing["plan_sha256"] != observed_before["plan_sha256"]
                 or existing["plan_md_sha256"] != observed_before["plan_md_sha256"])):
        raise PlanStateError(
            "plan %s changed before the revision lock was acquired; "
            "concurrent revision refused" % spec.plan_id
        )

    if not existing:
        raise PlanStateError("plan %s has no local execution state to revise"
                             % spec.plan_id)
    if (existing["plan_version"] == spec.version
            and existing["plan_sha256"] == spec.fingerprint
            and existing["plan_md_sha256"] == spec.md_sha256):
        return existing
    _assert_manual(conn, spec.plan_id, by, reason)
    if int(existing["total_launches"]) != int(spec.budget["total_launches"]):
        raise PlanStateError(
            "plan revision may not change total_launches (%s -> %s)"
            % (existing["total_launches"], spec.budget["total_launches"])
        )

    stored_plan_contract = existing["contract_json"]
    wanted_plan_contract = plan_contract_json(spec)
    if stored_plan_contract is None:
        raise PlanStateError(
            "plan %s has no persisted semantic contract (legacy state); "
            "cannot prove semantic equality, use a new plan_id" % spec.plan_id
        )
    try:
        stored_contract_payload = json.loads(stored_plan_contract)
    except (TypeError, ValueError):
        stored_contract_payload = None
    if not isinstance(stored_contract_payload, dict) or not stored_contract_payload.get("plan_md_semantic_sha256"):
        raise PlanStateError(
            "plan %s persisted contract predates PLAN.md semantic fingerprinting; "
            "the previous Markdown body cannot be proven from its hash alone. "
            "Use a new plan_id instead of revising completed state" % spec.plan_id
        )
    if stored_plan_contract != wanted_plan_contract:
        raise PlanStateError(
            "plan %s semantic contract changed; version/hash revision is not allowed "
            "to reuse completed state. Use a new plan_id (changed objective/input/"
            "dependencies/output_schema/acceptance_checks/model_profile/timeout/authority)"
            % spec.plan_id
        )

    rows = {row["step_id"]: row for row in all_steps(conn, spec.plan_id)}
    if set(rows) != {step["step_id"] for step in spec.steps}:
        raise PlanStateError("plan revision may not add or remove steps")
    changes = {}
    for step in spec.steps:
        row = rows[step["step_id"]]
        stored_step_contract = row["contract_json"]
        wanted_step_contract = step_contract_json(step)
        if stored_step_contract is None:
            raise PlanStateError(
                "step %s has no persisted semantic contract (legacy v0.2.4 state); "
                "cannot prove semantic equality, use a new plan_id"
                % step["step_id"]
            )
        if stored_step_contract != wanted_step_contract:
            raise PlanStateError(
                "step %s semantic contract changed; use a new plan_id instead of "
                "revising a completed step" % step["step_id"]
            )
        if (row["route_level"] != step["route_level"]
                or row["execution_mode"] != step["execution_mode"]
                or row["task_type"] != step["task_type"]):
            raise PlanStateError(
                "step %s execution contract may not change in a revision"
                % step["step_id"]
            )
        committed = int(row["launches_used"]) + int(row["launches_reserved"])
        cap = int(step["budget"]["max_launches"])
        if cap < committed:
            raise PlanStateError(
                "step %s cap %d is below already committed launches %d"
                % (step["step_id"], cap, committed)
            )
        changes[step["step_id"]] = {"old_cap": int(row["launches_cap"]),
                                    "new_cap": cap, "committed": committed}
    ts = _now()
    old_version = existing["plan_version"]
    old_sha = existing["plan_sha256"]
    old_md = existing["plan_md_sha256"]
    cur = conn.execute(
        """UPDATE plans SET plan_version=?, plan_sha256=?, plan_md_sha256=?,
           updated_at=? WHERE plan_id=? AND plan_version=? AND plan_sha256=?
           AND plan_md_sha256=?""",
        (spec.version, spec.fingerprint, spec.md_sha256, ts, spec.plan_id,
         old_version, old_sha, old_md),
    )
    if cur.rowcount != 1:
        raise PlanStateError(
            "plan %s changed while the revision was being validated; "
            "concurrent revision refused (CAS on version+sha256)" % spec.plan_id
        )
    for step in spec.steps:
        conn.execute(
            "UPDATE plan_steps SET launches_cap=? WHERE plan_id=? AND step_id=?",
            (int(step["budget"]["max_launches"]), spec.plan_id, step["step_id"]),
        )
    _event(conn, spec.plan_id, None, "PLAN_REVISED", {
        "by": by, "reason": reason,
        "old_version": old_version, "new_version": spec.version,
        "old_sha256": old_sha, "new_sha256": spec.fingerprint,
        "total_launches": int(spec.budget["total_launches"]),
        "semantic_contract_sha256": sha256_contract(wanted_plan_contract),
        "caps": changes,
    }, ts)
    return get_plan(conn, spec.plan_id)


def sha256_contract(text):
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _ensure_steps(conn, spec, ts=None, commit=True):
    ts = ts or _now()
    existing = {row["step_id"] for row in all_steps(conn, spec.plan_id)}
    for step in spec.steps:
        step_id = step["step_id"]
        wanted_contract = step_contract_json(step)
        if step_id in existing:
            row = get_step(conn, spec.plan_id, step_id)
            stored = row["contract_json"]
            if stored is None:
                # Same plan version/hash as persisted state: safe backfill.
                conn.execute(
                    "UPDATE plan_steps SET contract_json=? WHERE plan_id=? AND step_id=?",
                    (wanted_contract, spec.plan_id, step_id),
                )
            elif stored != wanted_contract:
                raise PlanStateError(
                    "step %s semantic contract differs from persisted state; use a "
                    "new plan_id or a new step, never reuse the completed artifact"
                    % step_id
                )
            if (row["route_level"] != step["route_level"]
                    or row["execution_mode"] != step["execution_mode"]
                    or row["task_type"] != step["task_type"]
                    or int(row["launches_cap"]) != int(step["budget"]["max_launches"])):
                raise PlanStateError(
                    "step %s contract differs from persisted execution state"
                    % step_id
                )
            continue
        conn.execute(
            """INSERT INTO plan_steps (plan_id, step_id, seq, route_level, execution_mode,
               task_type, contract_json, status, launches_cap, launches_reserved, launches_used)
               VALUES (?,?,?,?,?,?,?,?,?,0,0)""",
            (spec.plan_id, step_id, int(step["seq"]), step["route_level"],
             step["execution_mode"], step["task_type"], wanted_contract, "PENDING",
             int(step["budget"]["max_launches"])),
        )
        _event(conn, spec.plan_id, step_id, "STEP_REGISTERED",
               {"route_level": step["route_level"], "task_id": step["task_id"]}, ts)
    if commit:
        conn.commit()


def _event(conn, plan_id, step_id, event, detail=None, ts=None):
    conn.execute(
        "INSERT INTO plan_events (plan_id, step_id, event, detail, ts) VALUES (?,?,?,?,?)",
        (plan_id, step_id, event,
         json.dumps(detail or {}, ensure_ascii=False, sort_keys=True, default=str),
         ts or _now()),
    )


def record_event(conn, plan_id, step_id, event, detail=None, fence=None):
    if event.startswith("LAUNCH_"):
        raise PlanStateError("launch audit events must originate in budget operations")
    fence = _coerce_fence(fence)
    conn.execute("BEGIN IMMEDIATE")
    try:
        if fence["attempt_id"] is not None:
            _assert_step_fence(conn, plan_id, step_id, fence, running=False)
        else:
            _assert_scheduler_fence(conn, plan_id, fence)
        _event(conn, plan_id, step_id, event, detail)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def begin_running(conn, plan_id, detail=None, fence=None):
    """Atomically transition VALIDATED -> RUNNING under the scheduler fence.

    R17-C01: reading the plan status and writing RUNNING must be one locked
    operation.  Otherwise two schedulers can both pass a pre-check while a
    quarantine is being placed, or a late scheduler can overwrite
    RECOVERY_REQUIRED back to RUNNING and reopen the plan.
    """
    fence = _coerce_fence(fence)
    conn.execute("BEGIN IMMEDIATE")
    try:
        plan = _assert_scheduler_fence(conn, plan_id, fence)
        if plan["status"] == QUARANTINED_PLAN_STATUS:
            conn.rollback()
            raise PlanQuarantined(
                "plan %s is quarantined; manual reconciliation is required "
                "before it may run" % plan_id)
        conn.execute("UPDATE plans SET status='RUNNING', updated_at=? WHERE plan_id=?",
                     (_now(), plan_id))
        _event(conn, plan_id, None, "PLAN_STATUS", {"status": "RUNNING", "detail": detail})
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return get_plan(conn, plan_id)


def set_plan_status(conn, plan_id, status, detail=None, fence=None):
    """Persist plan status for the current scheduler."""
    fence = _coerce_fence(fence)
    conn.execute("BEGIN IMMEDIATE")
    try:
        plan = _assert_scheduler_fence(conn, plan_id, fence)
        # R17-C01: a scheduler must never overwrite a recovery quarantine back
        # to RUNNING.  begin_running is the only sanctioned VALIDATED->RUNNING
        # path; every other caller (including the B06 supervisor) is fenced.
        if status == "RUNNING" and plan["status"] == QUARANTINED_PLAN_STATUS:
            conn.rollback()
            raise PlanQuarantined(
                "plan %s is quarantined; it may not be set to RUNNING" % plan_id)
        conn.execute("UPDATE plans SET status=?, updated_at=? WHERE plan_id=?",
                     (status, _now(), plan_id))
        _event(conn, plan_id, None, "PLAN_STATUS", {"status": status, "detail": detail})
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _lease_duration(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError) as exc:
        raise PlanStateError("plan lease_seconds must be finite and > 0") from exc
    if not math.isfinite(seconds) or seconds <= 0:
        raise PlanStateError("plan lease_seconds must be finite and > 0")
    return seconds

def acquire_plan_lease(conn, plan_id, owner_token, lease_seconds):
    """Atomically take the single-writer scheduler lease and bump the epoch.

    Every acquisition (including an expired-lease takeover) increments
    ``plans.lease_epoch``.  All later step writes must present this epoch, so a
    worker from an older lease can never overwrite the new owner's state.
    """
    if not owner_token:
        raise PlanStateError("plan lease requires a non-empty owner token")
    seconds = _lease_duration(lease_seconds)
    if current_fence() is not None:
        raise FenceViolation("a worker cannot acquire a scheduler lease")
    conn.execute("BEGIN IMMEDIATE")
    try:
        now = time.time()
        expires = now + seconds
        plan = get_plan(conn, plan_id)
        if plan is None:
            raise PlanStateError("plan %s is not registered" % plan_id)
        current = plan["owner_token"]
        current_expiry = float(plan["lease_expires_at"] or 0.0)
        stolen = False
        if current and current_expiry > now:
            raise PlanLeaseConflict(
                "plan %s is already owned by %s until %.3f (now %.3f); "
                "two schedulers may not execute the same plan"
                % (plan_id, current, current_expiry, now)
            )
        stolen = bool(current and current != owner_token)
        old_epoch = int(plan["lease_epoch"] or 0)
        new_epoch = old_epoch + 1
        conn.execute(
            "UPDATE plans SET owner_token=?, lease_expires_at=?, lease_epoch=?, "
            "updated_at=? WHERE plan_id=?",
            (owner_token, expires, new_epoch, _now(), plan_id),
        )
        _event(conn, plan_id, None,
               "PLAN_LEASE_STOLEN" if stolen else "PLAN_LEASE_ACQUIRED", {
                   "owner_token": owner_token,
                   "lease_seconds": float(lease_seconds),
                   "expires_at_epoch": expires,
                   "lease_epoch": new_epoch,
                   "previous_owner": current,
                   "previous_expiry_epoch": current_expiry,
                   "previous_epoch": old_epoch,
               })
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"owner_token": owner_token, "expires_at_epoch": expires,
            "stolen": stolen, "epoch": new_epoch}


def renew_plan_lease(conn, plan_id, owner_token, lease_seconds, epoch=None):
    """Extend a live lease in its exact epoch; an expired lease stays expired."""
    seconds = _lease_duration(lease_seconds)
    fence = _coerce_fence({"owner_token": owner_token, "epoch": epoch})
    conn.execute("BEGIN IMMEDIATE")
    try:
        try:
            _assert_scheduler_fence(conn, plan_id, fence)
        except FenceViolation as exc:
            raise PlanLeaseConflict(str(exc)) from exc
        now = time.time()
        expires = now + seconds
        updated = conn.execute(
            """UPDATE plans SET lease_expires_at=?, updated_at=?
               WHERE plan_id=? AND lease_expires_at>?""",
            (expires, _now(), plan_id, now),
        )
        if updated.rowcount != 1:
            raise PlanLeaseConflict("lease expired before renewal")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return expires


def release_plan_lease(conn, plan_id, owner_token, epoch=None):
    """Clear only the same epoch, including cleanup after local expiry."""
    fence = _coerce_fence({"owner_token": owner_token, "epoch": epoch})
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            """UPDATE plans SET owner_token=NULL, lease_expires_at=0, updated_at=?
               WHERE plan_id=? AND owner_token=? AND lease_epoch=?""",
            (_now(), plan_id, fence["owner_token"], fence["epoch"]),
        )
        released = cur.rowcount == 1
        if released:
            _event(conn, plan_id, None, "PLAN_LEASE_RELEASED",
                   {"owner_token": owner_token, "epoch": epoch})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return released

def budget_invariants(conn, plan_id):
    """Read-only budget invariant check used by tests and the export."""
    plan = get_plan(conn, plan_id)
    steps = all_steps(conn, plan_id)
    violations = []
    if plan is None:
        return {"ok": False, "violations": ["plan is not registered"]}
    total = int(plan["total_launches"])
    used = int(plan["launches_used"])
    reserved = int(plan["launches_reserved"])
    if used < 0 or reserved < 0:
        violations.append("negative usage")
    if used + reserved > total:
        violations.append("plan overspent: used=%d reserved=%d total=%d"
                          % (used, reserved, total))
    if used != sum(row["launches_used"] for row in steps):
        violations.append("plan used total differs from step totals")
    if reserved != sum(row["launches_reserved"] for row in steps):
        violations.append("plan reserved total differs from step totals")
    for row in steps:
        if row["launches_used"] < 0 or row["launches_reserved"] < 0:
            violations.append("step %s has negative usage" % row["step_id"])
        if row["launches_used"] + row["launches_reserved"] > row["launches_cap"]:
            violations.append("step %s overspent" % row["step_id"])
    return {"ok": not violations, "violations": violations,
            "used": used, "reserved": reserved, "total": total}


def _update_step(conn, plan_id, step_id, status, fields):
    allowed = {"run_id", "artifact_path", "artifact_sha256", "verdict",
               "checks_json", "review_status", "review_evidence_path",
               "review_evidence_sha256", "reviewer", "reviewer_authentication",
               "error_code", "error_summary"}
    if status not in STEP_STATUSES:
        raise PlanStateError("unknown step status %r" % status)
    unknown = sorted(set(fields) - allowed)
    if unknown:
        raise PlanStateError("field(s) not updatable: %s" % unknown)
    assignments = ["status=?", "ended_at=?"]
    values = [status, _now()]
    for key, value in fields.items():
        if key == "checks_json" and value is not None and not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        assignments.append("%s=?" % key)
        values.append(value)
    conn.execute("UPDATE plan_steps SET " + ", ".join(assignments)
                 + " WHERE plan_id=? AND step_id=?", (*values, plan_id, step_id))


def set_step_status(conn, plan_id, step_id, status, fence=None, **fields):
    """Finish the exact RUNNING attempt under a live lease."""
    fence = _coerce_fence(fence)
    permitted = ("COMPLETED", "COMPLETED_REVIEW_REQUIRED", "FAILED", "BLOCKED", "UNCERTAIN")
    conn.execute("BEGIN IMMEDIATE")
    try:
        _, row = _assert_step_fence(conn, plan_id, step_id, fence)
        if status not in permitted:
            raise PlanStateError("worker may not transition to %s" % status)
        if row["launches_reserved"] and status != "UNCERTAIN":
            raise PlanStateError("unsettled launch requires UNCERTAIN")
        _update_step(conn, plan_id, step_id, status, fields)
        _event(conn, plan_id, step_id, "STEP_STATUS", {
            "status": status, "verdict": fields.get("verdict"),
            "artifact_sha256": fields.get("artifact_sha256"),
            "error_code": fields.get("error_code"),
            "fence_epoch": fence["epoch"], "attempt_id": fence["attempt_id"],
        })
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return get_step(conn, plan_id, step_id)


def block_pending_step(conn, plan_id, step_id, blockers, fence=None):
    """Scheduler-only transition for a step with an unmet dependency."""
    fence = _coerce_fence(fence)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _assert_scheduler_fence(conn, plan_id, fence)
        row = get_step(conn, plan_id, step_id)
        if row is None or row["status"] != "PENDING" or row["start_token"]:
            conn.rollback()
            return False
        _update_step(conn, plan_id, step_id, "BLOCKED_BY_DEPENDENCY", {
            "error_code": "DEPENDENCY_NOT_SATISFIED",
            "error_summary": "unsatisfied dependencies: %s" % blockers,
            "review_status": "NOT_APPLICABLE",
        })
        _event(conn, plan_id, step_id, "STEP_BLOCKED_BY_DEPENDENCY", {"blocking": blockers})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return True


def record_manual_result(conn, plan_id, step_id, *, expected_step, expected_plan_sha256,
                         status, event, detail, by, reason, **fields):
    """CAS for reviewed or revalidated results under explicit operator authority."""
    if status == "ACCEPTED" or event in ("CONTENT_ACCEPTED", "REVALIDATED_EXISTING_EVIDENCE"):
        raise PlanStateError("AUTHORITY_EVIDENCE_UNAVAILABLE: acceptance or unverified revalidation is blocked")
    transition = {
        "CONTENT_ACCEPTED": (("COMPLETED_REVIEW_REQUIRED",), ("ACCEPTED",)),
        "CONTENT_REJECTED": (("COMPLETED_REVIEW_REQUIRED",), ("FAILED",)),
        "REVALIDATED_EXISTING_EVIDENCE": (
            ("FAILED", "BLOCKED", "COMPLETED", "COMPLETED_REVIEW_REQUIRED"),
            ("COMPLETED", "COMPLETED_REVIEW_REQUIRED"),
        ),
    }.get(event)
    if not transition or status not in transition[1]:
        raise PlanStateError("unknown manual result operation")
    conn.execute("BEGIN IMMEDIATE")
    try:
        plan = _assert_manual(conn, plan_id, by, reason)
        row = get_step(conn, plan_id, step_id)
        if (row is None or row != expected_step or row["status"] not in transition[0]
                or row["launches_reserved"]
                or plan["plan_sha256"] != expected_plan_sha256):
            raise PlanStateError("step or plan changed before manual result commit")
        _update_step(conn, plan_id, step_id, status, fields)
        _event(conn, plan_id, step_id, event, {**detail, "by": by, "reason": reason})
        if event == "CONTENT_REJECTED":
            conn.execute("UPDATE plans SET status='PARTIAL_BLOCKED', updated_at=? WHERE plan_id=?",
                         (_now(), plan_id))
        elif event == "CONTENT_ACCEPTED":
            remaining = conn.execute(
                "SELECT status FROM plan_steps WHERE plan_id=?", (plan_id,)).fetchall()
            if all(item["status"] in ("COMPLETED", "ACCEPTED") for item in remaining):
                conn.execute("UPDATE plans SET status='COMPLETED', updated_at=? WHERE plan_id=?",
                             (_now(), plan_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return get_step(conn, plan_id, step_id)


def _sha256_file(path):
    with open(path, "rb") as stream:
        return hashlib.sha256(stream.read()).hexdigest()


def project_trusted_review_outbox(conn, outbox_record, *, token=None, by, reason,
                                  crash_hook=None):
    """Project a *verified* reviewer-service envelope into PlanStore.

    A plain dict (or any object that is not a live verifier token) is rejected:
    this closes the A3.1 attack where a caller invoked this public function
    directly with a forged ACCEPTED record.  The token can only be minted by
    ``trusted_acceptance`` after it verified the service signature and re-read
    PlanStore, Ledger, the artifact bytes and the review evidence.

    Two databases never share one transaction.  The service record/outbox/nonce
    commit first; this projection is idempotent and commits its own receipt
    together with the step mutation; an interrupted projection leaves the
    outbox pending and is safely replayed.
    """
    from acceptance_provenance import canonical_json, is_trusted_projection
    from observation_integration import (
        ProjectionOutcomeUnknown, build_observation_payload,
        write_observation_in_transaction)
    if not is_trusted_projection(token):
        raise PlanStateError(
            "ACCEPTANCE_BLOCKED [UNVERIFIED_PROJECTION]: trusted review projection "
            "requires a token minted by the independent verifier")
    if not isinstance(outbox_record, dict) or not isinstance(outbox_record.get("projection"), dict):
        raise PlanStateError("trusted review outbox record is malformed")
    projection = outbox_record["projection"]
    outbox_id = outbox_record.get("outbox_id")
    if not isinstance(outbox_id, str) or not outbox_id.strip():
        raise PlanStateError("trusted review outbox id is required")
    if outbox_id != token.outbox_id:
        raise PlanStateError("outbox id differs from the verified envelope")
    if outbox_record.get("envelope_sha256") != token.envelope_sha256:
        raise PlanStateError("outbox envelope digest differs from the verified envelope")
    if outbox_record.get("identity_level") != token.identity_level:
        raise PlanStateError("outbox identity level differs from the verified envelope")
    if token.identity_level not in ("OS_VERIFIED", "TEST_ONLY"):
        raise PlanStateError(
            "ACCEPTANCE_BLOCKED [INDEPENDENT_IDENTITY_NOT_VERIFIED]: "
            "identity level is %r" % token.identity_level)
    if token.purpose == "PRODUCTION" and token.identity_level != "OS_VERIFIED":
        raise PlanStateError(
            "ACCEPTANCE_BLOCKED [INDEPENDENT_IDENTITY_NOT_VERIFIED]: production "
            "acceptance requires an OS-verified reviewer service")
    if token.purpose not in ("PRODUCTION", "TEST_ONLY"):
        raise PlanStateError("ACCEPTANCE_BLOCKED [PURPOSE_INVALID]")

    payload_sha = hashlib.sha256(canonical_json({
        "outbox_id": outbox_id, "envelope_sha256": token.envelope_sha256,
        "projection": projection,
        # RC1: the receipt is bound to the authoritative Host facts, so a
        # replay that would swap the underlying fact chain cannot reuse it.
        "authority_binding_sha256": getattr(token, "authority_binding_sha256", ""),
        "launch_fact_sha256": getattr(token, "launch_fact_sha256", ""),
        "outcome_fact_sha256": getattr(token, "outcome_fact_sha256", ""),
        "grant_sha256": getattr(token, "grant_sha256", ""),
        "attestation_sha256": getattr(token, "attestation_sha256", ""),
        "reviewer_evidence_sha256": getattr(token, "reviewer_evidence_sha256", ""),
        "review_conclusion_sha256": getattr(token, "review_conclusion_sha256", ""),
    }).encode("utf-8")).hexdigest()
    conn.execute("BEGIN IMMEDIATE")
    try:
        receipt = conn.execute("SELECT * FROM trusted_review_projection_receipts "
                               "WHERE outbox_id=?", (outbox_id,)).fetchone()
        if receipt:
            if (receipt["payload_sha256"] != payload_sha
                    or receipt["envelope_sha256"] != token.envelope_sha256):
                raise PlanStateError("outbox id was replayed with a different verified payload")
            conn.commit()
            return get_step(conn, projection["plan_id"], projection["step_id"])
        fields = ("plan_id", "step_id", "attempt_id", "run_id", "plan_sha256",
                  "artifact_sha256", "conclusion", "reviewer_subject",
                  "producer_subject", "finding_set_sha256")
        if any(projection.get(field) != outbox_record.get(field) for field in fields):
            raise PlanStateError("identity service outbox bindings differ from its review record")
        for field in fields:
            if projection.get(field) != getattr(token, field):
                raise PlanStateError("projection %s differs from the verified token" % field)
        if projection.get("artifact_copy_sha256") != token.artifact_copy_sha256:
            raise PlanStateError("projection artifact copy digest differs from the token")
        if projection.get("finding_ids") is not None:
            recomputed = hashlib.sha256(canonical_json(
                list(projection["finding_ids"])).encode("utf-8")).hexdigest()
            if recomputed != token.finding_set_sha256:
                raise PlanStateError("finding set differs from the verified finding hash")
        copy_path = token.artifact_copy_path
        if not isinstance(copy_path, str) or not os.path.isfile(copy_path):
            raise PlanStateError("verified artifact copy is missing")
        if _sha256_file(copy_path) != token.artifact_copy_sha256:
            raise PlanStateError("verified artifact copy changed after verification")
        evidence_path = projection.get("review_evidence_path")
        if evidence_path:
            if not os.path.isfile(evidence_path) or \
                    _sha256_file(evidence_path) != token.review_evidence_sha256:
                raise PlanStateError("verified review evidence copy changed after verification")
        raw_reviewer = getattr(token, "reviewer_evidence_path", "")
        if raw_reviewer:
            if not os.path.isfile(raw_reviewer) or \
                    _sha256_file(raw_reviewer) != token.reviewer_evidence_sha256:
                raise PlanStateError("raw reviewer signed evidence copy changed after verification")
            if int(os.path.getsize(raw_reviewer)) != int(
                    getattr(token, "reviewer_evidence_size", 0) or 0):
                raise PlanStateError("raw reviewer evidence size differs from the token")
        if token.purpose != "TEST_ONLY" and not raw_reviewer:
            raise PlanStateError("production acceptance has no raw reviewer evidence binding")
        if getattr(token, "review_conclusion_sha256", ""):
            conclusion_path = getattr(token, "review_conclusion_path", "")
            if not conclusion_path or not os.path.isfile(conclusion_path) or \
                    _sha256_file(conclusion_path) != token.review_conclusion_sha256:
                raise PlanStateError("signed review conclusion copy changed after verification")
        attestation_copy = getattr(token, "attestation_copy_path", "")
        if token.attestation_sha256:
            if not attestation_copy or not os.path.isfile(attestation_copy) or \
                    _sha256_file(attestation_copy) != token.attestation_sha256:
                raise PlanStateError("raw attestation copy changed after verification")

        plan_id, step_id = projection["plan_id"], projection["step_id"]
        plan = _assert_manual(conn, plan_id, by, reason)
        row = get_step(conn, plan_id, step_id)
        synthetic = bool(projection.get("synthetic_run"))
        run_matches = bool(row and row["run_id"] == projection["run_id"])
        if row and row["run_id"] is None and synthetic and token.purpose == "TEST_ONLY" \
                and str(projection["run_id"]).startswith("TEST_ONLY-"):
            run_matches = True
        if synthetic and token.purpose != "TEST_ONLY":
            raise PlanStateError("ACCEPTANCE_BLOCKED [SYNTHETIC_RUN_IN_PRODUCTION]")
        if (not row or row["status"] != "COMPLETED_REVIEW_REQUIRED"
                or row["attempt_id"] != projection["attempt_id"]
                or not run_matches
                or row["artifact_sha256"] != projection["artifact_sha256"]
                or plan["plan_sha256"] != projection["plan_sha256"]
                or row["launches_reserved"]):
            raise PlanStateError("PlanStore state differs from trusted review outbox bindings: "
                                 "status=%r step_attempt=%r/%r step_run=%r/%r artifact=%r/%r "
                                 "plan_hash=%r/%r reserved=%r" % (
                                     row["status"] if row else None,
                                     row["attempt_id"] if row else None, projection["attempt_id"],
                                     row["run_id"] if row else None, projection["run_id"],
                                     row["artifact_sha256"] if row else None,
                                     projection["artifact_sha256"],
                                     plan["plan_sha256"], projection["plan_sha256"],
                                     row["launches_reserved"] if row else None))
        conclusion = projection["conclusion"]
        if conclusion not in ("ACCEPTED", "REJECTED"):
            raise PlanStateError("trusted review conclusion is invalid")
        if conclusion != token.conclusion:
            raise PlanStateError("projection conclusion differs from the verified token")
        authentication = ("ED25519_OS_VERIFIED" if token.identity_level == "OS_VERIFIED"
                          else "ED25519_TEST_ONLY")
        status = "ACCEPTED" if conclusion == "ACCEPTED" else "FAILED"
        event = "CONTENT_ACCEPTED" if conclusion == "ACCEPTED" else "CONTENT_REJECTED"
        detail = {"outbox_id": outbox_id, "reviewer": projection["reviewer_subject"],
                  "producer": projection["producer_subject"], "finding_ids": projection["finding_ids"],
                  "synthetic_run": synthetic,
                  "finding_set_sha256": projection["finding_set_sha256"],
                  "review_evidence_path": projection["review_evidence_path"],
                  "review_evidence_sha256": projection["review_evidence_sha256"],
                  "artifact_sha256": projection["artifact_sha256"],
                  "artifact_copy_path": copy_path,
                  "artifact_copy_sha256": token.artifact_copy_sha256,
                  "reviewer_evidence_path": getattr(token, "reviewer_evidence_path", ""),
                  "reviewer_evidence_size": getattr(token, "reviewer_evidence_size", 0),
                  "review_conclusion_sha256": getattr(token, "review_conclusion_sha256", ""),
                  "review_conclusion_path": getattr(token, "review_conclusion_path", ""),
                  "review_policy_sha256": getattr(token, "review_policy_sha256", ""),
                  "envelope_sha256": token.envelope_sha256,
                  "identity_level": token.identity_level,
                  "purpose": token.purpose,
                  "reviewer_authentication": authentication,
                  "authority_basis": "SIGNED_SERVICE_ENVELOPE_AND_INDEPENDENT_AUTHORITY_READ"}
        nonce_receipt = conn.execute(
            "SELECT * FROM trusted_review_nonce_receipts WHERE issuer=? AND audience=? AND nonce=?",
            (token.issuer, token.audience, token.nonce)).fetchone()
        if nonce_receipt and nonce_receipt["envelope_sha256"] != token.envelope_sha256:
            raise PlanStateError("NONCE_REPLAY_REJECTED: nonce binds another envelope")
        if not nonce_receipt:
            conn.execute(
                "INSERT INTO trusted_review_nonce_receipts(issuer,audience,nonce,envelope_sha256,"
                "outbox_id,consumed_at) VALUES(?,?,?,?,?,?)",
                (token.issuer, token.audience, token.nonce, token.envelope_sha256,
                 outbox_id, _now()))
        _update_step(conn, plan_id, step_id, status, {
            "review_status": conclusion, "review_evidence_path": projection["review_evidence_path"],
            "review_evidence_sha256": projection["review_evidence_sha256"],
            "reviewer": projection["reviewer_subject"],
            "reviewer_authentication": authentication,
            "error_code": "CONTENT_REJECTED" if conclusion == "REJECTED" else None,
            "error_summary": reason if conclusion == "REJECTED" else None,
        })
        _event(conn, plan_id, step_id, event, {**detail, "by": by, "reason": reason})
        if conclusion == "REJECTED":
            conn.execute("UPDATE plans SET status='PARTIAL_BLOCKED',updated_at=? WHERE plan_id=?",
                         (_now(), plan_id))
        else:
            remaining = conn.execute("SELECT status FROM plan_steps WHERE plan_id=?", (plan_id,)).fetchall()
            if all(item["status"] in ("COMPLETED", "ACCEPTED") for item in remaining):
                conn.execute("UPDATE plans SET status='COMPLETED', updated_at=? WHERE plan_id=?",
                             (_now(), plan_id))
        # The observation is part of the SAME transaction as the ACCEPTED step
        # and this receipt.  A crash before COMMIT leaves all three absent; a
        # crash after COMMIT leaves all three recoverable from disk.
        observation = build_observation_payload(
            token=token, projection=projection, row=row, by=by, reason=reason)
        write_observation_in_transaction(conn, observation)
        conn.execute("""INSERT INTO trusted_review_projection_receipts
            (outbox_id,payload_sha256,plan_id,step_id,attempt_id,run_id,projected_at,
             envelope_sha256,identity_level,issuer,audience,consumer_id,
             attestation_sha256,launch_fact_sha256,outcome_fact_sha256,
             authority_version,namespace,protocol_schema_version,business_revision,
             grant_id,grant_sha256,grant_signed_sha256,authority_binding_sha256,
             host_instance_id,host_key_id,grant_consumed_at,
             projection_binding_sha256,reviewer_evidence_signer_key_id,
             service_instance_sha256,launch_projection_sha256,
             outcome_projection_sha256,reviewer_evidence_sha256,
             reviewer_evidence_path,reviewer_evidence_size,
             review_conclusion_sha256,review_conclusion_path,
             review_policy_sha256,review_conclusion_value,attestation_copy_path,gate_id)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (outbox_id, payload_sha, plan_id, step_id, projection["attempt_id"],
                      projection["run_id"], _now(), token.envelope_sha256, token.identity_level,
                      token.issuer, token.audience, "agenthub-plan-review",
                      observation["attestation_sha256"], observation["launch_fact_sha256"],
                      observation["outcome_fact_sha256"], observation["authority_version"],
                      observation["namespace"], observation["protocol_schema_version"],
                      observation["business_revision"],
                      observation.get("grant_id", ""),
                      observation.get("grant_sha256", ""),
                      observation.get("grant_signed_sha256", ""),
                      observation["authority_binding_sha256"],
                      observation.get("host_instance_id", ""),
                      observation.get("host_key_id", ""),
                      observation.get("grant_consumed_at", ""),
                      observation["projection_binding_sha256"],
                      observation.get("reviewer_evidence_signer_key_id", ""),
                      observation.get("service_instance_sha256", ""),
                      observation["launch_projection_sha256"],
                      observation["outcome_projection_sha256"],
                      observation.get("reviewer_evidence_sha256", ""),
                      observation.get("reviewer_evidence_path", ""),
                      int(observation.get("reviewer_evidence_size", 0) or 0),
                      observation.get("review_conclusion_sha256", ""),
                      observation.get("review_conclusion_path", ""),
                      observation.get("review_policy_sha256", ""),
                      observation.get("review_conclusion", ""),
                      observation.get("attestation_copy_path", ""),
                      observation.get("gate_id", "")))
        if crash_hook is not None:
            crash_hook("BEFORE_COMMIT")
        conn.commit()
        if crash_hook is not None:
            try:
                crash_hook("AFTER_COMMIT_BEFORE_RETURN")
            except Exception as exc:
                # COMMIT already returned; the caller cannot know whether the
                # response was lost.  Never report a clean failure or retry.
                raise ProjectionOutcomeUnknown(
                    "acceptance committed but the response was lost") from exc
        return get_step(conn, plan_id, step_id)
    except Exception:
        conn.rollback()
        raise

def human_review_result(conn, plan_id, step_id, *, expected_step, expected_plan_sha256,
                        artifact_root, decision, by, reason, source, confirmation_id, evidence=None):
    """Consume a local operator confirmation in the plan database, not identity proof."""
    if decision not in ("ACCEPT", "REJECT") or source != "LOCAL_CLI":
        raise PlanStateError("human confirmation requires a local CLI decision")
    if not all(isinstance(x, str) and x.strip() for x in (by, reason, confirmation_id)):
        raise PlanStateError("operator, reason and confirmation are required")
    conn.execute("BEGIN IMMEDIATE")
    try:
        plan = _assert_manual(conn, plan_id, by, reason)
        row = get_step(conn, plan_id, step_id)
        if (not row or row != expected_step or row["status"] != "COMPLETED_REVIEW_REQUIRED"
                or row["launches_reserved"] or not row["attempt_id"]
                or plan["plan_sha256"] != expected_plan_sha256):
            raise PlanStateError("plan, attempt or step changed before human confirmation")
        if decision == "ACCEPT" and json.loads(plan["contract_json"] or "{}").get("remediation"):
            raise PlanStateError("manual remediation requires a bound revalidation chain")
        checks = json.loads(row["checks_json"] or "[]")
        if decision == "ACCEPT" and (not checks or any(c.get("ok") is not True for c in checks)):
            raise PlanStateError("successful objective checks are required")
        if not plan["artifact_root"] or os.path.realpath(artifact_root) != plan["artifact_root"]:
            raise PlanStateError("artifact root is not bound to this plan")
        root = plan["artifact_root"]
        artifact_path = os.path.abspath(os.path.join(root, row["artifact_path"] or ""))
        if (os.path.commonpath([root, os.path.realpath(artifact_path)]) != root
                or os.path.islink(artifact_path) or not os.path.isfile(artifact_path)):
            raise PlanStateError("bound artifact is missing or escaped its root")
        with open(artifact_path, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        if digest != row["artifact_sha256"]:
            raise PlanStateError("artifact changed before confirmation")
        if (not isinstance(evidence, dict)
                or any(evidence.get(k) != v for k, v in
                       (("plan_id", plan_id), ("step_id", step_id),
                        ("attempt_id", row["attempt_id"]), ("artifact_sha256", digest),
                        ("conclusion", decision)))
                or not isinstance(evidence.get("review_note"), str)
                or not evidence["review_note"].strip()
                or not isinstance(evidence.get("findings"), list)
                or any(not isinstance(f, str) or not f.strip() for f in evidence["findings"])
                or (decision == "ACCEPT" and evidence["findings"])
                or (decision == "REJECT" and not evidence["findings"])):
            raise PlanStateError("bound review evidence, conclusion and findings are required")
        evidence_json = _canonical(evidence)
        evidence_sha = hashlib.sha256(evidence_json.encode("utf-8")).hexdigest()
        conn.execute("INSERT INTO human_confirmations VALUES (?,?,?,?,?,?)",
                     (confirmation_id, plan_id, step_id, row["attempt_id"], decision, _now()))
        status = "HUMAN_ACCEPTED" if decision == "ACCEPT" else "FAILED"
        _update_step(conn, plan_id, step_id, status, {
            "review_status": "HUMAN_ACCEPTED_UNTRUSTED" if decision == "ACCEPT" else "REJECTED",
            "reviewer": by, "reviewer_authentication": "IDENTITY_NOT_VERIFIED",
            "review_evidence_sha256": evidence_sha,
            "error_code": None if decision == "ACCEPT" else "CONTENT_REJECTED",
            "error_summary": None if decision == "ACCEPT" else reason,
        })
        _event(conn, plan_id, step_id, "HUMAN_" + decision, {
            "confirmation_id": confirmation_id, "source": source, "operator": by,
            "reason": reason, "identity": "IDENTITY_NOT_VERIFIED",
            "plan_sha256": plan["plan_sha256"], "plan_version": plan["plan_version"],
            "attempt_id": row["attempt_id"], "attempt_count": row["attempt_count"],
            "run_id": row["run_id"], "artifact_sha256": digest, "checks": checks,
            "review_evidence": evidence, "review_evidence_sha256": evidence_sha,
        })
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return get_step(conn, plan_id, step_id)


def try_start_step(conn, plan_id, step_id, owner_token, epoch=None, attempt_id=None):
    """CAS start claim: exactly one attempt may turn PENDING into RUNNING.

    The claim requires the live scheduler epoch and establishes one attempt ID.
    """
    fence = _coerce_fence({"owner_token": owner_token, "epoch": epoch})
    ts = _now()
    attempt_id = attempt_id or ("att-" + uuid.uuid4().hex)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _assert_scheduler_fence(conn, plan_id, fence)
        # R17-C01 hard gate: no step of a quarantined plan may be claimed by
        # any scheduler generation, even one holding a freshly acquired lease.
        # This is the lowest common gate for PlanRunner, B06 supervisor and
        # any other caller of the start CAS.
        current = get_plan(conn, plan_id)
        if current["status"] == QUARANTINED_PLAN_STATUS:
            raise StepCasConflict(
                "plan %s is quarantined for manual recovery; no step may start "
                "until an operator clears the quarantine" % plan_id)
        if conn.execute(
            "SELECT 1 FROM plan_events WHERE plan_id=? AND step_id=? AND event='STEP_STARTED' "
            "AND json_extract(detail, '$.attempt_id')=?",
            (plan_id, step_id, attempt_id),
        ).fetchone():
            raise StepCasConflict("attempt id has already been used")
        row = get_step(conn, plan_id, step_id)
        if row is None:
            raise PlanStateError("no step row for %s/%s" % (plan_id, step_id))
        try:
            contract = json.loads(row["contract_json"] or "{}")
            dependencies = contract["dependencies"]
            if not isinstance(dependencies, list):
                raise ValueError("invalid dependency contract")
        except (ValueError, TypeError, KeyError) as exc:
            raise StepCasConflict("missing or invalid dependency contract") from exc
        for dependency_id in dependencies:
            dep = get_step(conn, plan_id, dependency_id)
            if dep is None or not dependency_satisfied(contract, dependency_id, dep["status"]):
                raise StepCasConflict("dependency %s is not satisfied" % dependency_id)
        cur = conn.execute(
            """UPDATE plan_steps
               SET status='RUNNING', start_token=?, attempt_count=attempt_count+1,
                   owner_token=?, fence_epoch=?, attempt_id=?,
                   launch_run_id=NULL, launch_phase=NULL, launch_pid=NULL,
                   started_at=?, ended_at=NULL
               WHERE plan_id=? AND step_id=?
                 AND status IN ('PENDING','BLOCKED_BY_DEPENDENCY')
                 AND (start_token IS NULL OR start_token='')
                 AND launches_reserved=0""",
            (attempt_id, owner_token, int(epoch or 0), attempt_id,
             ts, plan_id, step_id),
        )
        if cur.rowcount != 1:
            raise StepCasConflict(
                "step %s is not startable (status=%s, start_token=%r); another "
                "attempt already claimed it" % (step_id, row["status"], row["start_token"])
            )
        row = get_step(conn, plan_id, step_id)
        _event(conn, plan_id, step_id, "STEP_STARTED", {
            "owner_token": owner_token,
            "attempt": int(row["attempt_count"]),
            "attempt_id": attempt_id,
            "fence_epoch": int(epoch or 0),
            "started_at": ts,
            "cas": "PENDING->RUNNING",
        })
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return row


def mark_step_started(conn, plan_id, step_id, *, owner_token=None, epoch=None):
    """Compatibility spelling for a fenced start claim."""
    return try_start_step(conn, plan_id, step_id, owner_token, epoch=epoch)

def reset_step_for_retry(conn, plan_id, step_id, by, reason):
    """CAS reset FAILED/BLOCKED -> PENDING for one explicit manual retry.

    Historical launch counts and attempt_count are preserved; the previous
    start token is cleared so exactly one new claim can be taken.
    """
    ts = _now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        plan = _assert_manual(conn, plan_id, by, reason)
        row = get_step(conn, plan_id, step_id)
        if row is None:
            raise PlanStateError("no step row for %s/%s" % (plan_id, step_id))
        if row["launches_reserved"]:
            raise PlanStateError("an unsettled launch must be reconciled before retry")
        if row.get("review_status") == "REJECTED" or row.get("error_code") == "CONTENT_REJECTED":
            raise PlanStateError("content rejection requires a separate bounded remediation plan")
        if row["launches_cap"] and (
                row["launches_used"] >= row["launches_cap"]
                or plan["launches_used"] + plan["launches_reserved"] >= plan["total_launches"]):
            raise PlanStateError("no launch budget remains for retry")
        cur = conn.execute(
            """UPDATE plan_steps
               SET status='PENDING', start_token=NULL, started_at=NULL, ended_at=NULL,
                   owner_token=NULL, fence_epoch=0, attempt_id=NULL,
                   run_id=NULL, launch_run_id=NULL, launch_phase=NULL, launch_pid=NULL,
                   verdict='MANUAL_RETRY_AUTHORIZED', error_code=NULL, error_summary=NULL
               WHERE plan_id=? AND step_id=? AND status IN ('FAILED','BLOCKED')""",
            (plan_id, step_id),
        )
        if cur.rowcount != 1:
            raise PlanStateError(
                "step %s is %s; only FAILED/BLOCKED may be reset for retry"
                % (step_id, row["status"])
            )
        _event(conn, plan_id, step_id, "MANUAL_RETRY_AUTHORIZED", {
            "by": by, "reason": reason, "previous_status": row["status"],
            "previous_error_code": row["error_code"],
            "attempt_count": int(row["attempt_count"]),
            "launches_used": int(row["launches_used"]),
        }, ts)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return get_step(conn, plan_id, step_id)


def stale_running_steps(conn, plan_id):
    """Steps left RUNNING by a previous scheduler process (no local owner)."""
    return [_row(r) for r in conn.execute(
        "SELECT * FROM plan_steps WHERE plan_id=? AND status='RUNNING' "
        "ORDER BY seq", (plan_id,)
    ).fetchall()]


def recover_stale_step(conn, plan_id, step_id, by, reason):
    """Explicit human recovery: orphaned RUNNING -> UNCERTAIN, never replay.

    A reservation created before the crash stays reserved: the operator must
    reconcile whether the process really started.  The start token is kept as
    audit evidence and the step cannot be started again automatically.
    """
    if not by or not reason:
        raise PlanStateError("stale-step recovery requires by and reason")
    ts = _now()
    conn.execute("BEGIN IMMEDIATE")
    try:
        plan = _assert_manual(conn, plan_id, by, reason)
        row = get_step(conn, plan_id, step_id)
        if row is None:
            raise PlanStateError("no step row for %s/%s" % (plan_id, step_id))
        old_epoch = int(plan["lease_epoch"] or 0)
        new_epoch = old_epoch + 1
        cur = conn.execute(
            """UPDATE plan_steps
               SET status='UNCERTAIN', ended_at=?, verdict='UNCERTAIN',
                   run_id=COALESCE(launch_run_id, run_id),
                   error_code='ORPHANED_RUNNING_REQUIRES_RECONCILE',
                   error_summary=?
               WHERE plan_id=? AND step_id=? AND status='RUNNING'""",
            (ts, "scheduler process ended while this step was RUNNING; manual "
                 "reconcile required, automatic replay forbidden",
             plan_id, step_id),
        )
        if cur.rowcount != 1:
            raise PlanStateError(
                "step %s is %s; only an orphaned RUNNING step can be recovered"
                % (step_id, row["status"])
            )
        # Invalidate every worker still holding the old epoch before exposing
        # the UNCERTAIN result.  Clearing the owner also makes the plan
        # available to a later scheduler under a fresh epoch.
        conn.execute(
            "UPDATE plans SET lease_epoch=?, owner_token=NULL, lease_expires_at=0, "
            "updated_at=? WHERE plan_id=?",
            (new_epoch, ts, plan_id),
        )
        _event(conn, plan_id, step_id, "ORPHANED_RUN_RECOVERED", {
            "by": by, "reason": reason,
            "previous_status": "RUNNING",
            "start_token": row["start_token"],
            "attempt_id": row["attempt_id"],
            "previous_epoch": old_epoch,
            "new_epoch": new_epoch,
            "launches_reserved": int(row["launches_reserved"]),
            "launches_used": int(row["launches_used"]),
        }, ts)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return get_step(conn, plan_id, step_id)


def reserve_launch(conn, plan_id, step_id, fence=None, *, run_id=None):
    """Reserve one launch for the exact RUNNING attempt."""
    fence = _coerce_fence(fence)
    if not isinstance(run_id, str) or not run_id.strip():
        raise PlanStateError("launch reservation requires a run_id")
    conn.execute("BEGIN IMMEDIATE")
    try:
        plan, step = _assert_step_fence(conn, plan_id, step_id, fence)
        total = int(plan["total_launches"])
        used = int(plan["launches_used"])
        reserved = int(plan["launches_reserved"])
        cap = int(step["launches_cap"])
        step_used = int(step["launches_used"])
        step_reserved = int(step["launches_reserved"])
        if used + reserved >= total:
            raise PlanBudgetExhausted(
                "plan budget exhausted: used=%d reserved=%d total=%d" % (used, reserved, total))
        if step_used + step_reserved >= cap:
            raise PlanBudgetExhausted(
                "step budget exhausted for %s: used=%d reserved=%d cap=%d"
                % (step_id, step_used, step_reserved, cap))
        if step["launch_phase"] is not None or step_reserved:
            raise PlanStateError("attempt already allocated a launch")
        conn.execute(
            "UPDATE plans SET launches_reserved=launches_reserved+1, updated_at=? WHERE plan_id=?",
            (_now(), plan_id))
        conn.execute(
            """UPDATE plan_steps SET launches_reserved=launches_reserved+1,
               launch_run_id=?, launch_phase='RESERVED', launch_pid=NULL
               WHERE plan_id=? AND step_id=?""",
            (run_id, plan_id, step_id))
        amounts = {"plan_used": used, "plan_reserved": reserved + 1, "total": total,
                   "step_used": step_used, "step_reserved": step_reserved + 1, "step_cap": cap}
        _event(conn, plan_id, step_id, "LAUNCH_RESERVED",
               {**amounts, "run_id": run_id, "attempt_id": fence["attempt_id"]})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return amounts


def record_launch_intent(conn, plan_id, step_id, run_id, fence=None):
    """Persist authorization to cross the SQLite-to-process boundary."""
    fence = _coerce_fence(fence)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _, row = _assert_step_fence(conn, plan_id, step_id, fence)
        if (row["launch_run_id"] != run_id or row["launch_phase"] != "RESERVED"
                or row["launches_reserved"] != 1):
            raise PlanStateError("launch intent requires this attempt's pending reservation")
        conn.execute(
            "UPDATE plan_steps SET launch_phase='INTENT' WHERE plan_id=? AND step_id=?",
            (plan_id, step_id))
        _event(conn, plan_id, step_id, "LAUNCH_INTENT", {
            "run_id": run_id, "attempt_id": fence["attempt_id"],
            "lease_epoch": fence["epoch"],
        })
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def authorize_process_start(conn, plan_id, step_id, run_id, fence=None):
    """Recheck the live attempt and recorded intent at the process boundary."""
    fence = _coerce_fence(fence)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _, row = _assert_step_fence(conn, plan_id, step_id, fence)
        if (row["launch_run_id"] != run_id or row["launch_phase"] != "INTENT"
                or row["launches_reserved"] != 1):
            raise PlanStateError("no live launch intent for this run")
    finally:
        conn.rollback()


def read_launch_confirmation(conn, plan_id, step_id, attempt_id, run_id):
    """Read the persisted positive launch fact for one attempt."""
    row = conn.execute(
        """SELECT detail FROM plan_events WHERE plan_id=? AND step_id=?
           AND event='LAUNCH_CONFIRMED'
           AND json_extract(detail, '$.attempt_id')=?
           AND json_extract(detail, '$.run_id')=? ORDER BY id DESC LIMIT 1""",
        (plan_id, step_id, attempt_id, run_id),
    ).fetchone()
    return json.loads(row["detail"]) if row else None


def _settle_launch(conn, plan_id, step_id, row, *, started, pid=None):
    used = int(started)
    plan = conn.execute(
        """UPDATE plans SET launches_reserved=launches_reserved-1,
           launches_used=launches_used+?, updated_at=?
           WHERE plan_id=? AND launches_reserved>0""",
        (used, _now(), plan_id))
    step = conn.execute(
        """UPDATE plan_steps SET launches_reserved=launches_reserved-1,
           launches_used=launches_used+?, launch_phase=?, launch_pid=?
           WHERE plan_id=? AND step_id=? AND launches_reserved>0""",
        (used, ("CONFIRMED" if started else "RELEASED") if row["launches_reserved"] == 1
         else row["launch_phase"], pid, plan_id, step_id))
    if plan.rowcount != 1 or step.rowcount != 1:
        raise PlanStateError("missing reservation for %s/%s" % (plan_id, step_id))


def _is_pid(pid):
    return type(pid) is int and pid > 0


def confirm_launch(conn, plan_id, step_id, fence=None, *, run_id=None, pid=None,
                   source=None, proof=None):
    """Record a positive start fact and consume budget within one transaction."""
    fence = _coerce_fence(fence)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _, row = _assert_step_fence(conn, plan_id, step_id, fence)
        if (not run_id or run_id != row["launch_run_id"] or row["launch_phase"] != "INTENT"
                or row["launches_reserved"] != 1):
            raise PlanStateError("launch confirmation requires this attempt's recorded intent")
        if not _is_pid(pid) or not source:
            raise PlanStateError("launch confirmation requires a positive PID and fact source")
        _settle_launch(conn, plan_id, step_id, row, started=True, pid=pid)
        _event(conn, plan_id, step_id, "LAUNCH_CONFIRMED", {
            "run_id": run_id, "attempt_id": fence["attempt_id"], "fence_epoch": fence["epoch"],
            "pid": pid, "source": source, "proof": proof,
        })
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def release_launch(conn, plan_id, step_id, reason, fence=None, *, run_id=None,
                   start_prevented=False):
    """Return a reservation with positive evidence that no process started."""
    fence = _coerce_fence(fence)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _, row = _assert_step_fence(conn, plan_id, step_id, fence)
        if (not run_id or run_id != row["launch_run_id"] or row["launches_reserved"] != 1
                or not (row["launch_phase"] == "RESERVED"
                        or (row["launch_phase"] == "INTENT" and start_prevented is True))):
            raise PlanStateError("cannot release this attempt's unresolved launch")
        _settle_launch(conn, plan_id, step_id, row, started=False)
        _event(conn, plan_id, step_id, "LAUNCH_RELEASED", {
            "reason": reason, "run_id": run_id, "attempt_id": fence["attempt_id"],
            "fence_epoch": fence["epoch"], "start_prevented": start_prevented,
        })
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def reconcile_launch_budget(conn, plan_id, step_id, *, attempt_id, run_id,
                            started, by, reason, evidence, pid=None):
    """Settle one orphaned reservation after operator review; preserve step status."""
    if type(started) is not bool or not str(evidence or "").strip():
        raise PlanStateError("reconciliation requires a disposition and evidence")
    if pid is not None and (not started or not _is_pid(pid)):
        raise PlanStateError("PID must be positive and only accompanies a confirmed start")
    conn.execute("BEGIN IMMEDIATE")
    try:
        _assert_manual(conn, plan_id, by, reason)
        row = get_step(conn, plan_id, step_id)
        if (row is None or row["status"] not in ("UNCERTAIN", "FAILED", "BLOCKED")
                or row["attempt_id"] != attempt_id
                or (row["launch_run_id"] or row["run_id"]) != run_id
                or not row["launches_reserved"]
                or row["launch_phase"] not in (None, "RESERVED", "INTENT")):
            raise PlanStateError("no unresolved reservation matches this step, attempt and run")
        _settle_launch(conn, plan_id, step_id, row, started=started, pid=pid)
        _event(conn, plan_id, step_id, "MANUAL_BUDGET_RECONCILED", {
            "operator": by, "reason": reason, "evidence": evidence,
            "run_id": run_id, "attempt_id": attempt_id, "pid": pid,
            "disposition": "CONFIRMED" if started else "RELEASED",
            "previous_phase": row["launch_phase"] or "LEGACY_RESERVATION",
            "previous_status": row["status"],
        })
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return budget_report(conn, plan_id)


def budget_report(conn, plan_id):
    plan = get_plan(conn, plan_id)
    steps = all_steps(conn, plan_id)
    return {
        "plan_id": plan_id,
        "total_launches": int(plan["total_launches"]),
        "reserved": int(plan["launches_reserved"]),
        "used": int(plan["launches_used"]),
        "remaining": int(plan["total_launches"]) - int(plan["launches_used"]) - int(plan["launches_reserved"]),
        "steps": [
            {
                "step_id": row["step_id"],
                "route_level": row["route_level"],
                "cap": int(row["launches_cap"]),
                "reserved": int(row["launches_reserved"]),
                "used": int(row["launches_used"]),
                "launch_phase": row["launch_phase"],
                "launch_run_id": row["launch_run_id"],
                "launch_pid": row["launch_pid"],
                "attempt_id": row["attempt_id"],
            }
            for row in steps
        ],
    }


def events(conn, plan_id):
    return [_row(row) for row in conn.execute(
        "SELECT * FROM plan_events WHERE plan_id=? ORDER BY id", (plan_id,)
    ).fetchall()]
