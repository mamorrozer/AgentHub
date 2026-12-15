"""TASK 12: Host Authority integration into the A6 trusted acceptance chain.

This is the authoritative-facts bridge that fixes the F-08 fact-source gap.
It never treats an envelope, an adapter dictionary, a caller-supplied
verification context or any caller-reported field as a source of launch or
outcome facts. Every authoritative value is read from the TASK 09 Host Fact
Store through ``FactResolver``/``GateAdapter``, recomputed from raw bytes and
independently verified before it is compared to envelope/attestation claims.

Hard boundaries
---------------
* All trust inputs (consumer, purpose, submission binding, namespace) are
  bound at construction time. There is no per-call verifier/resolver/context
  override, because such an override would let a caller replace the authority.
* ``grant_body=None``, a missing grant, a placeholder grant or an expired grant
  is an explicit rejection, never a "skip grant validation" path.
* A single grant has exactly one winner. Consumption is durable in the Host
  Authority database; a process restart cannot revive a consumed grant.
* ``UNKNOWN`` maps to ``UNCERTAIN``. Budget is not released, no attempt is
  replayed, and no new grant is minted automatically.
* An unreachable FactResolver keeps the result UNCERTAIN/BLOCKED. Nothing falls
  back to envelope self-reports or to a legacy runner.
* Everything here is TEST_ONLY. ``TEST_ONLY`` never satisfies a ``PRODUCTION``
  dependency, and no production key material is created or read.

The signing backend is the swappable ``SignatureBox``/``Verifier`` surface from
TASK 09. See ``host_authority_ed25519.py`` for the A6.1 Ed25519 adapter; in
this environment its provider is BLOCKED, so the executable tests use the
standard-library RSA TEST_ONLY backend that TASK 09 already ships.
"""
from __future__ import annotations

import os
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from host_authority.common import constant_equal, is_past, sha256_hex
from host_authority.database import Database
from host_authority.errors import (
    A6AuthorityError,
    AUTHORITY_EVIDENCE_UNAVAILABLE,
    AUTHORITY_FACT_MISMATCH,
    ENVELOPE_BINDING_MISMATCH,
    ENVELOPE_FACT_HASH_MISMATCH,
    FACT_EXPIRED,
    FACT_MISSING,
    FACT_STORE_UNAVAILABLE,
    HOST_INSTANCE_STALE,
    HOST_KEY_NOT_PINNED,
    LAUNCH_AUTHORITY_REFUSED,
    LAUNCH_GRANT_REPLAYED,
    TEST_ONLY_ARTIFACT_REJECTED,
    UNKNOWN_BUDGET_NOT_RELEASED,
)
from host_authority.fact_store import HostFactStore
from host_authority.gate_adapter import GateAdapter
from host_authority.grant_store import AuthorityGrantStore
from host_authority.resolver import FactResolver, VerifiedFacts

NAMESPACE_TEST_ONLY = "TEST_ONLY"
NAMESPACE_PRODUCTION = "PRODUCTION"

GRANT_REQUIRED = "GRANT_REQUIRED"
FACT_BINDING_MISMATCH = "FACT_BINDING_MISMATCH"
ARTIFACT_PATH_CHANGED = "ARTIFACT_PATH_CHANGED_TOCTOU"
PRODUCTION_DEPENDENCY_UNSATISFIED = "PRODUCTION_DEPENDENCY_UNSATISFIED"
AUTHORITY_UNAVAILABLE_CODES = frozenset((
    AUTHORITY_EVIDENCE_UNAVAILABLE, FACT_STORE_UNAVAILABLE,
))

PLACEHOLDER_GRANT_IDS = frozenset((
    "", "None", "null", "PLACEHOLDER", "UNKNOWN", "PENDING", "TODO", "0" * 64,
))

