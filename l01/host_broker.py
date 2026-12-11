"""Production Host Broker READY proof verification.

Production execution in ``l01/bridge.py`` and ``agenthub_workers/broker_port.py``
stays closed unless an injected Host Broker supplies a complete,
cryptographically verifiable ``agenthub.production-host-doctor/1`` READY proof.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from typing import Any

PRODUCTION_DOCTOR_SCHEMA = "agenthub.production-host-doctor/1"
PRODUCTION_READY_PROOF_SCHEMA = "agenthub.production.signed/1"
ALLOWED_KEY_PROVIDERS = frozenset({"windows-cng-p256", "tpm-p256", "hsm-p256"})

_SID_RE = re.compile(r"^(?:S-1-\d+(?:-\d+)+|UID:\d+)$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def canonical_doctor_digest(doctor_doc: dict[str, Any]) -> str:
    """Compute SHA-256 over canonical JSON of ``doctor_doc`` excluding ``ready_attestation``."""
    body = {k: v for k, v in dict(doctor_doc or {}).items() if k != "ready_attestation"}
    encoded = json.dumps(
        body,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _fail(code: str, detail: str, blockers: list[str] | None = None) -> dict[str, Any]:
    return {
        "ready": False,
        "code": code,
        "detail": detail,
        "blockers": list(blockers or [code]),
        "proof": None,
    }


def _valid_sid(value: Any) -> bool:
    return isinstance(value, str) and bool(_SID_RE.fullmatch(value.strip()))


def verify_production_broker_ready(
    broker: Any,
    *,
    trust_catalogue: Any = None,
    deployment: Any = None,
    expected_nonce: str | None = None,
    security_policy: Any = None,
    expected_scope: Any = None,
    now: int | None = None,
) -> dict[str, Any]:
    """Verify Host READY using caller-pinned public trust and deployment identity.

    A broker callback is not a trust root. The caller supplies the pinned
    ``TrustCatalogue`` and ``Deployment``; this verifier only accepts a fresh
    signed envelope bound to both plus the per-check nonce.
    """
    if broker is None or getattr(broker, "is_host_broker", False) is not True:
        return _fail(
            "PRODUCTION_HOST_BROKER_ABSENT",
            "production execution requires a Host Broker with is_host_broker=True",
        )
    if getattr(broker, "test_only", True) is not False:
        return _fail(
            "TEST_ONLY_BROKER_REFUSED",
            "test-only Host Broker cannot authorize production execution",
        )
    if getattr(broker, "supports_real_mode", False) is not True:
        return _fail(
            "PRODUCTION_REAL_MODE_UNSUPPORTED",
            "Host Broker does not assert supports_real_mode=True",
        )

    if trust_catalogue is None or deployment is None:
        return _fail(
            "EXTERNAL_HOST_TRUST_REQUIRED",
            "caller-pinned Host TrustCatalogue and Deployment are required",
        )
    if not isinstance(expected_nonce, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", expected_nonce):
        return _fail(
            "READY_NONCE_REQUIRED",
            "a fresh caller-generated READY challenge nonce is required",
        )
    try:
        from agenthub_host.broker import Deployment
        from agenthub_host.keys import TrustCatalogue, VerificationError, verify_envelope
        from agenthub_host.protocol import digest
        from agenthub_host.security_policy import DeploymentSecurityPolicy, VerificationScope
    except Exception as exc:
        return _fail("READY_PROOF_VERIFICATION_FAILED",
                     f"pinned Host verification primitives unavailable: {type(exc).__name__}")
    if not isinstance(trust_catalogue, TrustCatalogue) or not isinstance(deployment, Deployment):
        return _fail("EXTERNAL_HOST_TRUST_REQUIRED",
                     "trust catalogue and deployment must be caller-pinned AgentHub Host objects")
    if not isinstance(security_policy, DeploymentSecurityPolicy):
        return _fail("EXTERNAL_SECURITY_POLICY_REQUIRED",
                     "caller-pinned DeploymentSecurityPolicy is required")
    if not isinstance(expected_scope, VerificationScope):
        return _fail("EXPECTED_VERIFICATION_SCOPE_REQUIRED",
                     "caller-pinned VerificationScope is required")
    if not security_policy.matches_deployment(deployment):
        return _fail("SECURITY_POLICY_DEPLOYMENT_MISMATCH",
                     "pinned Security Policy does not bind the caller-pinned Deployment")
    scope_matches, scope_blockers = expected_scope.matches_policy(security_policy)
    if not scope_matches:
        return _fail("SECURITY_POLICY_SCOPE_MISMATCH",
                     "expected VerificationScope is outside the pinned policy", scope_blockers)

    doctor_fn = getattr(broker, "doctor", None)
    if not callable(doctor_fn):
        return _fail(
            "PRODUCTION_HOST_DOCTOR_FAILED",
            "Host Broker does not expose callable doctor()",
        )
    try:
        # No no-argument fallback: a cached/self-generated document is not a
        # response to this caller's freshness challenge.
        doc = doctor_fn(challenge_nonce=expected_nonce)
    except Exception as exc:  # noqa: BLE001
        return _fail(
            "PRODUCTION_HOST_DOCTOR_FAILED",
            f"Host Broker doctor() raised {type(exc).__name__}: {str(exc)[:200]}",
        )
    if not isinstance(doc, dict):
        return _fail(
            "PRODUCTION_HOST_DOCTOR_FAILED",
            "Host Broker doctor() returned non-object",
        )

    if doc.get("schema") != PRODUCTION_DOCTOR_SCHEMA:
        return _fail(
            "PRODUCTION_HOST_SCHEMA_INVALID",
            f"expected doctor schema {PRODUCTION_DOCTOR_SCHEMA!r}",
        )
    if doc.get("test_only") is not False or doc.get("protocol_test_only") is True:
        return _fail(
            "TEST_ONLY_BROKER_REFUSED",
            "doctor report is test_only or protocol_test_only",
        )
    if doc.get("supports_real_mode") is not True:
        return _fail(
            "PRODUCTION_REAL_MODE_UNSUPPORTED",
            "doctor report does not confirm supports_real_mode=True",
        )
    if doc.get("status") != "READY":
        reported_blockers = doc.get("blockers") if isinstance(doc.get("blockers"), list) else []
        detail = str(doc.get("detail") or doc.get("reason_code") or f"status={doc.get('status')!r}")
        return _fail(
            "PRODUCTION_HOST_NOT_READY",
            f"Host Broker is not READY: {detail}",
            blockers=[str(b) for b in reported_blockers] or ["PRODUCTION_HOST_NOT_READY"],
        )
    if doc.get("execution_mode") != "PRODUCTION_ISOLATED":
        return _fail(
            "PRODUCTION_ISOLATION_NOT_VERIFIED",
            f"expected execution_mode='PRODUCTION_ISOLATED', got {doc.get('execution_mode')!r}",
        )
    if doc.get("host_fact_verification") != "VERIFIED":
        return _fail(
            "HOST_FACT_VERIFICATION_REQUIRED",
            "doctor report lacks host_fact_verification='VERIFIED'",
        )
    if doc.get("isolation_claim") != "VERIFIED_OS_ISOLATION":
        return _fail(
            "PRODUCTION_ISOLATION_NOT_VERIFIED",
            f"expected isolation_claim='VERIFIED_OS_ISOLATION', got {doc.get('isolation_claim')!r}",
        )
    blockers = doc.get("blockers")
    if not isinstance(blockers, list) or len(blockers) > 0:
        return _fail(
            "PRODUCTION_HOST_BLOCKED",
            "doctor report contains unresolved blockers",
            blockers=[str(b) for b in blockers] if isinstance(blockers, list) else ["PRODUCTION_HOST_BLOCKED"],
        )
    key_provider_kind = doc.get("key_provider_kind")
    if key_provider_kind not in ALLOWED_KEY_PROVIDERS:
        return _fail(
            "PRODUCTION_KEY_PROVIDER_UNTRUSTED",
            f"untrusted key_provider_kind: {key_provider_kind!r}",
        )

    observations = doc.get("observations")
    if not isinstance(observations, dict):
        return _fail(
            "PRODUCTION_ISOLATION_NOT_VERIFIED",
            "doctor report missing observations object",
        )
    host_obs = observations.get("host") if isinstance(observations.get("host"), dict) else {}
    iso_obs = observations.get("isolation") if isinstance(observations.get("isolation"), dict) else {}
    svc_obs = observations.get("service") if isinstance(observations.get("service"), dict) else {}
    key_obs = observations.get("host_key") if isinstance(observations.get("host_key"), dict) else {}
    journal_obs = observations.get("journal") if isinstance(observations.get("journal"), dict) else {}
    qualification = (observations.get("qualification")
                     if isinstance(observations.get("qualification"), dict) else {})

    host_sid = host_obs.get("sid")
    executor_sid = iso_obs.get("executor_sid")
    if not _valid_sid(host_sid) or not _valid_sid(executor_sid) or str(host_sid).strip() == str(executor_sid).strip():
        return _fail(
            "PRODUCTION_ISOLATION_NOT_VERIFIED",
            "distinct valid host.sid and isolation.executor_sid are required",
        )
    if svc_obs.get("matches_current_process") is not True:
        return _fail(
            "PRODUCTION_ISOLATION_NOT_VERIFIED",
            "service.matches_current_process must be True",
        )
    if iso_obs.get("file_canary_verified") is not True or iso_obs.get("network_canary_verified") is not True:
        return _fail(
            "PRODUCTION_ISOLATION_NOT_VERIFIED",
            "file_canary_verified and network_canary_verified must both be True",
        )
    fingerprint = key_obs.get("fingerprint")
    if key_obs.get("non_exportable") is not True or not isinstance(fingerprint, str) or not _HEX64_RE.fullmatch(fingerprint):
        return _fail(
            "PRODUCTION_KEY_PROVIDER_UNTRUSTED",
            "host_key must report non_exportable=True and a 64-hex fingerprint",
        )
    if (fingerprint not in security_policy.pinned_host_key_fingerprints
            or not trust_catalogue.pins_fingerprint(fingerprint, purpose="host", now=now)):
        return _fail("HOST_KEY_FINGERPRINT_NOT_PINNED",
                     "Host key must be current in both the caller catalogue and Security Policy")
    if journal_obs.get("valid") is not True:
        return _fail(
            "PRODUCTION_ISOLATION_NOT_VERIFIED",
            "durable host journal integrity is not verified",
        )
    if journal_obs.get("external_anchor") is not True:
        return _fail("EXTERNAL_REPLAY_ANCHOR_REQUIRED",
                     "journal is not synchronized with an external rollback anchor")
    qualification_id = qualification.get("qualification_id")
    if (qualification.get("production_eligible") is not True
            or qualification.get("evidence_tier") != "REAL_OS_VERIFIED"
            or type(qualification_id) is not str or not qualification_id
            or qualification.get("security_policy_sha256") != security_policy.security_policy_sha256):
        return _fail("REAL_OS_QUALIFICATION_REQUIRED",
                     "Host readiness requires a REAL_OS_VERIFIED qualification bound to policy")

    expected_service_instance = getattr(broker, "service_instance", None)
    expected_scope_sha256 = digest(expected_scope.to_dict())
    if (doc.get("host_instance") != deployment.host_instance
            or doc.get("service_instance") != expected_service_instance
            or doc.get("policy_sha256") != deployment.policy_sha256
            or doc.get("security_policy_sha256") != security_policy.security_policy_sha256
            or doc.get("qualification_id") != qualification_id
            or doc.get("scope_sha256") != expected_scope_sha256):
        return _fail(
            "READY_PROOF_BINDING_FAILED",
            "doctor host/service/policy identity does not match pinned Deployment",
        )

    attestation = doc.get("ready_attestation")
    if not isinstance(attestation, dict):
        return _fail(
            "READY_PROOF_VERIFICATION_FAILED",
            "doctor report missing ready_attestation",
        )
    if attestation.get("schema") != PRODUCTION_READY_PROOF_SCHEMA:
        return _fail(
            "READY_PROOF_VERIFICATION_FAILED",
            f"unexpected ready_attestation schema: {attestation.get('schema')!r}",
        )
    if str(attestation.get("fingerprint") or "").lower() != fingerprint.lower():
        return _fail(
            "READY_PROOF_VERIFICATION_FAILED",
            "signed READY envelope key fingerprint does not match the reported Host key",
        )
    expected_digest = canonical_doctor_digest(doc)
    current_time = int(time.time()) if now is None else now
    try:
        issued, expires = attestation.get("issued_at"), attestation.get("expires_at")
        if type(issued) is not int or type(expires) is not int:
            raise ValueError("issued_at/expires_at must be integer timestamps")
        if not issued <= current_time < expires or expires - issued > 300:
            raise ValueError("READY attestation lifetime must be current and no longer than 300 seconds")
        payload = verify_envelope(
            attestation,
            trust_catalogue,
            expected_purpose="host",
            expected_operation="host-ready-attestation",
            now=current_time,
            max_lifetime=300,
        )
    except (VerificationError, ValueError, TypeError, KeyError) as exc:
        return _fail(
            "READY_PROOF_VERIFICATION_FAILED",
            f"caller-pinned READY envelope verification failed: {type(exc).__name__}: {str(exc)[:160]}",
        )
    expected_payload = {
        "host_instance": deployment.host_instance,
        "service_instance": expected_service_instance,
        "host_sid": deployment.host_sid,
        "executor_sid": deployment.executor_sid,
        "policy_sha256": deployment.policy_sha256,
        "security_policy_sha256": security_policy.security_policy_sha256,
        "qualification_id": qualification_id,
        "scope_sha256": expected_scope_sha256,
        "doctor_digest": expected_digest,
        "nonce": expected_nonce,
    }
    if payload != expected_payload:
        return _fail(
            "READY_PROOF_BINDING_FAILED",
            "signed READY payload does not bind pinned host, service, SIDs, policy, doctor digest and nonce",
        )

    return {
        "ready": True,
        "code": "OK",
        "detail": "production Host Broker READY proof verified",
        "blockers": [],
        "proof": {
            "broker": type(broker).__name__,
            "schema": PRODUCTION_DOCTOR_SCHEMA,
            "execution_mode": doc.get("execution_mode"),
            "isolation_claim": doc.get("isolation_claim"),
            "evidence_tier": qualification.get("evidence_tier"),
            "qualification_id": qualification_id,
            "security_policy_sha256": security_policy.security_policy_sha256,
            "key_provider_kind": key_provider_kind,
            "host_key_fingerprint": fingerprint.lower(),
            "doctor_digest": expected_digest,
            "ready_nonce": expected_nonce,
            "host_sid": str(host_sid),
            "executor_sid": str(executor_sid),
        },
    }


__all__ = [
    "ALLOWED_KEY_PROVIDERS",
    "PRODUCTION_DOCTOR_SCHEMA",
    "PRODUCTION_READY_PROOF_SCHEMA",
    "canonical_doctor_digest",
    "verify_production_broker_ready",
]
