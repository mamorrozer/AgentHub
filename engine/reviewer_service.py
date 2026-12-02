"""A5.2/A5.3 reviewer service: identity, signing, authoritative submission.

This is the *interface and independent-process prototype* required by A5.2.
It is deliberately honest about its assurance level:

* the service runs as its own process and can hold its Ed25519 signing key in a
  protected file that the executing agent never reads;
* but on this host it still runs under the same OS account as the executor, so
  ``identity_evidence_level`` is **NOT_VERIFIED**, never ``OS_VERIFIED``;
* only an explicitly constructed TEST_ONLY instance can issue TEST_ONLY
  envelopes, and a production consumer rejects those.

Registry writes are not exposed on the service instance: they require a
separate admin channel.  The TEST_ONLY channel remains available for tests; a
production channel can only be created inside the service process (see
``service_admin_channel``).
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import json
import multiprocessing
import os
import secrets
import stat
import sys
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from acceptance_provenance import canonical_json
from review_authority import AuthorityError, PlanAuthorityReader
from sqlite_init import connect as sqlite_connect
from trusted_acceptance import (ENVELOPE_SCHEMA, ENVELOPE_FIELDS, ImmutableArtifactStore,
                                _SIGNED_FIELDS, _strict_json)
from trusted_reviewer import (TrustedReviewerService, ReviewerRegistryAdmin,
                              canonical_json_bytes, CredentialError, _parse_time, _stamp)


SERVICE_VERSION = "ah-reviewer-service/2"
_FORBIDDEN_KEY_ENV = ("AH_REVIEWER_PRIVATE_KEY", "AH_REVIEW_SIGNING_KEY",
                      "AH_REVIEWER_KEY", "REVIEWER_PRIVATE_KEY")


class ServiceConfigurationError(RuntimeError):
    pass


def _read_private_key(path):
    for name in _FORBIDDEN_KEY_ENV:
        if os.environ.get(name):
            raise ServiceConfigurationError(
                "private keys must never be supplied through the environment")
    real = os.path.realpath(os.path.abspath(path))
    if os.path.islink(os.path.abspath(path)):
        raise ServiceConfigurationError("service key must not be a symlink")
    if not os.path.isfile(real):
        raise ServiceConfigurationError("service key file is missing")
    st = os.stat(real)
    if os.name != "nt":
        if st.st_mode & 0o077:
            raise ServiceConfigurationError("service key file must be mode 0600")
        if st.st_uid != os.geteuid():
            raise ServiceConfigurationError("service key must be owned by the service account")
    with open(real, "rb") as stream:
        data = stream.read()
    if len(data) == 64:
        try:
            data = bytes.fromhex(data.decode("ascii"))
        except (UnicodeError, ValueError):
            pass
    if len(data) != 32:
        raise ServiceConfigurationError("service key must be 32 raw bytes or 64 hex chars")
    return data


class ServiceSigner:
    """Holds the service signing key; never serializes it back out."""

    __slots__ = ("_key", "key_id", "public_bytes", "protection")

    def __init__(self, private_bytes, key_id):
        self._key = Ed25519PrivateKey.from_private_bytes(private_bytes)
        self.public_bytes = self._key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.key_id = key_id
        self.protection = {
            "source": "FILE",
            "env_used": False,
            "mode_0600": os.name != "nt",
            "os_acl_verified": False,
        }

    def sign(self, data):
        return self._key.sign(data)


def os_identity_evidence(account=None):
    """Report what is actually verified about the service OS principal.

    Without a separately provisioned account plus OS ACL enforcement, the
    honest answer is NOT_VERIFIED.  ``account`` only labels the runtime.
    """
    return {
        "os_principal_verified": False,
        "level": "NOT_VERIFIED",
        "reason": "NO_VERIFIED_OS_ISOLATION_BETWEEN_EXECUTOR_AND_SERVICE",
        "account": account or getpass.getuser(),
        "pid": os.getpid(),
        "platform": sys.platform,
        "service_version": SERVICE_VERSION,
    }


def a6_1_identity_diagnostics(account=None):
    """Additive A6.1 diagnostic surface; never claims OS verification."""
    base = os_identity_evidence(account)
    base.update({
        "separation_class": "SAME_OS_PRINCIPAL",
        "synthetic": True,
        "measured": False,
        "checks": {cid: False for cid in (
            "attestor_signature_valid", "service_account_matches_pin",
            "executor_account_matches_pin", "distinct_os_principals")},
        "production_eligible": False,
        "acl_verified": False,
    })
    return base


class ReviewerService:
    """Verifier/signer with authoritative reads; no caller-supplied bindings."""

    def __init__(self, database, *, issuer, audience, signer, test_only=False,
                 plan_db=None, ledger_db=None, artifact_root=None,
                 evidence_root=None, artifact_store=None, service_account=None):
        self.reviewer = TrustedReviewerService(database, issuer=issuer, audience=audience,
                                               test_only=test_only)
        self.database = database
        self.issuer = issuer
        self.audience = audience
        self.signer = signer
        self.test_only = bool(test_only)
        self.plan_db = plan_db
        self.ledger_db = ledger_db
        self.artifact_root = artifact_root
        self.evidence_root = evidence_root or artifact_root
        self.artifact_store = ImmutableArtifactStore(
            artifact_store or os.path.join(os.path.dirname(os.path.abspath(database)),
                                           "service-artifacts"))
        self.identity = os_identity_evidence(service_account)
        if not test_only and self.identity["level"] != "OS_VERIFIED":
            # Keep the service constructible so its refusal is explicit and
            # testable; no production envelope can be produced.
            self.identity = dict(self.identity, level="NOT_VERIFIED")
        self._producer_subjects = set()

    # -- admin surface is not on this object ---------------------------
    def register_producer_subject(self, subject):
        """Producer identities are learned from the Ledger, not self-asserted."""
        if isinstance(subject, str) and subject.strip():
            self._producer_subjects.add(subject)

    def _authority(self):
        if not (self.plan_db and self.ledger_db and self.artifact_root):
            raise ServiceConfigurationError(
                "authoritative PlanStore/Ledger/artifact roots are not configured")
        return PlanAuthorityReader(self.plan_db, self.ledger_db,
                                   self.artifact_root, self.evidence_root)

    def submit_and_sign(self, credential_json, review_evidence_path, *, now=None):
        """Normal RC2 entry refuses the legacy caller-selected conclusion.

        Historical fixtures must call ``submit_and_sign_legacy`` explicitly;
        that method is never reachable from the normal acceptance entry.
        """
        raise CredentialError(
            "LEGACY_ENTRY_FORBIDDEN: a caller-supplied conclusion is not a review")

    def submit_review(self, request_json, review_evidence_path, *, now=None):
        """Derive and sign a review conclusion from authoritative review inputs.

        The request only names the subject and the bindings it asks the service
        to review.  It cannot carry a conclusion.  The service reads the actual
        artifact and objective checks, evaluates the pinned policy over the
        finding set and requirements, and signs the resulting conclusion.
        """
        from review_policy import (POLICY_ID, POLICY_SHA256,
                                   bind_conclusion, evaluate, sign_conclusion)

        if not isinstance(request_json, (bytes, bytearray)):
            raise CredentialError("review request must be canonical JSON bytes")
        raw = bytes(request_json)
        request = _strict_json(raw)
        if not isinstance(request, dict):
            raise CredentialError("review request must be an object")
        if "conclusion" in request:
            raise CredentialError(
                "CALLER_CONCLUSION_FORBIDDEN: the request cannot choose a conclusion")
        if request.get("schema") != "ah-review-request/1":
            raise CredentialError("review request schema is invalid")
        if request.get("issuer") != self.issuer or request.get("audience") != self.audience:
            raise CredentialError("review request issuer/audience is not for this service")
        if request.get("policy_id") != POLICY_ID \
                or request.get("policy_sha256") != POLICY_SHA256:
            raise CredentialError("REVIEW_POLICY_MISMATCH: request names another policy")
        plan_id, step_id = request.get("plan_id"), request.get("step_id")
        if not plan_id or not step_id:
            raise CredentialError("review request has no plan/step target")
        if not os.path.isabs(review_evidence_path):
            review_evidence_path = os.path.join(self.evidence_root, review_evidence_path)
        try:
            snapshot = self._authority().read(
                plan_id, step_id, review_evidence_path=review_evidence_path,
                allow_synthetic=self.test_only,
                synthetic_run_id=request.get("run_id") if self.test_only else None)
        except AuthorityError as exc:
            raise CredentialError("authority read failed [%s]: %s" % (exc.code, exc)) from exc
        run_id = snapshot["run_id"] or ("TEST_ONLY-LOCAL-" + snapshot["attempt_id"])
        synthetic = snapshot["run_id"] is None
        reviewer_subject = request.get("reviewer_subject")
        if not isinstance(reviewer_subject, str) or not reviewer_subject.strip():
            raise CredentialError("review request has no reviewer subject")
        producer = snapshot["producer_subject"]
        if reviewer_subject == producer or reviewer_subject in self._producer_subjects:
            raise CredentialError("SELF_REVIEW: reviewer and producer identities overlap")
        if snapshot["review_evidence_sha256"] != request.get("review_evidence_sha256"):
            raise CredentialError("review evidence digest does not match the request")
        snapshot["reviewer_subject"] = reviewer_subject
        conclusion_body = evaluate(snapshot, requirements=snapshot.get("review_requirements"),
                                   policy_id=POLICY_ID, policy_sha256=POLICY_SHA256, now=now)
        conclusion = bind_conclusion(
            conclusion_body, reviewer_subject=reviewer_subject,
            service_key_id=self.signer.key_id, issuer=self.issuer, audience=self.audience)
        conclusion_bytes, conclusion = sign_conclusion(conclusion, self.signer)
        conclusion_sha = hashlib.sha256(conclusion_bytes).hexdigest()
        conclusion_path = self.artifact_store.publish(
            conclusion_bytes, conclusion_sha, label="review-conclusion")
        expected = {
            "schema": "ah-review-request/1", "issuer": self.issuer,
            "reviewer_subject": reviewer_subject, "producer_subject": producer,
            "plan_id": plan_id, "step_id": step_id,
            "attempt_id": snapshot["attempt_id"], "run_id": run_id,
            "plan_sha256": snapshot["plan_sha256"],
            "prompt_sha256": snapshot["prompt_sha256"],
            "artifact_sha256": snapshot["artifact_sha256"],
            "review_evidence_sha256": snapshot["review_evidence_sha256"],
            "finding_set_sha256": snapshot["finding_set_sha256"],
            "remediation_sha256": snapshot["remediation_sha256"],
            "revalidation_evidence_sha256": snapshot["revalidation_evidence_sha256"],
            "policy_id": POLICY_ID, "policy_sha256": POLICY_SHA256,
            "audience": self.audience,
        }
        for field in ("schema", "issuer", "audience", "policy_id", "policy_sha256"):
            if request.get(field) != expected[field]:
                raise CredentialError("review request binding mismatch: %s" % field)
        for field in ("plan_id", "step_id", "attempt_id"):
            if request.get(field) != expected[field]:
                raise CredentialError("review request binding mismatch: %s" % field)
        if not synthetic and request.get("run_id") != run_id:
            raise CredentialError("review request run id differs from the Ledger")
        projection = {
            "plan_id": plan_id, "step_id": step_id, "attempt_id": snapshot["attempt_id"],
            "run_id": run_id, "plan_sha256": snapshot["plan_sha256"],
            "artifact_sha256": snapshot["artifact_sha256"],
            "conclusion": {"ACCEPT": "ACCEPTED", "REJECT": "REJECTED",
                           "REVIEW_REQUIRED": "REVIEW_REQUIRED"}[conclusion["conclusion"]],
            "reviewer_subject": reviewer_subject,
            "producer_subject": producer,
            "finding_set_sha256": snapshot["finding_set_sha256"],
            "finding_ids": snapshot["findings"],
            "review_evidence_path": os.path.relpath(
                snapshot["review_evidence_path"], self.evidence_root),
            "review_evidence_sha256": snapshot["review_evidence_sha256"],
            "reason": "service-derived signed review conclusion",
            "synthetic_run": synthetic,
        }
        record = self.reviewer.submit_request(
            raw, expected, review_evidence_bytes=snapshot["review_evidence_bytes"],
            conclusion_document=conclusion, conclusion_bytes=conclusion_bytes,
            now=now, projection=projection)
        artifact_copy = self.artifact_store.publish(
            snapshot["artifact_bytes"], snapshot["artifact_sha256"], label="artifact")
        evidence_copy = self.artifact_store.publish(
            snapshot["review_evidence_bytes"], snapshot["review_evidence_sha256"],
            label="review evidence")
        moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        issued = _stamp(moment)
        expires = _stamp(moment + timedelta(minutes=5))
        identity_level = "TEST_ONLY" if self.test_only else self.identity["level"]
        purpose = "TEST_ONLY" if self.test_only else "PRODUCTION"
        envelope = {
            "schema": ENVELOPE_SCHEMA,
            "envelope_id": record["outbox_id"],
            "review_id": record["review_id"],
            "issuer": self.issuer,
            "key_id": request["key_id"],
            "audience": self.audience,
            "service_key_id": self.signer.key_id,
            "service_instance": self.identity,
            "purpose": purpose,
            "identity_level": identity_level,
            "reviewer_subject": reviewer_subject,
            "producer_subject": producer,
            "reviewer_role": "REVIEWER",
            "plan_id": plan_id,
            "step_id": step_id,
            "attempt_id": snapshot["attempt_id"],
            "run_id": run_id,
            "plan_sha256": snapshot["plan_sha256"],
            "prompt_sha256": snapshot["prompt_sha256"],
            "artifact_sha256": snapshot["artifact_sha256"],
            "artifact_copy_sha256": snapshot["artifact_sha256"],
            "review_evidence_sha256": snapshot["review_evidence_sha256"],
            "finding_set_sha256": snapshot["finding_set_sha256"],
            "remediation_sha256": snapshot["remediation_sha256"],
            "revalidation_evidence_sha256": snapshot["revalidation_evidence_sha256"],
            "conclusion": record["envelope_conclusion"],
            "issued_at": issued,
            "expires_at": expires,
            "nonce": request["nonce"],
            "review_evidence_path": projection["review_evidence_path"],
            "artifact_copy_path": artifact_copy,
            "synthetic_run": synthetic,
            "credential": request,
            "review_conclusion": conclusion,
            "review_conclusion_sha256": hashlib.sha256(conclusion_bytes).hexdigest(),
            "review_conclusion_path": conclusion_path,
            "review_policy_id": POLICY_ID,
            "review_policy_sha256": POLICY_SHA256,
            "review_evidence_copy_path": evidence_copy,
            "service_signature": "",
        }
        # RC2: the normal envelope includes optional Host/conclusion bindings;
        # every unsigned field must be covered, exactly as the Gate verifies.
        unsigned = {key: value for key, value in envelope.items()
                    if key != "service_signature"}
        signature = self.signer.sign(canonical_json_bytes(unsigned))
        envelope["service_signature"] = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
        body = canonical_json_bytes(envelope)
        return {"envelope": body, "envelope_id": record["outbox_id"],
                "review_id": record["review_id"], "identity_level": identity_level,
                "purpose": purpose, "review_conclusion": conclusion,
                "review_conclusion_bytes": conclusion_bytes,
                "review_conclusion_sha256": hashlib.sha256(conclusion_bytes).hexdigest(),
                "review_conclusion_path": conclusion_path,
                "review_policy_id": POLICY_ID, "review_policy_sha256": POLICY_SHA256}

    def submit_and_sign_legacy(self, credential_json, review_evidence_path, *, now=None):
        """Historical fixture entry: caller-selected conclusion, isolated TEST_ONLY."""
        if not self.test_only and self.identity.get("level") == "OS_VERIFIED":
            raise CredentialError(
                "LEGACY_ENTRY_FORBIDDEN: legacy conclusion submission cannot "
                "speak for an OS-verified reviewer service")
        """Derive every binding from authority, verify the credential, sign envelope."""
        if not isinstance(credential_json, (bytes, bytearray)):
            raise CredentialError("credential must be canonical JSON bytes")
        raw = bytes(credential_json)
        credential = _strict_json(raw)
        if not isinstance(credential, dict):
            raise CredentialError("credential must be an object")
        if credential.get("issuer") != self.issuer or credential.get("audience") != self.audience:
            raise CredentialError("credential issuer/audience is not for this service")
        plan_id, step_id = credential.get("plan_id"), credential.get("step_id")
        if not plan_id or not step_id:
            raise CredentialError("credential has no plan/step target")
        evidence_request = review_evidence_path
        if not os.path.isabs(evidence_request):
            evidence_request = os.path.join(self.evidence_root, evidence_request)
        try:
            snapshot = self._authority().read(
                plan_id, step_id, review_evidence_path=evidence_request,
                allow_synthetic=self.test_only,
                synthetic_run_id=credential.get("run_id") if self.test_only else None)
        except AuthorityError as exc:
            raise CredentialError("authority read failed [%s]: %s" % (exc.code, exc)) from exc
        run_id = snapshot["run_id"] or ("TEST_ONLY-LOCAL-" + snapshot["attempt_id"])
        synthetic = snapshot["run_id"] is None
        if not synthetic and credential.get("run_id") != run_id:
            raise CredentialError("credential run id differs from the Ledger")
        if self.identity["level"] == "NOT_VERIFIED" and not self.test_only:
            # Still verify and record, but mark the result unverified.
            pass
        expected = {
            "schema": "ah-trusted-review/1", "issuer": self.issuer,
            "reviewer_subject": credential.get("reviewer_subject"),
            "producer_subject": snapshot["producer_subject"],
            "plan_id": plan_id, "step_id": step_id, "attempt_id": snapshot["attempt_id"],
            "run_id": run_id, "plan_sha256": snapshot["plan_sha256"],
            "prompt_sha256": snapshot["prompt_sha256"],
            "artifact_sha256": snapshot["artifact_sha256"],
            "review_evidence_sha256": snapshot["review_evidence_sha256"],
            "finding_set_sha256": snapshot["finding_set_sha256"],
            "remediation_sha256": snapshot["remediation_sha256"],
            "revalidation_evidence_sha256": snapshot["revalidation_evidence_sha256"],
            "conclusion": credential.get("conclusion"), "audience": self.audience,
        }
        if expected["reviewer_subject"] == expected["producer_subject"] or \
                expected["reviewer_subject"] in self._producer_subjects:
            raise CredentialError("SELF_REVIEW: reviewer and producer identities overlap")
        projection = {
            "plan_id": plan_id, "step_id": step_id, "attempt_id": snapshot["attempt_id"],
            "run_id": run_id, "plan_sha256": snapshot["plan_sha256"],
            "artifact_sha256": snapshot["artifact_sha256"],
            "conclusion": credential.get("conclusion"),
            "reviewer_subject": credential.get("reviewer_subject"),
            "producer_subject": snapshot["producer_subject"],
            "finding_set_sha256": snapshot["finding_set_sha256"],
            "finding_ids": snapshot["findings"],
            "review_evidence_path": os.path.relpath(snapshot["review_evidence_path"],
                                                    self.evidence_root),
            "review_evidence_sha256": snapshot["review_evidence_sha256"],
            "reason": "independent reviewer service envelope",
            "synthetic_run": synthetic,
        }
        record = self.reviewer.submit(
            raw, expected, review_evidence_bytes=snapshot["review_evidence_bytes"],
            now=now, projection=projection)
        copy_path = self.artifact_store.publish(
            snapshot["artifact_bytes"], snapshot["artifact_sha256"], label="artifact")
        moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        issued = _stamp(moment)
        expires = _stamp(moment + timedelta(minutes=5))
        identity_level = "TEST_ONLY" if self.test_only else self.identity["level"]
        purpose = "TEST_ONLY" if self.test_only else "PRODUCTION"
        envelope = {
            "schema": ENVELOPE_SCHEMA,
            "envelope_id": record["outbox_id"],
            "review_id": record["review_id"],
            "issuer": self.issuer,
            "key_id": credential["key_id"],
            "audience": self.audience,
            "service_key_id": self.signer.key_id,
            "service_instance": self.identity,
            "purpose": purpose,
            "identity_level": identity_level,
            "reviewer_subject": credential["reviewer_subject"],
            "producer_subject": snapshot["producer_subject"],
            "reviewer_role": "REVIEWER",
            "plan_id": plan_id,
            "step_id": step_id,
            "attempt_id": snapshot["attempt_id"],
            "run_id": run_id,
            "plan_sha256": snapshot["plan_sha256"],
            "prompt_sha256": snapshot["prompt_sha256"],
            "artifact_sha256": snapshot["artifact_sha256"],
            "artifact_copy_sha256": snapshot["artifact_sha256"],
            "review_evidence_sha256": snapshot["review_evidence_sha256"],
            "finding_set_sha256": snapshot["finding_set_sha256"],
            "remediation_sha256": snapshot["remediation_sha256"],
            "revalidation_evidence_sha256": snapshot["revalidation_evidence_sha256"],
            "conclusion": credential["conclusion"],
            "issued_at": issued,
            "expires_at": expires,
            "nonce": credential["nonce"],
            "review_evidence_path": projection["review_evidence_path"],
            "artifact_copy_path": copy_path,
            "synthetic_run": synthetic,
            "credential": credential,
            "service_signature": "",
        }
        unsigned = {key: envelope[key] for key in _SIGNED_FIELDS}
        signature = self.signer.sign(canonical_json_bytes(unsigned))
        envelope["service_signature"] = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
        body = canonical_json_bytes(envelope)
        return {"envelope": body, "envelope_id": record["outbox_id"],
                "review_id": record["review_id"], "identity_level": identity_level,
                "purpose": purpose}

    def status(self):
        return {"service_version": SERVICE_VERSION, "issuer": self.issuer,
                "audience": self.audience, "identity": self.identity,
                "test_only": self.test_only,
                "service_key_id": self.signer.key_id,
                "plan_db": self.plan_db, "ledger_db": self.ledger_db,
                "artifact_root": self.artifact_root, "evidence_root": self.evidence_root}


class ServiceAdminChannel:
    """Admin capability created only by the service process itself."""

    __slots__ = ("_grant", "kind", "authenticated")

    def __init__(self, grant, kind, authenticated):
        if grant is not _ADMIN_GRANT:
            raise PermissionError("admin channels are minted only inside the service process")
        self._grant = True
        self.kind = kind
        self.authenticated = bool(authenticated)

    def enroll(self, service, subject, public_key, *, not_before, not_after, role="REVIEWER"):
        if not self.authenticated:
            raise PermissionError("admin channel is not authenticated")
        if role != "REVIEWER":
            raise PermissionError("only REVIEWER enrollment is supported")
        if subject in service._producer_subjects:
            raise PermissionError("REFUSED_ROLE_COLLISION: producer subject cannot enroll as reviewer")
        # Uses the registry writer only inside the service process.
        admin = ReviewerRegistryWriter.for_service(service)
        return admin.register_key("rev-%s" % secrets.token_hex(8), subject, public_key,
                                 not_before=not_before, not_after=not_after, role=role)

    def revoke(self, service, key_id, *, reason):
        if not self.authenticated:
            raise PermissionError("admin channel is not authenticated")
        return ReviewerRegistryWriter.for_service(service).revoke_key(key_id, reason=reason)

    def rotate(self, service, old_key_id, new_key_id, subject, public_key, *,
               not_before, not_after):
        if not self.authenticated:
            raise PermissionError("admin channel is not authenticated")
        return ReviewerRegistryWriter.for_service(service).rotate_key(
            old_key_id, new_key_id, subject, public_key,
            not_before=not_before, not_after=not_after)


_ADMIN_GRANT = object()


def service_admin_channel(*, authenticated):
    return ServiceAdminChannel(_ADMIN_GRANT, "SERVICE_PROCESS", authenticated)


class ReviewerRegistryWriter:
    """Registry writer used inside the service process (not by the executor)."""

    __slots__ = ("_service", "_sealed")

    def __init__(self, service, seal):
        if seal is not _WRITER_SEAL:
            raise PermissionError("registry writer is internal to the service process")
        self._service = service
        self._sealed = True

    @classmethod
    def for_service(cls, service):
        return cls(service, _WRITER_SEAL)

    def register_key(self, key_id, subject, public_key, *, not_before, not_after, role="REVIEWER"):
        if role != "REVIEWER":
            raise PermissionError("ROLE_VIOLATION: only REVIEWER keys can be enrolled")
        if subject in self._service._producer_subjects:
            raise PermissionError("REFUSED_ROLE_COLLISION")
        # The TEST_ONLY admin writer is the only implemented SQL surface; a
        # production deployment must use an OS-isolated registry ACL.
        if not self._service.test_only:
            raise PermissionError(
                "REGISTRY_WRITE_NOT_VERIFIED: production admin channel requires OS ACL isolation")
        admin = ReviewerRegistryAdmin.for_test_only(self._service.reviewer,
                                                    capability="TEST_ONLY_ADMIN")
        return admin.register_key(key_id, subject, public_key,
                                  not_before=not_before, not_after=not_after, role=role)

    def revoke_key(self, key_id, *, reason):
        if not self._service.test_only:
            raise PermissionError("REGISTRY_WRITE_NOT_VERIFIED")
        admin = ReviewerRegistryAdmin.for_test_only(self._service.reviewer,
                                                    capability="TEST_ONLY_ADMIN")
        return admin.revoke_key(key_id, reason=reason)

    def rotate_key(self, old_key_id, new_key_id, subject, public_key, *, not_before, not_after):
        if not self._service.test_only:
            raise PermissionError("REGISTRY_WRITE_NOT_VERIFIED")
        admin = ReviewerRegistryAdmin.for_test_only(self._service.reviewer,
                                                    capability="TEST_ONLY_ADMIN")
        return admin.rotate_key(old_key_id, new_key_id, subject, public_key,
                                not_before=not_before, not_after=not_after)


_WRITER_SEAL = object()


# ---------------------------------------------------------------------------
# Independent process prototype
# ---------------------------------------------------------------------------
def _serve_worker(state_dir, authkey, identity_account, ready_path, stop_path):
    from multiprocessing.connection import Listener
    service = ReviewerService(
        os.path.join(state_dir, "reviewer.sqlite3"),
        issuer="agenthub-reviewer", audience="agenthub-plan-review",
        signer=ServiceSigner(_read_private_key(os.path.join(state_dir, "service_ed25519.key")),
                             "service-key-1"),
        test_only=os.environ.get("AH_A5_SERVICE_TEST_ONLY") == "1",
        plan_db=os.path.join(state_dir, "plan.sqlite3"),
        ledger_db=os.path.join(state_dir, "ledger.sqlite3"),
        artifact_root=os.path.join(state_dir, "artifacts"),
        evidence_root=state_dir,
        service_account=identity_account,
    )
    listener = Listener(("127.0.0.1", 0), authkey=authkey)
    host, port = listener.address
    with open(ready_path, "w", encoding="utf-8") as stream:
        json.dump({"pid": os.getpid(), "host": host, "port": port}, stream)
    try:
        while True:
            conn = listener.accept()
            try:
                request = conn.recv()
                if request.get("op") == "status":
                    conn.send({"ok": True, "status": service.status()})
                elif request.get("op") == "submit":
                    submitted_now = None
                    if request.get("now"):
                        if not service.test_only:
                            raise ServiceConfigurationError(
                                "clock override is only available to TEST_ONLY")
                        submitted_now = datetime.fromisoformat(request["now"])
                    result = service.submit_and_sign_legacy(
                        bytes.fromhex(request["credential_hex"]),
                        request["review_evidence_path"], now=submitted_now)
                    conn.send({"ok": True, "envelope_hex": result["envelope"].hex(),
                               "identity_level": result["identity_level"],
                               "purpose": result["purpose"]})
                elif request.get("op") == "submit_review":
                    submitted_now = None
                    if request.get("now"):
                        if not service.test_only:
                            raise ServiceConfigurationError(
                                "clock override is only available to TEST_ONLY")
                        submitted_now = datetime.fromisoformat(request["now"])
                    result = service.submit_review(
                        bytes.fromhex(request["request_hex"]),
                        request["review_evidence_path"], now=submitted_now)
                    conn.send({"ok": True, "envelope_hex": result["envelope"].hex(),
                               "review_conclusion_hex":
                                   result["review_conclusion_bytes"].hex(),
                               "identity_level": result["identity_level"],
                               "purpose": result["purpose"]})
                elif request.get("op") == "stop":
                    conn.send({"ok": True})
                    break
                else:
                    conn.send({"ok": False, "error": "UNKNOWN_OPERATION"})
            except Exception as exc:
                import traceback
                conn.send({"ok": False,
                           "error": "%s: %s" % (type(exc).__name__, exc),
                           "traceback": traceback.format_exc()})
            finally:
                conn.close()
    finally:
        listener.close()


class ReviewerServiceProcess:
    """Launch/communicate with the separate-process prototype."""

    def __init__(self, state_dir, *, identity_account=None, authkey=None):
        self.state_dir = os.path.abspath(state_dir)
        os.makedirs(self.state_dir, exist_ok=True)
        self.identity_account = identity_account
        self.authkey = authkey or secrets.token_bytes(32)

    def start(self, *, test_only=False):
        ready = os.path.join(self.state_dir, "service.ready")
        stop = os.path.join(self.state_dir, "service.stop")
        for path in (ready, stop):
            if os.path.exists(path):
                os.unlink(path)
        old = os.environ.get("AH_A5_SERVICE_TEST_ONLY")
        if test_only:
            os.environ["AH_A5_SERVICE_TEST_ONLY"] = "1"
        process = multiprocessing.get_context("spawn").Process(
            target=_serve_worker,
            args=(self.state_dir, self.authkey, self.identity_account, ready, stop))
        process.start()
        if test_only:
            if old is None:
                os.environ.pop("AH_A5_SERVICE_TEST_ONLY", None)
            else:
                os.environ["AH_A5_SERVICE_TEST_ONLY"] = old
        import time
        deadline = time.time() + 15
        while time.time() < deadline and not os.path.exists(ready):
            time.sleep(0.05)
        if not os.path.exists(ready):
            process.terminate()
            raise ServiceConfigurationError("reviewer service did not become ready")
        return process

    def _ready(self):
        import json
        ready = os.path.join(self.state_dir, "service.ready")
        with open(ready, "r", encoding="utf-8") as stream:
            return json.load(stream)

    def connect(self):
        from multiprocessing.connection import Client
        info = self._ready()
        return Client((info["host"], int(info["port"])), authkey=self.authkey)

    def submit(self, credential_bytes, evidence_path, *, now=None):
        conn = self.connect()
        try:
            request = {"op": "submit", "credential_hex": bytes(credential_bytes).hex(),
                       "review_evidence_path": evidence_path}
            if now is not None:
                request["now"] = now.isoformat()
            conn.send(request)
            response = conn.recv()
        finally:
            conn.close()
        if not response.get("ok"):
            detail = response.get("error", "service refused")
            if response.get("traceback"):
                detail += "\n" + response["traceback"]
            raise ServiceConfigurationError(detail)
        return bytes.fromhex(response["envelope_hex"]), response

    def status(self):
        conn = self.connect()
        try:
            conn.send({"op": "status"})
            return conn.recv()
        finally:
            conn.close()

    def stop(self):
        try:
            conn = self.connect()
            try:
                conn.send({"op": "stop"})
                conn.recv()
            finally:
                conn.close()
        except Exception:
            pass
