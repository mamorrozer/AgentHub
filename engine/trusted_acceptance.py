"""Consumer-side verification of a signed reviewer-service envelope.

A5.3 closes the acceptance chain:

* the envelope is signed by the separately operated reviewer service;
* the reviewer signature is re-verified against the read-only registry;
* the nonce, review record and outbox are read back from the service DB;
* every plan/step/attempt/run/prompt/artifact/finding/remediation/revalidation
  binding is re-read from PlanStore, Ledger and the actual file bytes;
* the artifact and evidence bytes are published as an immutable copy BEFORE
  the PlanStore commit, so a post-verification file swap cannot change what
  was accepted;
* only a verifier-minted ``ProjectionToken`` can be projected into PlanStore.

No claim is made that two SQLite files commit atomically.  The service record
and its outbox are one transaction; the PlanStore projection is idempotent and
replayable; an unprojected outbox simply stays pending.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone

from acceptance_provenance import _mint_projection_token, canonical_json
from gate_config import (SealedConfig, TestOnlyConfig, derive_trust_anchors)
from os_identity import fs_identity
from os_identity.authority import TrustedAuthority
from os_identity.errors import A6Error
from os_identity.verifier import AttestationVerifier, VerificationContext
from review_authority import AuthorityError, PlanAuthorityReader, sha256_bytes
from sqlite_init import connect as sqlite_connect
from sqlite_init import initialize_database
from trusted_reviewer import CredentialError, canonical_json_bytes, _parse_time, _stamp

ENVELOPE_SCHEMA = "ah-review-envelope/2"
REVIEWER_EVIDENCE_AUDIENCE_TEST_ONLY = "ah-a6-2-consumer-testonly"
_SERVICE_SIG = re.compile(r"[A-Za-z0-9_-]{86}\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")

ENVELOPE_FIELDS = (
    "schema", "envelope_id", "review_id", "issuer", "key_id", "audience",
    "service_key_id", "service_instance", "purpose", "identity_level",
    "reviewer_subject", "producer_subject", "reviewer_role",
    "plan_id", "step_id", "attempt_id", "run_id", "plan_sha256",
    "prompt_sha256", "artifact_sha256", "artifact_copy_sha256",
    "review_evidence_sha256", "finding_set_sha256", "remediation_sha256",
    "revalidation_evidence_sha256", "conclusion", "issued_at", "expires_at",
    "nonce", "review_evidence_path", "artifact_copy_path", "synthetic_run",
    "credential", "service_signature",
)
_SIGNED_FIELDS = tuple(f for f in ENVELOPE_FIELDS if f != "service_signature")
# A6.1-R1 optional bindings. They are covered by the service signature when
# present; A5 envelopes without them keep the exact historical signature bytes.
ENVELOPE_OPTIONAL_FIELDS = (
    "launch_fact_sha256", "outcome_fact_sha256", "attestation_sha256",
    "grant_id", "grant_sha256", "grant_signed_sha256", "host_instance_id",
    "host_key_id", "consumer_id", "state_version", "mode", "submission_binding",
    "authority_purpose",
    # RC1 P0-01: full execution identity carried from the authoritative facts.
    "launch_id", "executor_pid", "process_start_time_utc",
    "grant_consumed_at", "grant_consumer_id", "launch_created_at",
    "outcome_created_at", "launch_issued_at", "outcome_issued_at",
    "authority_binding_sha256",
    # RC1 P0-03: the reviewer-service-signed evidence digest and its key.
    "reviewer_evidence_sha256", "reviewer_evidence_signer_key_id",
    # RC2: the service-derived, independently signed review conclusion.
    "review_conclusion", "review_conclusion_sha256", "review_conclusion_path",
    "review_policy_id", "review_policy_sha256", "review_evidence_copy_path",
)
_ENVELOPE_ALLOWED = frozenset(ENVELOPE_FIELDS) | frozenset(ENVELOPE_OPTIONAL_FIELDS)
_TEST_ONLY_LAUNCH_SENTINEL = hashlib.sha256(
    b"TEST_ONLY:NO_LAUNCH_FACT").hexdigest()
_TEST_ONLY_OUTCOME_SENTINEL = hashlib.sha256(
    b"TEST_ONLY:NO_OUTCOME_FACT").hexdigest()


class EnvelopeError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _strict_json(raw):
    try:
        value = json.loads(raw.decode("utf-8"),
                           object_pairs_hook=_no_duplicates,
                           parse_constant=lambda _: (_ for _ in ()).throw(
                               EnvelopeError("NON_FINITE_JSON", "non-finite JSON value")))
    except EnvelopeError:
        raise
    except (UnicodeError, ValueError, TypeError) as exc:
        raise EnvelopeError("ENVELOPE_NOT_JSON", "envelope is not strict UTF-8 JSON") from exc
    return value


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise EnvelopeError("DUPLICATE_JSON_KEY", "duplicate JSON key %r" % key)
        result[key] = value
    return result


def signature_bytes(text):
    if not isinstance(text, str) or not _SERVICE_SIG.fullmatch(text):
        raise EnvelopeError("SIGNATURE_MALFORMED", "signature must be base64url Ed25519")
    try:
        raw = base64.urlsafe_b64decode(text + "==")
    except (ValueError, TypeError) as exc:
        raise EnvelopeError("SIGNATURE_MALFORMED", "signature encoding is invalid") from exc
    if len(raw) != 64:
        raise EnvelopeError("SIGNATURE_MALFORMED", "signature must be 64 bytes")
    return raw


def _require_hex(value, field):
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise EnvelopeError("BINDING_MALFORMED", "%s must be a lowercase SHA-256" % field)


class ImmutableArtifactStore:
    """Content-addressed copies that cannot be replaced by a path swap."""

    def __init__(self, root):
        self.root = os.path.realpath(root)
        self.objects = os.path.join(self.root, "objects")
        os.makedirs(self.objects, exist_ok=True)

    def publish(self, data, expected_sha256, *, label):
        if sha256_bytes(data) != expected_sha256:
            raise EnvelopeError("ARTIFACT_CHANGED",
                                "%s bytes do not match the signed digest" % label)
        target = os.path.join(self.objects, expected_sha256)
        if os.path.exists(target):
            try:
                with open(target, "rb") as stream:
                    existing = stream.read()
            except OSError as exc:
                raise EnvelopeError("COPY_UNAVAILABLE", "existing copy is unreadable: %s" % exc) from exc
            if sha256_bytes(existing) != expected_sha256:
                raise EnvelopeError("COPY_CORRUPT", "existing immutable copy is corrupt")
            return target
        dir_fd = None
        if os.name != "nt":
            dir_fd = os.open(self.objects, os.O_RDONLY)
        try:
            fd, tmp = tempfile.mkstemp(prefix=".incoming-", dir=self.objects)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            try:
                os.link(tmp, target)
            except OSError:
                # Windows without hard links: exclusive create under a lock-ish name.
                try:
                    with open(target, "xb") as stream:
                        stream.write(data)
                        stream.flush()
                        os.fsync(stream.fileno())
                except FileExistsError:
                    pass
            finally:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            if dir_fd is not None:
                os.fsync(dir_fd)
        finally:
            if dir_fd is not None:
                os.close(dir_fd)
        try:
            with open(target, "rb") as stream:
                if sha256_bytes(stream.read()) != expected_sha256:
                    raise EnvelopeError("COPY_CORRUPT", "immutable copy failed verification")
        except OSError as exc:
            raise EnvelopeError("COPY_UNAVAILABLE", "immutable copy cannot be read back") from exc
        return target


_INBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_inbox (
    envelope_sha256 TEXT PRIMARY KEY,
    outbox_id TEXT NOT NULL UNIQUE,
    review_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    status TEXT NOT NULL,
    identity_level TEXT NOT NULL,
    projected_at TEXT,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_nonces (
    issuer TEXT NOT NULL,
    audience TEXT NOT NULL,
    nonce TEXT NOT NULL,
    envelope_sha256 TEXT NOT NULL,
    consumed_at TEXT NOT NULL,
    PRIMARY KEY (issuer, audience, nonce)
);
CREATE TRIGGER IF NOT EXISTS review_nonces_no_delete
    BEFORE DELETE ON review_nonces BEGIN
        SELECT RAISE(ABORT, 'consumed review nonces cannot be deleted');
    END;
CREATE TRIGGER IF NOT EXISTS review_nonces_no_reissue
    BEFORE UPDATE OF envelope_sha256 ON review_nonces BEGIN
        SELECT RAISE(ABORT, 'consumed review nonce is immutable');
    END;
CREATE TABLE IF NOT EXISTS review_projection_intents (
    outbox_id TEXT PRIMARY KEY,
    envelope_sha256 TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    detail_json TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS review_intents_no_delete
    BEFORE DELETE ON review_projection_intents BEGIN
        SELECT RAISE(ABORT, 'review projection intents cannot be deleted');
    END;
CREATE TRIGGER IF NOT EXISTS review_intents_no_reset
    BEFORE UPDATE OF state ON review_projection_intents
    WHEN OLD.state = 'PROJECTED' AND NEW.state != 'PROJECTED' BEGIN
        SELECT RAISE(ABORT, 'projected review intent cannot be reset');
    END;
"""


