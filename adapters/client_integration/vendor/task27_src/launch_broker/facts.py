"""OS-measured process observations and fact payload construction.

The central rule: a LaunchFact can only be built from a ``ProcessObservation``
that a process backend created with the module-private seal.  A plain integer
PID, a fixture dict or a configuration boolean can never become a fact.

``ProcessObservation`` values are captured from the real OS process handle while
the child is suspended (Windows) or immediately after fork/exec (POSIX).
"""
from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field

from .binding import Binding
from .canonical import iso_sec, parse_utc_sec, sha256_hex
from .errors import (BrokerError, FACT_BINDING_MISMATCH, SCHEMA_INVALID,
                     TEST_ONLY_ESCALATION, FORGED_OBSERVATION)
from .isolation import (CLAIM_LOCAL_OWNER_LIFECYCLE, CLAIM_LOCAL_OWNER_POSIX,
                        CLAIM_LOCAL_OWNER_RESTRICTED, CLAIM_PRINCIPAL_ONLY,
                        CLAIM_PROCESS_LIFECYCLE_ONLY, CLAIM_SECURITY_SANDBOX,
                        MODE_LOCAL_TRUSTED_OWNER, MODE_REAL_LOW_PRIVILEGE,
                        MODE_TEST_ONLY_LOW_PRIVILEGE, MODE_TEST_ONLY_SAME_USER)

SEAL = object()

# AgentHub personal: a real model step (native agy implementation/review) can
# easily exceed the legacy 120 s fact lifetime, which made every long run fail
# verification with GRANT_EXPIRED after the child had already exited.  The
# lifetime stays 120 s by default; the personal bridge raises it explicitly.
FACT_TTL_SECONDS = int(os.environ.get("AGENTHUB_FACT_TTL_SECONDS", "120") or 120)

ALLOWED_BACKENDS = frozenset({
    "windows-job", "windows-restricted-token", "windows-dedicated-account",
    "posix-process-group", "linux-uid-cgroup", "linux-systemd-scope",
})
ALLOWED_SOURCES = frozenset({"OS_HANDLE", "OS_PROC", "OS_PRESTART"})
ALLOWED_EVIDENCE_GRADES = frozenset({"OS_MEASURED", "OS_PRESTART_CHECK"})
ALLOWED_CLAIMS = frozenset({
    CLAIM_PROCESS_LIFECYCLE_ONLY, CLAIM_PRINCIPAL_ONLY, CLAIM_SECURITY_SANDBOX,
    CLAIM_LOCAL_OWNER_LIFECYCLE, CLAIM_LOCAL_OWNER_RESTRICTED,
    CLAIM_LOCAL_OWNER_POSIX,
})
ALLOWED_MODES = frozenset({
    MODE_TEST_ONLY_SAME_USER, MODE_TEST_ONLY_LOW_PRIVILEGE,
    MODE_LOCAL_TRUSTED_OWNER, MODE_REAL_LOW_PRIVILEGE,
})


