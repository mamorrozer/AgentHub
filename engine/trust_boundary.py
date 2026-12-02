"""Three runtime entries and the checks that keep them apart (A6.1-R2).

``PRODUCTION``
    The only trusted runtime entry. It requires a SealedConfig whose
    qualification comes from the closed stage gate. Today it is always
    ``BLOCKED``; it is never silently replaced by a legacy path.

``ATTESTED_TEST_ONLY``
    An explicit TestOnlyConfig with its own root, keys, pins, databases and
    copy store. It produces TEST_ONLY tokens that can never satisfy a
    production dependency.

``LEGACY_REGRESSION``
    The historical A5 call shape. Reachable only when the caller spells out
    the acknowledgement string, and only so the 599 historical tests keep
    running. A production runtime must not fall back into it.

Also here: cross-config isolation checks (path/file identity, key reuse, pin
reuse, DB alias) and the guards that stop TEST_ONLY tokens or receipts from
being consumed as production evidence.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from gate_config import (SealedConfig, TestOnlyConfig, derive_trust_anchors)
from os_identity import fs_identity
from os_identity.errors import A6Error
from os_identity.qualification import QualificationAuthority, STAGE

ENTRY_PRODUCTION = "PRODUCTION"
ENTRY_TEST_ONLY = "ATTESTED_TEST_ONLY"
ENTRY_LEGACY = "LEGACY_REGRESSION"
LEGACY_ACKNOWLEDGEMENT = "LEGACY_REGRESSION_ONLY"

_PATH_NAMES = ("plan_db", "ledger_db", "artifact_store", "reviewer_db",
               "inbox_db", "copy_store", "reviewer_key", "attestor_key",
               "authority_key")
_SECTIONS = ("attestors", "reviewer_services", "authorities")


@dataclass(frozen=True)
class EntryDecision:
    kind: str
    status: str
    reason_code: str = ""
    detail: str = ""
    config: Any = None
    audit: dict = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return self.status == "READY"

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "status": self.status,
            "reason_code": self.reason_code,
            "detail": self.detail,
            "stage": STAGE,
            "os_isolation": "NOT_VERIFIED",
        }


# ------------------------------------------------------------------ entries
def resolve_production_entry(deployment_lock, now, **overrides) -> EntryDecision:
    """Load the production entry. Fail-closed by construction in this stage."""
    config = SealedConfig.load(deployment_lock, now)
    try:
        anchors = derive_trust_anchors(config, **overrides)
    except A6Error as exc:
        return EntryDecision(ENTRY_PRODUCTION, "BLOCKED", exc.code, exc.message,
                             config)
    result = QualificationAuthority.evaluate(config.lock,
                                             config_sha256=config.config_sha256)
    audit = {
        "declared_production_eligible": config.declared_production_eligible,
        "declared_acl_verified": config.declared_acl_verified,
        "derived_production_eligible": config.production_eligible,
        "qualification": result.as_dict(),
        "anchors_verified": anchors["_verified"],
        "anchor_unverified": anchors["_audit"]["unverified"],
        "os_isolation": "NOT_VERIFIED",
    }
    if not result.qualified:
        return EntryDecision(ENTRY_PRODUCTION, "BLOCKED",
                             "PRODUCTION_NOT_QUALIFIED", result.detail,
                             config, audit)
    return EntryDecision(ENTRY_PRODUCTION, "READY", config=config, audit=audit)


def resolve_test_only_entry(lock_path, now, *,
                            production_config: SealedConfig | None = None
                            ) -> EntryDecision:
    config = TestOnlyConfig.load(lock_path, now)
    audit: dict[str, Any] = {"isolated": True, "stage": STAGE}
    if production_config is not None:
        audit = assert_config_isolation(production_config, config)
    return EntryDecision(ENTRY_TEST_ONLY, "READY", config=config, audit=audit)


def legacy_entry(*, acknowledgement: str) -> EntryDecision:
    if acknowledgement != LEGACY_ACKNOWLEDGEMENT:
        raise A6Error("LEGACY_ENTRY_FORBIDDEN",
                      "legacy entry needs the explicit regression acknowledgement",
                      "no_acknowledgement")
    return EntryDecision(ENTRY_LEGACY, "READY",
                         detail="historical A5 regression surface; TEST_ONLY only")


def require_production_entry(runner) -> None:
    """CLI/dispatcher gate: the runtime must be a qualified production entry."""
    kind = getattr(runner, "entry_kind", "UNCLASSIFIED")
    if kind != ENTRY_PRODUCTION:
        raise A6Error("PRODUCTION_ENTRY_BLOCKED",
                      f"production ACCEPT requires the production entry, got {kind}",
                      "entry_kind")
    config = getattr(runner, "sealed_config", None)
    if not isinstance(config, SealedConfig):
        raise A6Error("PRODUCTION_ENTRY_BLOCKED",
                      "production entry is not bound to a SealedConfig",
                      "no_sealed_config")
    result = QualificationAuthority.evaluate(config.lock,
                                             config_sha256=config.config_sha256)
    if not result.qualified:
        raise A6Error("PRODUCTION_ENTRY_BLOCKED",
                      f"production qualification is closed: {result.reason_code}",
                      result.reason_code)
    config.require_production_eligible()


# --------------------------------------------------------------- isolation
def _key_material(lock: dict) -> dict[str, set]:
    out: dict[str, set] = {}
    for section in _SECTIONS:
        for entry in lock.get(section) or []:
            out.setdefault(entry.get("key_id"), set()).add(section)
    return out


def _raw_keys(lock: dict) -> set[str]:
    values = set()
    for section in _SECTIONS:
        for entry in lock.get(section) or []:
            if isinstance(entry.get("public_key_b64url"), str):
                values.add(entry["public_key_b64url"])
    return values


def assert_config_isolation(production: SealedConfig,
                            test_only: TestOnlyConfig) -> dict:
    """Reject any resource-level overlap between production and TEST_ONLY.

    Path strings are compared first, then real file identity for resources
    that exist. The check never claims OS isolation: it only proves the two
    configurations do not *name or resolve to* the same objects.
    """
    if not isinstance(production, SealedConfig):
        raise A6Error("SEALED_CONFIG_REQUIRED", "production side must be SealedConfig")
    if not isinstance(test_only, TestOnlyConfig):
        raise A6Error("TEST_ONLY_CONFIG_MISMATCH",
                      "TEST_ONLY side must be TestOnlyConfig")
    report = {"path_pairs_checked": 0, "key_ids_checked": 0,
              "same_config_sha256": production.config_sha256 == test_only.config_sha256,
              "os_isolation": "NOT_VERIFIED"}
    if report["same_config_sha256"]:
        raise A6Error("TEST_ONLY_CONFIG_MISMATCH",
                      "TEST_ONLY and production config share one digest",
                      "same_config")

    prod_paths, test_paths = production.lock["paths"], test_only.lock["paths"]
    for test_name in _PATH_NAMES:
        if test_name not in test_paths:
            continue
        for prod_name in _PATH_NAMES:
            if prod_name not in prod_paths:
                continue
            report["path_pairs_checked"] += 1
            left, right = prod_paths[prod_name], test_paths[test_name]
            try:
                same = fs_identity.same_file(left, right)
            except A6Error:
                same = os.path.normcase(os.path.abspath(left)) == \
                    os.path.normcase(os.path.abspath(right))
            if not same:
                continue
            if test_name in ("plan_db", "ledger_db", "reviewer_db", "inbox_db"):
                raise A6Error("DB_ALIAS_REJECTED",
                              f"TEST_ONLY {test_name} aliases production {prod_name}",
                              "cross_config_db")
            raise A6Error("CROSS_CONFIG_PATH_OVERLAP",
                          f"TEST_ONLY {test_name} aliases production {prod_name}",
                          "cross_config_path")

    prod_root = production.path_for("artifact_store")
    test_root = test_only.test_only_root
    if fs_identity.contains(prod_root, test_root) or fs_identity.contains(test_root, prod_root):
        raise A6Error("TEST_ONLY_RESOURCE_REUSE",
                      "the TEST_ONLY root and the production artifact root are nested",
                      "nested_root")

    prod_keys, test_keys = _key_material(production.lock), _key_material(test_only.lock)
    for kid in sorted(set(prod_keys) & set(test_keys)):
        report["key_ids_checked"] += 1
        if prod_keys[kid] == test_keys[kid]:
            raise A6Error("KEY_REUSE_REJECTED",
                          f"key {kid} is pinned in both configurations", "same_key_id")
        raise A6Error("PIN_REUSE_REJECTED",
                      f"pin {kid} is reused under another role "
                      f"({sorted(prod_keys[kid])} vs {sorted(test_keys[kid])})",
                      "same_pin_other_role")
    if _raw_keys(production.lock) & _raw_keys(test_only.lock):
        raise A6Error("KEY_REUSE_REJECTED",
                      "the same public key is pinned in both configurations",
                      "same_public_key")

    prod_pins = {key: value for section in _SECTIONS
                 for key, value in ((production.lock[section][0]["key_id"],
                                     section),)}
    test_pins = {key: value for section in _SECTIONS
                 for key, value in ((test_only.lock[section][0]["key_id"],
                                     section),)}
    for kid in set(prod_pins) & set(test_pins):
        raise A6Error("PIN_REUSE_REJECTED",
                      f"pin {kid} is reused across configurations", "same_pin")
    report["isolated"] = True
    return report


# ------------------------------------------------------- consumption guards
def require_production_token(token, *, expected_config_sha256=None,
                             expected_consumer_id=None,
                             expected_gate_id=None,
                             expected_state_version=None) -> None:
    """A TEST_ONLY projection token can never be a production dependency.

    A token that merely says ``purpose=PRODUCTION`` is not enough (NF-05):
    the token must carry the exact configuration digest, consumer identity,
    PRODUCTION namespace and a positive durable state version, and every
    caller that knows those values must compare them.
    """
    from acceptance_provenance import ProjectionToken
    if not isinstance(token, ProjectionToken):
        raise A6Error("NOT_OS_VERIFIED", "a verifier token is required", "no_token")
    if getattr(token, "purpose", None) != "PRODUCTION" \
            or getattr(token, "identity_level", None) != "OS_VERIFIED":
        raise A6Error("TEST_ONLY_ARTIFACT_REJECTED",
                      "TEST_ONLY token cannot satisfy a production dependency",
                      "token_test_only")
    config_sha256 = getattr(token, "config_sha256", None)
    if not isinstance(config_sha256, str) or len(config_sha256) != 64 \
            or any(ch not in "0123456789abcdef" for ch in config_sha256):
        raise A6Error("TOKEN_BINDING_MISSING",
                      "production token must bind a configuration SHA-256", "no_config")
    consumer_id = getattr(token, "consumer_id", None)
    if not isinstance(consumer_id, str) or not consumer_id.strip():
        raise A6Error("TOKEN_BINDING_MISSING",
                      "production token must bind a consumer identity", "no_consumer")
    if getattr(token, "namespace", None) != "PRODUCTION":
        raise A6Error("TOKEN_NAMESPACE_MISMATCH",
                      "production token namespace must be PRODUCTION", "namespace")
    state_version = getattr(token, "state_version", None)
    if isinstance(state_version, bool) or not isinstance(state_version, int) \
            or state_version <= 0:
        raise A6Error("TOKEN_STATE_INVALID",
                      "production token must bind a positive state version", "state")
    if expected_config_sha256 is not None \
            and config_sha256 != expected_config_sha256:
        raise A6Error("TOKEN_CONFIG_MISMATCH",
                      "production token binds another configuration", "config")
    if expected_consumer_id is not None \
            and consumer_id != expected_consumer_id:
        raise A6Error("TOKEN_CONSUMER_MISMATCH",
                      "production token binds another consumer", "consumer")
    if expected_gate_id is not None:
        gate_id = getattr(token, "gate_id", None)
        if not isinstance(gate_id, str) or not gate_id:
            raise A6Error("TOKEN_BINDING_MISSING",
                          "production token must bind a gate identity", "no_gate")
        if gate_id != expected_gate_id:
            raise A6Error("TOKEN_GATE_MISMATCH",
                          "production token binds another gate", "gate")
    if expected_state_version is not None:
        if isinstance(expected_state_version, bool) or not isinstance(
                expected_state_version, int) or expected_state_version <= 0:
            raise A6Error("TOKEN_STATE_INVALID",
                          "expected state version must be a positive integer", "state")
        if state_version != expected_state_version:
            raise A6Error("TOKEN_STATE_MISMATCH",
                          "production token binds another durable state version", "state")


def require_production_receipt(receipt: dict) -> None:
    """Receipts written from TEST_ONLY envelopes are not production evidence."""
    if not isinstance(receipt, dict):
        raise A6Error("NOT_OS_VERIFIED", "receipt must be a mapping", "no_receipt")
    if receipt.get("purpose") != "PRODUCTION" \
            or receipt.get("identity_level") != "OS_VERIFIED":
        raise A6Error("TEST_ONLY_ARTIFACT_REJECTED",
                      "TEST_ONLY receipt cannot satisfy a production dependency",
                      "receipt_test_only")


def stage_report() -> dict:
    return {
        "stage": STAGE,
        "production_entry": "BLOCKED",
        "production_eligible": False,
        "qualification_provider": QualificationAuthority.installed_provider_id(),
        "acl_verification_available": QualificationAuthority.acl_verification_available(),
        "os_isolation": "NOT_VERIFIED",
        "real_pass_claimed": False,
    }
