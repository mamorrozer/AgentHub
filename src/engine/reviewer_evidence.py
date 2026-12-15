"""Verification of the *original* acceptance evidence issued by the Reviewer
Service (RC1 P0-03).

The Gate must never accept the main process's own reconstruction of what the
reviewer said.  This module verifies the raw evidence bytes that the separate
reviewer service process signed, with the service key pinned outside the
acceptance call path, and re-derives the submission binding from the plan/step
identity the Gate already holds.

TEST_ONLY: signatures use the standard ``cryptography`` Ed25519 primitive.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

EVIDENCE_SCHEMA = "ah-a6-2-bound-review-evidence/1"
EVIDENCE_DOMAIN = b"AH-A6-2-ACCEPTANCE-EVIDENCE\x00"
BINDING_FIELDS = (
    "plan_id", "step_id", "run_id", "attempt_id", "grant_id",
    "host_instance_id", "artifact_digest",
)
_OPTIONAL = object()


class ReviewerEvidenceError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code


def _b64url_decode(value: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise ReviewerEvidenceError("EVIDENCE_ENCODING", "b64url value is required")
    import base64
    padded = value + "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeError) as exc:
        raise ReviewerEvidenceError("EVIDENCE_ENCODING", "invalid b64url") from exc


def _canonical_bytes(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _parse_utc(value: str) -> datetime:
    text = str(value or "").replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def signing_bytes(evidence: dict) -> bytes:
    body = {k: v for k, v in evidence.items() if k != "signature"}
    return EVIDENCE_DOMAIN + _canonical_bytes(body)


def expected_binding_sha256(binding: dict, *, purpose: str, audience: str,
                            namespace: str) -> str:
    payload = {name: binding.get(name, "") for name in BINDING_FIELDS}
    payload.update({"purpose": purpose, "audience": audience,
                    "namespace": namespace})
    return sha256_bytes(_canonical_bytes(payload))


def verify_reviewer_evidence(raw: bytes, *, public_key_b64url: str, binding: dict,
                             audience: str, now: datetime | None = None,
                             max_ttl_seconds: int = 900,
                             binding_purpose: str = "REVIEW_SUBMIT") -> dict:
    """Verify the reviewer-signed evidence bytes and its binding.

    ``binding`` is the Gate's own view of the execution (plan/step/run/attempt,
    grant id, host instance, artifact digest).  A caller cannot pass a
    *precomputed* binding digest: this function recomputes it from those
    fields, so evidence for another execution can never satisfy it.
    """
    if not isinstance(raw, (bytes, bytearray)):
        raise ReviewerEvidenceError("EVIDENCE_BYTES_REQUIRED",
                                    "exact reviewer evidence bytes are required")
    raw = bytes(raw)
    try:
        evidence = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise ReviewerEvidenceError("EVIDENCE_JSON_INVALID",
                                    "reviewer evidence is not valid UTF-8 JSON") from exc
    if not isinstance(evidence, dict):
        raise ReviewerEvidenceError("EVIDENCE_SCHEMA", "evidence must be an object")
    if _canonical_bytes(evidence) != raw:
        raise ReviewerEvidenceError("EVIDENCE_NOT_CANONICAL",
                                    "evidence bytes are not canonical JSON")
    if evidence.get("schema") != EVIDENCE_SCHEMA:
        raise ReviewerEvidenceError("EVIDENCE_SCHEMA", "unexpected evidence schema")
    if "signature" not in evidence:
        raise ReviewerEvidenceError("EVIDENCE_SIGNATURE_MISSING",
                                    "reviewer evidence carries no signature")

    public = _b64url_decode(public_key_b64url)
    if len(public) != 32:
        raise ReviewerEvidenceError("EVIDENCE_PIN_INVALID",
                                    "pinned reviewer key must be 32 raw bytes")
    fingerprint = sha256_bytes(public)
    if evidence.get("signer_key_id") != fingerprint:
        raise ReviewerEvidenceError("EVIDENCE_SIGNER_MISMATCH",
                                    "evidence was signed by another reviewer key")
    signature = _b64url_decode(evidence["signature"])
    if len(signature) != 64:
        raise ReviewerEvidenceError("EVIDENCE_ENCODING", "signature must be 64 bytes")
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, signing_bytes(evidence))
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise ReviewerEvidenceError("EVIDENCE_SIGNATURE_INVALID",
                                    "reviewer evidence signature is invalid") from exc

    if evidence.get("purpose") not in ("TEST_ONLY", "PRODUCTION", "ACCEPTANCE_EVIDENCE"):
        raise ReviewerEvidenceError("EVIDENCE_PURPOSE", "unknown evidence purpose")
    if str(evidence.get("audience") or "") != audience:
        raise ReviewerEvidenceError("EVIDENCE_AUDIENCE", "evidence is for another audience")
    if evidence.get("namespace") != "TEST_ONLY":
        raise ReviewerEvidenceError("EVIDENCE_NAMESPACE",
                                    "RC1 only accepts TEST_ONLY reviewer evidence")
    if evidence.get("business_accept_decided") is not False:
        raise ReviewerEvidenceError("EVIDENCE_NOT_REVIEW_ONLY",
                                    "reviewer evidence must not decide business acceptance")
    try:
        issued = _parse_utc(evidence["issued_at"])
        expires = _parse_utc(evidence["expires_at"])
    except (KeyError, ValueError, TypeError) as exc:
        raise ReviewerEvidenceError("EVIDENCE_TIME", "invalid evidence timestamps") from exc
    reference = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ttl = (expires - issued).total_seconds()
    if ttl <= 0 or ttl > max_ttl_seconds:
        raise ReviewerEvidenceError("EVIDENCE_TIME", "evidence ttl out of range")
    if issued > reference or expires < reference:
        raise ReviewerEvidenceError("EVIDENCE_EXPIRED", "reviewer evidence is not current")

    recomputed = expected_binding_sha256(
        binding, purpose=binding_purpose, audience=evidence["audience"],
        namespace=evidence["namespace"])
    if evidence.get("binding_sha256") != recomputed:
        raise ReviewerEvidenceError("EVIDENCE_BINDING_MISMATCH",
                                    "reviewer evidence binds another execution")
    if evidence.get("submission_binding") != recomputed:
        raise ReviewerEvidenceError("EVIDENCE_BINDING_MISMATCH",
                                    "evidence submission binding differs")
    for name in BINDING_FIELDS:
        if name == "artifact_digest":
            if str(binding.get("artifact_digest") or "") == "":
                raise ReviewerEvidenceError("EVIDENCE_BINDING_MISMATCH",
                                            "gate has no artifact digest to bind")
    return evidence
