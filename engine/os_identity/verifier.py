"""A6.1 Trust Evidence Kernel: independent attestation verification.

The verifier never accepts pins, time, purpose, challenge state or submission
bindings from the caller. All trust inputs come from SealedConfig, TrustedClock,
ChallengeStore and VerificationContext.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .errors import A6Error
from .pins import parse_utc
from .protocol import (Ed25519Box, canonical_json_bytes, parse_json_strict,
                       sha256_hex)

MAX_TTL_SECONDS = 120
SKEW_SECONDS = 120

CHECKS: tuple[tuple[str, str], ...] = (
    ("c01", "attestor_signature_valid"),
    ("c02", "attestation_fresh"),
    ("c03", "challenge_matches_request"),
    ("c04", "submission_binding_matches"),
    ("c05", "service_account_matches_pin"),
    ("c06", "service_sid_present"),
    ("c07", "service_started_by_os_manager"),
    ("c08", "service_image_matches_pin"),
    ("c09", "service_config_matches_pin"),
    ("c10", "service_not_admin"),
    ("c11", "service_no_dangerous_privileges"),
    ("c12", "executor_account_matches_pin"),
    ("c13", "executor_low_integrity"),
    ("c14", "executor_has_no_service_sid"),
    ("c15", "executor_not_in_service_groups"),
    ("c16", "authority_account_matches_pin"),
    ("c17", "authority_owns_plan_db"),
    ("c18", "executor_cannot_write_plan_db"),
    ("c19", "reviewer_cannot_write_plan_db"),
    ("c20", "executor_cannot_read_key"),
    ("c21", "ipc_client_matches_allowed_submitter"),
    ("c22", "ipc_server_matches_service"),
    ("c23", "distinct_os_principals"),
)

PURPOSE_BY_OPERATION = {
    "REVIEW_SUBMIT": "REVIEW_SUBMIT",
    "SERVICE_START": "SERVICE_START",
    "AUTHORITY_CHECK": "AUTHORITY_CHECK",
}

BINDING_FIELDS = (
    "credential_sha256", "review_evidence_sha256", "plan_id", "step_id",
    "attempt_id", "run_id", "plan_sha256", "prompt_sha256", "artifact_sha256",
    "finding_set_sha256", "service_key_id", "service_instance_id",
    "launch_fact_sha256", "outcome_fact_sha256",
)


# ------------------------------------------------------------------ clock
class TrustedClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class TestClock(TrustedClock):
    """Only for TEST_ONLY verifier instances."""

    def __init__(self, instant: str | datetime):
        self._now = parse_utc(instant) if isinstance(instant, str) else instant
        if self._now.tzinfo is None:
            self._now = self._now.replace(tzinfo=timezone.utc)

    def set(self, instant: str) -> None:
        self._now = parse_utc(instant).replace(tzinfo=timezone.utc)

    def advance(self, seconds: int) -> None:
        self._now += timedelta(seconds=seconds)

    def now(self) -> datetime:
        return self._now


# --------------------------------------------------------------- challenge
@dataclass
class ChallengeRecord:
    challenge: str
    purpose: str
    binding: str
    state: str = "ISSUED"
    consumer: str | None = None


class ChallengeStore:
    def issue(self, *, purpose: str, binding: str) -> ChallengeRecord:
        raise NotImplementedError

    def lookup(self, challenge: str) -> ChallengeRecord | None:
        raise NotImplementedError

    def consume(self, challenge: str) -> ChallengeRecord:
        raise NotImplementedError

    def is_consumed(self, challenge: str) -> bool:
        raise NotImplementedError


class InMemoryChallengeStore(ChallengeStore):
    """A6.1 synthetic store. A6.2 replaces it with a persisted Reviewer DB."""

    def __init__(self):
        import threading
        self._lock = threading.Lock()
        self._records: dict[str, ChallengeRecord] = {}

    def issue(self, *, purpose: str, binding: str) -> ChallengeRecord:
        import secrets
        value = __import__("base64").urlsafe_b64encode(
            secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
        rec = ChallengeRecord(value, purpose, binding)
        with self._lock:
            self._records[value] = rec
        return rec

    def lookup(self, challenge: str) -> ChallengeRecord | None:
        with self._lock:
            return self._records.get(challenge)

    def consume(self, challenge: str) -> ChallengeRecord:
        with self._lock:
            rec = self._records.get(challenge)
            if rec is None:
                raise A6Error("ATTESTATION_CHALLENGE_UNKNOWN", "challenge not issued")
            if rec.state == "CONSUMED":
                raise A6Error("ATTESTATION_CHALLENGE_REPLAYED", "challenge already consumed")
            rec.state = "CONSUMED"
            return rec

    def is_consumed(self, challenge: str) -> bool:
        with self._lock:
            rec = self._records.get(challenge)
            return bool(rec and rec.state == "CONSUMED")


# ----------------------------------------------------------------- context
@dataclass(frozen=True)
class VerificationContext:
    operation: str
    authoritative: dict[str, Any]
    allowed_submitter_sids: tuple[str, ...]
    expected_audience: str
    expected_issuer: str
    test_only: bool = False
    consumer_id: str = "a6-console"

    def value(self, name: str) -> Any:
        if name not in self.authoritative:
            raise A6Error("ATTESTATION_SUBMISSION_BINDING_INCOMPLETE",
                          f"authoritative field {name} missing")
        return self.authoritative[name]

    def submission_binding(self) -> str:
        payload = {name: self.value(name) for name in BINDING_FIELDS}
        return sha256_hex(canonical_json_bytes(payload))


# ----------------------------------------------------------------- result
def require_production_purpose(purpose: str) -> None:
    if purpose == "TEST_ONLY":
        raise A6Error("TEST_ONLY_ARTIFACT_REJECTED",
                      "TEST_ONLY artifact cannot satisfy a production dependency",
                      "purpose_test_only")


def require_os_verified(result: "VerificationResult | None") -> None:
    """Consumption-side guard: no attestation result means not verified.

    A TEST_ONLY result can never satisfy a production dependency, even though
    its synthetic checks may all be true.
    """
    if result is None or getattr(result, "level", None) != "OS_VERIFIED" \
            or getattr(result, "test_only", False):
        raise A6Error("NOT_OS_VERIFIED",
                      "no valid Attestor-signed attestation is available",
                      "no_attestation")


@dataclass
class VerificationResult:
    level: str
    checks: dict[str, bool]
    reason_codes: list[str] = field(default_factory=list)
    branches: list[str] = field(default_factory=list)
    submission_binding_sha256: str = ""
    attestation_sha256: str = ""
    test_only: bool = False

    def as_dict(self) -> dict:
        return {
            "level": self.level,
            "checks": dict(self.checks),
            "reason_codes": list(self.reason_codes),
            "branches": list(self.branches),
            "submission_binding_sha256": self.submission_binding_sha256,
            "attestation_sha256": self.attestation_sha256,
            "test_only": self.test_only,
        }


# ---------------------------------------------------------------- verifier
class AttestationVerifier:
    def __init__(self, config, clock: TrustedClock, challenge_store: ChallengeStore,
                 *, test_only: bool = False):
        if isinstance(clock, TestClock) and not test_only:
            raise A6Error("PRODUCTION_CLOCK_INVALID",
                          "TestClock is only valid for TEST_ONLY verifier")
        self.config = config
        self.clock = clock
        self.challenge_store = challenge_store
        self.test_only = bool(test_only)

    def verify(self, attestation_bytes: bytes, context: VerificationContext) -> VerificationResult:
        if not isinstance(context, VerificationContext):
            raise A6Error("SEALED_CONFIG_REQUIRED", "context must be VerificationContext")
        if context.test_only and not self.test_only:
            raise A6Error("TEST_ONLY_CONTEXT_REJECTED",
                          "production verifier rejects TEST_ONLY context")
        if not context.test_only and self.test_only:
            raise A6Error("TEST_ONLY_CONTEXT_REJECTED",
                          "TEST_ONLY verifier cannot verify production context")
        checks = {cid: False for cid, _ in CHECKS}
        branches: list[str] = []

        obj = parse_json_strict(attestation_bytes)
        if not isinstance(obj, dict):
            raise A6Error("ATTESTATION_SCHEMA", "attestation must be an object")
        if obj.get("schema") != "ah-os-attestation/1":
            raise A6Error("ATTESTATION_SCHEMA", "unsupported attestation schema")

        expected_purpose = PURPOSE_BY_OPERATION.get(context.operation)
        if expected_purpose is None or obj.get("purpose") != expected_purpose:
            raise A6Error("ATTESTATION_PURPOSE_INVALID",
                          f"purpose {obj.get('purpose')!r} != {expected_purpose!r}")

        issued = parse_utc(obj.get("issued_at", ""))
        expires = parse_utc(obj.get("expires_at", ""))
        ttl = int((expires - issued).total_seconds())
        if ttl <= 0 or ttl > MAX_TTL_SECONDS:
            raise A6Error("ATTESTATION_TTL_EXCEEDED", f"ttl={ttl}")
        now = self.clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        if now < issued - timedelta(seconds=SKEW_SECONDS):
            raise A6Error("ATTESTATION_FUTURE", "issued_at too far in the future")
        if now > expires + timedelta(seconds=SKEW_SECONDS):
            raise A6Error("ATTESTATION_EXPIRED", "attestation expired")
        checks["c02"] = True

        if obj.get("audience") != context.expected_audience:
            raise A6Error("ATTESTATION_AUDIENCE_MISMATCH", "audience mismatch")
        if obj.get("issuer") != context.expected_issuer:
            raise A6Error("ATTESTATION_ISSUER_MISMATCH", "issuer mismatch")

        challenge = obj.get("challenge")
        if not challenge:
            raise A6Error("ATTESTATION_CHALLENGE_MISSING", "challenge is required")
        record = self.challenge_store.lookup(challenge)
        if record is None:
            raise A6Error("ATTESTATION_CHALLENGE_UNKNOWN", "challenge was not issued")
        if record.purpose != expected_purpose or record.binding != context.submission_binding():
            raise A6Error("ATTESTATION_CHALLENGE_BINDING_MISMATCH",
                          "challenge bound to a different purpose/binding")

        attestor = obj.get("attestor") or {}
        kid = attestor.get("key_id")
        pin = self.config.pins.attestor(kid)
        pub = Ed25519Box.load_public(pin["public_key_b64url"])
        body = Ed25519Box.verify(obj, "ATTESTATION", pub, "attestor_signature")
        checks["c01"] = True
        branches.append("ed25519_attestor_ok")

        # Consume only after signature verification; any later semantic failure
        # still burns the challenge, preventing oracle retry.
        self.challenge_store.consume(challenge)
        checks["c03"] = True

        binding = context.submission_binding()
        if body.get("submission_binding_sha256") != binding:
            raise A6Error("ATTESTATION_SUBMISSION_BINDING_MISMATCH",
                          "binding recomputed from authority context differs", "binding")
        checks["c04"] = True

        service = body.get("service") or {}
        executor = body.get("executor") or {}
        authority = body.get("authority") or {}
        key_protection = body.get("key_protection") or {}
        ipc = body.get("ipc") or {}
        distinct = body.get("distinctness") or {}
        exec_groups = executor.get("groups") or []
        svc_groups = set(service.get("groups") or [])

        if service.get("sid") == executor.get("sid"):
            raise A6Error("SERVICE_PRINCIPAL_NOT_ISOLATED",
                          "reviewer and executor share one OS principal", "c05")

        svc_pin = self.config.pins.reviewer_service(service.get("service_key_id"))
        auth_pin = self.config.pins.authority(authority.get("authority_key_id", ""))
        exec_pin = self.config.pins.executor

        def check(cid: str, ok: bool, code: str, msg: str, branch: str):
            checks[cid] = bool(ok)
            if not ok:
                raise A6Error(code, msg, branch)

        check("c05", service.get("account") == svc_pin["account"]
              and service.get("sid") == svc_pin["sid"],
              "SERVICE_ACCOUNT_MISMATCH", "service account/SID != pin", "c05")
        check("c06", bool(service.get("service_sid_in_token"))
              and service.get("service_sid") == service.get("sid")
              and service.get("sid") in (service.get("groups") or []),
              "SERVICE_SID_IN_EXECUTOR", "service SID missing from token", "c06")
        started_by = service.get("started_by")
        if started_by == "SCM":
            start_ok = (str(service.get("parent_image") or "").endswith("services.exe")
                        and service.get("session_id") == 0)
        elif started_by == "systemd":
            start_ok = service.get("parent_pid") == 1
        else:
            start_ok = False
        check("c07", start_ok,
              "SERVICE_NOT_STARTED_BY_OS_MANAGER", "service not started by SCM/systemd", "c07")
        check("c08", service.get("image_sha256") == svc_pin.get("image_sha256"),
              "ATTESTATION_CHECK_FAILED", "service image hash != pin", "c08")
        check("c09", service.get("service_config_sha256") == svc_pin.get("service_config_sha256"),
              "ATTESTATION_CHECK_FAILED", "service config hash != pin", "c09")
        check("c10", service.get("admin_group") is False,
              "SERVICE_ADMIN_GROUP", "service is in admin group", "c10")
        check("c11", not service.get("dangerous_privileges"),
              "SERVICE_DANGEROUS_PRIVILEGES", "dangerous privileges present", "c11")

        check("c12", executor.get("account") == exec_pin["account"]
              and executor.get("sid") == exec_pin["sid"],
              "EXECUTOR_ACCOUNT_MISMATCH", "executor account/SID != pin", "c12")
        check("c13", executor.get("integrity") == exec_pin.get("integrity")
              and executor.get("no_new_privs") is True,
              "EXECUTOR_INTEGRITY_INVALID", "executor integrity policy mismatch", "c13")
        check("c14", service.get("sid") not in exec_groups,
              "SERVICE_SID_IN_EXECUTOR", "service SID present in executor token", "c14")
        check("c15", not (svc_groups & set(exec_groups))
              and distinct.get("executor_in_service_groups") is False,
              "EXECUTOR_IN_SERVICE_GROUPS", "executor belongs to a service group", "c15")

        check("c16", authority.get("account") == auth_pin["account"]
              and authority.get("sid") == auth_pin["sid"],
              "AUTHORITY_ACCOUNT_MISMATCH", "authority account/SID != pin", "c16")
        stores = ("plan_db", "ledger_db", "artifact_store")
        check("c17", all(authority.get(s, {}).get("owner_sid") == authority.get("sid")
                         for s in stores),
              "AUTHORITY_WRITE_OVERLAP", "authority does not own all stores", "c17")
        check("c18", all(authority.get(s, {}).get("executor_write") is False for s in stores),
              "AUTHORITY_WRITE_OVERLAP", "executor can write an authority store", "c18")
        check("c19", all(authority.get(s, {}).get("reviewer_write") is False for s in stores),
              "AUTHORITY_WRITE_OVERLAP", "reviewer can write an authority store", "c19")

        check("c20", str(key_protection.get("executor_open", "")).startswith("DENIED:")
              and key_protection.get("reviewer_open") == "ALLOWED"
              and key_protection.get("symlink") is False
              and key_protection.get("parent_dir_executor_write") is False,
              "PRIVATE_KEY_ACL_UNVERIFIED", "key protection policy mismatch", "c20")

        peer_sources = {"GetNamedPipeClientProcessId+ImpersonateNamedPipeClient",
                        "SO_PEERCRED"}
        check("c21", ipc.get("client_sid") in context.allowed_submitter_sids
              and ipc.get("peer_cred_source") in peer_sources,
              "IPC_PEER_IDENTITY_UNVERIFIED", "IPC client identity not kernel-sourced", "c21")
        check("c22", ipc.get("server_pid") == service.get("pid")
              and ipc.get("server_sid") == service.get("sid"),
              "IPC_SERVER_IDENTITY_UNVERIFIED", "IPC server identity mismatch", "c22")

        recomputed = {
            "service_vs_executor_same_user": service.get("sid") == executor.get("sid"),
            "service_sid_in_executor_token": service.get("sid") in exec_groups,
            "executor_in_service_groups": bool(svc_groups & set(exec_groups)),
            "authority_vs_executor_same_user": authority.get("sid") == executor.get("sid"),
            "reviewer_can_write_plan_db": authority.get("plan_db", {}).get("reviewer_write") is True,
            "executor_can_write_plan_db": authority.get("plan_db", {}).get("executor_write") is True,
            "executor_can_write_reviewer_db": bool(authority.get("reviewer_db_write")),
            "executor_can_read_reviewer_key": not str(
                key_protection.get("executor_open", "")).startswith("DENIED:"),
        }
        distinct_ok = all(recomputed.get(k) is v for k, v in distinct.items()) \
            and not any(v for k, v in recomputed.items())
        check("c23", distinct_ok, "DISTINCTNESS_RECOMPUTE_FAILED",
              "distinctness flags inconsistent with raw fields", "c23")

        reported = body.get("verdict") or {}
        if reported.get("level") == "OS_VERIFIED" and any(not v for v in checks.values()):
            raise A6Error("ATTESTATION_VERDICT_MISMATCH",
                          "verdict claims OS_VERIFIED but checks disagree")
        claimed_checks = body.get("checks") or {}
        if any(claimed_checks.get(k) is False for k in claimed_checks):
            raise A6Error("ATTESTATION_VERDICT_MISMATCH",
                          "diagnostic checks contain false values")
        return VerificationResult("OS_VERIFIED", checks, [], branches, binding,
                                  sha256_hex(attestation_bytes),
                                  bool(self.test_only))
