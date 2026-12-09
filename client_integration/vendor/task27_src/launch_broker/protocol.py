"""Versioned v1 wire objects: Grant, LaunchFact, OutcomeFact.

Wire version ``ah-launch-broker/1.0.0``.  Every signed body is a superset of the
frozen Host-authority field set, so the same bytes verify in the existing Grant
Store / Host Fact Store.  A separate base64url projection of the identical body
is what the frozen A6 ``launch_protocol.verify_host_launch_fact`` consumes.
"""
from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass

from .binding import Binding, env_pairs, validate_timeout
from .canonical import (canonical_json_bytes, iso_sec, parse_utc_sec, sha256_hex)
from .crypto import (PublicKey, SigningKey, require_declared_mode,
                     require_test_only_mode, sign_b64, sign_hex, verify_b64,
                     verify_hex, assert_key_id)
from .errors import (BrokerError, DUAL_PROJECTION_MISMATCH,
                     FACT_BINDING_MISMATCH, FACT_SCHEMA_INVALID,
                     FACT_TIME_INVALID, GRANT_BINDING_MISMATCH,
                     GRANT_EXPIRED, GRANT_NOT_YET_VALID, GRANT_SIGNATURE_INVALID,
                     LAUNCH_FACT_SIGNATURE_INVALID, MODE_INVALID,
                     OUTCOME_FACT_SIGNATURE_INVALID, PROTOCOL_VERSION_MISMATCH,
                     SCHEMA_INVALID, TEST_ONLY_ESCALATION, TIMEOUT_INVALID)

PROTOCOL_ID = "AH-TRUSTED-WORKER-LAUNCH"
PROTOCOL_VERSION = "ah-launch-broker/1.0.0"

GRANT_FIELDS = (
    "protocol_version", "grant_id", "plan_id", "step_id", "authority_key_id",
    "issuer", "audience", "run_id", "attempt_id", "argv", "env", "cwd",
    "argv_sha256", "env_sha256", "executor_identity", "executor_sid",
    "issued_at", "expires_at", "nonce", "mode", "executable_path",
    "executable_sha256", "timeout_seconds", "max_stdout_bytes",
    "max_stderr_bytes", "execution_mode", "test_only",
)

LAUNCH_FACT_FIELDS = (
    "protocol_version", "launch_id", "grant_id", "grant_sha256", "plan_id",
    "step_id", "run_id", "attempt_id", "argv_sha256", "env_sha256", "cwd",
    "executable_path", "executable_sha256", "executor_identity", "executor_sid",
    "executor_pid", "process_start_time_utc", "process_creation_filetime",
    "executor_token_sid", "executor_integrity_level", "executor_token_type",
    "executor_session_id", "executor_appcontainer", "executor_restricted_sid_count",
    "executor_image_path", "job_object_name", "job_active_process_limit",
    "job_limit_flags", "job_kill_on_close", "backend_id", "observation_source",
    "evidence_grade", "execution_mode", "isolation_claim", "started",
    "not_started_reason", "host_instance_id", "host_key_id", "issuer",
    "audience", "state_version", "issued_at", "not_after", "mode", "test_only",
)

OUTCOME_FACT_FIELDS = (
    "protocol_version", "launch_id", "grant_id", "grant_sha256",
    "launch_fact_sha256", "plan_id", "step_id", "run_id", "attempt_id",
    "executor_pid", "process_start_time_utc", "process_creation_filetime",
    "outcome", "exit_code", "timed_out", "tree_empty", "tree_active_processes",
    "tree_source", "stdout_sha256", "stderr_sha256", "artifact_sha256",
    "artifact_exists", "duration_ms", "reattached", "host_instance_id",
    "host_key_id", "issuer", "audience", "state_version", "issued_at",
    "not_after", "mode", "test_only",
)