@dataclass(frozen=True)
class ProcessObservation:
    launch_id: str
    grant_id: str
    attempt_id: str
    pid: int
    process_start_time_utc: str
    process_creation_filetime: int
    executor_token_sid: str
    executor_integrity_level: str
    executor_token_type: str
    executor_session_id: int
    executor_appcontainer: bool
    executor_restricted_sid_count: int
    executor_image_path: str
    job_name: str
    job_active_process_limit: int
    job_limit_flags: int
    job_kill_on_close: bool
    backend_id: str
    observation_source: str
    execution_mode: str
    isolation_claim: str
    evidence_grade: str
    test_only: bool
    started: bool
    not_started_reason: str
    host_instance_id: str
    _seal: object = field(repr=False, compare=False, default=None)

    def validate(self) -> None:
        if self._seal is not SEAL:
            raise BrokerError(FORGED_OBSERVATION,
                              "ProcessObservation was not created by a backend")
        if self.backend_id not in ALLOWED_BACKENDS:
            raise BrokerError(FORGED_OBSERVATION, "unknown backend id")
        if self.observation_source not in ALLOWED_SOURCES:
            raise BrokerError(FORGED_OBSERVATION, "observation is not OS-measured")
        if self.execution_mode not in ALLOWED_MODES:
            raise BrokerError(SCHEMA_INVALID, "unknown execution mode")
        if self.isolation_claim not in ALLOWED_CLAIMS:
            raise BrokerError(SCHEMA_INVALID, "unknown isolation claim")
        if self.evidence_grade not in ALLOWED_EVIDENCE_GRADES:
            raise BrokerError(FORGED_OBSERVATION, "unknown evidence grade")
        if self.execution_mode == MODE_LOCAL_TRUSTED_OWNER:
            if self.test_only is not False:
                raise BrokerError(TEST_ONLY_ESCALATION,
                                  "LOCAL_TRUSTED_OWNER observation must set test_only=False")
        elif self.test_only is not True:
            raise BrokerError(TEST_ONLY_ESCALATION,
                              "this build only produces TEST_ONLY observations")
        if not isinstance(self.pid, int) or isinstance(self.pid, bool):
            raise BrokerError(FORGED_OBSERVATION, "pid must be an integer")
        if self.started:
            if self.evidence_grade != "OS_MEASURED":
                raise BrokerError(FORGED_OBSERVATION,
                                  "started observation needs OS_MEASURED evidence")
            if self.pid <= 0:
                raise BrokerError(FORGED_OBSERVATION, "started observation needs a live PID")
            if self.process_creation_filetime <= 0:
                raise BrokerError(FORGED_OBSERVATION, "creation time was not measured")
            if not self.executor_token_sid:
                raise BrokerError(FORGED_OBSERVATION, "executor token SID was not measured")
            if not self.executor_image_path:
                raise BrokerError(FORGED_OBSERVATION, "image path was not measured")
            if self.not_started_reason:
                raise BrokerError(SCHEMA_INVALID, "started observation has a failure reason")
        else:
            if self.evidence_grade != "OS_PRESTART_CHECK":
                raise BrokerError(FORGED_OBSERVATION,
                                  "not-started fact is not a prestart OS check")
            if self.pid != 0:
                raise BrokerError(FORGED_OBSERVATION, "not-started observation must use pid 0")
            if not self.not_started_reason:
                raise BrokerError(SCHEMA_INVALID, "not-started observation needs a reason")
        expected_source = ("OS_HANDLE", "OS_PROC") if self.started else ("OS_PRESTART",)
        if self.observation_source not in expected_source:
            raise BrokerError(FORGED_OBSERVATION,
                              f"observation source must be {expected_source}")
        parse_utc_sec(self.process_start_time_utc)


def make_observation(*, seal: object, **kwargs) -> ProcessObservation:
    """Backend-only constructor.  The seal is module-private."""
    if seal is not SEAL:
        raise BrokerError(FORGED_OBSERVATION, "caller does not hold the observation seal")
    obs = ProcessObservation(_seal=SEAL, **kwargs)
    obs.validate()
    return obs


def build_not_started_observation(*, seal: object, launch_id: str, grant: dict,
                                  backend_id: str, execution_mode: str,
                                  isolation_claim: str, reason: str,
                                  host_instance_id: str,
                                  executor_sid: str = "") -> ProcessObservation:
    return make_observation(
        seal=seal,
        launch_id=launch_id,
        grant_id=grant["grant_id"],
        attempt_id=grant["attempt_id"],
        pid=0,
        process_start_time_utc=iso_sec(),
        process_creation_filetime=0,
        executor_token_sid=executor_sid or grant["executor_sid"],
        executor_integrity_level="NOT_MEASURED",
        executor_token_type="NOT_MEASURED",
        executor_session_id=0,
        executor_appcontainer=False,
        executor_restricted_sid_count=0,
        executor_image_path="",
        job_name="",
        job_active_process_limit=0,
        job_limit_flags=0,
        job_kill_on_close=False,
        backend_id=backend_id,
        observation_source="OS_PRESTART",
        execution_mode=execution_mode,
        isolation_claim=isolation_claim,
        evidence_grade="OS_PRESTART_CHECK",
        test_only=(execution_mode != MODE_LOCAL_TRUSTED_OWNER),
        started=False,
        not_started_reason=reason,
        host_instance_id=host_instance_id,
    )


