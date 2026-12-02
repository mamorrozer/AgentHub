"""Stable RC2 component interfaces for TASK26/27/28 integration.

These are *contracts*, not a new security boundary.  They name the existing
Host/Authority/Reviewer/Worker components so later tasks can compose them
without importing each other's internals.

Every bundle built here is explicitly ``TEST_ONLY``: the synthetic factory
cannot issue a production launch fact or a production acceptance commitment.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

HOST_INTERFACE = "AH-HOST-INTERFACE/1"
AUTHORITY_INTERFACE = "AH-AUTHORITY-INTERFACE/1"
REVIEWER_INTERFACE = "AH-REVIEWER-INTERFACE/1"
WORKER_INTERFACE = "AH-WORKER-INTERFACE/1"


@runtime_checkable
class HostInterface(Protocol):
    """Authoritative Host facts: grants, launch facts, outcome facts."""

    def authoritative_binding(self, *, plan_id: str, step_id: str,
                              run_id: str, attempt_id: str) -> tuple[Any, dict]:
        ...

    def verify(self, envelope: dict, attestation: dict, *, plan_id: str,
               step_id: str, run_id: str, attempt_id: str) -> Any:
        ...


@runtime_checkable
class AuthorityInterface(Protocol):
    """Verifier + Gate: verify signed evidence, decide the business submission."""

    def verify(self, envelope_bytes: bytes, **kwargs) -> dict:
        ...

    def project(self, verified: dict, *, by: str, reason: str, **kwargs) -> Any:
        ...


@runtime_checkable
class ReviewerInterface(Protocol):
    """Service-derived signed review conclusions and raw evidence verification."""

    def submit_review(self, request_json: bytes, review_evidence_path: str, *,
                      now=None) -> dict:
        ...


@runtime_checkable
class WorkerInterface(Protocol):
    """Execution surface used by PlanRunner (unified adapter contract)."""

    def execute(self, *args, **kwargs) -> Any:
        ...


@dataclass(frozen=True)
class InterfaceBundle:
    schema: str
    test_only: bool
    production_launch_facts: bool
    host: HostInterface
    authority: AuthorityInterface
    reviewer: ReviewerInterface
    worker: WorkerInterface

    def describe(self) -> dict:
        return {
            "schema": self.schema,
            "test_only": self.test_only,
            "production_launch_facts": self.production_launch_facts,
            "host": HOST_INTERFACE,
            "authority": AUTHORITY_INTERFACE,
            "reviewer": REVIEWER_INTERFACE,
            "worker": WORKER_INTERFACE,
            "production_gate_open": False,
        }


def build_test_only_interfaces(*, host, authority, reviewer, worker) -> InterfaceBundle:
    """Build a TEST_ONLY bundle and refuse production launch/accept claims."""
    for name, component in (("host", host), ("authority", authority),
                            ("reviewer", reviewer), ("worker", worker)):
        if component is None:
            raise ValueError("missing %s component" % name)
    production_flag = bool(getattr(authority, "production_mode", False)) or \
        bool(getattr(authority, "sealed_config", None)) or \
        bool(getattr(host, "production_mode", False))
    if production_flag:
        raise ValueError(
            "SYNTHETIC_INTERFACE_FORBIDDEN: a TEST_ONLY bundle cannot wrap "
            "production authorities")
    if not isinstance(reviewer, ReviewerInterface) or "submit_review" not in dir(reviewer):
        raise TypeError("reviewer component does not expose the RC2 submit_review contract")
    return InterfaceBundle(
        schema="AH-INTERFACE-BUNDLE/1", test_only=True,
        production_launch_facts=False,
        host=host, authority=authority, reviewer=reviewer, worker=worker)