TERMINAL_OUTCOMES = frozenset({"SUCCEEDED", "FAILED"})
ALLOWED_MODES = frozenset({"TEST_ONLY", "LOCAL_TRUSTED_OWNER", "PRODUCTION"})
MAX_OUTPUT_BYTES = 1024 * 1024


def require_v1(obj: dict) -> None:
    if obj.get("protocol_version") != PROTOCOL_VERSION:
        raise BrokerError(PROTOCOL_VERSION_MISMATCH,
                          f"expected {PROTOCOL_VERSION}")


@dataclass(frozen=True)
class GrantEnvelope:
    body: dict
    signed: dict
    body_sha256: str
    signed_sha256: str

    def as_dict(self) -> dict:
        return {"body": self.body, "signed": self.signed,
                "body_sha256": self.body_sha256,
                "signed_sha256": self.signed_sha256}


def build_grant(*, plan_id: str, step_id: str, run_id: str, attempt_id: str,
                binding: Binding, authority_key: PublicKey,
                issuer: str = "AH-AUTHORITY", audience: str = "AH-HOST",
                expires_in_seconds: int | None = None,
                execution_mode: str = "TEST_ONLY_SAME_USER",
                grant_id: str | None = None, nonce: str | None = None,
                max_stdout_bytes: int = MAX_OUTPUT_BYTES,
                max_stderr_bytes: int = MAX_OUTPUT_BYTES) -> dict:
    for name, value in (("plan_id", plan_id), ("step_id", step_id),
                        ("run_id", run_id), ("attempt_id", attempt_id),
                        ("issuer", issuer), ("audience", audience),
                        ("executor_identity", binding.executor_identity),
                        ("executor_sid", binding.executor_sid)):
        if not isinstance(value, str) or not value:
            raise BrokerError(SCHEMA_INVALID, f"{name} must be a non-empty string")
    timeout = validate_timeout(binding.timeout_seconds)
    expires = expires_in_seconds if expires_in_seconds is not None else timeout + 120
    if not isinstance(expires, int) or expires <= timeout + 30:
        raise BrokerError(TIMEOUT_INVALID, "grant expiry must exceed timeout by 30s")
    if not isinstance(max_stdout_bytes, int) or not 1024 <= max_stdout_bytes <= 64 * 1024 * 1024:
        raise BrokerError(SCHEMA_INVALID, "max_stdout_bytes out of range")
    if not isinstance(max_stderr_bytes, int) or not 1024 <= max_stderr_bytes <= 64 * 1024 * 1024:
        raise BrokerError(SCHEMA_INVALID, "max_stderr_bytes out of range")
    if execution_mode not in ("TEST_ONLY_SAME_USER", "TEST_ONLY_LOW_PRIVILEGE",
                              "LOCAL_TRUSTED_OWNER", "REAL_LOW_PRIVILEGE"):
        raise BrokerError(MODE_INVALID, f"unknown execution_mode {execution_mode!r}")
    issued = iso_sec()
    # Subtract two seconds from the reference clock shape by issuing now, and
    # allowing the verifier's clock to be slightly behind.
    from datetime import datetime, timedelta, timezone
    reference = datetime.now(timezone.utc)
    issued = iso_sec(reference - timedelta(seconds=2))
    expires_at = iso_sec(reference + timedelta(seconds=expires))
    is_local_owner = execution_mode == "LOCAL_TRUSTED_OWNER"
    body = {
        "protocol_version": PROTOCOL_VERSION,
        "grant_id": grant_id or ("GRANT-" + uuid.uuid4().hex),
        "plan_id": plan_id,
        "step_id": step_id,
        "authority_key_id": authority_key.key_id,
        "issuer": issuer,
        "audience": audience,
        "run_id": run_id,
        "attempt_id": attempt_id,
        "argv": list(binding.argv),
        "env": env_pairs(binding.env),
        "cwd": binding.cwd,
        "argv_sha256": sha256_hex(canonical_json_bytes(list(binding.argv))),
        "env_sha256": sha256_hex(canonical_json_bytes(env_pairs(binding.env))),
        "executor_identity": binding.executor_identity,
        "executor_sid": binding.executor_sid,
        "issued_at": issued,
        "expires_at": expires_at,
        "nonce": nonce or secrets.token_urlsafe(32),
        "mode": "LOCAL_TRUSTED_OWNER" if is_local_owner else "TEST_ONLY",
        "executable_path": binding.executable_path,
        "executable_sha256": binding.executable_sha256,
        "timeout_seconds": timeout,
        "max_stdout_bytes": max_stdout_bytes,
        "max_stderr_bytes": max_stderr_bytes,
        "execution_mode": execution_mode,
        "test_only": not is_local_owner,
    }
    return body


