"""Execution modes, measured isolation evidence and the fail-closed policy.

A Job Object or cgroup is process-lifecycle control.  It is NOT a filesystem or
network security sandbox.  The policy therefore distinguishes:

* ``PROCESS_LIFECYCLE_ONLY_NOT_A_SANDBOX``  (same user + Job/cgroup)
* ``PRINCIPAL_SEPARATION_ONLY_NOT_A_SANDBOX`` (different uid/SID, still no
  verified file/network boundary)
* ``SECURITY_SANDBOX_VERIFIED`` (requires independent file AND network boundary
  evidence, which this build cannot produce)

REAL mode is refused unless every measured condition holds.  In this build a
production key provider does not exist, so REAL is always refused; the refusal
code names the first missing condition.  Configuration booleans are not part of
``IsolationEvidence`` and are deliberately ignored.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import BrokerError, SCHEMA_INVALID, TEST_ONLY_ESCALATION

MODE_TEST_ONLY_SAME_USER = "TEST_ONLY_SAME_USER"
MODE_TEST_ONLY_LOW_PRIVILEGE = "TEST_ONLY_LOW_PRIVILEGE"
MODE_LOCAL_TRUSTED_OWNER = "LOCAL_TRUSTED_OWNER"
MODE_REAL_LOW_PRIVILEGE = "REAL_LOW_PRIVILEGE"

CLAIM_PROCESS_LIFECYCLE_ONLY = "PROCESS_LIFECYCLE_ONLY_NOT_A_SANDBOX"
CLAIM_PRINCIPAL_ONLY = "PRINCIPAL_SEPARATION_ONLY_NOT_A_SANDBOX"
CLAIM_SECURITY_SANDBOX = "SECURITY_SANDBOX_VERIFIED"
CLAIM_LOCAL_OWNER_LIFECYCLE = "LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX"
CLAIM_LOCAL_OWNER_RESTRICTED = "LOCAL_OWNER_RESTRICTED_TOKEN_NOT_A_SANDBOX"
CLAIM_LOCAL_OWNER_POSIX = "LOCAL_OWNER_PROCESS_GROUP_NOT_A_SANDBOX"

# Stable refusal codes.
REAL_MODE_REFUSED = "REAL_WORKER_MODE_REFUSED"
EVIDENCE_NOT_OS_MEASURED = "ISOLATION_EVIDENCE_NOT_OS_MEASURED"
NO_PRINCIPAL_SEPARATION = "NO_MEASURED_PRINCIPAL_SEPARATION"
PRINCIPAL_NOT_EXISTING = "EXECUTOR_PRINCIPAL_NOT_MEASURED"
JOB_OBJECT_IS_NOT_A_SANDBOX = "JOB_OBJECT_IS_NOT_A_SANDBOX"
NO_FILESYSTEM_BOUNDARY = "NO_VERIFIED_FILESYSTEM_BOUNDARY"
NO_NETWORK_BOUNDARY = "NO_VERIFIED_NETWORK_BOUNDARY"
TOKEN_NOT_RESTRICTED = "EXECUTOR_TOKEN_NOT_RESTRICTED"
PRODUCTION_PROVIDER_ABSENT = "PRODUCTION_KEY_PROVIDER_ABSENT"
TEST_ONLY_KEY_MODE = "TEST_ONLY_KEY_MODE_CANNOT_CLAIM_REAL"


@dataclass(frozen=True)
class IsolationEvidence:
    platform: str
    host_sid: str
    executor_sid: str
    principal_source: str          # MEASURED_CURRENT_TOKEN / MEASURED_ACCOUNT_LOOKUP / MEASURED_PROC_STATUS
    account_exists: bool
    job_lifecycle_supported: bool | None
    job_object_assigned: bool | None
    job_limit_flags: int | None
    job_active_limit: int | None
    cgroup_lifecycle_supported: bool | None
    cgroup_attached: bool | None
    cgroup_path: str | None
    token_restricted_sid_count: int | None
    integrity_level: str | None
    filesystem_boundary: str       # VERIFIED / NOT_VERIFIED
    filesystem_evidence_sha256: str | None
    network_boundary: str          # VERIFIED / NOT_VERIFIED
    network_evidence_sha256: str | None
    evidence_source: str           # OS_MEASURED / CONFIG / FIXTURE
    test_only: bool
    process_tree_supported: bool | None = None

    def validate(self) -> None:
        if self.principal_source not in (
                "MEASURED_CURRENT_TOKEN", "MEASURED_ACCOUNT_LOOKUP",
                "MEASURED_PROC_STATUS", "UNMEASURED"):
            raise BrokerError(SCHEMA_INVALID, "unknown principal source")
        if self.evidence_source not in ("OS_MEASURED", "CONFIG", "FIXTURE"):
            raise BrokerError(SCHEMA_INVALID, "unknown evidence source")
        for name in ("filesystem_boundary", "network_boundary"):
            if getattr(self, name) not in ("VERIFIED", "NOT_VERIFIED"):
                raise BrokerError(SCHEMA_INVALID, f"invalid {name}")


@dataclass(frozen=True)
class IsolationDecision:
    allowed: bool
    mode: str
    claim: str
    code: str
    detail: str

    def as_dict(self) -> dict:
        return {"allowed": self.allowed, "mode": self.mode, "claim": self.claim,
                "code": self.code, "detail": self.detail}


def _refuse(mode: str, code: str, detail: str) -> IsolationDecision:
    return IsolationDecision(False, mode, "", code, detail)


def _has_sha(value: str | None) -> bool:
    return isinstance(value, str) and len(value) == 64


class IsolationPolicy:
    """Fail-closed evaluation.  No boolean shortcut exists."""

    def evaluate(self, mode: str, evidence: IsolationEvidence) -> IsolationDecision:
        evidence.validate()
        if evidence.evidence_source != "OS_MEASURED":
            return _refuse(mode, EVIDENCE_NOT_OS_MEASURED,
                           f"evidence_source={evidence.evidence_source}")
        if evidence.principal_source == "UNMEASURED" or not evidence.host_sid \
                or not evidence.executor_sid:
            return _refuse(mode, PRINCIPAL_NOT_EXISTING,
                           "host/executor identity was not measured by the OS")

        if mode == MODE_TEST_ONLY_SAME_USER:
            if evidence.host_sid != evidence.executor_sid:
                return _refuse(mode, NO_PRINCIPAL_SEPARATION,
                               "same-user mode requires equal measured SIDs")
            if evidence.platform == "windows" and evidence.job_lifecycle_supported is not True:
                return _refuse(mode, JOB_OBJECT_IS_NOT_A_SANDBOX,
                               "Job Object lifecycle control is unavailable")
            if evidence.platform == "linux" and not (
                    evidence.cgroup_lifecycle_supported is True
                    or evidence.process_tree_supported is True):
                return _refuse(mode, JOB_OBJECT_IS_NOT_A_SANDBOX,
                               "Linux lifecycle control (cgroup/process tree) is unavailable")
            if evidence.test_only is not True:
                return _refuse(mode, TEST_ONLY_ESCALATION,
                               "same-user execution can only be TEST_ONLY")
            return IsolationDecision(True, MODE_TEST_ONLY_SAME_USER,
                                     CLAIM_PROCESS_LIFECYCLE_ONLY, "OK",
                                     "same user, measured lifecycle control only")

        if mode == MODE_TEST_ONLY_LOW_PRIVILEGE:
            if evidence.host_sid == evidence.executor_sid:
                return _refuse(mode, NO_PRINCIPAL_SEPARATION,
                               "executor SID equals host SID")
            if not evidence.account_exists:
                return _refuse(mode, PRINCIPAL_NOT_EXISTING,
                               "executor principal does not exist")
            if evidence.test_only is not True:
                return _refuse(mode, TEST_ONLY_ESCALATION,
                               "unverified boundary can only be TEST_ONLY")
            return IsolationDecision(True, MODE_TEST_ONLY_LOW_PRIVILEGE,
                                     CLAIM_PRINCIPAL_ONLY, "OK",
                                     "SID separation measured; boundary unverified")

        if mode == MODE_LOCAL_TRUSTED_OWNER:
            if evidence.host_sid != evidence.executor_sid:
                return _refuse(mode, NO_PRINCIPAL_SEPARATION,
                               "local trusted owner mode requires equal measured SIDs")
            if evidence.platform == "windows" and evidence.job_lifecycle_supported is not True:
                return _refuse(mode, JOB_OBJECT_IS_NOT_A_SANDBOX,
                               "Job Object lifecycle control is unavailable")
            if evidence.platform == "linux" and not (
                    evidence.cgroup_lifecycle_supported is True
                    or evidence.process_tree_supported is True):
                return _refuse(mode, JOB_OBJECT_IS_NOT_A_SANDBOX,
                               "Linux lifecycle control (cgroup/process tree) is unavailable")
            if evidence.test_only is not False:
                return _refuse(mode, TEST_ONLY_KEY_MODE,
                               "TEST_ONLY keys cannot authorize LOCAL_TRUSTED_OWNER")
            if evidence.platform == "windows":
                claim = (
                    CLAIM_LOCAL_OWNER_RESTRICTED
                    if (evidence.token_restricted_sid_count or 0) > 0
                    or evidence.integrity_level in ("LOW", "UNTRUSTED")
                    else CLAIM_LOCAL_OWNER_LIFECYCLE
                )
            else:
                claim = CLAIM_LOCAL_OWNER_POSIX
            return IsolationDecision(True, MODE_LOCAL_TRUSTED_OWNER,
                                     claim, "OK",
                                     "owner-acknowledged local process lifecycle control (not a sandbox)")

        if mode != MODE_REAL_LOW_PRIVILEGE:
            return _refuse(mode, SCHEMA_INVALID, f"unknown execution mode {mode!r}")

        # REAL: every condition is mandatory, in diagnosis order.
        if evidence.host_sid == evidence.executor_sid:
            return _refuse(mode, NO_PRINCIPAL_SEPARATION,
                           "executor SID equals Host SID")
        if not evidence.account_exists:
            return _refuse(mode, PRINCIPAL_NOT_EXISTING,
                           "executor account does not exist")
        if evidence.platform == "windows":
            if evidence.job_lifecycle_supported is not True:
                return _refuse(mode, JOB_OBJECT_IS_NOT_A_SANDBOX,
                               "Job Object lifecycle control is unavailable")
            if (evidence.token_restricted_sid_count or 0) <= 0 and \
                    evidence.integrity_level not in ("LOW", "UNTRUSTED"):
                return _refuse(mode, TOKEN_NOT_RESTRICTED,
                               "executor token is not restricted/low integrity")
        else:
            if evidence.cgroup_lifecycle_supported is not True:
                return _refuse(mode, JOB_OBJECT_IS_NOT_A_SANDBOX,
                               "cgroup lifecycle control is unavailable")
        if not (_has_sha(evidence.filesystem_evidence_sha256)
                and evidence.filesystem_boundary == "VERIFIED"):
            return _refuse(mode, NO_FILESYSTEM_BOUNDARY,
                           "Job/cgroup is not a filesystem sandbox; no measured boundary evidence")
        if not (_has_sha(evidence.network_evidence_sha256)
                and evidence.network_boundary == "VERIFIED"):
            return _refuse(mode, NO_NETWORK_BOUNDARY,
                           "no measured network boundary evidence")
        if evidence.test_only:
            return _refuse(mode, TEST_ONLY_KEY_MODE,
                           "TEST_ONLY keys cannot sign a REAL execution")
        return _refuse(mode, PRODUCTION_PROVIDER_ABSENT,
                       "no production key provider or approved OS trust deployment in this build")

    def require(self, mode: str, evidence: IsolationEvidence) -> IsolationDecision:
        decision = self.evaluate(mode, evidence)
        if not decision.allowed:
            raise BrokerError(decision.code, decision.detail,
                              {"mode": mode, "claim": decision.claim})
        return decision
