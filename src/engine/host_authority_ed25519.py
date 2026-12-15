"""A6.1 Ed25519 adapter for the TASK 09 SignatureBox/Verifier interface.

TASK 09's RSA backend is explicitly TEST_ONLY. Production A6.2 is expected to
replace it with the A6.1 Ed25519 implementation behind the same sign/verify
surface. This module is that adapter.

Environment reality: the A6.1 ``Ed25519Box`` lives in
``src/os_identity/protocol.py`` and imports ``cryptography``. That package is
not installed in this workspace, so the adapter is wired but not executable
here. Per TASK 12 section C we therefore keep the namespace TEST_ONLY, mark
the production provider BLOCKED, and never create or read a production key.
"""
from __future__ import annotations

from typing import Any

from host_authority.errors import A6AuthorityError

TEST_ONLY = "TEST_ONLY"
PRODUCTION = "PRODUCTION"
PROVIDER_UNAVAILABLE = "ED25519_PROVIDER_UNAVAILABLE"
PRODUCTION_DEPENDENCY_UNSATISFIED = "PRODUCTION_DEPENDENCY_UNSATISFIED"

# TASK 09 and A6.1 use the same domain-separation prefixes for these objects.
SUPPORTED_DOMAINS = ("LAUNCH_GRANT", "LAUNCH_FACT", "OUTCOME_FACT")


def _load_a6_box():
    """Return the A6.1 Ed25519Box, or None when its provider is unavailable."""
    try:
        from os_identity.protocol import Ed25519Box  # type: ignore
    except (ImportError, ModuleNotFoundError):
        return None
    return Ed25519Box


def provider_status() -> dict:
    box = _load_a6_box()
    available = box is not None
    return {
        "adapter": "A6.1 Ed25519Box -> TASK 09 SignatureBox/Verifier",
        "namespace": TEST_ONLY,
        "test_only_adapter_wired": True,
        "ed25519_provider_available": available,
        "reason_code": None if available else PROVIDER_UNAVAILABLE,
        "detail": (
            "A6.1 Ed25519Box importable" if available else
            "cryptography package is not installed; A6.1 Ed25519Box cannot be loaded"
        ),
        "production_provider": "BLOCKED",
        "production_eligible": False,
        "production_key_created": False,
        "production_key_read": False,
        "supported_domains": list(SUPPORTED_DOMAINS),
    }


def generate_test_only_keypair() -> Any:
    """Generate an A6.1 TEST_ONLY Ed25519 key; never a production key."""
    box = _load_a6_box()
    if box is None:
        raise A6AuthorityError(PROVIDER_UNAVAILABLE,
                               "A6.1 Ed25519 provider is unavailable; no key was created")
    return box.generate_test_only_key()


def sign(obj: dict, domain: str, private_key: Any, signature_field: str) -> dict:
    """Sign through the A6.1 Ed25519 TEST_ONLY implementation."""
    if domain not in SUPPORTED_DOMAINS:
        raise A6AuthorityError("FACT_SCHEMA", f"unsupported signing domain: {domain}")
    box = _load_a6_box()
    if box is None:
        raise A6AuthorityError(PROVIDER_UNAVAILABLE, "A6.1 Ed25519 provider is unavailable")
    return box.sign(obj, domain, private_key, signature_field)


def verify(signed_obj: dict, domain: str, public_key: Any,
           signature_field: str, error_code: str) -> dict:
    """Verify through the A6.1 Ed25519 TEST_ONLY implementation."""
    if domain not in SUPPORTED_DOMAINS:
        raise A6AuthorityError("FACT_SCHEMA", f"unsupported signing domain: {domain}")
    box = _load_a6_box()
    if box is None:
        raise A6AuthorityError(PROVIDER_UNAVAILABLE, "A6.1 Ed25519 provider is unavailable")
    return box.verify(signed_obj, domain, public_key, signature_field, error_code)


def require_production_provider() -> Any:
    """There is no production provider; this always fails closed."""
    raise A6AuthorityError(
        PRODUCTION_DEPENDENCY_UNSATISFIED,
        "no production Ed25519 provider, OS identity or key isolation is available",
    )


def assert_test_only_never_satisfies_production() -> bool:
    status = provider_status()
    return status["namespace"] == TEST_ONLY and not status["production_eligible"]