def sign_grant(body: dict, authority_key: SigningKey) -> GrantEnvelope:
    require_fields_local(body, GRANT_FIELDS, "GRANT_SCHEMA")
    mode = require_declared_mode(body)
    if mode != authority_key.mode:
        raise BrokerError(GRANT_SIGNATURE_INVALID, "grant mode does not match authority key mode")
    if body["authority_key_id"] != authority_key.key_id:
        raise BrokerError(GRANT_SIGNATURE_INVALID,
                          "grant names another authority key")
    signed = sign_hex(body, "LAUNCH_GRANT", authority_key, "authority_signature")
    return GrantEnvelope(
        body=body,
        signed=signed,
        body_sha256=sha256_hex(canonical_json_bytes(body)),
        signed_sha256=sha256_hex(canonical_json_bytes(signed)),
    )


def verify_grant(signed: dict, authority_public: PublicKey, *, now=None,
                 expected_issuer: str | None = None,
                 expected_audience: str | None = None) -> dict:
    require_fields_local(signed, GRANT_FIELDS + ("authority_signature",),
                         "GRANT_SCHEMA")
    body = verify_hex(signed, "LAUNCH_GRANT", authority_public,
                      "authority_signature", GRANT_SIGNATURE_INVALID)
    require_v1(body)
    mode = require_declared_mode(body)
    if mode != authority_public.mode:
        raise BrokerError(GRANT_SIGNATURE_INVALID, "grant mode does not match authority key mode")
    assert_key_id(body, authority_public, "authority_key_id")
    if body.get("authority_key_id") != authority_public.key_id:
        raise BrokerError(GRANT_SIGNATURE_INVALID, "authority key mismatch")
    if expected_issuer is not None and body.get("issuer") != expected_issuer:
        raise BrokerError(GRANT_SIGNATURE_INVALID, "unexpected grant issuer")
    if expected_audience is not None and body.get("audience") != expected_audience:
        raise BrokerError(GRANT_SIGNATURE_INVALID, "unexpected grant audience")
    argv = body.get("argv")
    env = body.get("env")
    if not isinstance(argv, list) or not argv or not isinstance(env, list):
        raise BrokerError(SCHEMA_INVALID, "grant argv/env are invalid")
    if body.get("argv_sha256") != sha256_hex(canonical_json_bytes(argv)):
        raise BrokerError("LAUNCH_ARGV_HASH_MISMATCH", "grant argv hash is not self-consistent")
    if body.get("env_sha256") != sha256_hex(canonical_json_bytes(env)):
        raise BrokerError("LAUNCH_ENV_HASH_MISMATCH", "grant env hash is not self-consistent")
    if body.get("executable_path") != argv[0]:
        raise BrokerError(GRANT_BINDING_MISMATCH, "grant executable_path differs from argv[0]")
    validate_timeout(body.get("timeout_seconds"))
    try:
        issued = parse_utc_sec(body["issued_at"])
        expires = parse_utc_sec(body["expires_at"])
    except KeyError as exc:
        raise BrokerError(SCHEMA_INVALID, "grant timestamps missing") from exc
    reference = now or _now_utc()
    if issued > reference:
        raise BrokerError(GRANT_NOT_YET_VALID, "grant is not yet valid")
    if expires <= reference:
        raise BrokerError(GRANT_EXPIRED, "grant has expired")
    if expires <= issued:
        raise BrokerError(GRANT_EXPIRED, "grant expiry does not follow issuance")
    if body.get("execution_mode") == "LOCAL_TRUSTED_OWNER":
        if body.get("mode") != "LOCAL_TRUSTED_OWNER" or body.get("test_only") is not False:
            raise BrokerError(TEST_ONLY_ESCALATION, "LOCAL_TRUSTED_OWNER grant has invalid mode/test_only")
    elif body.get("mode") != "TEST_ONLY" or body.get("test_only") is not True:
        raise BrokerError(TEST_ONLY_ESCALATION, "grant is not TEST_ONLY")
    if body.get("execution_mode") not in ("TEST_ONLY_SAME_USER",
                                          "TEST_ONLY_LOW_PRIVILEGE",
                                          "LOCAL_TRUSTED_OWNER",
                                          "REAL_LOW_PRIVILEGE"):
        raise BrokerError(MODE_INVALID, "grant states an unknown execution mode")
    return body


