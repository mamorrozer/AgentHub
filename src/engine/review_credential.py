"""HMAC-SHA256 signed review credentials (ADR-002 / SECURITY_CONTRACT 4.2).

Standard library only: ``hmac`` + ``hashlib``.  No self-invented crypto.

Trust boundary (MUST be disclosed in reports): the signature only proves that
a holder of ``AH_REVIEW_SIGNING_KEY`` issued the credential.  If OS isolation
(A2 / ADR-001) is not enforced, a Worker able to read the key can mint
credentials; in that case this module still fails closed on every structural
check, but identity strength is conditional and MUST NOT be reported as
REAL_PASS.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

CREDENTIAL_SCHEMA = "ah-review-credential/1"
ENV_KEY = "AH_REVIEW_SIGNING_KEY"
ENV_KEY_FILE = "AH_REVIEW_SIGNING_KEY_FILE"
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_CONCLUSIONS = ("ACCEPTED", "REJECTED")

# Fields that are signed and that must be present in every credential.
REQUIRED_FIELDS = (
    "schema", "reviewer_id", "producer_id", "plan_id", "step_id",
    "attempt_id", "run_id", "artifact_sha256", "conclusion",
    "issued_at", "expires_at", "nonce", "signature",
)


class CredentialError(Exception):
    """Fail-closed error with a stable, machine-readable reason code."""

    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def canonical_json_bytes(obj: dict) -> bytes:
    """Contract canonical form: sort_keys + compact separators + UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _coerce_secret(secret) -> bytes:
    if isinstance(secret, bytes):
        value = secret
    elif isinstance(secret, str):
        value = secret.encode("utf-8")
    else:
        raise CredentialError("SIGNING_KEY_INVALID", "signing key must be bytes or str")
    if len(value) < 16:
        raise CredentialError("SIGNING_KEY_TOO_SHORT",
                              "signing key must be at least 16 bytes; synthetic tests use a synthetic key")
    return value


def signing_key_info() -> dict:
    """Describe where the key would come from without reading its value."""
    if os.environ.get(ENV_KEY):
        return {"source": "env", "name": ENV_KEY, "available": True}
    path = os.environ.get(ENV_KEY_FILE)
    if path:
        return {"source": "protected_file", "path": path,
                "available": os.path.isfile(path)}
    return {"source": "none", "available": False}


def load_signing_key(*, env_key: str = ENV_KEY, env_key_file: str = ENV_KEY_FILE) -> bytes:
    """Load the Leader/verifier-held key. Fail closed when unavailable.

    Priority: environment variable, then a protected key file.  The file must
    not be group/world accessible on POSIX; on Windows the check is limited to
    a regular-file check (ACL verification is delegated to A2 OS isolation).
    """
    raw = os.environ.get(env_key)
    if raw:
        return _coerce_secret(raw)
    path = os.environ.get(env_key_file)
    if path:
        if not os.path.isfile(path):
            raise CredentialError("SIGNING_KEY_FILE_MISSING", "protected key file does not exist")
        if os.name != "nt":
            mode = os.stat(path).st_mode & 0o777
            if mode & 0o077:
                raise CredentialError("SIGNING_KEY_FILE_PERMISSIONS",
                                      "key file must not be group/world readable")
        with open(path, "r", encoding="utf-8") as fh:
            return _coerce_secret(fh.read().strip())
    raise CredentialError(
        "SIGNING_KEY_UNAVAILABLE",
        "set %s (or %s) to a Leader-held secret; acceptance is BLOCKED otherwise"
        % (env_key, env_key_file))


def compute_signature(credential: dict, secret) -> str:
    """HMAC-SHA256 over the canonical JSON of the credential minus signature."""
    if not isinstance(credential, dict):
        raise CredentialError("CREDENTIAL_NOT_OBJECT", "credential must be a JSON object")
    unsigned = {k: v for k, v in credential.items() if k != "signature"}
    key = _coerce_secret(secret)
    return hmac.new(key, canonical_json_bytes(unsigned), hashlib.sha256).hexdigest()