# Fields that must agree across Grant, authoritative LaunchFact, envelope and
# attestation. They are never taken from the caller as authoritative values.
GRANT_LINK_FIELDS = (
    "plan_id", "step_id", "run_id", "attempt_id",
    "argv_sha256", "env_sha256", "cwd", "executor_identity", "executor_sid",
)
# Compared for consistency but never written into the authoritative snapshot:
# these belong to the *Grant issuer*, not to the review envelope identity.
GRANT_ISSUER_FIELDS = ("issuer", "audience", "mode")
EXECUTION_BINDING_FIELDS = GRANT_LINK_FIELDS + (
    "launch_id", "executor_pid", "process_start_time_utc",
    "host_instance_id", "host_key_id",
    "grant_consumed_at", "grant_consumer_id",
    "launch_created_at", "outcome_created_at",
)
GRANT_BODY_FIELDS = GRANT_LINK_FIELDS + GRANT_ISSUER_FIELDS + (
    "grant_id", "nonce",
)
_GRANT_BODY_UNSET = object()


@dataclass(frozen=True)
class IntegrationDecision:
    """A decision whose facts come only from the authoritative store."""

    status: str
    reason_code: str
    namespace: str
    authoritative: dict
    envelope_claims: dict
    attestation_claims: dict
    budget_released: bool
    evidence_level: str
    facts: VerifiedFacts | None = None
    error: str = ""

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "reason_code": self.reason_code,
            "namespace": self.namespace,
            "authoritative": dict(self.authoritative),
            "envelope_claims": dict(self.envelope_claims),
            "attestation_claims": dict(self.attestation_claims),
            "budget_released": self.budget_released,
            "evidence_level": self.evidence_level,
            "error": self.error,
        }