def request_from_grant(body: dict) -> dict:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "plan_id": body["plan_id"],
        "step_id": body["step_id"],
        "run_id": body["run_id"],
        "attempt_id": body["attempt_id"],
        "argv": list(body["argv"]),
        "env": list(body["env"]),
        "cwd": body["cwd"],
        "executor_identity": body["executor_identity"],
        "executor_sid": body["executor_sid"],
        "executable_path": body["executable_path"],
        "executable_sha256": body["executable_sha256"],
        "timeout_seconds": body["timeout_seconds"],
    }


REQUEST_FIELDS = tuple(request_from_grant({
    "plan_id": "", "step_id": "", "run_id": "", "attempt_id": "", "argv": [],
    "env": [], "cwd": "", "executor_identity": "", "executor_sid": "",
    "executable_path": "", "executable_sha256": "", "timeout_seconds": 1,
}).keys())


def verify_request(request: dict, grant: dict) -> None:
    if not isinstance(request, dict):
        raise BrokerError(SCHEMA_INVALID, "launch request must be a mapping")
    for field in REQUEST_FIELDS:
        if field not in request:
            raise BrokerError(SCHEMA_INVALID, f"request missing {field}")
    if request.get("protocol_version") != PROTOCOL_VERSION:
        raise BrokerError(PROTOCOL_VERSION_MISMATCH, "request protocol version")
    for field in ("plan_id", "step_id", "run_id", "attempt_id", "cwd",
                  "executor_identity", "executor_sid", "executable_path",
                  "executable_sha256"):
        if request.get(field) != grant.get(field):
            code = GRANT_BINDING_MISMATCH
            if field == "cwd":
                code = "LAUNCH_CWD_MISMATCH"
            elif field in ("executor_identity", "executor_sid"):
                code = "LAUNCH_EXECUTOR_MISMATCH"
            elif field == "executable_sha256":
                code = "EXECUTABLE_HASH_MISMATCH"
            raise BrokerError(code, f"request {field} differs from the Grant")
    if list(request.get("argv") or []) != list(grant["argv"]):
        raise BrokerError("LAUNCH_ARGV_HASH_MISMATCH", "request argv differs from the Grant")
    if list(request.get("env") or []) != list(grant["env"]):
        raise BrokerError("LAUNCH_ENV_HASH_MISMATCH", "request env differs from the Grant")
    if request.get("argv_sha256") is not None and \
            request["argv_sha256"] != grant["argv_sha256"]:
        raise BrokerError("LAUNCH_ARGV_HASH_MISMATCH", "request argv hash mismatch")
    if request.get("env_sha256") is not None and \
            request["env_sha256"] != grant["env_sha256"]:
        raise BrokerError("LAUNCH_ENV_HASH_MISMATCH", "request env hash mismatch")
    if request.get("timeout_seconds") != grant.get("timeout_seconds"):
        raise BrokerError(TIMEOUT_INVALID, "request timeout differs from the Grant")


