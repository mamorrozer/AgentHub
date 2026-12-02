"""Production qualification gate (A6.1-R2).

A6.1-R1 derived ``production_eligible`` from two booleans in the deployment
lock.  Anyone who can write a JSON file could therefore write
``production_eligible=true``, ``acl_verified=true``, recompute
``config_sha256`` and become "production eligible".

A6.1-R2 removes that derivation entirely:

* the stage gate below is a compile-time constant and is **False**;
* a provider interface exists for A6.2, but there is no default provider that
  returns success — an absent provider is itself a refusal;
* installing a provider requires a seal only the trusted authority can obtain;
* even with a provider installed, the stage gate is evaluated first, so a
  forged provider cannot open production in this stage.

The honest limitation: a caller who can execute arbitrary Python in this
process can monkeypatch module globals.  This is a code-level gate, not an OS
boundary.  A6.2 must add account/SID/ACL evidence; until then no code path may
claim REAL_PASS.
"""
from __future__ import annotations

import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Mapping

from .errors import A6Error

STAGE = "A6.1-R2"

# Hard-coded, intentionally not readable from the lock, the environment or a
# constructor argument.  A6.2 flips this only together with real OS evidence.
STAGE_QUALIFICATION_OPEN = False

_TRUSTED_INSTALLERS = frozenset({"trusted_acceptance", "os_identity.authority",
                                 "trust_boundary"})


@dataclass(frozen=True)
class QualificationResult:
    qualified: bool
    stage: str
    provider_id: str
    reason_code: str
    detail: str = ""
    config_sha256: str = ""
    evidence_sha256: str = ""

    def as_dict(self) -> dict:
        return {
            "qualified": self.qualified,
            "stage": self.stage,
            "provider_id": self.provider_id,
            "reason_code": self.reason_code,
            "detail": self.detail,
            "config_sha256": self.config_sha256,
            "evidence_sha256": self.evidence_sha256,
            "os_isolation_verified": False,
        }


def _refusal(reason: str, detail: str = "", config_sha256: str = "",
             provider_id: str = "NONE") -> QualificationResult:
    return QualificationResult(False, STAGE, provider_id, reason, detail,
                               config_sha256, "")


class QualificationProvider(ABC):
    """A6.2 interface. Must be backed by verifiable OS evidence."""

    provider_id = "UNSPECIFIED"

    @abstractmethod
    def qualify(self, lock: Mapping, config_sha256: str) -> QualificationResult:
        raise NotImplementedError


def installer_seal() -> object:
    """Hand the installation seal to a trusted authority module only."""
    caller = sys._getframe(1).f_globals.get("__name__")
    if caller not in _TRUSTED_INSTALLERS:
        raise A6Error("QUALIFICATION_PROVIDER_UNTRUSTED",
                      f"module {caller!r} may not install a qualification provider",
                      "installer_seal")
    return _INSTALL_SEAL


_INSTALL_SEAL = object()
_PROVIDER: QualificationProvider | None = None


class QualificationAuthority:
    """Single place that decides whether production qualification exists."""

    @staticmethod
    def install_provider(provider: QualificationProvider, *, seal: object) -> None:
        if seal is not _INSTALL_SEAL:
            raise A6Error("QUALIFICATION_PROVIDER_UNTRUSTED",
                          "qualification providers need the authority seal",
                          "bad_seal")
        if not isinstance(provider, QualificationProvider):
            raise A6Error("QUALIFICATION_PROVIDER_UNTRUSTED",
                          "provider must implement QualificationProvider",
                          "not_a_provider")
        if not isinstance(getattr(provider, "provider_id", None), str) \
                or not provider.provider_id.strip():
            raise A6Error("QUALIFICATION_PROVIDER_UNTRUSTED",
                          "provider must declare a provider_id", "no_provider_id")
        global _PROVIDER
        _PROVIDER = provider

    @staticmethod
    def installed_provider_id() -> str:
        return getattr(_PROVIDER, "provider_id", "NONE") if _PROVIDER else "NONE"

    @staticmethod
    def acl_verification_available() -> bool:
        """This stage never verifies owner/DACL/SID, so it stays False."""
        return False

    @staticmethod
    def evaluate(lock: Mapping, *, config_sha256: str = "") -> QualificationResult:
        if not STAGE_QUALIFICATION_OPEN:
            # First and unconditional: no provider, valid or forged, can move
            # this stage into production.
            return _refusal("STAGE_GATE_CLOSED",
                            "A6.1-R2 hard-codes production qualification to false",
                            config_sha256)
        if _PROVIDER is None:
            return _refusal("NO_TRUSTED_PROVIDER",
                            "no A6.2 authority provider is installed", config_sha256)
        result = _PROVIDER.qualify(lock, config_sha256)
        if not isinstance(result, QualificationResult):
            raise A6Error("QUALIFICATION_PROVIDER_UNTRUSTED",
                          "provider returned a non-QualificationResult", "result_type")
        if result.provider_id != _PROVIDER.provider_id:
            raise A6Error("QUALIFICATION_PROVIDER_UNTRUSTED",
                          "provider id mismatch", "provider_id")
        if result.qualified and (len(result.evidence_sha256) != 64
                                 or not result.config_sha256
                                 or result.config_sha256 != config_sha256):
            raise A6Error("QUALIFICATION_PROVIDER_UNTRUSTED",
                          "a qualified result must bind evidence and config hash",
                          "unbound_result")
        return result

    # ---- explicit test hooks (documented, still stage-gated) --------------
    @staticmethod
    def _force_provider_for_test(provider: QualificationProvider | None) -> None:
        """Install/clear a provider bypassing the seal.

        Only for negative tests: it proves that even a provider that always
        answers ``qualified=True`` cannot pass the stage gate.
        """
        global _PROVIDER
        _PROVIDER = provider