class TrustedAcceptanceGate:
    """Verify a service envelope, then project it idempotently into PlanStore."""

    def __init__(self, *, plan_db=None, ledger_db=None, artifact_root=None,
                 reviewer_db=None, pinned_service_key_path=None,
                 pinned_service_key_id=None, inbox_db=None, copy_store=None,
                 evidence_root=None, allow_test_only=False,
                 max_clock_skew_seconds=120, sealed_config=None,
                 test_only_config=None, attestation_verifier=None,
                 verification_context=None, host_authority=None,
                 legacy_fixture=False):
        # A6.1-R2 trust-anchor rules.
        # Production: every anchor comes from the sealed config, the verifier
        # is built by the Authority, and any caller-supplied verification
        # input is an injection attempt. Legacy: the historical TEST_ONLY call
        # shape, kept so the 599-item suite still runs; it can never accept a
        # production envelope because it has no sealed config.
        # RC2: legacy_fixture is an explicitly isolated historical entry.  The
        # normal RC2 gate never allows reviewer evidence to be omitted.
        if legacy_fixture and sealed_config is not None:
            raise EnvelopeError("LEGACY_FIXTURE_NOT_ALLOWED",
                                "a legacy fixture gate cannot carry a sealed config")
        self.legacy_fixture = bool(legacy_fixture)
        if sealed_config is not None and test_only_config is not None:
            raise EnvelopeError("SEALED_CONFIG_NOT_ALLOWED",
                                "cannot pass production and TEST_ONLY configs together")
        if sealed_config is not None:
            if not isinstance(sealed_config, SealedConfig):
                raise EnvelopeError("SEALED_CONFIG_REQUIRED",
                                    "production gate requires a SealedConfig object")
            if sealed_config.test_only:
                raise EnvelopeError("SEALED_CONFIG_NOT_ALLOWED",
                                    "SealedConfig cannot carry TEST_ONLY namespaces")
            if allow_test_only:
                raise EnvelopeError("TEST_ONLY_NOT_ALLOWED_IN_PRODUCTION",
                                    "production gate cannot allow TEST_ONLY envelopes")
            try:
                TrustedAuthority.reject_caller_verifier(
                    attestation_verifier=attestation_verifier,
                    verification_context=verification_context)
            except A6Error as exc:
                raise EnvelopeError(exc.code, exc.message) from exc
            self.sealed_config = sealed_config
            self.test_only_config = None
            self.production_mode = True
            self.mode = "PRODUCTION"
            allow_test_only = False
            anchors = derive_trust_anchors(
                sealed_config, plan_db=plan_db, ledger_db=ledger_db,
                artifact_store=artifact_root, evidence_root=evidence_root,
                reviewer_db=reviewer_db,
                pinned_service_key_path=pinned_service_key_path,
                pinned_service_key_id=pinned_service_key_id,
                inbox_db=inbox_db, copy_store=copy_store)
            plan_db = anchors["plan_db"]
            ledger_db = anchors["ledger_db"]
            artifact_root = anchors["artifact_store"]
            evidence_root = anchors["evidence_root"]
            reviewer_db = anchors["reviewer_db"]
            pinned_service_key_path = anchors["reviewer_key_path"]
            pinned_service_key_id = anchors["reviewer_service_key_id"]
            inbox_db = anchors["inbox_db"]
            copy_store = anchors["copy_store"]
            # Production never inherits a verifier; verify() builds one from
            # the Authority after the eligibility and anchor checks.
            attestation_verifier = None
        elif test_only_config is not None:
            if not isinstance(test_only_config, TestOnlyConfig):
                raise EnvelopeError("TEST_ONLY_CONFIG_MISMATCH",
                                    "TEST_ONLY gate requires a TestOnlyConfig object")
            self.sealed_config = None
            self.test_only_config = test_only_config
            self.production_mode = False
            self.mode = "ATTESTED_TEST_ONLY"
            anchors = derive_trust_anchors(
                test_only_config, plan_db=plan_db, ledger_db=ledger_db,
                artifact_store=artifact_root, evidence_root=evidence_root,
                reviewer_db=reviewer_db,
                pinned_service_key_path=pinned_service_key_path,
                pinned_service_key_id=pinned_service_key_id,
                inbox_db=inbox_db, copy_store=copy_store)
            plan_db = anchors["plan_db"]
            ledger_db = anchors["ledger_db"]
            artifact_root = anchors["artifact_store"]
            evidence_root = anchors["evidence_root"]
            reviewer_db = anchors["reviewer_db"]
            pinned_service_key_path = anchors["reviewer_key_path"]
            pinned_service_key_id = anchors["reviewer_service_key_id"]
            inbox_db = anchors["inbox_db"]
            copy_store = anchors["copy_store"]
            allow_test_only = True
        else:
            self.sealed_config = None
            self.test_only_config = None
            self.production_mode = False
            self.mode = "LEGACY_REGRESSION"

        # A not-yet-eligible SealedConfig is deliberately not initialized:
        # verify() rejects PRODUCTION before any caller path or key is used.
        eligible = bool(sealed_config is not None
                        and sealed_config.production_eligible)
        need_paths = sealed_config is None or eligible
        if need_paths and any(value is None for value in (
                plan_db, ledger_db, artifact_root, reviewer_db,
                pinned_service_key_path, pinned_service_key_id, inbox_db,
                copy_store)):
            raise EnvelopeError("SEALED_CONFIG_REQUIRED",
                                "trust anchors must come from a sealed config")
        self.attestation_verifier = attestation_verifier
        self.verification_context = verification_context
        self.host_authority = host_authority
        self._config = sealed_config if sealed_config is not None else test_only_config
        self.require_attestation = bool(test_only_config is not None)
        self.plan_db = os.path.abspath(plan_db) if plan_db is not None else ""
        self.last_observation_id = None
        self.ledger_db = os.path.abspath(ledger_db) if ledger_db is not None else ""
        self.artifact_root = os.path.realpath(artifact_root) if artifact_root else ""
        self.evidence_root = os.path.realpath(evidence_root or artifact_root
                                              or ".") if artifact_root else ""
        self.reviewer_db = os.path.abspath(reviewer_db) if reviewer_db is not None else ""
        self.pinned_service_key_path = (os.path.abspath(pinned_service_key_path)
                                        if pinned_service_key_path is not None else "")
        self.pinned_service_key_id = pinned_service_key_id
        self.inbox_db = os.path.abspath(inbox_db) if inbox_db is not None else ""
        self.copy_store = ImmutableArtifactStore(copy_store) if copy_store else None
        self.copy_store_root = self.copy_store.root if self.copy_store else ""
        self.allow_test_only = bool(allow_test_only)
        self.max_clock_skew_seconds = int(max_clock_skew_seconds)
        self._trust_initialized = False
        self._service_public_key = None
        self._anchor_audit = None
        if need_paths:
            initialize_database(self.inbox_db, _INBOX_SCHEMA, None, user_version=1)
            self._service_public_key = self._load_pinned_key()
            self._trust_initialized = True

    def _require_live_production_eligibility(self) -> None:
        """Re-evaluate qualification; a stale boolean is not enough."""
        try:
            self.sealed_config.require_production_eligible()
        except A6Error as exc:
            raise EnvelopeError(exc.code, exc.message) from exc

    def assert_production_anchors(self) -> dict:
        """Re-derive every anchor from the sealed config and verify identity.

        Reachable only after the eligibility gate opens; covered directly by
        negative tests in this stage because eligibility is closed by design.
        """
        if not self.production_mode or self.sealed_config is None:
            raise EnvelopeError("SEALED_CONFIG_REQUIRED",
                                "production anchors need a sealed config")
        try:
            anchors = derive_trust_anchors(
                self.sealed_config, plan_db=self.plan_db,
                ledger_db=self.ledger_db, artifact_store=self.artifact_root,
                evidence_root=self.evidence_root, reviewer_db=self.reviewer_db,
                pinned_service_key_path=self.pinned_service_key_path,
                pinned_service_key_id=self.pinned_service_key_id,
                inbox_db=self.inbox_db, copy_store=self.copy_store_root,
                require_verified=True)
        except A6Error as exc:
            self._anchor_audit = {"verified": False, "error_code": exc.code,
                                  "branch": exc.branch}
            raise EnvelopeError(exc.code, exc.message) from exc
        self._anchor_audit = anchors["_audit"]
        return anchors

    def _build_production_verifier(self):
        """The Authority builds the production verifier; callers never do."""
        try:
            verifier = TrustedAuthority.build_verifier(self.sealed_config)
        except A6Error as exc:
            raise EnvelopeError(exc.code, exc.message) from exc
        self.attestation_verifier = verifier
        return verifier

    def _load_pinned_key(self):
        if not os.path.isfile(self.pinned_service_key_path):
            raise EnvelopeError("PINNED_KEY_MISSING", "pinned service public key is missing")
        with open(self.pinned_service_key_path, "rb") as stream:
            raw = stream.read()
        if len(raw) == 64 and re.fullmatch(rb"[0-9a-fA-F]{64}", raw):
            raw = bytes.fromhex(raw.decode("ascii"))
        if len(raw) != 32:
            raise EnvelopeError("PINNED_KEY_INVALID", "pinned key must be 32 raw Ed25519 bytes")
        return raw

    def _pinned_reviewer_evidence_key(self, raw: bytes) -> str:
        """Resolve the reviewer evidence key from the Gate's trusted pin.

        The caller never gets to nominate the reviewer evidence key.  The raw
        evidence names its signer fingerprint; that fingerprint must equal the
        configured, read-only reviewer-service public key.  A caller-supplied
        key cannot override this lookup.
        """
        try:
            body = json.loads(bytes(raw).decode("utf-8"))
            signer = body["signer_key_id"]
        except (ValueError, UnicodeError, KeyError, TypeError) as exc:
            raise EnvelopeError("REVIEWER_EVIDENCE_SCHEMA",
                                "reviewer evidence has no signer key id") from exc
        if not isinstance(signer, str) or not _HEX64.match(signer):
            raise EnvelopeError("REVIEWER_EVIDENCE_SCHEMA",
                                "reviewer evidence signer key id is malformed")
        trust_path = os.path.join(self.evidence_root, "state", "reviewer_trust",
                                  "current.json")
        if not os.path.isfile(trust_path):
            raise EnvelopeError("REVIEWER_EVIDENCE_PIN_MISSING",
                                "no reviewer trust anchor was constructed for this store")
        try:
            with open(trust_path, "r", encoding="utf-8") as stream:
                anchor = json.load(stream)
            public = base64.urlsafe_b64decode(
                str(anchor["public_key_b64url"]) + "==")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise EnvelopeError("REVIEWER_EVIDENCE_PIN_INVALID",
                                "reviewer trust anchor is malformed") from exc
        if len(public) != 32 or hashlib.sha256(public).hexdigest() != signer:
            raise EnvelopeError("REVIEWER_EVIDENCE_PIN_INVALID",
                                "reviewer evidence key differs from the constructed pin")
        return base64.urlsafe_b64encode(public).rstrip(b"=").decode("ascii")

    # ---- verification -------------------------------------------------
    def verify(self, envelope_bytes, *, now=None, attestation_bytes=None,
               reviewer_evidence_bytes=None, reviewer_evidence_pin=None,
               reviewer_evidence_audience=None,
               require_reviewer_evidence=None):
        # RC2 normal entry: the original reviewer-service-signed evidence is
        # mandatory and cannot be disabled by the caller.  The historical
        # fixture gate is constructed with legacy_fixture=True and is the only
        # place where omission is tolerated.
        if self.legacy_fixture:
            require_evidence = bool(require_reviewer_evidence)
        else:
            if require_reviewer_evidence is False:
                raise EnvelopeError(
                    "REVIEWER_EVIDENCE_DISABLE_FORBIDDEN",
                    "the normal RC2 entry always consumes reviewer-signed evidence")
            require_evidence = True
        if not isinstance(envelope_bytes, (bytes, bytearray)):
            raise EnvelopeError("ENVELOPE_BYTES_REQUIRED", "exact envelope bytes are required")
        raw = bytes(envelope_bytes)
        envelope = _strict_json(raw)
        if (not isinstance(envelope, dict)
                or not set(ENVELOPE_FIELDS).issubset(envelope)
                or not set(envelope).issubset(_ENVELOPE_ALLOWED)):
            raise EnvelopeError("ENVELOPE_FIELDS", "envelope fields are missing or extra")
        if canonical_json_bytes(envelope) != raw:
            raise EnvelopeError("ENVELOPE_NOT_CANONICAL", "envelope JSON is not canonical")
        if envelope["schema"] != ENVELOPE_SCHEMA:
            raise EnvelopeError("ENVELOPE_SCHEMA", "unsupported envelope schema")
        if envelope["purpose"] not in ("PRODUCTION", "TEST_ONLY"):
            raise EnvelopeError("PURPOSE_INVALID", "purpose must be PRODUCTION or TEST_ONLY")
        if envelope["identity_level"] not in ("OS_VERIFIED", "TEST_ONLY", "NOT_VERIFIED"):
            raise EnvelopeError("IDENTITY_LEVEL_INVALID", "unknown identity level")
        production_attested = (envelope["purpose"] != "TEST_ONLY"
                               and attestation_bytes is not None)
        if envelope["purpose"] == "TEST_ONLY":
            if not self.allow_test_only:
                raise EnvelopeError("TEST_ONLY_REJECTED",
                                    "TEST_ONLY envelopes cannot be projected in production")
            if self.require_attestation and attestation_bytes is None:
                raise EnvelopeError("NOT_OS_VERIFIED",
                                    "TEST_ONLY gate requires an attestation result")
        elif not production_attested:
            # Legacy A5 diagnostic order is preserved for the 599-item suite:
            # a self-reported NOT_VERIFIED/TEST_ONLY envelope still fails at
            # the historical code. Anything that claims OS_VERIFIED must then
            # present a SealedConfig; the old caller-key bypass is closed here.
            if envelope["identity_level"] != "OS_VERIFIED":
                raise EnvelopeError("INDEPENDENT_IDENTITY_NOT_VERIFIED",
                                    "production envelope was not signed by an OS-verified service")
            if not isinstance(envelope["service_instance"], dict) or \
                    envelope["service_instance"].get("os_principal_verified") is not True:
                raise EnvelopeError("INDEPENDENT_IDENTITY_NOT_VERIFIED",
                                    "service instance does not prove an independent OS principal")
            if self.sealed_config is None:
                raise EnvelopeError("SEALED_CONFIG_REQUIRED",
                                    "production acceptance requires a SealedConfig")
            self._require_live_production_eligibility()
            raise EnvelopeError("NOT_OS_VERIFIED",
                                "production acceptance requires a detached attestation")
        else:
            # Production attested path: envelope identity_level and
            # service_instance.os_principal_verified are diagnostic only.
            if self.sealed_config is None:
                raise EnvelopeError("SEALED_CONFIG_REQUIRED",
                                    "production acceptance requires a SealedConfig")
            self._require_live_production_eligibility()
            # Only after eligibility: every anchor must resolve to a provable
            # file identity, and the verifier must come from the Authority.
            self.assert_production_anchors()
            if self.attestation_verifier is None:
                self._build_production_verifier()
        if envelope["reviewer_subject"] == envelope["producer_subject"]:
            raise EnvelopeError("SEPARATION_VIOLATION", "reviewer and producer are the same subject")
        if envelope["reviewer_role"] != "REVIEWER":
            raise EnvelopeError("ROLE_INVALID", "signing key is not bound to the REVIEWER role")
        for field in ("plan_sha256", "prompt_sha256", "artifact_sha256",
                      "artifact_copy_sha256", "review_evidence_sha256", "finding_set_sha256"):
            _require_hex(envelope[field], field)
        for field in ("remediation_sha256", "revalidation_evidence_sha256"):
            if envelope[field] is not None:
                _require_hex(envelope[field], field)
        if not isinstance(envelope["synthetic_run"], bool):
            raise EnvelopeError("SYNTHETIC_FLAG_INVALID", "synthetic_run must be boolean")

        moment = (now or datetime.now(timezone.utc))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        moment = moment.astimezone(timezone.utc)
        issued, expires = _parse_time(envelope["issued_at"]), _parse_time(envelope["expires_at"])
        if expires <= issued or (expires - issued).total_seconds() > 3600:
            raise EnvelopeError("TIME_BOUNDS", "envelope lifetime must be 1..3600 seconds")
        if issued > moment or (moment - issued).total_seconds() > self.max_clock_skew_seconds:
            raise EnvelopeError("TIME_BOUNDS", "envelope is future-dated or outside clock skew")
        if expires <= moment:
            raise EnvelopeError("ENVELOPE_EXPIRED", "envelope is expired")

        # Service signature over the exact canonical unsigned envelope.
        if envelope["service_key_id"] != self.pinned_service_key_id:
            raise EnvelopeError("SERVICE_KEY_MISMATCH", "service key id differs from the pin")
        unsigned = {key: value for key, value in envelope.items()
                    if key != "service_signature"}
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        try:
            Ed25519PublicKey.from_public_bytes(self._service_public_key).verify(
                signature_bytes(envelope["service_signature"]),
                canonical_json_bytes(unsigned))
        except (InvalidSignature, ValueError) as exc:
            raise EnvelopeError("SERVICE_SIGNATURE_INVALID",
                                "service signature does not verify") from exc
        if envelope["artifact_copy_sha256"] != envelope["artifact_sha256"]:
            raise EnvelopeError("ARTIFACT_COPY_MISMATCH",
                                "signed copy digest differs from the artifact digest")

        credential = envelope["credential"]
        if not isinstance(credential, dict):
            raise EnvelopeError("CREDENTIAL_MISSING", "signed reviewer credential is missing")
        if credential.get("schema") == "ah-review-request/1":
            # RC2 normal path: the request carries bindings only.  A conclusion
            # field in a caller request is forbidden and makes the envelope
            # unusable even if somebody signs it.
            if "conclusion" in credential:
                raise EnvelopeError("CALLER_CONCLUSION_FORBIDDEN",
                                    "a review request cannot select a conclusion")
            if credential.get("policy_id") != envelope.get("review_policy_id") or \
                    credential.get("policy_sha256") != envelope.get("review_policy_sha256"):
                raise EnvelopeError("REVIEW_POLICY_MISMATCH",
                                    "credential and envelope name different policies")
        else:
            if credential.get("reviewer_subject") != envelope["reviewer_subject"] or \
                    credential.get("producer_subject") != envelope["producer_subject"] or \
                    credential.get("conclusion") != envelope["conclusion"] or \
                    credential.get("nonce") != envelope["nonce"]:
                raise EnvelopeError("CREDENTIAL_MISMATCH", "envelope and credential disagree")
            if "review_conclusion" in envelope:
                raise EnvelopeError("LEGACY_CREDENTIAL_WITH_CONCLUSION",
                                    "a service-derived conclusion requires a review request")
        self._verify_reviewer_registry(credential, envelope)

        # Read the service's own record/outbox back; do not trust the envelope.
        record = self._read_service_record(envelope)
        if record["credential_sha256"] != hashlib.sha256(canonical_json_bytes(credential)).hexdigest():
            raise EnvelopeError("CREDENTIAL_RECORD_MISMATCH", "service record binds another credential")

        envelope_sha = sha256_bytes(raw)
        # Attested paths must run the attestation verifier before any replay
        # token is minted; the legacy TEST_ONLY replay shortcut stays intact.
        replay = (None if attestation_bytes is not None
                  else self._replay_projection(envelope, envelope_sha))
        if replay is not None:
            host_snapshot = self._host_authority_snapshot(envelope)
            token = _mint_projection_token(
                outbox_id=envelope["envelope_id"], review_id=envelope["review_id"],
                envelope_sha256=envelope_sha, issuer=envelope["issuer"],
                key_id=envelope["key_id"], audience=envelope["audience"],
                reviewer_subject=envelope["reviewer_subject"],
                producer_subject=envelope["producer_subject"],
                conclusion=envelope["conclusion"], plan_id=envelope["plan_id"],
                step_id=envelope["step_id"], attempt_id=envelope["attempt_id"],
                run_id=envelope["run_id"], plan_sha256=envelope["plan_sha256"],
                prompt_sha256=envelope["prompt_sha256"],
                artifact_sha256=envelope["artifact_sha256"],
                artifact_copy_path=replay["artifact_copy_path"],
                artifact_copy_sha256=envelope["artifact_copy_sha256"],
                review_evidence_sha256=envelope["review_evidence_sha256"],
                finding_set_sha256=envelope["finding_set_sha256"],
                remediation_sha256=envelope["remediation_sha256"],
                revalidation_evidence_sha256=envelope["revalidation_evidence_sha256"],
                nonce=envelope["nonce"], purpose=envelope["purpose"],
                identity_level=envelope["identity_level"],
                service_instance=envelope["service_instance"],
                verified_at=_stamp((now or datetime.now(timezone.utc))),
                ledger_run_state="REPLAYED_PROJECTED",
                synthetic_run=bool(envelope["synthetic_run"]),
                config_sha256=getattr(self._config, "config_sha256", "") or "",
                consumer_id=envelope.get("consumer_id", "") or "",
                namespace=("TEST_ONLY" if envelope["purpose"] == "TEST_ONLY"
                           else "PRODUCTION"),
                state_version=int(envelope.get("state_version", 0) or 0),
                attestation_sha256="",
                attestation_copy_path=replay.get("attestation_copy_path", ""),
                reviewer_evidence_path=replay.get("reviewer_evidence_path", ""),
                reviewer_evidence_size=int(replay.get("reviewer_evidence_size", 0) or 0),
                review_conclusion_sha256=replay.get("review_conclusion_sha256", ""),
                review_conclusion_path=replay.get("review_conclusion_path", ""),
                review_policy_sha256=replay.get("review_policy_sha256", ""),
                gate_id=replay.get("gate_id", ""),
                **self._authority_token_fields(host_snapshot),
            )
            return {"token": token, "projection": replay, "snapshot": None,
                    "envelope": envelope, "envelope_sha256": envelope_sha,
                    "host_snapshot": host_snapshot}

        authorities = PlanAuthorityReader(self.plan_db, self.ledger_db,
                                          self.artifact_root, self.evidence_root)
        try:
            snapshot = authorities.read_envelope_authority({
                "plan_id": envelope["plan_id"], "step_id": envelope["step_id"],
                "review_evidence_path": self._resolve_review_evidence(envelope),
                "synthetic_run": envelope["synthetic_run"],
            })
        except AuthorityError as exc:
            raise EnvelopeError(exc.code, str(exc)) from exc
        self._check_authority(snapshot, envelope)
        review_conclusion_doc = None
        if "review_conclusion" in envelope:
            review_conclusion_doc = self._verify_review_conclusion(
                envelope, snapshot, credential, record)
            if review_conclusion_doc["conclusion"] != "ACCEPT":
                # Signed rejection / incomplete review: the Gate decides there
                # is no business submission.  No token, no inbox intent, no
                # PlanStore mutation.
                return {
                    "token": None, "projection": None, "snapshot": snapshot,
                    "envelope": envelope, "envelope_sha256": envelope_sha,
                    "review_decision": review_conclusion_doc["conclusion"],
                    "review_conclusion": review_conclusion_doc,
                    "review_conclusion_sha256": envelope["review_conclusion_sha256"],
                    "identity_level": envelope["identity_level"],
                    "host_snapshot": None,
                }
        host_snapshot = self._host_authority_snapshot(envelope)

        derived_identity = envelope["identity_level"]
        attestation_sha256 = ""
        if attestation_bytes is not None:
            result, context = self._verify_acceptance_attestation(
                envelope, snapshot, credential, raw, attestation_bytes)
            if result.test_only:
                if self.production_mode:
                    raise EnvelopeError("TEST_ONLY_ARTIFACT_REJECTED",
                                        "TEST_ONLY attestation cannot prove production")
                derived_identity = "TEST_ONLY"
            else:
                if not self.production_mode:
                    raise EnvelopeError("TEST_ONLY_CONTEXT_REJECTED",
                                        "production attestation cannot enter a TEST_ONLY gate")
                derived_identity = "OS_VERIFIED"
            attestation_sha256 = result.attestation_sha256
            declared = envelope.get("attestation_sha256")
            if declared is not None and declared != attestation_sha256:
                raise EnvelopeError("ATTESTATION_SUBMISSION_BINDING_MISMATCH",
                                    "envelope binds another attestation")

        if review_conclusion_doc is None:
            # Historical envelope semantics: ACCEPTED must have an empty
            # finding set; REJECTED must name findings.
            if envelope["conclusion"] == "ACCEPTED" and snapshot["findings"]:
                raise EnvelopeError("FINDINGS_ON_ACCEPT",
                                    "an accepted review must have an empty finding set")
            if envelope["conclusion"] == "REJECTED" and not snapshot["findings"]:
                raise EnvelopeError("FINDINGS_REQUIRED",
                                    "a rejected review must name at least one finding")
            if envelope["conclusion"] == "ACCEPTED" and not snapshot["all_checks_ok"]:
                raise EnvelopeError("CHECKS_NOT_OK",
                                    "acceptance requires successful objective checks")
            if snapshot.get("finding_errors"):
                raise EnvelopeError("FINDING_SET_INVALID",
                                    "legacy review evidence has malformed findings")
        else:
            if envelope["conclusion"] != "ACCEPTED":
                raise EnvelopeError("CONCLUSION_STATE_INVALID",
                                    "non-accept conclusion reached the projection path")
            if snapshot.get("finding_errors"):
                raise EnvelopeError("FINDING_SET_INVALID",
                                    "review evidence has malformed findings")

        # RC1 P0-03: the Gate verifies the evidence that the *reviewer service*
        # signed, not a main-process reconstruction.  When required, an
        # acceptance without that original evidence never reaches projection.
        reviewer_evidence_sha256 = ""
        reviewer_evidence_signer = ""
        if reviewer_evidence_bytes is None:
            if require_evidence:
                raise EnvelopeError(
                    "REVIEWER_EVIDENCE_MISSING",
                    "acceptance requires the reviewer service's signed evidence")
        else:
            if self.legacy_fixture:
                if not reviewer_evidence_pin:
                    raise EnvelopeError("REVIEWER_EVIDENCE_PIN_REQUIRED",
                                        "the legacy fixture reviewer evidence key is not pinned")
                evidence_pin = reviewer_evidence_pin
                evidence_audience = (reviewer_evidence_audience
                                     or envelope["audience"])
            else:
                if reviewer_evidence_pin is not None or reviewer_evidence_audience is not None:
                    raise EnvelopeError(
                        "CALLER_TRUST_OVERRIDE_FORBIDDEN",
                        "reviewer evidence pin/audience are fixed by the Gate, "
                        "not by the runtime caller")
                evidence_pin = self._pinned_reviewer_evidence_key(
                    bytes(reviewer_evidence_bytes))
                evidence_audience = REVIEWER_EVIDENCE_AUDIENCE_TEST_ONLY
            from reviewer_evidence import (ReviewerEvidenceError,
                                           verify_reviewer_evidence)
            try:
                evidence_body = verify_reviewer_evidence(
                    reviewer_evidence_bytes, public_key_b64url=evidence_pin,
                    binding={
                        "plan_id": envelope["plan_id"], "step_id": envelope["step_id"],
                        "run_id": envelope["run_id"], "attempt_id": envelope["attempt_id"],
                        "grant_id": envelope.get("grant_id", ""),
                        "host_instance_id": envelope.get("host_instance_id", ""),
                        "artifact_digest": envelope["artifact_sha256"],
                    },
                    audience=evidence_audience)
            except ReviewerEvidenceError as exc:
                raise EnvelopeError(exc.code, str(exc)) from exc
            reviewer_evidence_sha256 = sha256_bytes(bytes(reviewer_evidence_bytes))
            reviewer_evidence_signer = evidence_body["signer_key_id"]
            declared = envelope.get("reviewer_evidence_sha256")
            if declared is not None and declared != reviewer_evidence_sha256:
                raise EnvelopeError("REVIEWER_EVIDENCE_MISMATCH",
                                    "envelope binds another reviewer evidence")
            if (envelope.get("reviewer_evidence_signer_key_id") is not None
                    and envelope["reviewer_evidence_signer_key_id"] != reviewer_evidence_signer):
                raise EnvelopeError("REVIEWER_EVIDENCE_MISMATCH",
                                    "envelope names another reviewer signing key")
            # The A6 evidence record must transcribe the same reviewer bytes.
            record = snapshot.get("review_evidence_bytes")
            if record is not None:
                try:
                    recorded = json.loads(record.decode("utf-8"))
                except (UnicodeError, ValueError) as exc:
                    raise EnvelopeError("REVIEWER_EVIDENCE_MISMATCH",
                                        "review evidence record is not JSON") from exc
                if not isinstance(recorded, dict) or \
                        recorded.get("reviewer_evidence_sha256") != reviewer_evidence_sha256:
                    raise EnvelopeError("REVIEWER_EVIDENCE_MISMATCH",
                                        "review record does not name the reviewer evidence")

        # Immutable copies in the consumer's own store (A16/A17).
        copy_path = self.copy_store.publish(snapshot["artifact_bytes"],
                                            snapshot["artifact_sha256"], label="artifact")
        evidence_copy = None
        if snapshot["review_evidence_bytes"] is not None:
            evidence_copy = self.copy_store.publish(
                snapshot["review_evidence_bytes"], snapshot["review_evidence_sha256"],
                label="review evidence")
        reviewer_evidence_copy = None
        reviewer_evidence_size = 0
        if reviewer_evidence_bytes is not None:
            reviewer_evidence_copy = self.copy_store.publish(
                bytes(reviewer_evidence_bytes), reviewer_evidence_sha256,
                label="reviewer signed evidence")
            reviewer_evidence_size = len(bytes(reviewer_evidence_bytes))
        attestation_copy = None
        if attestation_bytes is not None:
            attestation_copy = self.copy_store.publish(
                bytes(attestation_bytes), attestation_sha256, label="attestation")
            raw_digest = sha256_bytes(bytes(attestation_bytes))
            if attestation_sha256 != raw_digest:
                raise EnvelopeError("ATTESTATION_DIGEST_MISMATCH",
                                    "attestation digest is not computed from raw bytes")
        conclusion_copy = None
        conclusion_doc = review_conclusion_doc
        if conclusion_doc is not None:
            conclusion_copy = self.copy_store.publish(
                canonical_json_bytes(conclusion_doc),
                envelope["review_conclusion_sha256"], label="review conclusion")
        gate_id = ""
        config_sha = getattr(self._config, "config_sha256", "") or ""
        if config_sha and self.pinned_service_key_id:
            gate_id = hashlib.sha256(("AH-GATE:%s:%s" % (
                config_sha, self.pinned_service_key_id)).encode("utf-8")).hexdigest()

        projection = {
            "plan_id": envelope["plan_id"], "step_id": envelope["step_id"],
            "attempt_id": envelope["attempt_id"], "run_id": envelope["run_id"],
            "plan_sha256": envelope["plan_sha256"],
            "artifact_sha256": envelope["artifact_sha256"],
            "conclusion": envelope["conclusion"],
            "reviewer_subject": envelope["reviewer_subject"],
            "producer_subject": envelope["producer_subject"],
            "finding_set_sha256": envelope["finding_set_sha256"],
            "finding_ids": snapshot["findings"],
            "review_evidence_path": evidence_copy or "",
            "review_evidence_sha256": envelope["review_evidence_sha256"],
            "reason": "independent reviewer service envelope %s" % envelope["review_id"],
            "synthetic_run": bool(envelope["synthetic_run"]),
            "artifact_copy_path": copy_path,
            "artifact_copy_sha256": sha256_bytes(snapshot["artifact_bytes"]),
            "identity_level": derived_identity,
            "purpose": envelope["purpose"],
            "envelope_sha256": envelope_sha,
            "attestation_sha256": attestation_sha256,
            "attestation_copy_path": attestation_copy or "",
            "reviewer_evidence_sha256": reviewer_evidence_sha256,
            "reviewer_evidence_path": reviewer_evidence_copy or "",
            "reviewer_evidence_size": reviewer_evidence_size,
            "review_conclusion_sha256": envelope.get("review_conclusion_sha256", ""),
            "review_conclusion_path": conclusion_copy or "",
            "review_policy_sha256": envelope.get("review_policy_sha256", ""),
            "gate_id": gate_id,
        }
        self._record_inbox_intent(envelope, envelope_sha, projection,
                                  identity_level=derived_identity)
        token = _mint_projection_token(
            outbox_id=envelope["envelope_id"], review_id=envelope["review_id"],
            envelope_sha256=envelope_sha, issuer=envelope["issuer"],
            key_id=envelope["key_id"], audience=envelope["audience"],
            reviewer_subject=envelope["reviewer_subject"],
            producer_subject=envelope["producer_subject"],
            conclusion=envelope["conclusion"], plan_id=envelope["plan_id"],
            step_id=envelope["step_id"], attempt_id=envelope["attempt_id"],
            run_id=envelope["run_id"], plan_sha256=envelope["plan_sha256"],
            prompt_sha256=envelope["prompt_sha256"],
            artifact_sha256=envelope["artifact_sha256"],
            artifact_copy_path=copy_path,
            artifact_copy_sha256=sha256_bytes(snapshot["artifact_bytes"]),
            review_evidence_sha256=envelope["review_evidence_sha256"],
            finding_set_sha256=envelope["finding_set_sha256"],
            remediation_sha256=envelope["remediation_sha256"],
            revalidation_evidence_sha256=envelope["revalidation_evidence_sha256"],
            nonce=envelope["nonce"], purpose=envelope["purpose"],
            identity_level=derived_identity,
            service_instance=envelope["service_instance"],
            verified_at=_stamp(moment), ledger_run_state=snapshot["ledger_run_state"],
            synthetic_run=bool(envelope["synthetic_run"]),
            config_sha256=getattr(self._config, "config_sha256", "") or "",
            consumer_id=envelope.get("consumer_id", "") or "",
            namespace=("TEST_ONLY" if derived_identity == "TEST_ONLY"
                       else "PRODUCTION"),
            state_version=int(snapshot.get("state_version", 0) or 0),
            attestation_sha256=attestation_sha256,
            attestation_copy_path=attestation_copy or "",
            reviewer_evidence_sha256=reviewer_evidence_sha256,
            reviewer_evidence_signer_key_id=reviewer_evidence_signer,
            reviewer_evidence_path=reviewer_evidence_copy or "",
            reviewer_evidence_size=reviewer_evidence_size,
            review_conclusion_sha256=envelope.get("review_conclusion_sha256", ""),
            review_conclusion_path=conclusion_copy or "",
            review_policy_sha256=envelope.get("review_policy_sha256", ""),
            gate_id=gate_id,
            **self._authority_token_fields(host_snapshot),
        )
        return {"token": token, "projection": projection, "snapshot": snapshot,
                "envelope": envelope, "envelope_sha256": envelope_sha,
                "attestation_sha256": attestation_sha256,
                "reviewer_evidence_sha256": reviewer_evidence_sha256,
                "reviewer_evidence_signer_key_id": reviewer_evidence_signer,
                "reviewer_evidence_path": reviewer_evidence_copy or "",
                "review_conclusion": review_conclusion_doc,
                "review_conclusion_sha256": envelope.get("review_conclusion_sha256", ""),
                "identity_level": derived_identity, "host_snapshot": host_snapshot}

    def _verify_review_conclusion(self, envelope, snapshot, credential, record):
        """Verify the service-signed conclusion and its bindings.

        The Gate re-evaluates the pinned policy over its own authoritative
        read.  A signature over a conclusion that does not match the actual
        artifact/checks/findings is rejected as stale or substituted.
        """
        from review_policy import (POLICY_ID, POLICY_SHA256,
                                   evaluate, verify_conclusion_signature)
        document = envelope.get("review_conclusion")
        if not isinstance(document, dict):
            raise EnvelopeError("REVIEW_CONCLUSION_MISSING",
                                "review conclusion must be an object")
        if document.get("schema") != "ah-review-conclusion/1":
            raise EnvelopeError("REVIEW_CONCLUSION_SCHEMA",
                                "review conclusion schema is invalid")
        if document.get("business_accept_decided") is not False:
            raise EnvelopeError("REVIEW_CONCLUSION_BUSINESS_COMMIT",
                                "reviewer cannot decide a business acceptance")
        if not isinstance(document.get("complete"), bool):
            raise EnvelopeError("REVIEW_CONCLUSION_INCOMPLETE_FLAG",
                                "complete must be boolean")
        if self._service_public_key is None:
            raise EnvelopeError("PINNED_KEY_MISSING",
                                "the review conclusion key is not pinned")
        try:
            verify_conclusion_signature(document, self._service_public_key)
        except Exception as exc:
            raise EnvelopeError(getattr(exc, "code", "REVIEW_CONCLUSION_SIGNATURE_INVALID"),
                                str(exc)) from exc
        conclusion = document.get("conclusion")
        if conclusion not in ("ACCEPT", "REJECT", "REVIEW_REQUIRED"):
            raise EnvelopeError("REVIEW_CONCLUSION_VALUE",
                                "unknown review conclusion")
        mapped = {"ACCEPT": "ACCEPTED", "REJECT": "REJECTED",
                  "REVIEW_REQUIRED": "REVIEW_REQUIRED"}[conclusion]
        if envelope["conclusion"] != mapped:
            raise EnvelopeError("REVIEW_CONCLUSION_MISMATCH",
                                "envelope and signed conclusion disagree")
        if document.get("policy_id") != POLICY_ID or \
                document.get("policy_sha256") != POLICY_SHA256 or \
                envelope.get("review_policy_id") != POLICY_ID or \
                envelope.get("review_policy_sha256") != POLICY_SHA256:
            raise EnvelopeError("REVIEW_POLICY_MISMATCH",
                                "review conclusion uses another policy")
        if document.get("service_key_id") != envelope["service_key_id"] or \
                document.get("issuer") != envelope["issuer"] or \
                document.get("audience") != envelope["audience"]:
            raise EnvelopeError("REVIEW_CONCLUSION_IDENTITY",
                                "review conclusion identity differs from the envelope")
        for field in ("reviewer_subject", "producer_subject", "plan_id", "step_id",
                      "attempt_id", "plan_sha256", "prompt_sha256",
                      "review_evidence_sha256", "finding_set_sha256",
                      "remediation_sha256", "revalidation_evidence_sha256"):
            if document.get(field) != envelope[field]:
                raise EnvelopeError("REVIEW_CONCLUSION_BINDING",
                                    "review conclusion binds another %s" % field)
        if document.get("run_id") != envelope["run_id"]:
            raise EnvelopeError("REVIEW_CONCLUSION_BINDING",
                                "review conclusion binds another run")
        if document.get("artifact_sha256") != snapshot["artifact_sha256"]:
            raise EnvelopeError("REVIEW_CONCLUSION_BINDING",
                                "review conclusion binds another artifact")
        if document.get("finding_set_sha256") != snapshot["finding_set_sha256"]:
            raise EnvelopeError("REVIEW_CONCLUSION_BINDING",
                                "review conclusion binds another finding set")
        digest = sha256_bytes(canonical_json_bytes(document))
        if envelope.get("review_conclusion_sha256") != digest:
            raise EnvelopeError("REVIEW_CONCLUSION_DIGEST_MISMATCH",
                                "envelope digest does not cover the conclusion bytes")
        try:
            record_payload = json.loads(record.get("payload_json") or "{}")
        except ValueError as exc:
            raise EnvelopeError("SERVICE_RECORD_INVALID",
                                "service record payload is unreadable") from exc
        if record_payload.get("review_conclusion_sha256") != digest:
            raise EnvelopeError("REVIEW_CONCLUSION_DIGEST_MISMATCH",
                                "service record does not bind this conclusion")
        if record_payload.get("review_conclusion") is None:
            raise EnvelopeError("SERVICE_RECORD_MISSING",
                                "service record has no review conclusion")
        path = envelope.get("review_conclusion_path")
        if path:
            absolute = os.path.abspath(path)
            if not os.path.isfile(absolute):
                raise EnvelopeError("REVIEW_CONCLUSION_COPY_MISSING",
                                    "persisted review conclusion is missing")
            with open(absolute, "rb") as stream:
                persisted = stream.read()
            if sha256_bytes(persisted) != digest:
                raise EnvelopeError("REVIEW_CONCLUSION_COPY_CHANGED",
                                    "persisted review conclusion was replaced")

        # Independent policy re-evaluation over the Gate's authoritative read.
        snapshot["reviewer_subject"] = envelope["reviewer_subject"]
        reevaluated = evaluate(snapshot, requirements=snapshot.get("review_requirements"),
                               policy_id=POLICY_ID, policy_sha256=POLICY_SHA256)
        for field in ("conclusion", "finding_ids", "blocking_finding_ids",
                      "major_finding_ids", "complete", "artifact_sha256",
                      "review_evidence_sha256", "finding_set_sha256"):
            if document.get(field) != reevaluated.get(field):
                raise EnvelopeError("REVIEW_CONCLUSION_STALE",
                                    "signed conclusion does not match the actual review inputs (%s)"
                                    % field)
        return document

    def _host_authority_snapshot(self, envelope):
        """Authoritative Host facts for this attempt, read before any token mints.

        Only the Host Fact Store is consulted; envelope/attestation claims are
        never used as the source of a digest.
        """
        if self.host_authority is None:
            return None
        if envelope["purpose"] != "TEST_ONLY":
            raise EnvelopeError("PRODUCTION_NOT_ELIGIBLE",
                                "Host Authority integration is TEST_ONLY only")
        try:
            _facts, snapshot = self.host_authority.authoritative_binding(
                plan_id=envelope["plan_id"], step_id=envelope["step_id"],
                run_id=envelope["run_id"], attempt_id=envelope["attempt_id"])
        except Exception as exc:  # A6AuthorityError and store failures
            code = getattr(exc, "code", "") or "AUTHORITY_EVIDENCE_UNAVAILABLE"
            raise EnvelopeError(code, str(exc)) from exc
        return dict(snapshot)

    def _authority_token_fields(self, snapshot):
        """The receipt fields that must come from the authoritative Host store."""
        if snapshot is None:
            return {}
        return {
            "grant_id": snapshot.get("grant_id", ""),
            "grant_sha256": snapshot.get("grant_sha256", ""),
            "grant_signed_sha256": snapshot.get("grant_signed_sha256", ""),
            "launch_fact_sha256": snapshot.get("launch_fact_sha256", ""),
            "outcome_fact_sha256": snapshot.get("outcome_fact_sha256", ""),
            "authority_binding_sha256": snapshot.get("authority_binding_sha256", ""),
            "host_instance_id": snapshot.get("host_instance_id", ""),
            "host_key_id": snapshot.get("host_key_id", ""),
            "grant_consumed_at": snapshot.get("grant_consumed_at", ""),
            "grant_consumer_id": snapshot.get("grant_consumer_id", ""),
            "launch_id": snapshot.get("launch_id", ""),
            "executor_pid": snapshot.get("executor_pid", 0),
            "process_start_time_utc": snapshot.get("process_start_time_utc", ""),
        }

    def _verification_context(self, envelope, credential, attestation=None):
        """Build the attestation context from the authoritative surface.

        The caller cannot supply this object: it is derived from the verified
        PlanStore/Ledger snapshot, the signed envelope, the sealed pins and,
        when configured, the Host Authority Grant/Fact chain.
        """
        if self._config is None:
            raise EnvelopeError("SEALED_CONFIG_REQUIRED",
                                "attestation context needs a sealed config")
        test_only = (envelope["purpose"] == "TEST_ONLY"
                     or self.test_only_config is not None)
        host_authoritative = None
        if self.host_authority is not None:
            if not test_only:
                raise EnvelopeError("PRODUCTION_NOT_ELIGIBLE",
                                    "Host Authority integration is TEST_ONLY only")
            decision = self.host_authority.verify(
                envelope, attestation or envelope,
                plan_id=envelope["plan_id"], step_id=envelope["step_id"],
                run_id=envelope["run_id"], attempt_id=envelope["attempt_id"])
            if decision.status != "READY_FOR_ACCEPTANCE":
                raise EnvelopeError(
                    decision.reason_code or "AUTHORITY_EVIDENCE_UNAVAILABLE",
                    decision.error or "Host Authority did not authorize acceptance")
            host_authoritative = dict(decision.authoritative)
            launch_sha = host_authoritative["launch_fact_sha256"]
            outcome_sha = host_authoritative["outcome_fact_sha256"]
        else:
            launch_sha = envelope.get("launch_fact_sha256")
            outcome_sha = envelope.get("outcome_fact_sha256")
            if launch_sha is None or outcome_sha is None:
                if not test_only:
                    raise EnvelopeError("ATTESTATION_SUBMISSION_BINDING_INCOMPLETE",
                                        "production attestation needs launch/outcome facts")
                launch_sha = _TEST_ONLY_LAUNCH_SENTINEL
                outcome_sha = _TEST_ONLY_OUTCOME_SENTINEL
        instance = envelope["service_instance"]
        instance_id = (instance.get("instance_id") if isinstance(instance, dict)
                       else None)
        if not isinstance(instance_id, str) or not instance_id:
            instance_id = hashlib.sha256(
                canonical_json_bytes(instance)).hexdigest()
        authoritative = {
            "credential_sha256": hashlib.sha256(
                canonical_json_bytes(credential)).hexdigest(),
            "review_evidence_sha256": envelope["review_evidence_sha256"],
            "plan_id": envelope["plan_id"],
            "step_id": envelope["step_id"],
            "attempt_id": envelope["attempt_id"],
            "run_id": envelope["run_id"],
            "plan_sha256": envelope["plan_sha256"],
            "prompt_sha256": envelope["prompt_sha256"],
            "artifact_sha256": envelope["artifact_sha256"],
            "finding_set_sha256": envelope["finding_set_sha256"],
            "service_key_id": envelope["service_key_id"],
            "service_instance_id": instance_id,
            "launch_fact_sha256": launch_sha,
            "outcome_fact_sha256": outcome_sha,
        }
        if host_authoritative is not None:
            # Extra host fields are carried for auditability; BINDING_FIELDS
            # still determines the canonical submission binding.
            for name in ("grant_id", "grant_sha256", "grant_signed_sha256",
                         "host_instance_id", "host_key_id", "consumer_id",
                         "purpose", "state_version", "mode",
                         "submission_binding", "launch_id", "executor_pid",
                         "process_start_time_utc", "grant_consumed_at",
                         "grant_consumer_id", "launch_created_at",
                         "outcome_created_at", "launch_issued_at",
                         "outcome_issued_at", "authority_binding_sha256"):
                if name in host_authoritative:
                    authoritative[name] = host_authoritative[name]
        if self.test_only_config is not None:
            allowed = self.test_only_config.allowed_submitter_sids
        else:
            allowed = tuple(self._config.lock.get("allowed_submitter_sids") or ())
        return VerificationContext(
            operation="REVIEW_SUBMIT", authoritative=authoritative,
            allowed_submitter_sids=allowed,
            expected_audience=self._config.pins.expected_audience,
            expected_issuer=self._config.pins.expected_issuer,
            test_only=test_only,
        )

    def _verify_acceptance_attestation(self, envelope, snapshot, credential,
                                       envelope_raw, attestation_bytes):
        if self._config is None:
            raise EnvelopeError("SEALED_CONFIG_REQUIRED",
                                "attestation requires a sealed config")
        if self.attestation_verifier is None:
            raise EnvelopeError("NOT_OS_VERIFIED",
                                "attestation verifier is not configured")
        if not isinstance(self.attestation_verifier, AttestationVerifier):
            raise EnvelopeError("NOT_OS_VERIFIED",
                                "attestation verifier must be an AttestationVerifier")
        if self.production_mode and not getattr(
                self.attestation_verifier, "authority_built", False):
            raise EnvelopeError("VERIFIER_INJECTION_REJECTED",
                                "production verifier must be built by the Authority")
        if getattr(self.attestation_verifier, "config", None) is not self._config:
            raise EnvelopeError("TRUST_ANCHOR_OVERRIDE_REJECTED",
                                "attestation verifier is bound to another config")
        attestation_obj = None
        if self.host_authority is not None:
            try:
                attestation_obj = json.loads(bytes(attestation_bytes).decode("utf-8"))
            except (TypeError, ValueError, UnicodeDecodeError) as exc:
                raise EnvelopeError("ATTESTATION_INVALID",
                                    "attestation is not canonical JSON") from exc
            if not isinstance(attestation_obj, dict):
                raise EnvelopeError("ATTESTATION_INVALID",
                                    "attestation must be an object")
        context = self._verification_context(envelope, credential, attestation_obj)
        if self.production_mode and self.attestation_verifier.test_only:
            raise EnvelopeError("TEST_ONLY_ARTIFACT_REJECTED",
                                "production gate cannot use a TEST_ONLY verifier")
        if not self.production_mode and not self.attestation_verifier.test_only:
            raise EnvelopeError("TEST_ONLY_CONTEXT_REJECTED",
                                "TEST_ONLY gate requires a TEST_ONLY verifier")
        try:
            result = self.attestation_verifier.verify(
                bytes(attestation_bytes), context)
        except A6Error as exc:
            raise EnvelopeError(exc.code, str(exc)) from exc
        if result.level != "OS_VERIFIED" or not all(result.checks.values()):
            raise EnvelopeError("NOT_OS_VERIFIED",
                                "attestation checks did not all verify")
        if result.submission_binding_sha256 != context.submission_binding():
            raise EnvelopeError("ATTESTATION_SUBMISSION_BINDING_MISMATCH",
                                "attestation is bound to another submission")
        if result.test_only != context.test_only:
            raise EnvelopeError("TEST_ONLY_CONTEXT_REJECTED",
                                "attestation and gate disagree about TEST_ONLY")
        return result, context

    def _resolve_review_evidence(self, envelope):
        path = envelope.get("review_evidence_path")
        if not isinstance(path, str) or not path.strip():
            raise EnvelopeError("EVIDENCE_PATH_MISSING", "review evidence path is required")
        absolute = os.path.abspath(os.path.join(self.evidence_root, path))
        if not fs_identity.contains(self.evidence_root, absolute):
            raise EnvelopeError("UNSAFE_PATH", "review evidence escapes the artifact root")
        try:
            found = fs_identity.identity(absolute)
        except A6Error as exc:
            raise EnvelopeError(exc.code, exc.message) from exc
        if found.redirected_components:
            # A symlink/junction/8.3 spelling inside the evidence root could
            # point anywhere; do not resolve it into "inside the root".
            raise EnvelopeError("UNSAFE_PATH",
                                "review evidence path resolves through a link or alias")
        return absolute

    def _verify_reviewer_registry(self, credential, envelope):
        if not os.path.isfile(self.reviewer_db):
            raise EnvelopeError("REVIEWER_DB_MISSING", "reviewer registry database is missing")
        conn = sqlite_connect(self.reviewer_db, read_only=True)
        try:
            key = conn.execute(
                "SELECT * FROM reviewer_keys WHERE issuer=? AND key_id=?",
                (credential.get("issuer"), credential.get("key_id"))).fetchone()
            if key is None:
                raise EnvelopeError("REVIEWER_KEY_UNKNOWN", "reviewer key is not registered")
            if key["reviewer_subject"] != envelope["reviewer_subject"]:
                raise EnvelopeError("REVIEWER_BINDING_MISMATCH", "key is bound to another subject")
            if key["revoked_at"] is not None:
                raise EnvelopeError("REVIEWER_KEY_REVOKED", "reviewer key is revoked")
            if "role" in key.keys() and key["role"] != "REVIEWER":
                raise EnvelopeError("ROLE_INVALID", "key role is not REVIEWER")
            issued = _parse_time(credential["issued_at"])
            expires = _parse_time(credential["expires_at"])
            not_before = _parse_time(key["not_before"])
            not_after = _parse_time(key["not_after"])
            if issued < not_before or expires > not_after:
                raise EnvelopeError("KEY_VALIDITY", "credential is outside the key validity window")
        finally:
            conn.close()
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        try:
            Ed25519PublicKey.from_public_bytes(bytes(key["public_key"])).verify(
                signature_bytes(credential.get("signature")),
                canonical_json_bytes({k: v for k, v in credential.items() if k != "signature"}))
        except (InvalidSignature, ValueError) as exc:
            raise EnvelopeError("REVIEWER_SIGNATURE_INVALID",
                                "reviewer credential signature does not verify") from exc

    def _read_service_record(self, envelope):
        conn = sqlite_connect(self.reviewer_db, read_only=True)
        try:
            record = conn.execute("SELECT * FROM review_records WHERE review_id=?",
                                  (envelope["review_id"],)).fetchone()
            outbox = conn.execute("SELECT * FROM review_outbox WHERE outbox_id=?",
                                  (envelope["envelope_id"],)).fetchone()
            nonce = conn.execute("SELECT * FROM nonces WHERE issuer=? AND audience=? AND nonce=?",
                                 (envelope["issuer"], envelope["audience"],
                                  envelope["nonce"])).fetchone()
        finally:
            conn.close()
        if record is None or outbox is None:
            raise EnvelopeError("SERVICE_RECORD_MISSING", "service review record/outbox is missing")
        if nonce is None or nonce["state"] != "CONSUMED":
            raise EnvelopeError("NONCE_NOT_CONSUMED", "nonce was never consumed by the service")
        if record["conclusion"] != envelope["conclusion"] or \
                record["reviewer_subject"] != envelope["reviewer_subject"]:
            raise EnvelopeError("SERVICE_RECORD_MISMATCH", "service record disagrees with envelope")
        return dict(record)

    def _check_authority(self, snapshot, envelope):
        checks = {
            "plan_id": snapshot["plan_id"], "step_id": snapshot["step_id"],
            "attempt_id": snapshot["attempt_id"], "run_id": snapshot["run_id"] or "",
            "plan_sha256": snapshot["plan_sha256"],
            "prompt_sha256": snapshot["prompt_sha256"],
            "artifact_sha256": snapshot["artifact_sha256"],
            "finding_set_sha256": snapshot["finding_set_sha256"],
            "remediation_sha256": snapshot["remediation_sha256"],
            "revalidation_evidence_sha256": snapshot["revalidation_evidence_sha256"],
            "producer_subject": snapshot["producer_subject"],
            "review_evidence_sha256": snapshot["review_evidence_sha256"],
        }
        for field, actual in checks.items():
            expected = envelope[field]
            if field == "run_id":
                expected = expected or ""
            if actual != expected:
                raise EnvelopeError("AUTHORITATIVE_BINDING_MISMATCH",
                                    "%s differs from authoritative data (%r != %r)"
                                    % (field, actual, expected))

    def _record_inbox_intent(self, envelope, envelope_sha, projection,
                             identity_level=None):
        conn = sqlite_connect(self.inbox_db, timeout=30)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT outbox_id,status,payload_json FROM review_inbox WHERE outbox_id=?",
                    (envelope["envelope_id"],)).fetchone()
                if existing and existing["outbox_id"] != envelope["envelope_id"]:
                    raise EnvelopeError("OUTBOX_REPLAY_WITH_DIFFERENT_PAYLOAD",
                                        "outbox id was reused with a different envelope")
                payload = canonical_json({
                    "outbox_id": envelope["envelope_id"],
                    "envelope_sha256": envelope_sha,
                    "review_id": envelope["review_id"],
                    "projection": projection,
                })
                nonce = conn.execute(
                    "SELECT envelope_sha256 FROM review_nonces WHERE issuer=? AND audience=? AND nonce=?",
                    (envelope["issuer"], envelope["audience"], envelope["nonce"])).fetchone()
                if nonce and nonce["envelope_sha256"] != envelope_sha:
                    raise EnvelopeError("NONCE_REPLAY_REJECTED",
                                        "nonce was already consumed by a different envelope")
                if not nonce:
                    conn.execute(
                        "INSERT INTO review_nonces(issuer,audience,nonce,envelope_sha256,consumed_at) "
                        "VALUES(?,?,?,?,?)",
                        (envelope["issuer"], envelope["audience"], envelope["nonce"],
                         envelope_sha, _stamp(datetime.now(timezone.utc))))
                if not existing:
                    conn.execute(
                        "INSERT INTO review_inbox(envelope_sha256,outbox_id,review_id,plan_id,"
                        "step_id,status,identity_level,payload_json) VALUES(?,?,?,?,?,?,?,?)",
                        (envelope_sha, envelope["envelope_id"], envelope["review_id"],
                         envelope["plan_id"], envelope["step_id"], "VERIFIED",
                         identity_level or envelope["identity_level"], payload))
                elif existing["status"] != "PROJECTED":
                    conn.execute("UPDATE review_inbox SET payload_json=? "
                                 "WHERE outbox_id=? AND status='VERIFIED'",
                                 (payload, envelope["envelope_id"]))
                intent = conn.execute(
                    "SELECT state FROM review_projection_intents WHERE outbox_id=?",
                    (envelope["envelope_id"],)).fetchone()
                now = _stamp(datetime.now(timezone.utc))
                if intent is None:
                    conn.execute(
                        "INSERT INTO review_projection_intents(outbox_id,envelope_sha256,plan_id,"
                        "step_id,state,created_at,updated_at,detail_json) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (envelope["envelope_id"], envelope_sha, envelope["plan_id"],
                         envelope["step_id"], "VERIFIED", now, now, "{}"))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        finally:
            conn.close()

    def _replay_projection(self, envelope, envelope_sha):
        """Return the projection already committed for this exact envelope."""
        conn = sqlite_connect(self.inbox_db, read_only=True)
        try:
            row = conn.execute(
                "SELECT envelope_sha256,status,payload_json FROM review_inbox WHERE outbox_id=?",
                (envelope["envelope_id"],)).fetchone()
        finally:
            conn.close()
        if row is None or row["status"] != "PROJECTED":
            return None
        if row["envelope_sha256"] != envelope_sha:
            raise EnvelopeError("OUTBOX_REPLAY_WITH_DIFFERENT_PAYLOAD",
                                "outbox id was projected with a different envelope")
        try:
            payload = json.loads(row["payload_json"])
        except ValueError as exc:
            raise EnvelopeError("INBOX_CORRUPT", "stored inbox projection is unreadable") from exc
        projection = payload.get("projection")
        if not isinstance(projection, dict) or payload.get("outbox_id") != envelope["envelope_id"]:
            raise EnvelopeError("INBOX_CORRUPT", "stored inbox projection is incomplete")
        if projection.get("envelope_sha256") != envelope_sha:
            raise EnvelopeError("INBOX_CORRUPT", "stored projection binds another envelope")
        return projection

    def _mark_projected(self, token):
        conn = sqlite_connect(self.inbox_db, timeout=30)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE review_projection_intents SET state='PROJECTED',updated_at=? "
                         "WHERE outbox_id=? AND state IN ('VERIFIED','PROJECTED')",
                         (_stamp(datetime.now(timezone.utc)), token.outbox_id))
            conn.execute("UPDATE review_inbox SET status='PROJECTED',projected_at=? "
                         "WHERE envelope_sha256=?",
                         (_stamp(datetime.now(timezone.utc)), token.envelope_sha256))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---- projection ---------------------------------------------------
    def project(self, verified, *, by, reason, crash_hook=None):
        token = verified["token"]
        projection = dict(verified["projection"])
        record = {
            "outbox_id": token.outbox_id,
            "review_id": token.review_id,
            "conclusion": token.conclusion,
            "reviewer_subject": token.reviewer_subject,
            "producer_subject": token.producer_subject,
            "plan_id": token.plan_id,
            "step_id": token.step_id,
            "attempt_id": token.attempt_id,
            "run_id": token.run_id,
            "plan_sha256": token.plan_sha256,
            "artifact_sha256": token.artifact_sha256,
            "finding_set_sha256": token.finding_set_sha256,
            "projection": projection,
            "envelope_sha256": token.envelope_sha256,
            "identity_level": token.identity_level,
        }
        import plan_store
        conn = plan_store.connect(self.plan_db)
        try:
            row = plan_store.project_trusted_review_outbox(
                conn, record, token=token, by=by, reason=reason, crash_hook=crash_hook)
            observed = conn.execute(
                "SELECT observation_id FROM trusted_review_observation_outbox WHERE outbox_id=?",
                (token.outbox_id,)).fetchone()
            self.last_observation_id = observed["observation_id"] if observed else None
        finally:
            conn.close()
        self._mark_projected(token)
        return row