@dataclass(frozen=True)
class FactProjections:
    body: dict
    signed_hex: dict
    signed_b64: dict
    body_sha256: str
    hex_sha256: str
    b64_sha256: str

    def as_dict(self) -> dict:
        return {
            "body": self.body,
            "signed_hex": self.signed_hex,
            "signed_b64": self.signed_b64,
            "body_sha256": self.body_sha256,
            "hex_sha256": self.hex_sha256,
            "b64_sha256": self.b64_sha256,
        }


def _projections(body: dict, key: SigningKey) -> FactProjections:
    signed_hex = sign_hex(body, "LAUNCH_FACT", key, "host_signature")
    signed_b64 = sign_b64(body, "LAUNCH_FACT", key, "host_signature")
    return FactProjections(
        body=body,
        signed_hex=signed_hex,
        signed_b64=signed_b64,
        body_sha256=sha256_hex(canonical_json_bytes(body)),
        hex_sha256=sha256_hex(canonical_json_bytes(signed_hex)),
        b64_sha256=sha256_hex(canonical_json_bytes(signed_b64)),
    )


def sign_launch_fact(body: dict, host_key: SigningKey) -> FactProjections:
    require_fields_local(body, LAUNCH_FACT_FIELDS, "LAUNCH_FACT_SCHEMA")
    mode = require_declared_mode(body)
    if mode != host_key.mode:
        raise BrokerError(LAUNCH_FACT_SIGNATURE_INVALID, "launch fact mode does not match host key mode")
    if body["host_key_id"] != host_key.key_id:
        raise BrokerError(LAUNCH_FACT_SIGNATURE_INVALID, "host key mismatch")
    return _projections(body, host_key)


def sign_outcome_fact(body: dict, host_key: SigningKey) -> FactProjections:
    require_fields_local(body, OUTCOME_FACT_FIELDS, "OUTCOME_FACT_SCHEMA")
    mode = require_declared_mode(body)
    if mode != host_key.mode:
        raise BrokerError(OUTCOME_FACT_SIGNATURE_INVALID, "outcome fact mode does not match host key mode")
    if body["host_key_id"] != host_key.key_id:
        raise BrokerError(OUTCOME_FACT_SIGNATURE_INVALID, "host key mismatch")
    signed_hex = sign_hex(body, "OUTCOME_FACT", host_key, "host_signature")
    signed_b64 = sign_b64(body, "OUTCOME_FACT", host_key, "host_signature")
    return FactProjections(body, signed_hex, signed_b64,
                           sha256_hex(canonical_json_bytes(body)),
                           sha256_hex(canonical_json_bytes(signed_hex)),
                           sha256_hex(canonical_json_bytes(signed_b64)))


