"""Explicit execution tiers; local owner consent never implies isolation."""

from __future__ import annotations

from enum import Enum


class ExecutionTier(str, Enum):
    TEST_ONLY = "TEST_ONLY"
    LOCAL_TRUSTED_OWNER = "LOCAL_TRUSTED_OWNER"
    REAL_LOW_PRIVILEGE = "REAL_LOW_PRIVILEGE"


def parse_execution_tier(value) -> ExecutionTier:
    if isinstance(value, ExecutionTier):
        return value
    try:
        return ExecutionTier(str(getattr(value, "value", value)))
    except (ValueError, TypeError) as exc:
        raise ValueError("EXECUTION_TIER_INVALID: explicit known execution tier required") from exc


def tier_contract(value) -> dict:
    tier = parse_execution_tier(value)
    if tier is ExecutionTier.TEST_ONLY:
        return {
            "execution_tier": tier.value,
            "execution_mode": "TEST_ONLY",
            "test_only": True,
            "production_eligible": False,
            "not_a_sandbox": False,
            "requires_external_ready_attestation": False,
            "requires_launch_fact_verification": False,
        }
    if tier is ExecutionTier.LOCAL_TRUSTED_OWNER:
        return {
            "execution_tier": tier.value,
            "execution_mode": tier.value,
            "test_only": False,
            "production_eligible": False,
            "not_a_sandbox": True,
            "requires_external_ready_attestation": False,
            "requires_launch_fact_verification": True,
        }
    return {
        "execution_tier": tier.value,
        "execution_mode": tier.value,
        "test_only": False,
        "production_eligible": True,
        "not_a_sandbox": False,
        "requires_external_ready_attestation": True,
        "requires_launch_fact_verification": True,
    }


__all__ = ["ExecutionTier", "parse_execution_tier", "tier_contract"]