class HostAuthorityIntegration:
    """Fail-closed authority bridge. No caller-controlled trust overrides."""

    def __init__(self, db_path: str | os.PathLike[str], *,
                 authority_public, host_public,
                 consumer_id: str, purpose: str, submission_binding: dict,
                 namespace: str = NAMESPACE_TEST_ONLY):
        if namespace != NAMESPACE_TEST_ONLY:
            # A production namespace needs a production provider, OS-issued
            # identity and real key isolation. None of those exist here.
            raise A6AuthorityError(PRODUCTION_DEPENDENCY_UNSATISFIED,
                                   "production namespace is not available in this environment")
        if not consumer_id or not purpose:
            raise A6AuthorityError("INVALID_ARGUMENT",
                                   "consumer_id and purpose must be bound at construction")
        if not isinstance(submission_binding, dict):
            raise A6AuthorityError("INVALID_ARGUMENT", "submission_binding must be a mapping")

        self.db = Database(str(db_path))
        self.authority_public = authority_public
        self.host_public = host_public
        self._consumer_id = str(consumer_id)
        self._purpose = str(purpose)
        self._submission_binding = dict(submission_binding)
        self._namespace = NAMESPACE_TEST_ONLY
        self.db.initialize()

        self.grant_store = AuthorityGrantStore(self.db, authority_public=authority_public)
        self.fact_store = HostFactStore(self.db, host_public=host_public,
                                        authority_public=authority_public,
                                        consumer_id=self._consumer_id)
        self.resolver = FactResolver(
            self.db, authority_public=authority_public, host_public=host_public,
            consumer_id=self._consumer_id, purpose=self._purpose,
            submission_binding=self._submission_binding,
            allowed_mode=NAMESPACE_TEST_ONLY,
        )
        self.gate = GateAdapter(self.resolver)

    # ------------------------------------------------------------ grant gate
    @staticmethod
    def require_grant_body(grant_body: Any) -> dict:
        """Reject missing/None/placeholder grants before any other work."""
        if grant_body is None:
            raise A6AuthorityError(GRANT_REQUIRED,
                                   "grant_body=None is never a valid authority source")
        if not isinstance(grant_body, dict):
            raise A6AuthorityError(GRANT_REQUIRED, "grant_body must be a mapping")
        grant_id = str(grant_body.get("grant_id") or "")
        if grant_id in PLACEHOLDER_GRANT_IDS:
            raise A6AuthorityError(GRANT_REQUIRED, "grant_id is missing or a placeholder")
        missing = [name for name in ("plan_id", "step_id", "run_id", "attempt_id", "nonce")
                   if not grant_body.get(name)]
        if missing:
            raise A6AuthorityError(GRANT_REQUIRED,
                                   f"grant binding fields are missing: {missing}")
        return grant_body

    def consume_grant(self, grant_body: Any, *, consumer_id: str | None = None):
        """Atomically consume a verified grant. Exactly one caller can win."""
        body = self.require_grant_body(grant_body)
        if consumer_id is not None and consumer_id != self._consumer_id:
            raise A6AuthorityError(ENVELOPE_BINDING_MISMATCH,
                                   "consumer_id cannot be rebound on a per-call basis")
        expected = {name: body[name] for name in GRANT_BODY_FIELDS if name in body}
        return self.grant_store.consume(
            body["grant_id"], expected=expected, consumer_id=self._consumer_id,
        )

    # ------------------------------------------------------- authoritative IO
    def authoritative_binding(self, *, plan_id: str, step_id: str,
                              run_id: str, attempt_id: str) -> tuple[VerifiedFacts, dict]:
        """Read, recompute and cross-check facts. Envelope values are ignored."""
        facts = self.resolver.resolve_verified_facts(plan_id, step_id, run_id, attempt_id)
        snapshot = facts.gate_snapshot()
        recomputed = {
            "grant_sha256": sha256_hex(facts.grant_body_raw),
            "grant_signed_sha256": sha256_hex(facts.grant_signed_raw),
            "launch_fact_sha256": sha256_hex(facts.launch_fact_raw),
            "outcome_fact_sha256": sha256_hex(facts.outcome_fact_raw),
        }
        for field_name, digest in recomputed.items():
            if not constant_equal(digest, str(snapshot[field_name])):
                raise A6AuthorityError(AUTHORITY_FACT_MISMATCH,
                                       f"recomputed {field_name} differs from the stored claim")
        snapshot.update(recomputed)

        grant = facts.grant_body
        launch = facts.launch_fact_body
        outcome = facts.outcome_fact_body
        for field_name in GRANT_LINK_FIELDS:
            if field_name not in launch or field_name not in grant:
                raise A6AuthorityError(FACT_BINDING_MISMATCH,
                                       f"authoritative fact is missing {field_name}")
            if not constant_equal(str(launch[field_name]), str(grant[field_name])):
                raise A6AuthorityError(FACT_BINDING_MISMATCH,
                                       f"LaunchFact {field_name} does not bind the Grant")
            snapshot[field_name] = launch[field_name]
        for field_name in ("launch_id", "executor_pid", "process_start_time_utc",
                           "host_instance_id", "host_key_id"):
            if field_name not in launch:
                raise A6AuthorityError(FACT_BINDING_MISMATCH,
                                       f"LaunchFact is missing {field_name}")
            snapshot[field_name] = launch[field_name]
        for field_name in ("issuer", "audience", "nonce", "mode"):
            if field_name not in launch:
                continue  # e.g. nonce is a Grant-only field; TASK09 handles that schema
            if not constant_equal(str(launch[field_name]), str(grant.get(field_name))):
                raise A6AuthorityError(FACT_BINDING_MISMATCH,
                                       f"LaunchFact {field_name} does not bind the Grant")
        if not constant_equal(str(outcome.get("launch_fact_sha256")),
                              str(snapshot["launch_fact_sha256"])):
            raise A6AuthorityError(FACT_BINDING_MISMATCH,
                                   "OutcomeFact does not bind the authoritative LaunchFact")
        snapshot["not_after"] = launch["not_after"]
        snapshot["outcome_not_after"] = outcome["not_after"]
        snapshot["grant_id"] = facts.grant_id
        return facts, snapshot

    # --------------------------------------------------------- gate decision
    def verify(self, envelope: dict, attestation: dict, *,
               plan_id: str, step_id: str, run_id: str, attempt_id: str,
               grant_body: Any = _GRANT_BODY_UNSET) -> IntegrationDecision:
        """Compare envelope/attestation claims to authoritative facts only."""
        envelope = envelope if isinstance(envelope, dict) else {}
        attestation = attestation if isinstance(attestation, dict) else {}
        claims = {
            "envelope_claims": dict(envelope),
            "attestation_claims": dict(attestation),
        }

        def blocked(status: str, code: str, error: str,
                    authoritative: dict | None = None,
                    facts: VerifiedFacts | None = None) -> IntegrationDecision:
            return IntegrationDecision(
                status=status, reason_code=code, namespace=self._namespace,
                authoritative=dict(authoritative or {}),
                facts=facts, budget_released=False, evidence_level="TEST_ONLY",
                error=error, **claims,
            )

        if grant_body is not _GRANT_BODY_UNSET and grant_body is None:
            return blocked("REJECTED", GRANT_REQUIRED,
                           "explicit grant_body=None cannot skip authority binding")
        if grant_body is not _GRANT_BODY_UNSET:
            try:
                self.require_grant_body(grant_body)
            except A6AuthorityError as exc:
                return blocked("REJECTED", exc.code, exc.message)
        for source in (envelope, attestation):
            if "grant_body" in source and source["grant_body"] is None:
                return blocked("REJECTED", GRANT_REQUIRED,
                               "grant_body=None cannot skip authority binding")

        try:
            facts, authoritative = self.authoritative_binding(
                plan_id=plan_id, step_id=step_id, run_id=run_id, attempt_id=attempt_id,
            )
        except A6AuthorityError as exc:
            if exc.code in AUTHORITY_UNAVAILABLE_CODES:
                return blocked("UNCERTAIN", AUTHORITY_EVIDENCE_UNAVAILABLE,
                               "authoritative facts are unavailable; budget stays reserved")
            return blocked("BLOCKED", exc.code, exc.message)

        # The GateAdapter treats envelope/attestation values as claims only.
        gate_decision = self.gate.verify_envelope_binding(
            envelope, attestation, plan_id=plan_id, step_id=step_id,
            run_id=run_id, attempt_id=attempt_id,
        )
        if gate_decision.status == "UNCERTAIN":
            return IntegrationDecision(
                status="UNCERTAIN", reason_code=gate_decision.reason_code,
                namespace=self._namespace, authoritative=authoritative,
                facts=facts, budget_released=False, evidence_level="TEST_ONLY",
                error=gate_decision.error, **claims,
            )
        if gate_decision.status != "VERIFIED":
            status = "REJECTED" if gate_decision.reason_code in (
                GRANT_REQUIRED, FACT_BINDING_MISMATCH,
            ) else "BLOCKED"
            return blocked(status, gate_decision.reason_code, gate_decision.error,
                           authoritative, facts)

        # argv/env/cwd and run identity are executable fields: an envelope
        # declaration can only be compared, never promoted to a fact source.
        for source_name, source in (("envelope", envelope), ("attestation", attestation)):
            for field_name in EXECUTION_BINDING_FIELDS:
                if field_name in source and not constant_equal(
                        str(source[field_name]), str(authoritative[field_name])):
                    return blocked("REJECTED", FACT_BINDING_MISMATCH,
                                   f"{source_name} {field_name} is not the authoritative value",
                                   authoritative, facts)

        # Explicit freshness cross-check against Host-signed not_after values.
        if is_past(authoritative["not_after"]) or is_past(authoritative["outcome_not_after"]):
            return blocked("BLOCKED", FACT_EXPIRED,
                           "authoritative Host facts are expired", authoritative, facts)

        # SF-10: an OS identity level is never accepted from a caller/envelope
        # self-report. Only OS-issued evidence can support that claim.
        for source_name, source in (("envelope", envelope), ("attestation", attestation)):
            if source.get("identity_level") == "OS_VERIFIED":
                return blocked("REJECTED", "OS_IDENTITY_NOT_OS_ISSUED",
                               f"{source_name} self-reported OS_VERIFIED; OS-issued evidence required",
                               authoritative, facts)

        # A TEST_ONLY receipt/fact can never satisfy a PRODUCTION dependency.
        for source in (envelope, attestation):
            required = source.get("required_namespace") or source.get("dependency_namespace")
            if required == NAMESPACE_PRODUCTION:
                return blocked("REJECTED", PRODUCTION_DEPENDENCY_UNSATISFIED,
                               "TEST_ONLY authority cannot satisfy a PRODUCTION dependency",
                               authoritative, facts)

        return IntegrationDecision(
            status="READY_FOR_ACCEPTANCE", reason_code="", namespace=self._namespace,
            authoritative=authoritative, facts=facts, budget_released=True,
            evidence_level="MOCK_PASS/TEST_ONLY", error="", **claims,
        )

    # ------------------------------------------------- namespace / production
    @staticmethod
    def satisfies_production_dependency(dependency: Any) -> bool:
        """Always False: no TEST_ONLY evidence can open a PRODUCTION gate."""
        return False

    def production_status(self) -> dict:
        return {
            "namespace": self._namespace,
            "production_eligible": False,
            "production_accept_enabled": False,
            "os_verified_producible": False,
            "real_pass_claimed": False,
            "production_entry": "BLOCKED",
        }

    # ------------------------------------------------------------ TOCTOU probe
    @staticmethod
    def verify_artifact_path_binding(path: str | os.PathLike[str],
                                     declared_sha256: str,
                                     *, before_compare: Callable[[], None] | None = None) -> str:
        """Read twice around an optional probe and reject any path replacement.

        ``before_compare`` is a TEST_ONLY probe hook used by the red-team test.
        It can only trigger a second read; it cannot supply bytes or change the
        comparison, so it is not a trust override.
        """
        with open(path, "rb") as handle:
            first = sha256_hex(handle.read())
        if before_compare is not None:
            before_compare()
        try:
            with open(path, "rb") as handle:
                second = sha256_hex(handle.read())
        except OSError as exc:
            raise A6AuthorityError(ARTIFACT_PATH_CHANGED,
                                   f"artifact path disappeared before compare: {exc}") from exc
        if not constant_equal(first, second) or not constant_equal(first, str(declared_sha256)):
            raise A6AuthorityError(ARTIFACT_PATH_CHANGED,
                                   "artifact bytes changed between authoritative read and compare")
        return first

    # -------------------------------------- P0-3 transaction boundary replica
    @staticmethod
    def commit_acceptance_transaction(
        plan_db_path: str | os.PathLike[str], *,
        observation_id: str, plan_id: str, step_id: str, run_id: str,
        attempt_id: str, receipt_id: str, namespace: str = NAMESPACE_TEST_ONLY,
    ) -> dict:
        """P0-3 semantic regression: ACCEPTED + receipt + outbox in one txn.

        This is a faithful, self-contained replica of the TASK 07 transaction
        boundary. It is used because the full TASK 07 runtime cannot be loaded
        in this environment (its A6.1 Ed25519 module needs ``cryptography``).
        The frozen TASK 07 source and its P0-3 evidence are left untouched.
        """
        if namespace != NAMESPACE_TEST_ONLY:
            raise A6AuthorityError(PRODUCTION_DEPENDENCY_UNSATISFIED,
                                   "production acceptance is not available")
        conn = sqlite3.connect(str(plan_db_path))
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS trusted_step_state ("
                "plan_id TEXT, step_id TEXT, run_id TEXT, attempt_id TEXT, state TEXT,"
                " PRIMARY KEY (plan_id, step_id, run_id, attempt_id))"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS trusted_review_projection_receipts ("
                "receipt_id TEXT PRIMARY KEY, plan_id TEXT, step_id TEXT, namespace TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS trusted_review_observation_outbox ("
                "observation_id TEXT PRIMARY KEY, outbox_id TEXT UNIQUE, receipt_id TEXT,"
                " state TEXT, namespace TEXT)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO trusted_step_state VALUES (?,?,?,?,?)",
                (plan_id, step_id, run_id, attempt_id, "ACCEPTED"),
            )
            conn.execute(
                "INSERT INTO trusted_review_projection_receipts VALUES (?,?,?,?)",
                (receipt_id, plan_id, step_id, namespace),
            )
            conn.execute(
                "INSERT INTO trusted_review_observation_outbox VALUES (?,?,?,?,?)",
                (observation_id, observation_id, receipt_id, "PENDING", namespace),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "observation_id": observation_id, "receipt_id": receipt_id,
            "state": "ACCEPTED", "namespace": namespace,
        }

    @staticmethod
    def leader_consume_once(db_path: str | os.PathLike[str], *,
                            observation_id: str, consumer_id: str) -> bool:
        """Leader idempotent observation consumption. Returns True only once."""
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS leader_observation_consumed ("
                "observation_id TEXT PRIMARY KEY, consumer_id TEXT)"
            )
            cursor = conn.execute(
                "INSERT OR IGNORE INTO leader_observation_consumed VALUES (?,?)",
                (observation_id, consumer_id),
            )
            conn.commit()
            return cursor.rowcount == 1
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