def _validate_launch_body(body: dict) -> None:
    require_v1(body)
    require_declared_mode(body)
    for field in ("launch_id", "grant_id", "grant_sha256", "argv_sha256",
                  "env_sha256", "cwd", "executor_sid", "host_instance_id",
                  "host_key_id"):
        if not isinstance(body.get(field), str) or not body.get(field):
            raise BrokerError(FACT_SCHEMA_INVALID, f"launch fact {field} is missing")
    if body.get("backend_id") not in (
            "windows-job", "windows-restricted-token", "windows-dedicated-account",
            "posix-process-group", "linux-uid-cgroup", "linux-systemd-scope"):
        raise BrokerError(FACT_SCHEMA_INVALID, "launch fact backend id is unknown")
    if body.get("execution_mode") not in (
            "TEST_ONLY_SAME_USER", "TEST_ONLY_LOW_PRIVILEGE",
            "LOCAL_TRUSTED_OWNER", "REAL_LOW_PRIVILEGE"):
        raise BrokerError(FACT_SCHEMA_INVALID, "launch fact execution mode is unknown")
    if body.get("isolation_claim") not in (
            "PROCESS_LIFECYCLE_ONLY_NOT_A_SANDBOX",
            "PRINCIPAL_SEPARATION_ONLY_NOT_A_SANDBOX",
            "LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX",
            "LOCAL_OWNER_RESTRICTED_TOKEN_NOT_A_SANDBOX",
            "LOCAL_OWNER_PROCESS_GROUP_NOT_A_SANDBOX",
            "SECURITY_SANDBOX_VERIFIED"):
        raise BrokerError(FACT_SCHEMA_INVALID, "launch fact isolation claim is unknown")
    if not isinstance(body.get("started"), bool):
        raise BrokerError(FACT_SCHEMA_INVALID, "started must be boolean")
    if not isinstance(body.get("executor_pid"), int) or isinstance(body["executor_pid"], bool):
        raise BrokerError(FACT_SCHEMA_INVALID, "executor_pid must be an integer")
    if not isinstance(body.get("process_creation_filetime"), int):
        raise BrokerError(FACT_SCHEMA_INVALID, "process_creation_filetime must be integer")
    if body["started"]:
        if body["executor_pid"] <= 0:
            raise BrokerError(FACT_SCHEMA_INVALID, "started fact has no positive PID")
        if body["process_creation_filetime"] <= 0:
            raise BrokerError(FACT_SCHEMA_INVALID, "started fact has no creation time")
        if not body.get("executor_token_sid") or not body.get("executor_image_path"):
            raise BrokerError(FACT_SCHEMA_INVALID, "started fact lacks measured token/image")
        expected_source = ("OS_HANDLE"
                           if str(body.get("backend_id", "")).startswith("windows")
                           else "OS_PROC")
        if body.get("observation_source") != expected_source:
            raise BrokerError(FACT_SCHEMA_INVALID,
                              f"started fact is not from the expected OS source ({expected_source})")
        if body.get("evidence_grade") != "OS_MEASURED":
            raise BrokerError(FACT_SCHEMA_INVALID, "started fact is not OS_MEASURED")
        if body.get("not_started_reason"):
            raise BrokerError(FACT_SCHEMA_INVALID, "started fact has a failure reason")
    else:
        if body["executor_pid"] != 0:
            raise BrokerError(FACT_SCHEMA_INVALID, "NOT_STARTED fact must use pid 0")
        if not body.get("not_started_reason"):
            raise BrokerError(FACT_SCHEMA_INVALID, "NOT_STARTED fact has no reason")
        if body.get("observation_source") != "OS_PRESTART":
            raise BrokerError(FACT_SCHEMA_INVALID, "NOT_STARTED fact is not a prestart check")
        if body.get("evidence_grade") != "OS_PRESTART_CHECK":
            raise BrokerError(FACT_SCHEMA_INVALID, "NOT_STARTED evidence grade is wrong")
    for name in ("issued_at", "process_start_time_utc"):
        try:
            parse_utc_sec(body[name])
        except KeyError as exc:
            raise BrokerError(FACT_TIME_INVALID, f"{name} is missing") from exc
    if not isinstance(body.get("state_version"), int) or body["state_version"] < 1:
        raise BrokerError(FACT_SCHEMA_INVALID, "state_version is invalid")


def verify_launch_fact_hex(signed: dict, host_public: PublicKey) -> dict:
    body = verify_hex(signed, "LAUNCH_FACT", host_public, "host_signature",
                      LAUNCH_FACT_SIGNATURE_INVALID)
    _validate_launch_body(body)
    if body.get("mode") != host_public.mode:
        raise BrokerError(LAUNCH_FACT_SIGNATURE_INVALID, "launch fact mode mismatch")
    assert_key_id(body, host_public, "host_key_id")
    not_after = parse_utc_sec(body["not_after"])
    if not_after <= _now_utc():
        raise BrokerError(GRANT_EXPIRED, "launch fact has expired")
    return body