def issue_credential(*, reviewer_id, producer_id, plan_id, step_id, attempt_id,
                     run_id, artifact_sha256, conclusion, secret,
                     plan_sha256=None, finding_ids=None, remediation=None,
                     verification=None, ttl_seconds=3600, now=None) -> dict:
    """Issue a signed credential. Only the Leader/verifier key holder can do this."""
    if conclusion not in _CONCLUSIONS:
        raise CredentialError("CONCLUSION_INVALID", "conclusion must be ACCEPTED or REJECTED")
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    payload = {
        "schema": CREDENTIAL_SCHEMA,
        "reviewer_id": str(reviewer_id or ""),
        "producer_id": str(producer_id or ""),
        "plan_id": str(plan_id or ""),
        "step_id": str(step_id or ""),
        "attempt_id": str(attempt_id or ""),
        "run_id": str(run_id or ""),
        "artifact_sha256": str(artifact_sha256 or "").lower(),
        "conclusion": conclusion,
        "finding_ids": list(finding_ids or []),
        "remediation": remediation,
        "verification": verification,
        "issued_at": moment.isoformat(),
        "expires_at": (moment + timedelta(seconds=int(ttl_seconds))).isoformat(),
        "nonce": secrets.token_hex(16),
    }
    # plan_sha256 is an extra signed field: it binds the credential to the exact
    # plan revision and is consumed by Leader.sync_plan_review.
    if plan_sha256 is not None:
        payload["plan_sha256"] = str(plan_sha256).lower()
    payload["signature"] = compute_signature(payload, secret)
    return payload


def verify_credential(credential: dict, secret, *, expected=None, now=None) -> dict:
    """Verify signature + bindings + expiry + reviewer separation.

    Any failure raises CredentialError and callers MUST turn that into
    UNCERTAIN/BLOCKED.  There is deliberately no "string match" fallback.
    """
    if not isinstance(credential, dict):
        raise CredentialError("CREDENTIAL_NOT_OBJECT", "credential must be a JSON object")
    if credential.get("schema") != CREDENTIAL_SCHEMA:
        raise CredentialError("SCHEMA_MISMATCH",
                              "credential schema must be %r" % CREDENTIAL_SCHEMA)
    for field in REQUIRED_FIELDS:
        if field not in credential:
            raise CredentialError("FIELD_MISSING", "credential field %s is missing" % field)
    signature = credential["signature"]
    if not isinstance(signature, str) or not _HEX64.fullmatch(signature):
        raise CredentialError("SIGNATURE_MALFORMED", "signature must be 64 lowercase hex chars")

    expected_signature = compute_signature(credential, secret)
    if not hmac.compare_digest(signature, expected_signature):
        raise CredentialError("SIGNATURE_MISMATCH", "HMAC-SHA256 signature did not verify")

    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    try:
        issued = datetime.fromisoformat(credential["issued_at"])
        expires = datetime.fromisoformat(credential["expires_at"])
    except (TypeError, ValueError) as exc:
        raise CredentialError("TIME_MALFORMED", "issued_at/expires_at must be ISO8601") from exc
    if issued.tzinfo is None or expires.tzinfo is None:
        raise CredentialError("TIME_MALFORMED", "issued_at/expires_at must carry a timezone")
    if moment < issued:
        raise CredentialError("NOT_YET_VALID", "credential issued_at is in the future")
    if moment > expires:
        raise CredentialError("CREDENTIAL_EXPIRED", "credential has expired")

    reviewer = str(credential.get("reviewer_id") or "").strip()
    producer = str(credential.get("producer_id") or "").strip()
    if not reviewer or not producer:
        raise CredentialError("IDENTITY_MISSING", "reviewer_id and producer_id are required")
    if reviewer == producer:
        raise CredentialError("SEPARATION_VIOLATION",
                              "reviewer_id must differ from producer_id (no self-review)")

    if credential.get("conclusion") not in _CONCLUSIONS:
        raise CredentialError("CONCLUSION_INVALID", "conclusion must be ACCEPTED or REJECTED")

    for field in ("plan_id", "step_id", "attempt_id", "run_id", "artifact_sha256"):
        if not str(credential.get(field) or "").strip():
            raise CredentialError("BINDING_MISSING", "credential %s is required" % field)

    if expected:
        for field, wanted in expected.items():
            actual = credential.get(field)
            if field in ("artifact_sha256", "plan_sha256"):
                actual = str(actual or "").lower()
                wanted = str(wanted or "").lower()
            if actual != wanted:
                raise CredentialError(
                    "BINDING_MISMATCH",
                    "credential %s mismatch: actual=%r expected=%r" % (field, actual, wanted))

    return {
        "verified": True,
        "reviewer_id": reviewer,
        "producer_id": producer,
        "conclusion": credential["conclusion"],
        "evidence_level": "HMAC_SHA256_VERIFIED",
        "key_source": signing_key_info()["source"],
        "note": ("signature proves Leader/verifier key issuance only; identity strength is "
                 "conditional on A2 OS isolation protecting the key from Worker read access"),
    }
