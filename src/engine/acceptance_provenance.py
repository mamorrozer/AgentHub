"""Capability objects shared by the trusted acceptance verifier and PlanStore.

``PlanStore`` must never project an outbox record supplied as a plain dict:
that was attack A03/A10 in the A3.1 red team (a forged outbox became
``ACCEPTED``).  The projection API therefore requires a ``ProjectionToken``
minted only by ``trusted_acceptance`` after it has verified the service
signature AND re-read every authoritative binding.

Python cannot make this an OS boundary.  The token is a defence against
accidental or naive API misuse inside one process; the actual trust boundary is
the separately operated reviewer service and the pinned public key file.
"""
from __future__ import annotations

import hashlib
import json
import sys

_MINT_CALLER = "trusted_acceptance"
_ISSUED = set()


class ProjectionTokenError(PermissionError):
    """A caller tried to project without a verifier-issued token."""


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


class ProjectionToken:
    """Proof object: 'trusted_acceptance verified this exact projection'."""

    __slots__ = (
        "outbox_id", "review_id", "envelope_sha256", "issuer", "key_id",
        "audience", "reviewer_subject", "producer_subject", "conclusion",
        "plan_id", "step_id", "attempt_id", "run_id", "plan_sha256",
        "prompt_sha256", "artifact_sha256", "artifact_copy_path",
        "artifact_copy_sha256", "review_evidence_sha256", "finding_set_sha256",
        "remediation_sha256", "revalidation_evidence_sha256", "nonce",
        "purpose", "identity_level", "service_instance", "verified_at",
        "ledger_run_state", "synthetic_run", "config_sha256", "consumer_id",
        "namespace", "state_version",
        # Authoritative Host-fact binding (empty for the legacy A6 replay path
        # that never touches a Host Fact Store).
        "grant_id", "grant_sha256", "grant_signed_sha256",
        "launch_fact_sha256", "outcome_fact_sha256", "authority_binding_sha256",
        "host_instance_id", "host_key_id", "grant_consumed_at",
        "grant_consumer_id", "launch_id", "executor_pid",
        "process_start_time_utc", "attestation_sha256",
        "reviewer_evidence_sha256", "reviewer_evidence_signer_key_id",
        # RC2: complete signed-evidence binding.
        "attestation_copy_path", "reviewer_evidence_path", "reviewer_evidence_size",
        "review_conclusion_sha256", "review_conclusion_path",
        "review_policy_sha256", "gate_id",
        "_seal",
    )

    def __init__(self, *, _seal, **fields):
        if _seal is not _SEAL:
            raise ProjectionTokenError("projection token must be minted by the verifier")
        defaults = {"config_sha256": "", "consumer_id": "", "namespace": "",
                    "state_version": 0, "grant_id": "", "grant_sha256": "",
                    "grant_signed_sha256": "", "launch_fact_sha256": "",
                    "outcome_fact_sha256": "", "authority_binding_sha256": "",
                    "host_instance_id": "", "host_key_id": "",
                    "grant_consumed_at": "", "grant_consumer_id": "",
                    "launch_id": "", "executor_pid": 0,
                    "process_start_time_utc": "", "attestation_sha256": "",
                    "reviewer_evidence_sha256": "",
                    "reviewer_evidence_signer_key_id": "",
                    "attestation_copy_path": "", "reviewer_evidence_path": "",
                    "reviewer_evidence_size": 0,
                    "review_conclusion_sha256": "", "review_conclusion_path": "",
                    "review_policy_sha256": "", "gate_id": ""}
        for name, value in defaults.items():
            object.__setattr__(self, name, fields.get(name, value))
        for name, value in fields.items():
            object.__setattr__(self, name, value)
        object.__setattr__(self, "_seal", True)

    def __setattr__(self, name, value):
        if getattr(self, "_seal", False):
            raise AttributeError("projection tokens are immutable")
        object.__setattr__(self, name, value)

    def as_dict(self):
        return {name: getattr(self, name) for name in self.__slots__ if name != "_seal"}

    def binding_sha256(self):
        return hashlib.sha256(canonical_json(self.as_dict()).encode("utf-8")).hexdigest()


_SEAL = object()


def _mint_projection_token(**fields):
    """Internal: only ``trusted_acceptance`` may call this."""
    caller = sys._getframe(1).f_globals.get("__name__")
    if caller != _MINT_CALLER:
        raise ProjectionTokenError(
            "TOKEN_MINT_DENIED: only the trusted acceptance verifier mints projection tokens")
    required = ("outbox_id", "review_id", "envelope_sha256", "issuer", "key_id",
                "audience", "reviewer_subject", "producer_subject", "conclusion",
                "plan_id", "step_id", "attempt_id", "run_id", "plan_sha256",
                "prompt_sha256", "artifact_sha256", "artifact_copy_sha256",
                "review_evidence_sha256", "finding_set_sha256", "nonce",
                "purpose", "identity_level", "verified_at")
    missing = [name for name in required if not fields.get(name)]
    if missing:
        raise ProjectionTokenError("projection token is missing %s" % ", ".join(missing))
    token = ProjectionToken(_seal=_SEAL, **fields)
    _ISSUED.add(id(token))
    return token


def is_trusted_projection(token):
    """Return True only for a live token minted by the verifier.

    SECURITY NOTE (P0-05): this object registry is a *defence in depth* against
    accidental API misuse inside one process.  It is NOT a production identity
    credential: a Python module name, a call stack or an ``id()`` registry can
    never prove identity across processes or restarts.  The production-grade
    credential is the verifier's signed receipt, whose ``authority_binding_sha256``
    and Host-fact digests can be re-verified against the Host Fact Store by any
    independent consumer.
    """
    return isinstance(token, ProjectionToken) and id(token) in _ISSUED and getattr(token, "_seal", False)