def verify_launch_fact_b64(signed: dict, host_public: PublicKey) -> dict:
    body = verify_b64(signed, "LAUNCH_FACT", host_public, "host_signature",
                     LAUNCH_FACT_SIGNATURE_INVALID)
    _validate_launch_body(body)
    if body.get("mode") != host_public.mode:
        raise BrokerError(LAUNCH_FACT_SIGNATURE_INVALID, "launch fact mode mismatch")
    assert_key_id(body, host_public, "host_key_id")
    not_after = parse_utc_sec(body["not_after"])
    if not_after <= _now_utc():
        raise BrokerError(GRANT_EXPIRED, "launch fact has expired")
    return body


def verify_dual_launch(hex_signed: dict, b64_signed: dict,
                       host_public: PublicKey) -> FactProjections:
    body_hex = verify_launch_fact_hex(hex_signed, host_public)
    body_b64 = verify_launch_fact_b64(b64_signed, host_public)
    if canonical_json_bytes(body_hex) != canonical_json_bytes(body_b64):
        raise BrokerError(DUAL_PROJECTION_MISMATCH,
                          "hex and base64url launch facts carry different bodies")
    return FactProjections(
        body=body_hex,
        signed_hex=hex_signed,
        signed_b64=b64_signed,
        body_sha256=sha256_hex(canonical_json_bytes(body_hex)),
        hex_sha256=sha256_hex(canonical_json_bytes(hex_signed)),
        b64_sha256=sha256_hex(canonical_json_bytes(b64_signed)),
    )


def _validate_outcome_body(body: dict) -> None:
    require_v1(body)
    require_declared_mode(body)
    for field in ("launch_id", "grant_id", "host_instance_id", "host_key_id"):
        if not isinstance(body.get(field), str) or not body.get(field):
            raise BrokerError(FACT_SCHEMA_INVALID, f"outcome fact {field} is missing")
    for field in ("grant_sha256", "launch_fact_sha256", "stdout_sha256",
                  "stderr_sha256"):
        value = body.get(field)
        if not isinstance(value, str) or len(value) != 64:
            raise BrokerError(FACT_SCHEMA_INVALID, f"outcome fact {field} is not a SHA-256")
    if body.get("outcome") not in TERMINAL_OUTCOMES:
        raise BrokerError(FACT_SCHEMA_INVALID, "outcome must be terminal")
    for name in ("executor_pid", "exit_code", "tree_active_processes", "duration_ms"):
        if not isinstance(body.get(name), int) or isinstance(body[name], bool):
            raise BrokerError(FACT_SCHEMA_INVALID, f"{name} must be an integer")
    for name in ("timed_out", "tree_empty", "artifact_exists", "reattached"):
        if not isinstance(body.get(name), bool):
            raise BrokerError(FACT_SCHEMA_INVALID, f"{name} must be boolean")
    if body.get("artifact_sha256") is not None:
        if not isinstance(body["artifact_sha256"], str) or len(body["artifact_sha256"]) != 64:
            raise BrokerError(FACT_SCHEMA_INVALID, "artifact_sha256 is not a SHA-256")
    if body.get("executor_pid") <= 0:
        raise BrokerError(FACT_SCHEMA_INVALID, "outcome requires a positive PID")
    for name in ("issued_at", "process_start_time_utc"):
        try:
            parse_utc_sec(body[name])
        except KeyError as exc:
            raise BrokerError(FACT_TIME_INVALID, f"{name} is missing") from exc
    if not isinstance(body.get("state_version"), int) or body["state_version"] < 1:
        raise BrokerError(FACT_SCHEMA_INVALID, "state_version is invalid")


