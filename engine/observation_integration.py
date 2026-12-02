"""Durable observation bridge accepted by PlanStore and consumed by Leader.

TEST_ONLY / MOCK_PASS.  This module is the single integration point for the
P0-3 repair:

* The ACCEPTED step mutation, the acceptance receipt and the observation row
  are written by ``plan_store.project_trusted_review_outbox`` inside ONE
  ``BEGIN IMMEDIATE`` transaction on the plan-state SQLite file.
* Leader consumes a committed observation into its OWN database with an
  idempotent, persistent consumer record.  Re-delivery of the same
  observation_id cannot create a second task event or a second state change.
* The ACK written back to the plan database is itself idempotent.  A crash or
  lost ACK leaves the row PENDING/IN_FLIGHT and reconciliation re-delivers it;
  the leader-side consumer record prevents duplicate side effects.

There is deliberately no cross-database single transaction.  No business
commit is claimed before the plan-state COMMIT returns.  The authority check
in ``Leader.sync_plan_review`` is not removed: it is replaced for ACCEPTED
steps only by an authoritative, receipt-bound observation that the Leader can
verify from disk.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import Any

PROTOCOL_SCHEMA_VERSION = "ah-trusted-review/1"
OBSERVATION_SCHEMA_VERSION = "ah-observation/1"
NAMESPACE_TEST_ONLY = "TEST_ONLY"
NAMESPACE_PRODUCTION = "PRODUCTION"
CONSUMER_ID = "agenthub-plan-review"

PENDING = "ACCEPTED_PENDING_OBSERVATION"
OBSERVED = "ACCEPTED_AND_OBSERVED"
UNKNOWN = "UNKNOWN"
# Explicit aliases used by integration callers.
ACCEPTED_PENDING_OBSERVATION = PENDING
ACCEPTED_AND_OBSERVED = OBSERVED


class ObservationError(RuntimeError):
    """Base class for fail-closed observation failures."""

    code = "OBSERVATION_ERROR"

    def __init__(self, message: str, **detail: Any):
        super().__init__(f"{self.code}: {message}")
        self.detail = detail


class ObservationNotFound(ObservationError):
    code = "OBSERVATION_UNKNOWN"


class ObservationConflict(ObservationError):
    code = "OBSERVATION_ID_CONFLICT"


class ObservationStaleOwner(ObservationError):
    code = "STALE_LEASE_OWNER"


class ReceiptInconsistent(ObservationError):
    code = "RECEIPT_PLANSTORE_INCONSISTENT"


class ObservationClockRegression(ObservationError):
    code = "OBSERVATION_CLOCK_REGRESSION"


class ProjectionOutcomeUnknown(ObservationError):
    code = "ACCEPTANCE_OUTCOME_UNKNOWN"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def sha256_text(value: Any) -> str:
    if not isinstance(value, str):
        value = canonical_json(value)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now_ms() -> int:
    return int(time.time() * 1000)


def build_observation_id(*, outbox_id: str, envelope_sha256: str,
                         attempt_id: str, run_id: str) -> str:
    """Deterministic identity: identical input always yields one observation."""
    return sha256_text(canonical_json({
        "outbox_id": outbox_id,
        "envelope_sha256": envelope_sha256,
        "attempt_id": str(attempt_id),
        "run_id": str(run_id),
    }))


def build_observation_payload(*, token: Any, projection: dict, row: dict,
                              by: str, reason: str, purpose: str | None = None,
                              namespace: str | None = None) -> dict:
    """Derive the observation solely from verifier token + canonical state.

    Field naming is strict (P0-01).  ``launch_fact_sha256`` / ``outcome_fact_sha256``
    are the *authoritative Host Fact* digests carried by the verifier token, not
    a digest computed from PlanStore columns.  The PlanStore-local launch/outcome
    views are recorded separately as ``*_projection_sha256``; the two layers are
    tied together by ``projection_binding_sha256``.
    """
    effective_purpose = purpose or getattr(token, "purpose", NAMESPACE_TEST_ONLY)
    effective_namespace = namespace or (
        NAMESPACE_TEST_ONLY if effective_purpose == "TEST_ONLY" else NAMESPACE_PRODUCTION)
    observation_id = build_observation_id(
        outbox_id=token.outbox_id, envelope_sha256=token.envelope_sha256,
        attempt_id=projection["attempt_id"], run_id=projection["run_id"])
    # PlanStore-local launch/outcome projections.  These are NOT Host facts; the
    # field names must never be confused with the authoritative digests below.
    launch_projection = {
        "plan_id": token.plan_id, "step_id": token.step_id,
        "attempt_id": token.attempt_id, "run_id": token.run_id,
        "launch_run_id": row.get("launch_run_id"),
        "launch_phase": row.get("launch_phase"),
        "launch_pid": row.get("launch_pid"),
        "start_token": row.get("start_token"),
    }
    outcome_projection = {
        "plan_id": token.plan_id, "step_id": token.step_id,
        "attempt_id": token.attempt_id, "run_id": token.run_id,
        "artifact_sha256": token.artifact_sha256,
        "review_evidence_sha256": token.review_evidence_sha256,
        "conclusion": token.conclusion,
    }
    launch_projection_sha = sha256_text(launch_projection)
    outcome_projection_sha = sha256_text(outcome_projection)
    authority = {
        "grant_id": getattr(token, "grant_id", ""),
        "grant_sha256": getattr(token, "grant_sha256", ""),
        "grant_signed_sha256": getattr(token, "grant_signed_sha256", ""),
        "launch_fact_sha256": getattr(token, "launch_fact_sha256", ""),
        "outcome_fact_sha256": getattr(token, "outcome_fact_sha256", ""),
        "authority_binding_sha256": getattr(token, "authority_binding_sha256", ""),
        "host_instance_id": getattr(token, "host_instance_id", ""),
        "host_key_id": getattr(token, "host_key_id", ""),
        "grant_consumed_at": getattr(token, "grant_consumed_at", ""),
        "grant_consumer_id": getattr(token, "grant_consumer_id", ""),
        "launch_id": getattr(token, "launch_id", ""),
        "executor_pid": getattr(token, "executor_pid", 0),
        "process_start_time_utc": getattr(token, "process_start_time_utc", ""),
        "attestation_sha256": getattr(token, "attestation_sha256", ""),
        "reviewer_evidence_signer_key_id": getattr(
            token, "reviewer_evidence_signer_key_id", ""),
        "reviewer_evidence_sha256": getattr(token, "reviewer_evidence_sha256", ""),
        "reviewer_evidence_path": getattr(token, "reviewer_evidence_path", ""),
        "reviewer_evidence_size": int(getattr(token, "reviewer_evidence_size", 0) or 0),
        "review_conclusion_sha256": getattr(token, "review_conclusion_sha256", ""),
        "review_conclusion_path": getattr(token, "review_conclusion_path", ""),
        "review_policy_sha256": getattr(token, "review_policy_sha256", ""),
        "attestation_copy_path": getattr(token, "attestation_copy_path", ""),
        "gate_id": getattr(token, "gate_id", ""),
    }
    # Legacy A6 replay tokens carry no Host-fact digests; there is nothing to
    # bind, so the binding stays empty instead of hashing placeholders.
    if authority["launch_fact_sha256"] and authority["outcome_fact_sha256"]:
        projection_binding_sha = sha256_text(canonical_json({
            "schema": "AH-OBSERVATION-PROJECTION-BINDING/1",
            "plan_id": token.plan_id, "step_id": token.step_id,
            "attempt_id": token.attempt_id, "run_id": token.run_id,
            "authority_binding_sha256": authority["authority_binding_sha256"],
            "launch_fact_sha256": authority["launch_fact_sha256"],
            "outcome_fact_sha256": authority["outcome_fact_sha256"],
            "launch_projection_sha256": launch_projection_sha,
            "outcome_projection_sha256": outcome_projection_sha,
        }))
    else:
        projection_binding_sha = ""
    return {
        "schema": OBSERVATION_SCHEMA_VERSION,
        "observation_id": observation_id,
        "outbox_id": token.outbox_id,
        "receipt_id": token.outbox_id,
        "idempotency_key": f"accept:{token.outbox_id}:{token.envelope_sha256}",
        "envelope_sha256": token.envelope_sha256,
        "issuer": token.issuer,
        "audience": token.audience,
        "consumer_id": CONSUMER_ID,
        "plan_id": token.plan_id,
        "step_id": token.step_id,
        "attempt_id": token.attempt_id,
        "run_id": token.run_id,
        "plan_sha256": token.plan_sha256,
        "artifact_sha256": token.artifact_sha256,
        "review_evidence_sha256": token.review_evidence_sha256,
        "reviewer_subject": token.reviewer_subject,
        "producer_subject": token.producer_subject,
        "conclusion": token.conclusion,
        "identity_level": token.identity_level,
        "purpose": effective_purpose,
        "namespace": effective_namespace,
        # protocol version describes the envelope schema; business_revision is
        # derived from authoritative PlanStore fencing state and must never be
        # replaced by the protocol version.
        "protocol_schema_version": PROTOCOL_SCHEMA_VERSION,
        "business_revision": int(row.get("fence_epoch") or 0),
        "authority_version": int(row.get("attempt_count") or 0),
        # --- authoritative Host fact layer (P0-01) -----------------------
        "attestation_sha256": authority["attestation_sha256"],
        "service_instance_sha256": sha256_text(token.service_instance),
        "launch_fact_sha256": authority["launch_fact_sha256"],
        "outcome_fact_sha256": authority["outcome_fact_sha256"],
        "authority_binding_sha256": authority["authority_binding_sha256"],
        "grant_id": authority["grant_id"],
        "grant_sha256": authority["grant_sha256"],
        "grant_signed_sha256": authority["grant_signed_sha256"],
        "host_instance_id": authority["host_instance_id"],
        "host_key_id": authority["host_key_id"],
        "grant_consumed_at": authority["grant_consumed_at"],
        "grant_consumer_id": authority["grant_consumer_id"],
        "launch_id": authority["launch_id"],
        "executor_pid": authority["executor_pid"],
        "process_start_time_utc": authority["process_start_time_utc"],
        "reviewer_evidence_signer_key_id": authority["reviewer_evidence_signer_key_id"],
        "reviewer_evidence_sha256": authority["reviewer_evidence_sha256"],
        "reviewer_evidence_path": authority["reviewer_evidence_path"],
        "reviewer_evidence_size": authority["reviewer_evidence_size"],
        "review_conclusion_sha256": authority["review_conclusion_sha256"],
        "review_conclusion_path": authority["review_conclusion_path"],
        "review_policy_sha256": authority["review_policy_sha256"],
        "attestation_copy_path": authority["attestation_copy_path"],
        "gate_id": authority["gate_id"],
        "review_conclusion": token.conclusion,
        # --- PlanStore projection layer ----------------------------------
        "launch_projection_sha256": launch_projection_sha,
        "outcome_projection_sha256": outcome_projection_sha,
        "projection_binding_sha256": projection_binding_sha,
        "authority": authority,
        "by": by,
        "reason": reason,
    }


def _require_observation_table(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name='trusted_review_observation_outbox'").fetchone()
    if row is None:
        raise ObservationError(
            "observation outbox table is missing; run migrations/001_add_durable_and_observation.sql")


def write_observation_in_transaction(conn: sqlite3.Connection, payload: dict) -> str:
    """Write inside the caller's transaction.  Never commits or rolls back."""
    if not conn.in_transaction:
        raise ObservationError("caller must open the SQLite transaction first")
    _require_observation_table(conn)
    observation_id = payload.get("observation_id")
    if not isinstance(observation_id, str) or not observation_id:
        raise ObservationError("observation_id is required")
    text = canonical_json(payload)
    payload_sha = sha256_text(text)
    state_sha = sha256_text(canonical_json({
        "plan_id": payload["plan_id"], "step_id": payload["step_id"],
        "attempt_id": payload["attempt_id"], "run_id": payload["run_id"],
        "conclusion": payload["conclusion"],
        "business_revision": payload["business_revision"],
    }))
    existing = conn.execute(
        "SELECT payload_sha256 FROM trusted_review_observation_outbox WHERE observation_id=?",
        (observation_id,)).fetchone()
    if existing is not None:
        if existing["payload_sha256"] != payload_sha:
            raise ObservationConflict("observation_id was reused with a different payload")
        return observation_id
    at = _now_ms()
    try:
        conn.execute(
            "INSERT INTO trusted_review_observation_outbox("
            "observation_id,outbox_id,idempotency_key,payload_json,payload_sha256,"
            "business_state_sha256,purpose,namespace,state,lease_owner,lease_until_ms,"
            "attempts,ack_id,receipt_id,created_at_ms,acked_at_ms) "
            "VALUES(?,?,?,?,?,?,?,?,'PENDING',NULL,NULL,0,NULL,?,?,NULL)",
            (observation_id, payload["outbox_id"], payload["idempotency_key"],
             text, payload_sha, state_sha, payload["purpose"], payload["namespace"],
             payload["receipt_id"], at))
    except sqlite3.IntegrityError as exc:
        raise ObservationConflict("observation identity collision: %s" % exc) from exc
    return observation_id


