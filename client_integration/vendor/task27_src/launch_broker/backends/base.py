"""Backend interface shared by Windows and Linux process launchers.

A backend owns the OS primitive.  It never signs facts; it returns a sealed
``ProcessObservation`` plus a ``SpawnControl`` for lifecycle operations.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from ..facts import ProcessObservation


@dataclass(frozen=True)
class ExitStatus:
    exit_code: int
    timed_out: bool
    tree_empty: bool
    tree_active_processes: int
    tree_source: str
    duration_ms: int

    @property
    def outcome(self) -> str:
        return "SUCCEEDED" if self.exit_code == 0 and not self.timed_out else "FAILED"

    def as_dict(self) -> dict:
        return {
            "outcome": self.outcome,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "tree_empty": self.tree_empty,
            "tree_active_processes": self.tree_active_processes,
            "tree_source": self.tree_source,
            "duration_ms": self.duration_ms,
        }


@dataclass(frozen=True)
class BackendCapability:
    backend_id: str
    supported: bool
    code: str
    detail: str
    platform: str
    lifecycle_control: str
    is_sandbox: bool
    real_principal_available: bool
    measured_sid: str
    measured_integrity: str
    restricted_sid_count: int

    def as_dict(self) -> dict:
        return {
            "backend_id": self.backend_id, "supported": self.supported,
            "code": self.code, "detail": self.detail, "platform": self.platform,
            "lifecycle_control": self.lifecycle_control, "is_sandbox": self.is_sandbox,
            "real_principal_available": self.real_principal_available,
            "measured_sid": self.measured_sid,
            "measured_integrity": self.measured_integrity,
            "restricted_sid_count": self.restricted_sid_count,
        }


@dataclass(frozen=True)
class SpawnContext:
    launch_id: str
    grant_id: str
    attempt_id: str
    host_instance_id: str
    execution_mode: str
    isolation_claim: str
    timeout_seconds: int
    job_kill_on_close: bool = True


class SpawnControl(ABC):
    observation: ProcessObservation
    pid: int
    stdout_path: str
    stderr_path: str

    @abstractmethod
    def wait(self, timeout_seconds: float | None = None) -> ExitStatus:
        ...

    @abstractmethod
    def terminate_tree(self, reason: str) -> None:
        ...

    @abstractmethod
    def tree_state(self) -> tuple[int, bool, str]:
        ...

    @abstractmethod
    def close(self) -> None:
        ...

    def has_live_process(self) -> bool:
        active, _, _ = self.tree_state()
        return active > 0


class ProcessBackend(ABC):
    backend_id: str = "base"
    platform: str = "unknown"

    @abstractmethod
    def probe(self) -> BackendCapability:
        ...

    @abstractmethod
    def measure_host_identity(self) -> dict:
        """Return measured {sid, integrity, token_type, session, appcontainer,
        restricted_sid_count, username, platform}."""

    @abstractmethod
    def resolve_executor(self, mode: str, account: str | None = None) -> dict:
        """Return measured executor identity for the requested mode.

        ``principal_source`` must be a measured source; ``account_exists`` is
        derived from the OS, never from configuration.
        """

    @abstractmethod
    def spawn(self, binding, *, context: SpawnContext, stdout_path: str,
              stderr_path: str, work_dir: str) -> SpawnControl:
        ...

    def isolation_evidence(self, mode: str, account: str | None = None) -> Any:
        from ..isolation import IsolationEvidence
        cap = self.probe()
        host = self.measure_host_identity()
        executor = self.resolve_executor(mode, account)
        return IsolationEvidence(
            platform=self.platform,
            host_sid=host["sid"],
            executor_sid=executor["sid"],
            principal_source=executor["principal_source"],
            account_exists=executor["account_exists"],
            job_lifecycle_supported=(cap.supported if self.platform == "windows" else None),
            job_object_assigned=None,
            job_limit_flags=None,
            job_active_limit=None,
            cgroup_lifecycle_supported=(
                cap.supported if self.platform == "linux"
                and cap.lifecycle_control.startswith("CGROUP") else None),
            process_tree_supported=(
                cap.supported if self.platform == "linux"
                and cap.lifecycle_control == "PROCESS_GROUP" else None),
            cgroup_attached=None,
            cgroup_path=None,
            token_restricted_sid_count=executor.get("restricted_sid_count"),
            integrity_level=executor.get("integrity"),
            filesystem_boundary="NOT_VERIFIED",
            filesystem_evidence_sha256=None,
            network_boundary="NOT_VERIFIED",
            network_evidence_sha256=None,
            evidence_source="OS_MEASURED",
            test_only=(mode != "LOCAL_TRUSTED_OWNER"),
        )