def _check_grant_fields(grant: dict, binding: Binding) -> None:
    if list(binding.argv) != list(grant["argv"]):
        raise BrokerError(FACT_BINDING_MISMATCH, "binding argv differs from grant")
    if list(binding.env) != list(grant["env"]):
        raise BrokerError(FACT_BINDING_MISMATCH, "binding env differs from grant")
    if binding.cwd != grant["cwd"]:
        raise BrokerError(FACT_BINDING_MISMATCH, "binding cwd differs from grant")
    if binding.executor_sid != grant["executor_sid"]:
        raise BrokerError(FACT_BINDING_MISMATCH, "binding executor differs from grant")


def new_launch_id() -> str:
    return "LAUNCH-" + uuid.uuid4().hex


def build_launch_fact_body(*, grant: dict, binding: Binding,
                           observation: ProcessObservation, host_instance_id: str,
                           host_key_id: str, issuer: str, audience: str,
                           state_version: int = 1,
                           issued_at: str | None = None) -> dict:
    observation.validate()
    _check_grant_fields(grant, binding)
    if observation.grant_id != grant["grant_id"]:
        raise BrokerError(FACT_BINDING_MISMATCH, "observation binds another grant")
    if observation.attempt_id != grant["attempt_id"]:
        raise BrokerError(FACT_BINDING_MISMATCH, "observation binds another attempt")
    if observation.host_instance_id != host_instance_id:
        raise BrokerError(FACT_BINDING_MISMATCH, "observation came from another Host")
    if not isinstance(state_version, int) or state_version < 1:
        raise BrokerError(SCHEMA_INVALID, "state_version must be >= 1")
    issued = issued_at or iso_sec()
    body = {
        "protocol_version": "ah-launch-broker/1.0.0",
        "launch_id": observation.launch_id,
        "grant_id": grant["grant_id"],
        "grant_sha256": sha256_hex(_canonical(grant)),
        "plan_id": grant["plan_id"],
        "step_id": grant["step_id"],
        "run_id": grant["run_id"],
        "attempt_id": grant["attempt_id"],
        "argv_sha256": binding.argv_sha256,
        "env_sha256": binding.env_sha256,
        "cwd": binding.cwd,
        "executable_path": binding.executable_path,
        "executable_sha256": binding.executable_sha256,
        "executor_identity": grant["executor_identity"],
        "executor_sid": observation.executor_token_sid if observation.started
        else grant["executor_sid"],
        "executor_pid": observation.pid,
        "process_start_time_utc": observation.process_start_time_utc,
        "process_creation_filetime": observation.process_creation_filetime,
        "executor_token_sid": observation.executor_token_sid,
        "executor_integrity_level": observation.executor_integrity_level,
        "executor_token_type": observation.executor_token_type,
        "executor_session_id": observation.executor_session_id,
        "executor_appcontainer": observation.executor_appcontainer,
        "executor_restricted_sid_count": observation.executor_restricted_sid_count,
        "executor_image_path": observation.executor_image_path,
        "job_object_name": observation.job_name,
        "job_active_process_limit": observation.job_active_process_limit,
        "job_limit_flags": observation.job_limit_flags,
        "job_kill_on_close": observation.job_kill_on_close,
        "backend_id": observation.backend_id,
        "observation_source": observation.observation_source,
        "evidence_grade": observation.evidence_grade,
        "execution_mode": observation.execution_mode,
        "isolation_claim": observation.isolation_claim,
        "started": observation.started,
        "not_started_reason": observation.not_started_reason,
        "host_instance_id": host_instance_id,
        "host_key_id": host_key_id,
        "issuer": issuer,
        "audience": audience,
        "state_version": state_version,
        "issued_at": issued,
        "not_after": _plus_seconds(issued, FACT_TTL_SECONDS),
        "mode": (MODE_LOCAL_TRUSTED_OWNER
                 if observation.execution_mode == MODE_LOCAL_TRUSTED_OWNER
                 else "TEST_ONLY"),
        "test_only": (observation.execution_mode != MODE_LOCAL_TRUSTED_OWNER),
    }
    return body