def verify_test_only_outbox(outbox_record, *, reviewer_db, plan_db, ledger_db,
                            artifact_root, copy_store, evidence_root=None, now=None):
    """TEST_ONLY compatibility path for A3.1-style outbox records.

    This re-verifies the reviewer signature, the service nonce/record, and all
    authoritative bindings from PlanStore/Ledger/files before minting a
    TEST_ONLY projection token.  It is never accepted by a production gate.
    """
    if not isinstance(outbox_record, dict):
        raise EnvelopeError("OUTBOX_MALFORMED", "outbox record must be an object")
    projection = outbox_record.get("projection")
    if not isinstance(projection, dict) or "credential_json" not in outbox_record:
        raise EnvelopeError("TEST_ONLY_RECORD_INCOMPLETE",
                            "outbox record has no exact signed credential")
    try:
        credential = _strict_json(outbox_record["credential_json"].encode("utf-8"))
    except (AttributeError, UnicodeError) as exc:
        raise EnvelopeError("TEST_ONLY_RECORD_INCOMPLETE", "credential JSON is not text") from exc
    if not isinstance(credential, dict) or credential.get("schema") != "ah-trusted-review/1":
        raise EnvelopeError("CREDENTIAL_SCHEMA", "unsupported reviewer credential")
    for field in ("plan_id", "step_id", "attempt_id", "run_id", "plan_sha256",
                  "prompt_sha256", "artifact_sha256", "review_evidence_sha256",
                  "finding_set_sha256", "conclusion", "reviewer_subject",
                  "producer_subject", "nonce", "issuer", "audience"):
        if credential.get(field) != projection.get(field) and field not in ("issuer", "audience"):
            raise EnvelopeError("CREDENTIAL_PROJECTION_MISMATCH", "%s differs" % field)
    if outbox_record.get("outbox_id") != projection.get("outbox_id") and \
            "outbox_id" in projection:
        raise EnvelopeError("OUTBOX_ID_MISMATCH", "outbox id differs from projection")

    conn = sqlite_connect(reviewer_db, read_only=True)
    try:
        key = conn.execute("SELECT * FROM reviewer_keys WHERE issuer=? AND key_id=?",
                           (credential.get("issuer"), credential.get("key_id"))).fetchone()
        record = conn.execute("SELECT * FROM review_records WHERE review_id=?",
                              (outbox_record.get("review_id"),)).fetchone()
        nonce = conn.execute("SELECT * FROM nonces WHERE issuer=? AND audience=? AND nonce=?",
                             (credential.get("issuer"), credential.get("audience"),
                              credential.get("nonce"))).fetchone()
    finally:
        conn.close()
    if key is None or key["revoked_at"] is not None or \
            key["reviewer_subject"] != credential.get("reviewer_subject"):
        raise EnvelopeError("REVIEWER_KEY_UNKNOWN", "reviewer key is unknown or revoked")
    if record is None or record["credential_sha256"] != hashlib.sha256(
            canonical_json_bytes(credential)).hexdigest():
        raise EnvelopeError("SERVICE_RECORD_MISMATCH", "service record binds another credential")
    if nonce is None or nonce["state"] != "CONSUMED":
        raise EnvelopeError("NONCE_NOT_CONSUMED", "nonce was not consumed")
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        Ed25519PublicKey.from_public_bytes(bytes(key["public_key"])).verify(
            signature_bytes(credential.get("signature")),
            canonical_json_bytes({k: v for k, v in credential.items() if k != "signature"}))
    except (InvalidSignature, ValueError) as exc:
        raise EnvelopeError("REVIEWER_SIGNATURE_INVALID", "reviewer signature failed") from exc

    authorities = PlanAuthorityReader(plan_db, ledger_db, artifact_root)
    try:
        snapshot = authorities.read(
            credential["plan_id"], credential["step_id"],
            review_evidence_path=os.path.join(evidence_root or artifact_root,
                                              projection["review_evidence_path"]),
            allow_synthetic=bool(projection.get("synthetic_run")),
            synthetic_run_id=credential["run_id"] if projection.get("synthetic_run") else None,
        )
    except AuthorityError as exc:
        raise EnvelopeError(exc.code, str(exc)) from exc
    for field in ("plan_sha256", "prompt_sha256", "artifact_sha256",
                  "finding_set_sha256", "review_evidence_sha256"):
        if snapshot[field] != credential[field]:
            raise EnvelopeError("AUTHORITATIVE_BINDING_MISMATCH", "%s differs" % field)
    if snapshot["run_id"] and snapshot["run_id"] != credential["run_id"]:
        raise EnvelopeError("AUTHORITATIVE_BINDING_MISMATCH", "run id differs")
    if snapshot["producer_subject"] != credential["producer_subject"]:
        raise EnvelopeError("AUTHORITATIVE_BINDING_MISMATCH", "producer differs")

    store = ImmutableArtifactStore(copy_store)
    copy_path = store.publish(snapshot["artifact_bytes"], snapshot["artifact_sha256"],
                              label="artifact")
    evidence_copy = None
    if snapshot["review_evidence_bytes"] is not None:
        evidence_copy = store.publish(snapshot["review_evidence_bytes"],
                                      snapshot["review_evidence_sha256"], label="evidence")
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    envelope_sha = sha256_bytes(canonical_json_bytes({
        "outbox_id": outbox_record["outbox_id"],
        "review_id": outbox_record["review_id"],
        "credential": credential,
        "projection": projection,
    }))
    token = _mint_projection_token(
        outbox_id=outbox_record["outbox_id"], review_id=outbox_record["review_id"],
        envelope_sha256=envelope_sha, issuer=credential["issuer"],
        key_id=credential["key_id"], audience=credential["audience"],
        reviewer_subject=credential["reviewer_subject"],
        producer_subject=credential["producer_subject"],
        conclusion=credential["conclusion"], plan_id=credential["plan_id"],
        step_id=credential["step_id"], attempt_id=credential["attempt_id"],
        run_id=credential["run_id"], plan_sha256=credential["plan_sha256"],
        prompt_sha256=credential["prompt_sha256"],
        artifact_sha256=credential["artifact_sha256"], artifact_copy_path=copy_path,
        artifact_copy_sha256=snapshot["artifact_sha256"],
        review_evidence_sha256=credential["review_evidence_sha256"],
        finding_set_sha256=credential["finding_set_sha256"],
        remediation_sha256=credential["remediation_sha256"],
        revalidation_evidence_sha256=credential["revalidation_evidence_sha256"],
        nonce=credential["nonce"], purpose="TEST_ONLY", identity_level="TEST_ONLY",
        service_instance={"os_principal_verified": False, "mode": "TEST_ONLY"},
        verified_at=_stamp(moment), ledger_run_state=snapshot["ledger_run_state"],
        synthetic_run=bool(projection.get("synthetic_run")),
        config_sha256="",
        consumer_id="AH_CONSUMER_TEST_ONLY",
        namespace="TEST_ONLY",
        state_version=int(snapshot.get("state_version", 0) or 0),
    )
    augmented = dict(projection)
    augmented.update({
        "artifact_copy_path": copy_path,
        "artifact_copy_sha256": snapshot["artifact_sha256"],
        "review_evidence_path": evidence_copy or projection.get("review_evidence_path"),
        "identity_level": "TEST_ONLY",
        "purpose": "TEST_ONLY",
        "envelope_sha256": envelope_sha,
    })
    return {"token": token, "projection": augmented, "snapshot": snapshot,
            "envelope": None, "envelope_sha256": envelope_sha}
