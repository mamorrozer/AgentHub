"""Single acceptance entry point (ADR-003 / SECURITY_CONTRACT 4.4).

Every ACCEPT of a plan/CLI_ARTIFACT result must pass through
``AcceptanceAuthority.authorize_acceptance()``.  The decision is fail-closed:
any unmet precondition returns BLOCKED with a stable reason code and the caller
must not mutate state.  The actual state write remains a CAS in PlanStore.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from review_credential import CredentialError, load_signing_key, verify_credential

_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_REQUIRED_STATE = "COMPLETED_REVIEW_REQUIRED"


@dataclass
class AcceptanceRequest:
    plan_id: str
    step_id: str
    attempt_id: str
    run_id: str
    artifact_sha256: str
    plan_sha256: str = ""
    credential: Optional[Dict[str, Any]] = None
    state: str = _REQUIRED_STATE
    # Audit-only caller string. It is never an identity proof and is rejected
    # if it disagrees with the signed reviewer_id.
    caller_id: Optional[str] = None
    remediation: Optional[Dict[str, Any]] = None
    requires_run_and_fresh_review: bool = False
    old_run_id: Optional[str] = None
    old_artifact_sha256: Optional[str] = None


@dataclass
class AcceptanceDecision:
    allowed: bool
    reason_code: str
    evidence: Dict[str, Any] = field(default_factory=dict)

    @property
    def blocked(self) -> bool:
        return not self.allowed


def _blocked(code: str, message: str) -> AcceptanceDecision:
    return AcceptanceDecision(allowed=False, reason_code=code,
                              evidence={"detail": message, "evidence_level": "BLOCKED"})


class AcceptanceAuthority:
    """Verifies all acceptance preconditions; performs no state mutation itself."""

    def __init__(self, signing_key=None):
        self._signing_key = signing_key

    @property
    def signing_key(self):
        if self._signing_key is None:
            self._signing_key = load_signing_key()
        return self._signing_key

    def _verify(self, credential, expected_conclusion, expected_bindings) -> dict:
        return verify_credential(
            credential, self.signing_key,
            expected={**expected_bindings, "conclusion": expected_conclusion},
        )

    @staticmethod
    def _check_remediation(request: AcceptanceRequest, credential: dict) -> dict:
        """A remediation must bind the original finding and both artifact hashes."""
        remediation = credential.get("remediation")
        if request.remediation is not None:
            if remediation != request.remediation:
                return {"ok": False, "code": "REMEDIATION_NOT_BOUND",
                        "detail": "remediation record differs from the signed credential"}
        if remediation is None:
            return {"ok": True, "remediation": None}
        if not isinstance(remediation, dict):
            return {"ok": False, "code": "REMEDIATION_MALFORMED",
                    "detail": "remediation must be an object"}
        finding_ids = remediation.get("binding_finding_ids")
        if (not isinstance(finding_ids, list) or not finding_ids
                or not all(isinstance(x, str) and x.strip() for x in finding_ids)):
            return {"ok": False, "code": "FINDING_BINDING_MISSING",
                    "detail": "remediation.binding_finding_ids must be a non-empty string list"}
        patch_sha = str(remediation.get("patch_sha256") or "")
        if not _HEX64.fullmatch(patch_sha):
            return {"ok": False, "code": "PATCH_HASH_MISSING",
                    "detail": "remediation.patch_sha256 must be a 64-hex sha256"}
        before = str(remediation.get("before_artifact_sha256") or "").lower()
        after = str(remediation.get("after_artifact_sha256") or "").lower()
        if not _HEX64.fullmatch(before) or not _HEX64.fullmatch(after):
            return {"ok": False, "code": "REMEDIATION_HASH_MISSING",
                    "detail": "before/after artifact sha256 are required"}
        if before == after:
            return {"ok": False, "code": "REMEDIATION_NO_CHANGE",
                    "detail": "remediation must change the artifact hash"}
        if after != str(request.artifact_sha256).lower():
            return {"ok": False, "code": "REMEDIATION_AFTER_MISMATCH",
                    "detail": "remediation after-hash is not the artifact being accepted"}
        if request.old_artifact_sha256 and before != str(request.old_artifact_sha256).lower():
            return {"ok": False, "code": "REMEDIATION_BEFORE_MISMATCH",
                    "detail": "remediation before-hash is not the rejected artifact"}
        return {"ok": True, "remediation": remediation,
                "finding_ids": finding_ids, "patch_sha256": patch_sha,
                "before_artifact_sha256": before, "after_artifact_sha256": after}

    @staticmethod
    def _check_fresh_verification(request: AcceptanceRequest, credential: dict) -> dict:
        """FRESH_RUN means a new run_id/hash/evidence, never a renamed old run."""
        verification = credential.get("verification")
        if not isinstance(verification, dict):
            return {"ok": False, "code": "VERIFICATION_MISSING",
                    "detail": "credential.verification is required"}
        if verification.get("kind") != "FRESH_RUN":
            return {"ok": False, "code": "VERIFICATION_KIND_INVALID",
                    "detail": "verification.kind must be FRESH_RUN (REVALIDATION is not accepted)"}
        new_run = str(verification.get("run_id") or "").strip()
        new_hash = str(verification.get("artifact_sha256") or "").lower()
        evidence_sha = str(verification.get("evidence_sha256") or "").lower()
        if not new_run or not _HEX64.fullmatch(new_hash) or not _HEX64.fullmatch(evidence_sha):
            return {"ok": False, "code": "VERIFICATION_EVIDENCE_MALFORMED",
                    "detail": "new run_id, artifact_sha256 and evidence_sha256 are required"}
        if new_run == request.run_id or (request.old_run_id and new_run == request.old_run_id):
            return {"ok": False, "code": "STALE_RUN_REUSED",
                    "detail": "verification run_id reuses the producer/old run; not an independent run"}
        if new_hash == str(request.artifact_sha256).lower():
            return {"ok": False, "code": "STALE_ARTIFACT_REUSED",
                    "detail": "verification artifact hash equals the reviewed artifact; not fresh evidence"}
        return {"ok": True, "verification": verification,
                "fresh_run_id": new_run, "fresh_artifact_sha256": new_hash,
                "evidence_sha256": evidence_sha}

    def authorize_acceptance(self, request: AcceptanceRequest) -> AcceptanceDecision:
        """The one and only ACCEPT gate. Fail closed on every error."""
        # No protected execution identity or authoritative review/verification
        # store is currently available. A valid HMAC over caller-supplied data
        # cannot establish either. Never promote fixture evidence to acceptance.
        return _blocked("AUTHORITY_EVIDENCE_UNAVAILABLE",
                        "trusted execution identity and authoritative review evidence are unavailable")
        if request.state != _REQUIRED_STATE:
            return _blocked("STATE_PRECONDITION_FAILED",
                            "only %s may be accepted, got %s" % (_REQUIRED_STATE, request.state))
        if not isinstance(request.credential, dict):
            return _blocked("CREDENTIAL_MISSING",
                            "a signed review credential is required for acceptance")
        try:
            verified = self._verify(
                request.credential, "ACCEPTED",
                {
                    "plan_id": request.plan_id,
                    "step_id": request.step_id,
                    "attempt_id": request.attempt_id,
                    "run_id": request.run_id,
                    "artifact_sha256": request.artifact_sha256,
                    **({"plan_sha256": request.plan_sha256} if request.plan_sha256 else {}),
                },
            )
        except CredentialError as exc:
            return _blocked(exc.code, exc.message)

        if request.caller_id and request.caller_id != verified["reviewer_id"]:
            return _blocked("CALLER_NOT_REVIEWER",
                            "caller %r is not the signed reviewer %r"
                            % (request.caller_id, verified["reviewer_id"]))

        remediation = self._check_remediation(request, request.credential)
        if not remediation["ok"]:
            return _blocked(remediation["code"], remediation["detail"])

        needs_fresh = (request.requires_run_and_fresh_review
                       or remediation.get("remediation") is not None)
        verification = {"ok": True, "verification": None}
        if needs_fresh:
            verification = self._check_fresh_verification(request, request.credential)
            if not verification["ok"]:
                return _blocked(verification["code"], verification["detail"])

        evidence = {
            "reviewer_id": verified["reviewer_id"],
            "producer_id": verified["producer_id"],
            "reviewer_authentication": verified["evidence_level"],
            "identity_evidence_level": "MOCK_PASS",
            "key_source": verified["key_source"],
            "credential_nonce": request.credential.get("nonce"),
            "credential_schema": request.credential.get("schema"),
            "artifact_sha256": request.artifact_sha256,
            "freshness_required": bool(needs_fresh),
            "os_isolation_dependency": (
                "CONDITIONAL_ON_A2: HMAC key protection assumes A2 OS isolation; "
                "if NOT_VERIFIED, identity strength is conditional and this is MOCK_PASS only"
            ),
        }
        if remediation.get("remediation") is not None:
            evidence["remediation"] = {k: v for k, v in remediation.items() if k != "ok"}
        if verification.get("verification") is not None:
            evidence["verification"] = {k: v for k, v in verification.items() if k != "ok"}
        return AcceptanceDecision(allowed=True, reason_code="ACCEPTANCE_AUTHORIZED",
                                  evidence=evidence)

    def authorize_rejection(self, request: AcceptanceRequest) -> AcceptanceDecision:
        """Production rejection remains blocked until an independent service is deployed."""
        # Shared local HMAC keys and caller-supplied identities cannot establish
        # an independent authenticated reviewer, including for a rejection.
        return _blocked("AUTHORITY_EVIDENCE_UNAVAILABLE",
                        "trusted reviewer identity and authoritative review evidence are unavailable")