def build_outcome_fact_body(*, launch_body: dict, grant: dict,
                            launch_fact_sha256: str, exit_status: dict,
                            stdout_sha256: str, stderr_sha256: str,
                            artifact_sha256: str | None,
                            host_instance_id: str, host_key_id: str,
                            issuer: str, audience: str, state_version: int = 2,
                            reattached: bool = False) -> dict:
    if launch_body.get("started") is not True:
        raise BrokerError(SCHEMA_INVALID, "outcome requires a started launch fact")
    if launch_body.get("grant_id") != grant["grant_id"]:
        raise BrokerError(FACT_BINDING_MISMATCH, "launch fact binds another grant")
    if any(launch_body.get(k) != grant.get(k) for k in
           ("plan_id", "step_id", "run_id", "attempt_id")):
        raise BrokerError(FACT_BINDING_MISMATCH, "launch fact binding mismatch")
    if launch_body.get("grant_sha256") != sha256_hex(_canonical(grant)):
        raise BrokerError(FACT_BINDING_MISMATCH, "launch fact grant hash mismatch")
    outcome = exit_status.get("outcome")
    if outcome not in ("SUCCEEDED", "FAILED"):
        raise BrokerError(SCHEMA_INVALID, "terminal outcome must be SUCCEEDED or FAILED")
    for name, value in (("stdout_sha256", stdout_sha256),
                        ("stderr_sha256", stderr_sha256)):
        if not isinstance(value, str) or len(value) != 64:
            raise BrokerError(SCHEMA_INVALID, f"{name} must be a SHA-256")
    if artifact_sha256 is not None and (not isinstance(artifact_sha256, str)
                                        or len(artifact_sha256) != 64):
        raise BrokerError(SCHEMA_INVALID, "artifact_sha256 must be a SHA-256 or null")
    issued = iso_sec()
    return {
        "protocol_version": "ah-launch-broker/1.0.0",
        "launch_id": launch_body["launch_id"],
        "grant_id": grant["grant_id"],
        "grant_sha256": launch_body["grant_sha256"],
        "launch_fact_sha256": launch_fact_sha256,
        "plan_id": grant["plan_id"],
        "step_id": grant["step_id"],
        "run_id": grant["run_id"],
        "attempt_id": grant["attempt_id"],
        "executor_pid": launch_body["executor_pid"],
        "process_start_time_utc": launch_body["process_start_time_utc"],
        "process_creation_filetime": launch_body.get("process_creation_filetime", 0),
        "outcome": outcome,
        "exit_code": int(exit_status.get("exit_code", 0)),
        "timed_out": bool(exit_status.get("timed_out", False)),
        "tree_empty": bool(exit_status.get("tree_empty", False)),
        "tree_active_processes": int(exit_status.get("tree_active_processes", 0)),
        "tree_source": str(exit_status.get("tree_source", "UNKNOWN")),
        "stdout_sha256": stdout_sha256,
        "stderr_sha256": stderr_sha256,
        "artifact_sha256": artifact_sha256,
        "artifact_exists": artifact_sha256 is not None,
        "duration_ms": int(exit_status.get("duration_ms", 0)),
        "reattached": bool(reattached),
        "host_instance_id": host_instance_id,
        "host_key_id": host_key_id,
        "issuer": issuer,
        "audience": audience,
        "state_version": state_version,
        "issued_at": issued,
        "not_after": _plus_seconds(issued, FACT_TTL_SECONDS),
        "mode": launch_body.get("mode") or "TEST_ONLY",
        "test_only": bool(launch_body.get("test_only", True)),
    }


def _canonical(obj: dict) -> bytes:
    from .canonical import canonical_json_bytes
    return canonical_json_bytes(obj)


def _plus_seconds(text: str, seconds: int) -> str:
    from datetime import timedelta
    return iso_sec(parse_utc_sec(text) + timedelta(seconds=seconds))

