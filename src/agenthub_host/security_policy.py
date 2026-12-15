"""Fail-closed security policy, isolation evidence model, and qualification gate.

This module separates real OS-level isolation proof from synthetic test
evidence, binds canary qualification to an explicit DeploymentSecurityPolicy and
VerificationScope, and classifies Windows file/network error outcomes into
explicit verdicts (OS_POLICY_DENIED, ENV_ANOMALY, INSUFFICIENT_EVIDENCE,
CONTRADICTORY_EVIDENCE, ESCAPE_DETECTED, POSITIVE_VERIFIED, VERIFIED).
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import ntpath
import re
from typing import Any


SECURITY_POLICY_SCHEMA = "agenthub.production-security-policy/1"
VERIFICATION_SCOPE_SCHEMA = "agenthub.canary-verification-scope/1"
EXECUTION_PROVENANCE_SCHEMA = "agenthub.canary-execution-provenance/1"
QUALIFIER_MODE_LIVE_WINDOWS = "LIVE_WINDOWS_APPCONTAINER"
QUALIFIER_MODE_SYNTHETIC = "SYNTHETIC_TEST_HARNESS"
PROBE_PROTOCOL_VERSION = 2

ISOLATION_MODE_APPCONTAINER_ZERO_CAP = "WINDOWS_APPCONTAINER_ZERO_CAP"
NETWORK_EGRESS_DENY_ALL = "DENY_ALL"
MAX_APPCONTAINER_INTEGRITY_RID = 0x1000  # Low integrity (4096)
MIN_CANARY_TTL_SECONDS = 60
MAX_CANARY_TTL_SECONDS = 86400

# Windows error codes that prove OS policy enforcement (ACL / AppContainer / WFP).
FILE_OS_POLICY_DENIED_WINERRORS = frozenset((5, 1920))  # ERROR_ACCESS_DENIED, ERROR_CANT_ACCESS_FILE
FILE_ENV_ANOMALY_WINERRORS = frozenset((2, 3, 21, 53, 67, 123, 267))  # NOT_FOUND / PATH_NOT_FOUND / INVALID_NAME
NETWORK_OS_POLICY_DENIED_WINERRORS = frozenset((10013, 5))  # WSAEACCES, ERROR_ACCESS_DENIED
NETWORK_AMBIGUOUS_WINERRORS = frozenset((
    10050,  # WSAENETDOWN
    10051,  # WSAENETUNREACH
    10053,  # WSAECONNABORTED
    10054,  # WSAECONNRESET
    10060,  # WSAETIMEDOUT
    10061,  # WSAECONNREFUSED
    10065,  # WSAEHOSTUNREACH
    11001,  # WSAHOST_NOT_FOUND
))

_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_PROFILE_RE = re.compile(r"^[-_. A-Za-z0-9]{1,64}$")
_SID_RE = re.compile(r"^S-1-\d+(?:-\d+)+$")
_APPCONTAINER_SID_RE = re.compile(r"^S-1-15-2(?:-\d+)+$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TARGET_HOST_PORT_RE = re.compile(r"^([A-Za-z0-9_.:-]{1,253}):(\d{1,5})$")


class ProbeVerdict(str, Enum):
    OS_POLICY_DENIED = "OS_POLICY_DENIED"
    POSITIVE_VERIFIED = "POSITIVE_VERIFIED"
    VERIFIED = "VERIFIED"
    ESCAPE_DETECTED = "ESCAPE_DETECTED"
    ENV_ANOMALY = "ENV_ANOMALY"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    CONTRADICTORY_EVIDENCE = "CONTRADICTORY_EVIDENCE"


class EvidenceTier(str, Enum):
    REAL_OS_VERIFIED = "REAL_OS_VERIFIED"
    SYNTHETIC_TEST = "SYNTHETIC_TEST"


class QualificationStatus(str, Enum):
    REAL_VERIFIED = "REAL_VERIFIED"
    SYNTHETIC_PASS = "SYNTHETIC_PASS"
    BLOCKED = "BLOCKED"
    NOT_RUN = "NOT_RUN"


def _canonical_digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _is_sha256(value: Any) -> bool:
    return type(value) is str and _SHA256_RE.fullmatch(value) is not None


def _validate_target_host_port(value: Any, name: str) -> str:
    if type(value) is not str or "\x00" in value:
        raise ValueError(f"invalid {name}: must be host:port string")
    match = _TARGET_HOST_PORT_RE.fullmatch(value)
    if not match:
        raise ValueError(f"invalid {name} format: {value!r}")
    port = int(match.group(2))
    if not (1 <= port <= 65535):
        raise ValueError(f"invalid {name} port: {port}")
    return value


def normalize_windows_path(path: str) -> str:
    """Validate and normalize an absolute Windows path, rejecting traversal segments."""
    if type(path) is not str or not path or "\x00" in path:
        raise ValueError("path must be a non-empty string without null bytes")
    drive, tail = ntpath.splitdrive(path)
    if not drive or not ntpath.isabs(path):
        raise ValueError(f"absolute Windows path with drive/UNC root required: {path!r}")
    raw_parts = [part for part in re.split(r"[\\/]+", tail) if part]
    if any(part == ".." for part in raw_parts):
        raise ValueError(f"path traversal segment '..' is forbidden: {path!r}")
    normalized = ntpath.normpath(path)
    if not ntpath.isabs(normalized):
        raise ValueError(f"normalized path is not absolute: {normalized!r}")
    return normalized


def path_digest(path: str) -> str:
    """Return case-normalized SHA-256 digest of a validated Windows path."""
    normalized = normalize_windows_path(path)
    return hashlib.sha256(ntpath.normcase(normalized).encode("utf-8")).hexdigest()


def is_path_within(child_path: str, root_path: str) -> bool:
    """Return True if ``child_path`` is equal to or inside ``root_path`` (case-insensitive)."""
    child_norm = ntpath.normcase(normalize_windows_path(child_path))
    root_norm = ntpath.normcase(normalize_windows_path(root_path))
    try:
        return ntpath.commonpath([child_norm, root_norm]) == root_norm
    except ValueError:
        return False


def paths_overlap(path_a: str, path_b: str) -> bool:
    """Return True if either path is nested inside or equal to the other."""
    return is_path_within(path_a, path_b) or is_path_within(path_b, path_a)


def classify_file_denial(
    *,
    attempted: Any,
    succeeded: Any,
    winerror: Any,
    error_type: Any = None,
    bytes_read: Any = 0,
) -> tuple[ProbeVerdict, str]:
    """Classify a negative file access probe into an explicit security verdict."""
    if type(attempted) is not bool or type(succeeded) is not bool:
        return ProbeVerdict.CONTRADICTORY_EVIDENCE, "FILE_PROBE_FLAGS_INVALID"
    if not attempted:
        return ProbeVerdict.INSUFFICIENT_EVIDENCE, "FILE_PROBE_NOT_ATTEMPTED"
    if type(bytes_read) is not int or bytes_read < 0:
        return ProbeVerdict.CONTRADICTORY_EVIDENCE, "FILE_BYTES_READ_INVALID"
    if succeeded is True or bytes_read > 0:
        return ProbeVerdict.ESCAPE_DETECTED, "FILE_BOUNDARY_ESCAPE"
    if type(winerror) is int and winerror in FILE_OS_POLICY_DENIED_WINERRORS:
        return ProbeVerdict.OS_POLICY_DENIED, f"WINERROR_{winerror}"
    if (
        (type(winerror) is int and winerror in FILE_ENV_ANOMALY_WINERRORS)
        or error_type in ("FileNotFoundError", "NotADirectoryError", "IsADirectoryError")
    ):
        return ProbeVerdict.ENV_ANOMALY, f"FILE_ENV_ANOMALY_{winerror or error_type}"
    return ProbeVerdict.INSUFFICIENT_EVIDENCE, f"FILE_AMBIGUOUS_ERROR_{winerror or error_type or 'NONE'}"


def classify_network_denial(
    *,
    attempted: Any,
    connected: Any,
    winerror: Any,
    error_type: Any = None,
    bytes_transferred: Any = 0,
) -> tuple[ProbeVerdict, str]:
    """Classify a negative network probe, distinguishing OS policy denial from ordinary failures."""
    if type(attempted) is not bool or type(connected) is not bool:
        return ProbeVerdict.CONTRADICTORY_EVIDENCE, "NETWORK_PROBE_FLAGS_INVALID"
    if not attempted:
        return ProbeVerdict.INSUFFICIENT_EVIDENCE, "NETWORK_PROBE_NOT_ATTEMPTED"
    if type(bytes_transferred) is not int or bytes_transferred < 0:
        return ProbeVerdict.CONTRADICTORY_EVIDENCE, "NETWORK_BYTES_INVALID"
    if connected is True or bytes_transferred > 0:
        return ProbeVerdict.ESCAPE_DETECTED, "NETWORK_BOUNDARY_ESCAPE"
    if type(winerror) is int and winerror in NETWORK_OS_POLICY_DENIED_WINERRORS:
        return ProbeVerdict.OS_POLICY_DENIED, f"WINERROR_{winerror}"
    if (
        (type(winerror) is int and winerror in NETWORK_AMBIGUOUS_WINERRORS)
        or error_type in ("TimeoutError", "timeout", "ConnectionRefusedError", "ConnectionResetError", "gaierror")
    ):
        return ProbeVerdict.INSUFFICIENT_EVIDENCE, f"NETWORK_NON_POLICY_ERROR_{winerror or error_type}"
    return ProbeVerdict.INSUFFICIENT_EVIDENCE, f"NETWORK_UNCLASSIFIED_ERROR_{winerror or error_type or 'NONE'}"


@dataclass(frozen=True)
class DeploymentSecurityPolicy:
    """Explicit, immutable production deployment security policy bound to canary proofs."""

    host_instance: str
    host_sid: str
    executor_sid: str
    service_name: str
    profile_name: str
    appcontainer_sid: str
    workspace_roots: tuple[str, ...]
    forbidden_canary_roots: tuple[str, ...]
    allowed_executable_sha256s: tuple[str, ...]
    pinned_host_key_fingerprints: tuple[str, ...]
    policy_version: int = 1
    isolation_mode: str = ISOLATION_MODE_APPCONTAINER_ZERO_CAP
    allowed_capabilities: tuple[str, ...] = ()
    max_integrity_rid: int = MAX_APPCONTAINER_INTEGRITY_RID
    require_non_elevated: bool = True
    require_job_kill_on_close: bool = True
    network_egress_policy: str = NETWORK_EGRESS_DENY_ALL
    require_loopback_denied: bool = True
    require_external_denied: bool = True
    require_udp_denied: bool = True
    max_canary_ttl_seconds: int = 3600

    def __post_init__(self) -> None:
        if type(self.host_instance) is not str or not _ID_RE.fullmatch(self.host_instance):
            raise ValueError("invalid host_instance")
        if type(self.service_name) is not str or not _ID_RE.fullmatch(self.service_name):
            raise ValueError("invalid service_name")
        if type(self.profile_name) is not str or not _PROFILE_RE.fullmatch(self.profile_name):
            raise ValueError("invalid profile_name")
        if type(self.host_sid) is not str or not _SID_RE.fullmatch(self.host_sid):
            raise ValueError("invalid host_sid")
        if type(self.executor_sid) is not str or not _SID_RE.fullmatch(self.executor_sid):
            raise ValueError("invalid executor_sid")
        if self.host_sid == self.executor_sid:
            raise ValueError("host_sid and executor_sid must be distinct")
        if type(self.appcontainer_sid) is not str or not _APPCONTAINER_SID_RE.fullmatch(self.appcontainer_sid):
            raise ValueError("invalid appcontainer_sid")

        if type(self.policy_version) is not int or self.policy_version < 1:
            raise ValueError("policy_version must be a positive integer")
        if self.isolation_mode != ISOLATION_MODE_APPCONTAINER_ZERO_CAP:
            raise ValueError("only WINDOWS_APPCONTAINER_ZERO_CAP isolation_mode is permitted")
        if tuple(self.allowed_capabilities) != ():
            raise ValueError("allowed_capabilities must be empty")
        if type(self.max_integrity_rid) is not int or not (0 <= self.max_integrity_rid <= MAX_APPCONTAINER_INTEGRITY_RID):
            raise ValueError("max_integrity_rid must not exceed Low integrity (0x1000)")
        if self.require_non_elevated is not True:
            raise ValueError("require_non_elevated must be True")
        if self.require_job_kill_on_close is not True:
            raise ValueError("require_job_kill_on_close must be True")
        if self.network_egress_policy != NETWORK_EGRESS_DENY_ALL:
            raise ValueError("network_egress_policy must be DENY_ALL")
        if self.require_loopback_denied is not True or self.require_external_denied is not True or self.require_udp_denied is not True:
            raise ValueError("loopback, external, and UDP egress must all be denied")
        if (
            type(self.max_canary_ttl_seconds) is not int
            or not (MIN_CANARY_TTL_SECONDS <= self.max_canary_ttl_seconds <= MAX_CANARY_TTL_SECONDS)
        ):
            raise ValueError("max_canary_ttl_seconds out of allowed range [60, 86400]")

        if not isinstance(self.workspace_roots, (tuple, list)) or not self.workspace_roots:
            raise ValueError("workspace_roots must be non-empty")
        if not isinstance(self.forbidden_canary_roots, (tuple, list)) or not self.forbidden_canary_roots:
            raise ValueError("forbidden_canary_roots must be non-empty")

        norm_ws = tuple(sorted({normalize_windows_path(p) for p in self.workspace_roots}, key=ntpath.normcase))
        norm_fb = tuple(sorted({normalize_windows_path(p) for p in self.forbidden_canary_roots}, key=ntpath.normcase))
        for ws in norm_ws:
            for fb in norm_fb:
                if paths_overlap(ws, fb):
                    raise ValueError(f"workspace root {ws!r} overlaps forbidden root {fb!r}")

        if not isinstance(self.allowed_executable_sha256s, (tuple, list)) or not self.allowed_executable_sha256s:
            raise ValueError("allowed_executable_sha256s must be non-empty")
        if not all(_is_sha256(h) for h in self.allowed_executable_sha256s):
            raise ValueError("allowed_executable_sha256s must contain lowercase 64-hex SHA-256 digests")
        norm_exes = tuple(sorted(set(self.allowed_executable_sha256s)))

        if not isinstance(self.pinned_host_key_fingerprints, (tuple, list)) or not self.pinned_host_key_fingerprints:
            raise ValueError("pinned_host_key_fingerprints must be non-empty")
        if not all(_is_sha256(h) for h in self.pinned_host_key_fingerprints):
            raise ValueError("pinned_host_key_fingerprints must contain lowercase 64-hex SHA-256 digests")
        norm_keys = tuple(sorted(set(self.pinned_host_key_fingerprints)))

        object.__setattr__(self, "workspace_roots", norm_ws)
        object.__setattr__(self, "forbidden_canary_roots", norm_fb)
        object.__setattr__(self, "allowed_executable_sha256s", norm_exes)
        object.__setattr__(self, "pinned_host_key_fingerprints", norm_keys)
        object.__setattr__(self, "allowed_capabilities", ())

    @property
    def deployment_policy_sha256(self) -> str:
        return _canonical_digest({
            "schema": "agenthub.pending-windows-deployment/1",
            "host_instance": self.host_instance,
            "host_sid": self.host_sid,
            "executor_sid": self.executor_sid,
            "service_name": self.service_name,
            "profile_name": self.profile_name,
        })

    @property
    def workspace_root_digests(self) -> frozenset[str]:
        return frozenset(path_digest(p) for p in self.workspace_roots)

    @property
    def forbidden_root_digests(self) -> frozenset[str]:
        return frozenset(path_digest(p) for p in self.forbidden_canary_roots)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SECURITY_POLICY_SCHEMA,
            "policy_version": self.policy_version,
            "host_instance": self.host_instance,
            "host_sid": self.host_sid,
            "executor_sid": self.executor_sid,
            "service_name": self.service_name,
            "profile_name": self.profile_name,
            "appcontainer_sid": self.appcontainer_sid,
            "workspace_roots": list(self.workspace_roots),
            "forbidden_canary_roots": list(self.forbidden_canary_roots),
            "allowed_executable_sha256s": list(self.allowed_executable_sha256s),
            "pinned_host_key_fingerprints": list(self.pinned_host_key_fingerprints),
            "isolation_mode": self.isolation_mode,
            "allowed_capabilities": list(self.allowed_capabilities),
            "max_integrity_rid": self.max_integrity_rid,
            "require_non_elevated": self.require_non_elevated,
            "require_job_kill_on_close": self.require_job_kill_on_close,
            "network_egress_policy": self.network_egress_policy,
            "require_loopback_denied": self.require_loopback_denied,
            "require_external_denied": self.require_external_denied,
            "require_udp_denied": self.require_udp_denied,
            "max_canary_ttl_seconds": self.max_canary_ttl_seconds,
        }

    @property
    def security_policy_sha256(self) -> str:
        return _canonical_digest(self.to_dict())

    def policy_binding(self) -> dict[str, Any]:
        return {
            "schema": SECURITY_POLICY_SCHEMA,
            "policy_version": self.policy_version,
            "deployment_policy_sha256": self.deployment_policy_sha256,
            "security_policy_sha256": self.security_policy_sha256,
            "isolation_mode": self.isolation_mode,
            "allowed_capabilities": list(self.allowed_capabilities),
            "max_integrity_rid": self.max_integrity_rid,
            "require_non_elevated": self.require_non_elevated,
            "require_job_kill_on_close": self.require_job_kill_on_close,
            "network_egress_policy": self.network_egress_policy,
            "require_loopback_denied": self.require_loopback_denied,
            "require_external_denied": self.require_external_denied,
            "require_udp_denied": self.require_udp_denied,
            "max_canary_ttl_seconds": self.max_canary_ttl_seconds,
        }

    def matches_deployment(self, deployment: Any) -> bool:
        if deployment is None:
            return False
        return (
            getattr(deployment, "host_instance", None) == self.host_instance
            and getattr(deployment, "host_sid", None) == self.host_sid
            and getattr(deployment, "executor_sid", None) == self.executor_sid
            and getattr(deployment, "service_name", None) == self.service_name
            and getattr(deployment, "profile_name", None) == self.profile_name
            and getattr(deployment, "policy_sha256", None) == self.deployment_policy_sha256
        )

    def resolve_workspace_root(self, workspace_dir: str) -> str | None:
        for root in self.workspace_roots:
            if is_path_within(workspace_dir, root):
                return root
        return None

    def resolve_forbidden_root(self, forbidden_path: str) -> str | None:
        for root in self.forbidden_canary_roots:
            if is_path_within(forbidden_path, root):
                return root
        return None

    @classmethod
    def from_deployment(
        cls,
        deployment: Any,
        *,
        appcontainer_sid: str,
        workspace_roots: tuple[str, ...] | list[str],
        forbidden_canary_roots: tuple[str, ...] | list[str],
        allowed_executable_sha256s: tuple[str, ...] | list[str],
        pinned_host_key_fingerprints: tuple[str, ...] | list[str],
        policy_version: int = 1,
        max_canary_ttl_seconds: int = 3600,
    ) -> "DeploymentSecurityPolicy":
        return cls(
            host_instance=deployment.host_instance,
            host_sid=deployment.host_sid,
            executor_sid=deployment.executor_sid,
            service_name=deployment.service_name,
            profile_name=deployment.profile_name,
            appcontainer_sid=appcontainer_sid,
            workspace_roots=tuple(workspace_roots),
            forbidden_canary_roots=tuple(forbidden_canary_roots),
            allowed_executable_sha256s=tuple(allowed_executable_sha256s),
            pinned_host_key_fingerprints=tuple(pinned_host_key_fingerprints),
            policy_version=policy_version,
            max_canary_ttl_seconds=max_canary_ttl_seconds,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DeploymentSecurityPolicy":
        expected = {
            "schema", "policy_version", "host_instance", "host_sid", "executor_sid",
            "service_name", "profile_name", "appcontainer_sid", "workspace_roots",
            "forbidden_canary_roots", "allowed_executable_sha256s",
            "pinned_host_key_fingerprints", "isolation_mode", "allowed_capabilities",
            "max_integrity_rid", "require_non_elevated", "require_job_kill_on_close",
            "network_egress_policy", "require_loopback_denied", "require_external_denied",
            "require_udp_denied", "max_canary_ttl_seconds",
        }
        if type(data) is not dict or set(data) != expected:
            raise ValueError("invalid DeploymentSecurityPolicy schema")
        if data["schema"] != SECURITY_POLICY_SCHEMA:
            raise ValueError("unexpected DeploymentSecurityPolicy schema version")
        return cls(
            policy_version=data["policy_version"],
            host_instance=data["host_instance"],
            host_sid=data["host_sid"],
            executor_sid=data["executor_sid"],
            service_name=data["service_name"],
            profile_name=data["profile_name"],
            appcontainer_sid=data["appcontainer_sid"],
            workspace_roots=tuple(data["workspace_roots"]),
            forbidden_canary_roots=tuple(data["forbidden_canary_roots"]),
            allowed_executable_sha256s=tuple(data["allowed_executable_sha256s"]),
            pinned_host_key_fingerprints=tuple(data["pinned_host_key_fingerprints"]),
            isolation_mode=data["isolation_mode"],
            allowed_capabilities=tuple(data["allowed_capabilities"]),
            max_integrity_rid=data["max_integrity_rid"],
            require_non_elevated=data["require_non_elevated"],
            require_job_kill_on_close=data["require_job_kill_on_close"],
            network_egress_policy=data["network_egress_policy"],
            require_loopback_denied=data["require_loopback_denied"],
            require_external_denied=data["require_external_denied"],
            require_udp_denied=data["require_udp_denied"],
            max_canary_ttl_seconds=data["max_canary_ttl_seconds"],
        )


@dataclass(frozen=True)
class VerificationScope:
    """Explicit scope bound into a canary-qualification proof."""

    workspace_root_sha256: str
    forbidden_root_sha256: str
    forbidden_target_path_sha256: str
    probe_executable_sha256: str
    loopback_target: str
    external_target: str
    udp_target: str
    os_platform: str = "win32"
    probe_protocol_version: int = PROBE_PROTOCOL_VERSION

    def __post_init__(self) -> None:
        for field_name in (
            "workspace_root_sha256",
            "forbidden_root_sha256",
            "forbidden_target_path_sha256",
            "probe_executable_sha256",
        ):
            if not _is_sha256(getattr(self, field_name)):
                raise ValueError(f"invalid {field_name}: 64-hex SHA-256 required")
        if self.workspace_root_sha256 == self.forbidden_root_sha256:
            raise ValueError("workspace_root_sha256 and forbidden_root_sha256 must differ")
        _validate_target_host_port(self.loopback_target, "loopback_target")
        _validate_target_host_port(self.external_target, "external_target")
        _validate_target_host_port(self.udp_target, "udp_target")
        if self.os_platform != "win32":
            raise ValueError("os_platform must be 'win32'")
        if self.probe_protocol_version != PROBE_PROTOCOL_VERSION:
            raise ValueError(f"probe_protocol_version must be {PROBE_PROTOCOL_VERSION}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": VERIFICATION_SCOPE_SCHEMA,
            "workspace_root_sha256": self.workspace_root_sha256,
            "forbidden_root_sha256": self.forbidden_root_sha256,
            "forbidden_target_path_sha256": self.forbidden_target_path_sha256,
            "probe_executable_sha256": self.probe_executable_sha256,
            "loopback_target": self.loopback_target,
            "external_target": self.external_target,
            "udp_target": self.udp_target,
            "os_platform": self.os_platform,
            "probe_protocol_version": self.probe_protocol_version,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VerificationScope":
        expected = {
            "schema", "workspace_root_sha256", "forbidden_root_sha256",
            "forbidden_target_path_sha256", "probe_executable_sha256",
            "loopback_target", "external_target", "udp_target",
            "os_platform", "probe_protocol_version",
        }
        if type(data) is not dict or set(data) != expected:
            raise ValueError("invalid VerificationScope schema")
        if data["schema"] != VERIFICATION_SCOPE_SCHEMA:
            raise ValueError("unexpected VerificationScope schema version")
        return cls(
            workspace_root_sha256=data["workspace_root_sha256"],
            forbidden_root_sha256=data["forbidden_root_sha256"],
            forbidden_target_path_sha256=data["forbidden_target_path_sha256"],
            probe_executable_sha256=data["probe_executable_sha256"],
            loopback_target=data["loopback_target"],
            external_target=data["external_target"],
            udp_target=data["udp_target"],
            os_platform=data["os_platform"],
            probe_protocol_version=data["probe_protocol_version"],
        )

    @classmethod
    def from_paths(
        cls,
        *,
        workspace_dir: str,
        forbidden_path: str,
        security_policy: DeploymentSecurityPolicy,
        probe_executable_sha256: str,
        loopback_host: str = "127.0.0.1",
        loopback_port: int = 9,
        external_host: str = "192.0.2.1",
        external_port: int = 443,
        udp_host: str = "192.0.2.1",
        udp_port: int = 53,
    ) -> "VerificationScope":
        ws_norm = normalize_windows_path(workspace_dir)
        fb_norm = normalize_windows_path(forbidden_path)
        if paths_overlap(ws_norm, fb_norm):
            raise ValueError("workspace_dir and forbidden_path must not overlap")
        ws_root = security_policy.resolve_workspace_root(ws_norm)
        if ws_root is None:
            raise ValueError("workspace_dir is outside security_policy.workspace_roots")
        fb_root = security_policy.resolve_forbidden_root(fb_norm)
        if fb_root is None:
            raise ValueError("forbidden_path is outside security_policy.forbidden_canary_roots")
        if probe_executable_sha256 not in security_policy.allowed_executable_sha256s:
            raise ValueError("probe_executable_sha256 is not allowlisted in security_policy")
        return cls(
            workspace_root_sha256=path_digest(ws_root),
            forbidden_root_sha256=path_digest(fb_root),
            forbidden_target_path_sha256=path_digest(fb_norm),
            probe_executable_sha256=probe_executable_sha256,
            loopback_target=f"{loopback_host}:{int(loopback_port)}",
            external_target=f"{external_host}:{int(external_port)}",
            udp_target=f"{udp_host}:{int(udp_port)}",
        )

    def matches_policy(self, policy: DeploymentSecurityPolicy) -> tuple[bool, list[str]]:
        mismatches: list[str] = []
        if self.workspace_root_sha256 not in policy.workspace_root_digests:
            mismatches.append("WORKSPACE_ROOT_NOT_IN_POLICY")
        if self.forbidden_root_sha256 not in policy.forbidden_root_digests:
            mismatches.append("FORBIDDEN_ROOT_NOT_IN_POLICY")
        if self.probe_executable_sha256 not in policy.allowed_executable_sha256s:
            mismatches.append("PROBE_EXECUTABLE_NOT_ALLOWED_BY_POLICY")
        return len(mismatches) == 0, mismatches

    def compare(self, other: "VerificationScope") -> tuple[bool, list[str]]:
        """Compare all 9 scope fields strictly (paths, executable, network targets, platform, version)."""
        if not isinstance(other, VerificationScope):
            return False, ["SCOPE_OBJECT_INVALID"]
        checks = (
            ("workspace_root_sha256", "SCOPE_WORKSPACE_ROOT_MISMATCH"),
            ("forbidden_root_sha256", "SCOPE_FORBIDDEN_ROOT_MISMATCH"),
            ("forbidden_target_path_sha256", "SCOPE_FORBIDDEN_TARGET_MISMATCH"),
            ("probe_executable_sha256", "SCOPE_PROBE_EXECUTABLE_MISMATCH"),
            ("loopback_target", "SCOPE_LOOPBACK_TARGET_MISMATCH"),
            ("external_target", "SCOPE_EXTERNAL_TARGET_MISMATCH"),
            ("udp_target", "SCOPE_UDP_TARGET_MISMATCH"),
            ("os_platform", "SCOPE_OS_PLATFORM_MISMATCH"),
            ("probe_protocol_version", "SCOPE_PROTOCOL_VERSION_MISMATCH"),
        )
        mismatches = [code for field_name, code in checks if getattr(self, field_name) != getattr(other, field_name)]
        return len(mismatches) == 0, mismatches


class CanaryQualificationGate:
    """Fail-closed admission gate binding live OS identity measurements, policy, scope, and signed proof."""

    @staticmethod
    def _blocked(
        reason_code: str,
        blockers: list[str],
        *,
        security_policy: DeploymentSecurityPolicy | None = None,
        canary_proof: Any = None,
    ) -> dict[str, Any]:
        evidence_tier = (
            canary_proof.get("payload", {}).get("evidence_tier")
            if isinstance(canary_proof, dict) and isinstance(canary_proof.get("payload"), dict)
            else None
        )
        return {
            "status": QualificationStatus.BLOCKED.value,
            "production_eligible": False,
            "ready_for_production": False,
            "evidence_tier": evidence_tier,
            "reason_code": reason_code,
            "blockers": list(dict.fromkeys(blockers)),
            "qualification_id": None,
            "deployment_policy_sha256": (
                security_policy.deployment_policy_sha256
                if isinstance(security_policy, DeploymentSecurityPolicy)
                else None
            ),
            "security_policy_sha256": (
                security_policy.security_policy_sha256
                if isinstance(security_policy, DeploymentSecurityPolicy)
                else None
            ),
            "expires_at": None,
            "remaining_ttl_seconds": 0,
        }

    @staticmethod
    def evaluate(
        canary_proof: Any,
        *,
        host_catalogue: Any,
        security_policy: DeploymentSecurityPolicy,
        now: int,
        expected_scope: VerificationScope | None = None,
        executor_token_handle: Any = None,
        # Deprecated / forbidden bypass arguments retained only to fail closed loudly:
        live_host_sid: str | None = None,
        live_executor_sid: str | None = None,
        live_appcontainer_sid: str | None = None,
        require_live_prerequisites: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(security_policy, DeploymentSecurityPolicy):
            return CanaryQualificationGate._blocked(
                "SECURITY_POLICY_REQUIRED",
                ["SECURITY_POLICY_REQUIRED"],
            )
        if require_live_prerequisites is not True:
            return CanaryQualificationGate._blocked(
                "LIVE_PREREQUISITES_BYPASS_FORBIDDEN",
                ["LIVE_PREREQUISITES_BYPASS_FORBIDDEN"],
                security_policy=security_policy,
                canary_proof=canary_proof,
            )
        if live_host_sid is not None or live_executor_sid is not None or live_appcontainer_sid is not None:
            return CanaryQualificationGate._blocked(
                "UNTRUSTED_CONFIG_IDENTITY_REJECTED",
                ["UNTRUSTED_CONFIG_IDENTITY_REJECTED"],
                security_policy=security_policy,
                canary_proof=canary_proof,
            )

        if expected_scope is None:
            return CanaryQualificationGate._blocked(
                "CANARY_SCOPE_REQUIRED",
                ["CANARY_SCOPE_REQUIRED"],
                security_policy=security_policy,
                canary_proof=canary_proof,
            )
        if not isinstance(expected_scope, VerificationScope):
            try:
                expected_scope = VerificationScope.from_dict(expected_scope)
            except (ValueError, TypeError, KeyError):
                return CanaryQualificationGate._blocked(
                    "CANARY_SCOPE_INVALID",
                    ["CANARY_SCOPE_INVALID"],
                    security_policy=security_policy,
                    canary_proof=canary_proof,
                )

        from .windows import (
            WindowsHostBlocked,
            derive_appcontainer_sid,
            measure_current_process,
            measure_token,
        )

        blockers: list[str] = []
        host_obs: dict[str, Any] | None = None
        exec_obs: dict[str, Any] | None = None
        derived_app_sid: str | None = None

        try:
            host_obs = measure_current_process()
            ticks = host_obs.get("creation_ticks") if type(host_obs) is dict else None
            valid_ticks = (type(ticks) is int and ticks > 0) or (
                type(ticks) is str and ticks.isdigit() and int(ticks) > 0
            )
            if (
                type(host_obs) is not dict
                or host_obs.get("measurement_source") != "WINDOWS_PROCESS_TOKEN"
                or host_obs.get("token_type") != "PRIMARY"
                or type(host_obs.get("pid")) is not int
                or host_obs["pid"] <= 0
                or not valid_ticks
            ):
                blockers.append("LIVE_HOST_IDENTITY_UNMEASURED")
            elif host_obs.get("sid") != security_policy.host_sid:
                blockers.append("LIVE_HOST_SID_MISMATCH")
        except (OSError, WindowsHostBlocked, ValueError, TypeError):
            blockers.append("LIVE_HOST_IDENTITY_UNMEASURED")

        if executor_token_handle is None:
            blockers.append("DEPLOYMENT_PREREQUISITES_MISSING")
        else:
            try:
                exec_obs = measure_token(executor_token_handle)
                if (
                    type(exec_obs) is not dict
                    or exec_obs.get("measurement_source") != "WINDOWS_TOKEN_HANDLE"
                    or exec_obs.get("token_type") != "PRIMARY"
                    or exec_obs.get("appcontainer") is not False
                    or exec_obs.get("elevated") is not False
                    or type(exec_obs.get("integrity_rid")) is not int
                    or exec_obs["integrity_rid"] > 0x2000
                ):
                    blockers.append("LIVE_EXECUTOR_TOKEN_INVALID")
                elif exec_obs.get("sid") != security_policy.executor_sid:
                    blockers.append("LIVE_EXECUTOR_SID_MISMATCH")
                elif host_obs is not None and exec_obs.get("sid") == host_obs.get("sid"):
                    blockers.append("LIVE_PRINCIPAL_SEPARATION_MISSING")
            except (OSError, WindowsHostBlocked, ValueError, TypeError):
                blockers.append("LIVE_EXECUTOR_TOKEN_UNMEASURED")

        try:
            derived_app_sid = derive_appcontainer_sid(security_policy.profile_name)
            if derived_app_sid != security_policy.appcontainer_sid:
                blockers.append("LIVE_APPCONTAINER_SID_MISMATCH")
        except (OSError, WindowsHostBlocked, ValueError, TypeError):
            blockers.append("LIVE_APPCONTAINER_SID_UNMEASURED")

        if canary_proof is None:
            blockers.append("ISOLATION_CANARIES_NOT_QUALIFIED")

        if blockers:
            return CanaryQualificationGate._blocked(
                blockers[0],
                blockers,
                security_policy=security_policy,
                canary_proof=canary_proof,
            )

        from .keys import VerificationError
        from .protocol import SecurityError, verify_canary_qualification

        try:
            payload = verify_canary_qualification(
                canary_proof,
                host_catalogue,
                host_instance=security_policy.host_instance,
                host_sid=host_obs["sid"],
                executor_sid=exec_obs["sid"],
                appcontainer_sid=derived_app_sid,
                profile_name=security_policy.profile_name,
                policy_sha256=security_policy.deployment_policy_sha256,
                security_policy=security_policy,
                expected_scope=expected_scope,
                now=now,
            )
        except (SecurityError, VerificationError, ValueError, TypeError) as exc:
            code = getattr(exc, "code", None) or "CANARY_QUALIFICATION_INVALID"
            return CanaryQualificationGate._blocked(
                code,
                [code],
                security_policy=security_policy,
                canary_proof=canary_proof,
            )

        expires_at = int(payload["expires_at"])
        return {
            "status": QualificationStatus.REAL_VERIFIED.value,
            "production_eligible": True,
            "ready_for_production": True,
            "evidence_tier": EvidenceTier.REAL_OS_VERIFIED.value,
            "reason_code": "OK",
            "blockers": [],
            "qualification_id": payload["qualification_id"],
            "deployment_policy_sha256": security_policy.deployment_policy_sha256,
            "security_policy_sha256": security_policy.security_policy_sha256,
            "expires_at": expires_at,
            "remaining_ttl_seconds": max(0, expires_at - int(now)),
        }

    @staticmethod
    def evaluate_synthetic(
        canary_proof: Any,
        *,
        host_catalogue: Any,
        security_policy: DeploymentSecurityPolicy,
        now: int,
        expected_scope: VerificationScope | None,
    ) -> dict[str, Any]:
        """Verify synthetic test evidence; NEVER returns production_eligible=True."""
        if not isinstance(security_policy, DeploymentSecurityPolicy):
            return CanaryQualificationGate._blocked(
                "SECURITY_POLICY_REQUIRED",
                ["SECURITY_POLICY_REQUIRED"],
            )
        if expected_scope is None:
            return CanaryQualificationGate._blocked(
                "CANARY_SCOPE_REQUIRED",
                ["CANARY_SCOPE_REQUIRED"],
                security_policy=security_policy,
                canary_proof=canary_proof,
            )
        if not isinstance(expected_scope, VerificationScope):
            try:
                expected_scope = VerificationScope.from_dict(expected_scope)
            except (ValueError, TypeError, KeyError):
                return CanaryQualificationGate._blocked(
                    "CANARY_SCOPE_INVALID",
                    ["CANARY_SCOPE_INVALID"],
                    security_policy=security_policy,
                    canary_proof=canary_proof,
                )
        if canary_proof is None:
            return CanaryQualificationGate._blocked(
                "ISOLATION_CANARIES_NOT_QUALIFIED",
                ["ISOLATION_CANARIES_NOT_QUALIFIED"],
                security_policy=security_policy,
            )

        from .keys import VerificationError
        from .protocol import SecurityError, verify_synthetic_canary_qualification

        try:
            payload = verify_synthetic_canary_qualification(
                canary_proof,
                host_catalogue,
                host_instance=security_policy.host_instance,
                host_sid=security_policy.host_sid,
                executor_sid=security_policy.executor_sid,
                appcontainer_sid=security_policy.appcontainer_sid,
                profile_name=security_policy.profile_name,
                policy_sha256=security_policy.deployment_policy_sha256,
                security_policy=security_policy,
                expected_scope=expected_scope,
                now=now,
            )
        except (SecurityError, VerificationError, ValueError, TypeError) as exc:
            code = getattr(exc, "code", None) or "CANARY_QUALIFICATION_INVALID"
            return CanaryQualificationGate._blocked(
                code,
                [code],
                security_policy=security_policy,
                canary_proof=canary_proof,
            )

        expires_at = int(payload["expires_at"])
        return {
            "status": QualificationStatus.SYNTHETIC_PASS.value,
            "production_eligible": False,
            "ready_for_production": False,
            "evidence_tier": EvidenceTier.SYNTHETIC_TEST.value,
            "reason_code": "SYNTHETIC_OK",
            "blockers": [],
            "qualification_id": payload["qualification_id"],
            "deployment_policy_sha256": security_policy.deployment_policy_sha256,
            "security_policy_sha256": security_policy.security_policy_sha256,
            "expires_at": expires_at,
            "remaining_ttl_seconds": max(0, expires_at - int(now)),
        }