def _connect_read(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def get_observation(plan_db: str, observation_id: str) -> dict | None:
    conn = _connect_read(plan_db)
    try:
        row = conn.execute(
            "SELECT * FROM trusted_review_observation_outbox WHERE observation_id=?",
            (observation_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def find_observation_for_step(plan_db: str, *, plan_id: str, step_id: str,
                              attempt_id: str, run_id: str) -> dict | None:
    """Find the committed observation bound to one accepted attempt."""
    conn = _connect_read(plan_db)
    try:
        rows = conn.execute(
            "SELECT * FROM trusted_review_observation_outbox ORDER BY rowid").fetchall()
    finally:
        conn.close()
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            continue
        if (payload.get("plan_id") == plan_id and payload.get("step_id") == step_id
                and str(payload.get("attempt_id")) == str(attempt_id)
                and str(payload.get("run_id")) == str(run_id)):
            return dict(row)
    return None


def get_receipt(plan_db: str, outbox_id: str) -> dict | None:
    conn = _connect_read(plan_db)
    try:
        row = conn.execute(
            "SELECT * FROM trusted_review_projection_receipts WHERE outbox_id=?",
            (outbox_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def acceptance_status(plan_db: str, observation_id: str, *,
                      leader_observed: bool | None = None) -> str:
    """Return the externally visible acceptance/observation status."""
    observation = get_observation(plan_db, observation_id)
    if observation is None:
        return UNKNOWN
    if leader_observed is True or observation["state"] == "ACKNOWLEDGED":
        return OBSERVED
    if observation["state"] in ("PENDING", "IN_FLIGHT"):
        return PENDING
    return UNKNOWN


def require_production_receipt(plan_db: str, outbox_id: str) -> dict:
    """Negative guard: a TEST_ONLY receipt can never satisfy production."""
    receipt = get_receipt(plan_db, outbox_id)
    if receipt is None:
        raise ReceiptInconsistent("acceptance receipt is missing")
    if receipt.get("namespace") == NAMESPACE_TEST_ONLY or not receipt.get("namespace"):
        raise ReceiptInconsistent("TEST_ONLY receipt cannot satisfy a production dependency")
    if receipt.get("state") not in (None, "", "ACCEPTED"):
        raise ReceiptInconsistent("receipt is not in an accepted state")
    return receipt


def recover_acceptance(plan_db: str, outbox_id: str) -> dict:
    """Recover the original acceptance outcome after a lost response.

    This is read-only.  It never re-runs the original review/launch and never
    returns a successful status unless the receipt is actually on disk.
    """
    receipt = get_receipt(plan_db, outbox_id)
    if receipt is None:
        return {"status": UNKNOWN, "receipt": None, "observation": None,
                "reason": "NO_COMMITTED_RECEIPT"}
    conn = _connect_read(plan_db)
    try:
        row = conn.execute(
            "SELECT * FROM trusted_review_observation_outbox WHERE outbox_id=?",
            (outbox_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return {"status": UNKNOWN, "receipt": receipt, "observation": None,
                "reason": "RECEIPT_WITHOUT_OBSERVATION"}
    observation = dict(row)
    status = OBSERVED if observation["state"] == "ACKNOWLEDGED" else PENDING
    return {"status": status, "receipt": receipt, "observation": observation,
            "observation_id": observation["observation_id"], "reason": "RECOVERED"}


def _leader_task_id(leader: Any, observation: dict) -> str | None:
    payload = json.loads(observation["payload_json"])
    with leader._connect() as conn:
        row = conn.execute(
            "SELECT leader_task_id FROM plan_links WHERE plan_id=? AND step_id=? "
            "AND attempt_id=? ORDER BY rowid DESC LIMIT 1",
            (payload["plan_id"], payload["step_id"],
             payload["attempt_id"])).fetchone()
        if row is not None:
            return row["leader_task_id"]
        rows = conn.execute("SELECT task_id,payload FROM tasks").fetchall()
        for item in rows:
            try:
                payload = json.loads(item["payload"])
            except (TypeError, ValueError):
                continue
            if (payload.get("plan_id") == observation["plan_id"]
                    and payload.get("step_id") == observation["step_id"]
                    and payload.get("attempt_id") == observation["attempt_id"]):
                return item["task_id"]
    return None


def _validate_authoritative_state(plan_db: str, observation: dict) -> dict:
    """Refuse to observe a receipt that disagrees with authoritative state."""
    payload = json.loads(observation["payload_json"])
    receipt = get_receipt(plan_db, observation["outbox_id"])
    if receipt is None:
        raise ReceiptInconsistent("acceptance receipt is missing")
    for field, column in (("envelope_sha256", "envelope_sha256"),
                          ("plan_id", "plan_id"), ("step_id", "step_id"),
                          ("attempt_id", "attempt_id"), ("run_id", "run_id"),
                          ("identity_level", "identity_level"),
                          ("launch_fact_sha256", "launch_fact_sha256"),
                          ("outcome_fact_sha256", "outcome_fact_sha256"),
                          ("attestation_sha256", "attestation_sha256"),
                          ("authority_binding_sha256", "authority_binding_sha256"),
                          ("projection_binding_sha256", "projection_binding_sha256")):
        if receipt.get(column) != payload.get(field):
            raise ReceiptInconsistent("%s differs between receipt and observation" % field)
    authority_binding = payload.get("authority_binding_sha256")
    host_digests = (payload.get("launch_fact_sha256"),
                    payload.get("outcome_fact_sha256"))
    if not any(host_digests):
        # Legacy A6 replay path: no Host Fact chain exists, so no authoritative
        # digest can be claimed.  Anything half-filled is still rejected.
        if any(host_digests) or authority_binding:
            raise ReceiptInconsistent(
                "partial authoritative Host-fact binding in a legacy observation")
        return payload
    if not isinstance(authority_binding, str) or len(authority_binding) != 64:
        raise ReceiptInconsistent(
            "acceptance receipt has no authoritative Host-fact binding")
    for field in ("launch_fact_sha256", "outcome_fact_sha256"):
        value = payload.get(field)
        if payload.get("authority", {}).get(field) != value:
            raise ReceiptInconsistent("%s differs between the authority block and the "
                                      "receipt field" % field)
        if not isinstance(value, str) or len(value) != 64:
            raise ReceiptInconsistent("%s is not an authoritative Host digest" % field)
    projection_binding = payload.get("projection_binding_sha256")
    expected_binding = sha256_text(canonical_json({
        "schema": "AH-OBSERVATION-PROJECTION-BINDING/1",
        "plan_id": payload["plan_id"], "step_id": payload["step_id"],
        "attempt_id": payload["attempt_id"], "run_id": payload["run_id"],
        "authority_binding_sha256": authority_binding,
        "launch_fact_sha256": payload["launch_fact_sha256"],
        "outcome_fact_sha256": payload["outcome_fact_sha256"],
        "launch_projection_sha256": payload["launch_projection_sha256"],
        "outcome_projection_sha256": payload["outcome_projection_sha256"],
    }))
    if projection_binding != expected_binding:
        raise ReceiptInconsistent(
            "projection binding does not cover the authoritative Host facts")
    conn = _connect_read(plan_db)
    try:
        row = conn.execute(
            "SELECT * FROM plan_steps WHERE plan_id=? AND step_id=?",
            (payload["plan_id"], payload["step_id"])).fetchone()
    finally:
        conn.close()
    if row is None:
        raise ReceiptInconsistent("accepted plan step is missing")
    step = dict(row)
    if (step.get("status") != "ACCEPTED" or step.get("review_status") != "ACCEPTED"
            or str(step.get("attempt_id")) != str(payload["attempt_id"])
            or str(step.get("run_id")) != str(payload["run_id"])):
        raise ReceiptInconsistent("PlanStore state disagrees with the acceptance receipt")
    if step.get("review_evidence_sha256") != payload.get("review_evidence_sha256"):
        raise ReceiptInconsistent("review evidence differs between PlanStore and observation")
    return payload


def claim_observation(plan_db: str, observation_id: str, *, consumer_id: str,
                      lease_ms: int = 60000, at_ms: int | None = None) -> dict:
    """Atomically lease one observation.  Expired leases may be reclaimed."""
    at = _now_ms() if at_ms is None else int(at_ms)
    conn = sqlite3.connect(plan_db, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM trusted_review_observation_outbox WHERE observation_id=?",
            (observation_id,)).fetchone()
        if row is None:
            raise ObservationNotFound("observation not found")
        state = row["state"]
        if state == "ACKNOWLEDGED":
            return dict(row)
        if int(row["last_lease_at_ms"] or 0) > at:
            raise ObservationClockRegression(
                "observation clock moved backwards; lease ordering cannot be trusted")
        if state == "IN_FLIGHT" and row["lease_owner"] not in (None, consumer_id) \
                and (row["lease_until_ms"] or 0) > at:
            raise ObservationStaleOwner("observation is leased by another consumer")
        conn.execute(
            "UPDATE trusted_review_observation_outbox SET state='IN_FLIGHT', "
            "lease_owner=?,lease_until_ms=?,attempts=attempts+1,"
            "lease_epoch=lease_epoch+1,last_lease_at_ms=? WHERE observation_id=?",
            (consumer_id, at + int(lease_ms), at, observation_id))
        conn.commit()
        fresh = conn.execute(
            "SELECT * FROM trusted_review_observation_outbox WHERE observation_id=?",
            (observation_id,)).fetchone()
        return dict(fresh)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _check_lease(observation: dict, *, consumer_id: str, at: int | None = None,
                 lease_epoch: int | None = None) -> None:
    at = _now_ms() if at is None else at
    if lease_epoch is not None and int(observation.get("lease_epoch") or 0) != int(lease_epoch):
        raise ObservationStaleOwner(
            "observation generation changed; the ACK belongs to a stale lease")
    if (observation.get("state") == "IN_FLIGHT"
            and observation.get("lease_owner") not in (None, consumer_id)
            and (observation.get("lease_until_ms") or 0) > at):
        raise ObservationStaleOwner("observation is leased by another consumer")


def _ack_observation(plan_db: str, observation_id: str, *, consumer_id: str,
                     ack_id: str, lease_epoch: int) -> None:
    conn = sqlite3.connect(plan_db, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT observation_id,state,ack_id,lease_owner,lease_until_ms,lease_epoch,"
            "last_lease_at_ms FROM trusted_review_observation_outbox "
            "WHERE observation_id=?", (observation_id,)).fetchone()
        if row is None:
            raise ObservationNotFound("observation vanished before ACK")
        if row["state"] == "ACKNOWLEDGED":
            # A concurrent consumer may have committed the same ACK while this
            # consumer was waiting for the Leader transaction.  Treat the exact
            # same ack_id as idempotent: there is no new generation to bind.
            if row["ack_id"] and row["ack_id"] != ack_id:
                raise ObservationConflict("ack_id differs from stored ACK")
            return
        # RC1 P0-05 / RC2: the ACK must prove it still holds the *current*
        # lease generation.  An A->B->A re-lease is a new epoch, so A's first
        # ACK can never acknowledge B's work.
        _check_lease(dict(row), consumer_id=consumer_id, lease_epoch=int(lease_epoch))
        if row["ack_id"] and row["ack_id"] != ack_id:
            raise ObservationConflict("ack_id differs from stored ACK")
        now_ms = max(_now_ms(), int(row["last_lease_at_ms"] or 0))
        conn.execute(
            "INSERT OR IGNORE INTO trusted_review_observation_acks("
            "observation_id,ack_id,consumer_id,acknowledged_at_ms,lease_epoch) "
            "VALUES(?,?,?,?,?)",
            (observation_id, ack_id, consumer_id, now_ms, int(lease_epoch)))
        conn.execute(
            "UPDATE trusted_review_observation_outbox SET state='ACKNOWLEDGED', "
            "lease_owner=NULL,lease_until_ms=NULL,ack_id=?,acked_at_ms=? WHERE observation_id=?",
            (ack_id, now_ms, observation_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


HOST_FACT_FIELDS = ("grant_id", "grant_sha256", "grant_signed_sha256",
                    "launch_fact_sha256", "outcome_fact_sha256",
                    "authority_binding_sha256", "host_instance_id", "host_key_id")


def _check_host_fact_binding(leader: Any, payload: dict) -> None:
    """Leader-side check: receipt facts must resolve in the Host Fact Store.

    A missing reader is only tolerated for the explicit historical fixture;
    a missing or substituted fact is never tolerated for a payload that claims
    authoritative Host facts.
    """
    host = getattr(leader, "host_authority", None)
    claimed = any(payload.get(name) for name in HOST_FACT_FIELDS)
    if host is None:
        if claimed:
            raise ReceiptInconsistent(
                "observation claims Host facts but the Leader has no Host Fact reader")
        if not getattr(leader, "legacy_observation_fixture", False):
            raise ReceiptInconsistent(
                "observation has no authoritative Host facts and no declared legacy fixture")
        return
    if not all(payload.get(name) for name in ("launch_fact_sha256",
                                              "outcome_fact_sha256",
                                              "authority_binding_sha256")):
        raise ReceiptInconsistent("observation is missing required Host fact bindings")
    try:
        facts, snapshot = host.authoritative_binding(
            plan_id=payload["plan_id"], step_id=payload["step_id"],
            run_id=payload["run_id"], attempt_id=payload["attempt_id"])
    except Exception as exc:
        raise ReceiptInconsistent(
            "Host fact binding could not be resolved: %s" % exc) from exc
    for field in ("grant_id", "grant_sha256", "grant_signed_sha256",
                  "launch_fact_sha256", "outcome_fact_sha256",
                  "authority_binding_sha256", "host_instance_id", "host_key_id"):
        if str(payload.get(field, "")) != str(snapshot.get(field, "")):
            raise ReceiptInconsistent(
                "observation Host fact %s differs from the Host Fact Store" % field)


def consume_observation(leader: Any, observation_id: str, *, actor: str,
                        reason: str, consumer_id: str = CONSUMER_ID) -> dict:
    """Idempotently observe one committed ACCEPTED step in the Leader DB."""
    stores = getattr(leader, "dispatch_authority", None)
    if stores is None or not hasattr(stores, "resolve_stores"):
        raise ObservationError("Leader has no dispatch authority store registry")
    plan_db, observation = find_observation_in_stores(leader, observation_id)
    if observation is None:
        raise ObservationNotFound("observation %s is not committed" % observation_id)
    # RC2: consumption owns a persisted, monotonic lease generation.  A
    # PENDING row is leased here; an expired IN_FLIGHT row is reclaimed by the
    # same atomic claim, and every ACK below proves the current generation.
    # A concurrent consumer may win the lease first; wait briefly for its
    # ACK/expiry instead of turning a normal duplicate into a spurious error.
    import time
    for _attempt in range(100):
        if observation["state"] == "PENDING":
            try:
                observation = claim_observation(
                    plan_db, observation_id, consumer_id=consumer_id, lease_ms=120000)
                break
            except ObservationStaleOwner:
                pass
        elif (observation["state"] == "IN_FLIGHT"
              and observation.get("lease_owner") not in (None, consumer_id)
              and int(observation.get("lease_until_ms") or 0) > _now_ms()):
            pass
        else:
            break
        time.sleep(0.02)
        observation = get_observation(plan_db, observation_id)
        if observation is None:
            raise ObservationNotFound("observation %s vanished while leasing" % observation_id)
    _check_lease(observation, consumer_id=consumer_id)
    payload = _validate_authoritative_state(plan_db, observation)
    _check_host_fact_binding(leader, payload)
    payload_sha = sha256_text(observation["payload_json"])
    task_id = _leader_task_id(leader, observation)
    ack_id = f"{observation_id}:{payload_sha}"
    acked = False
    with leader._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        prior = conn.execute(
            "SELECT * FROM leader_observation_consumed WHERE observation_id=?",
            (observation_id,)).fetchone()
        if prior is not None:
            if prior["payload_sha256"] != payload_sha:
                raise ObservationConflict("observation_id was consumed with a different payload")
            if prior["consumer_id"] != consumer_id:
                raise ObservationStaleOwner("observation already owned by another consumer")
            acked = True
            result = json.loads(prior["ack_json"])
        else:
            if task_id is None:
                raise ObservationNotFound("no Leader task is bound to this observation")
            task = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if task is None:
                raise ObservationNotFound("bound Leader task is missing")
            current = dict(json.loads(task["payload"]))
            if (current.get("plan_id") != payload["plan_id"]
                    or current.get("step_id") != payload["step_id"]
                    or current.get("attempt_id") != payload["attempt_id"]
                    or current.get("run_id") != payload["run_id"]):
                raise ReceiptInconsistent("Leader task binding differs from observation")
            if task["run_id"] != payload["run_id"] or task["attempt_id"] != payload["attempt_id"]:
                raise ObservationStaleOwner("Leader attempt changed during observation")
            result = {
                "state": "ACCEPTED", "leader_task_id": task_id,
                "review_status": payload["conclusion"],
                "canonical_plan_status": "ACCEPTED",
                "artifact_sha256": payload["artifact_sha256"],
                "review_evidence_sha256": payload["review_evidence_sha256"],
                "observation_id": observation_id,
                "observation_status": OBSERVED,
            }
            conn.execute(
                "INSERT INTO leader_observation_consumed("
                "observation_id,payload_sha256,outbox_id,receipt_id,plan_id,step_id,"
                "attempt_id,run_id,consumer_id,ack_id,state,consumed_at_ms,ack_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,'ACKNOWLEDGED',?,?)",
                (observation_id, payload_sha, observation["outbox_id"],
                 observation["receipt_id"], payload["plan_id"], payload["step_id"],
                 payload["attempt_id"], payload["run_id"], consumer_id, ack_id,
                 _now_ms(), canonical_json(result)))
            conn.execute(
                "INSERT OR IGNORE INTO leader_observation_acks("
                "observation_id,ack_id,acknowledged_at_ms) VALUES(?,?,?)",
                (observation_id, ack_id, _now_ms()))
            conn.execute(
                "UPDATE tasks SET state='ACCEPTED',result=?,updated=CURRENT_TIMESTAMP "
                "WHERE task_id=? AND run_id=? AND attempt_id=?",
                (canonical_json(result), task_id, payload["run_id"], payload["attempt_id"]))
            conn.execute(
                "INSERT INTO leader_task_events(task_id,event,actor,reason,evidence_json,detail_json) "
                "VALUES(?,?,?,?,?,?)",
                (task_id, "PLAN_REVIEW_OBSERVED", actor, reason,
                 canonical_json([{"uri": observation_id, "sha256": payload_sha}]),
                 canonical_json(result)))
    # ACK lives in the plan database; a lost ACK is repaired by re-delivery.
    # This is idempotent and also runs on a duplicate Leader record, so a
    # PlanStore ACK lost after the Leader committed is restored without a
    # second business side effect.
    # If this same owner renewed the lease while the Leader transaction was
    # in flight, the old snapshot's epoch is stale.  The committed Leader
    # record is authoritative; ACK under the current generation of the same
    # owner.  A stale ACK from a previous owner is still rejected inside
    # _ack_observation.
    current = get_observation(plan_db, observation_id)
    if (current is not None and current.get("state") == "IN_FLIGHT"
            and current.get("lease_owner") == consumer_id):
        observation = current
    _ack_observation(plan_db, observation_id,
                     consumer_id=consumer_id, ack_id=ack_id,
                     lease_epoch=int(observation.get("lease_epoch") or 0))
    return {**result, "observation_id": observation_id, "duplicate": acked,
            "observation_status": OBSERVED}


def registered_plan_dbs(leader: Any) -> dict[str, str]:
    """All canonical plan DBs registered with this Leader, keyed by plan_id."""
    marker = getattr(leader, "_observation_plan_db", None)
    if marker:
        return {"*": marker}
    with leader._connect() as conn:
        rows = conn.execute(
            "SELECT plan_id,plan_db FROM canonical_plan_stores ORDER BY plan_id").fetchall()
    return {row["plan_id"]: row["plan_db"] for row in rows}


def leader_root_plan_db(leader: Any, plan_id: str | None = None) -> str:
    """Resolve the authoritative plan DB from the Leader's canonical registry."""
    stores = registered_plan_dbs(leader)
    if not stores:
        raise ObservationError("Leader has no registered plan database for observation")
    if plan_id is not None and plan_id in stores:
        return stores[plan_id]
    if "*" in stores:
        return stores["*"]
    return next(iter(stores.values()))


def find_observation_in_stores(leader: Any, observation_id: str) -> tuple[str, dict | None]:
    """Find one observation across every registered plan DB."""
    for plan_id, plan_db in registered_plan_dbs(leader).items():
        observation = get_observation(plan_db, observation_id)
        if observation is not None:
            return plan_db, observation
    return leader_root_plan_db(leader), None


def reconcile_observations(leader: Any, *, actor: str, reason: str,
                           limit: int = 16) -> list[dict]:
    """Claim-free reconciliation: consume every committed, unacked observation."""
    results = []
    for plan_db in registered_plan_dbs(leader).values():
        conn = _connect_read(plan_db)
        try:
            rows = conn.execute(
                "SELECT observation_id FROM trusted_review_observation_outbox "
                "WHERE state IN ('PENDING','IN_FLIGHT') "
                "ORDER BY created_at_ms,observation_id LIMIT ?", (limit,)).fetchall()
        finally:
            conn.close()
        for row in rows:
            try:
                results.append(consume_observation(leader, row["observation_id"],
                                                    actor=actor, reason=reason))
            except ObservationError as exc:
                results.append({"observation_id": row["observation_id"],
                                "status": "DELIVERY_FAILED", "error": str(exc)})
    return results