def verify_outcome_fact_hex(signed: dict, host_public: PublicKey) -> dict:
    body = verify_hex(signed, "OUTCOME_FACT", host_public, "host_signature",
                      OUTCOME_FACT_SIGNATURE_INVALID)
    _validate_outcome_body(body)
    if body.get("mode") != host_public.mode:
        raise BrokerError(OUTCOME_FACT_SIGNATURE_INVALID, "outcome fact mode mismatch")
    assert_key_id(body, host_public, "host_key_id")
    if parse_utc_sec(body["not_after"]) <= _now_utc():
        raise BrokerError(GRANT_EXPIRED, "outcome fact has expired")
    return body


def verify_outcome_fact_b64(signed: dict, host_public: PublicKey) -> dict:
    body = verify_b64(signed, "OUTCOME_FACT", host_public, "host_signature",
                      OUTCOME_FACT_SIGNATURE_INVALID)
    _validate_outcome_body(body)
    if body.get("mode") != host_public.mode:
        raise BrokerError(OUTCOME_FACT_SIGNATURE_INVALID, "outcome fact mode mismatch")
    assert_key_id(body, host_public, "host_key_id")
    if parse_utc_sec(body["not_after"]) <= _now_utc():
        raise BrokerError(GRANT_EXPIRED, "outcome fact has expired")
    return body


def verify_dual_outcome(hex_signed: dict, b64_signed: dict,
                        host_public: PublicKey) -> FactProjections:
    body_hex = verify_outcome_fact_hex(hex_signed, host_public)
    body_b64 = verify_outcome_fact_b64(b64_signed, host_public)
    if canonical_json_bytes(body_hex) != canonical_json_bytes(body_b64):
        raise BrokerError(DUAL_PROJECTION_MISMATCH,
                          "outcome projections carry different bodies")
    return FactProjections(body_hex, hex_signed, b64_signed,
                           sha256_hex(canonical_json_bytes(body_hex)),
                           sha256_hex(canonical_json_bytes(hex_signed)),
                           sha256_hex(canonical_json_bytes(b64_signed)))


def bind_fact_to_grant(fact_body: dict, grant_body: dict) -> None:
    if fact_body.get("grant_id") != grant_body.get("grant_id"):
        raise BrokerError(FACT_BINDING_MISMATCH, "fact grant_id mismatch")
    expected = sha256_hex(canonical_json_bytes(grant_body))
    if fact_body.get("grant_sha256") != expected:
        raise BrokerError(FACT_BINDING_MISMATCH, "fact grant hash mismatch")
    for field in ("plan_id", "step_id", "run_id", "attempt_id", "argv_sha256",
                  "env_sha256", "cwd", "executor_identity", "executor_sid",
                  "issuer", "audience", "mode", "executable_path",
                  "executable_sha256"):
        if field in fact_body and fact_body[field] != grant_body.get(field):
            raise BrokerError(FACT_BINDING_MISMATCH, f"fact {field} mismatch")


def bind_outcome_to_launch(outcome_body: dict, launch_body: dict) -> None:
    for field in ("launch_id", "grant_id", "grant_sha256", "plan_id", "step_id",
                  "run_id", "attempt_id", "executor_pid", "process_start_time_utc",
                  "host_instance_id", "host_key_id", "issuer", "audience", "mode"):
        if outcome_body.get(field) != launch_body.get(field):
            raise BrokerError(FACT_BINDING_MISMATCH, f"outcome {field} differs from launch fact")
    if outcome_body.get("state_version", 0) <= launch_body.get("state_version", 0):
        raise BrokerError(FACT_BINDING_MISMATCH, "outcome state_version must be newer")


def is_not_started(body: dict | None) -> bool:
    return bool(body and body.get("started") is False
                and body.get("not_started_reason"))


def require_fields_local(obj: dict, fields, code: str) -> None:
    if not isinstance(obj, dict):
        raise BrokerError(code, "object must be a mapping")
    missing = [name for name in fields if name not in obj]
    if missing:
        raise BrokerError(code, f"missing fields: {missing}")


def _now_utc():
    from .canonical import utc_now
    return utc_now()
