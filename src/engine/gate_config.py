"""Sealed production configuration and TEST_ONLY configuration.

A SealedConfig is a code-level container, not an OS security boundary. Real
owner/ACL verification is A6.2 work; A6.1-R2 hard-codes production
qualification to false and never upgrades a MOCK_PASS to REAL_PASS.

A6.1-R1 added a separate TestOnlyConfig type. A6.1-R2 strengthens both:

* eligibility no longer comes from the deployment lock's booleans — it comes
  from ``os_identity.qualification``, whose stage gate is closed;
* the trust-anchor set covers all nine resources plus the Host key, and every
  anchor is checked for absolute spelling, symlink/junction/alias redirection
  and file identity;
* an anchor that cannot be verified is reported as unverified, never assumed.
"""
from __future__ import annotations

import copy
import os
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from os_identity import fs_identity
from os_identity.errors import A6Error
from os_identity.pins import Pins, load_deployment_lock, load_test_only_lock
from os_identity.qualification import QualificationAuthority, QualificationResult

_SEAL = object()
_TEST_SEAL = object()

# The full sealed anchor set. Production must not accept a subset: a run that
# misses the Ledger DB or the Host pin has no verifiable trust root.
TRUST_ANCHOR_NAMES = (
    "plan_db", "ledger_db", "artifact_store", "evidence_root",
    "reviewer_db", "reviewer_key_path", "reviewer_service_key_id",
    "inbox_db", "copy_store", "host_key_path", "host_key_id",
)
_PATH_ANCHORS = (
    "plan_db", "ledger_db", "artifact_store", "evidence_root", "reviewer_db",
    "reviewer_key_path", "inbox_db", "copy_store", "host_key_path",
)
# evidence_root legitimately defaults to the artifact root; every other pair
# must name a distinct resource.
_DISTINCT_ANCHORS = tuple(name for name in _PATH_ANCHORS if name != "evidence_root")


def _deep_freeze(value):
    """Detached, recursively immutable snapshot of a JSON-like config value.

    A loaded SealedConfig must not change when a caller mutates the dict it
    read from disk (or any nested dict/list).  Lists become tuples so no
    element can be replaced through a saved reference.
    """
    if isinstance(value, MappingProxyType):
        return value
    if isinstance(value, dict):
        return MappingProxyType({key: _deep_freeze(item)
                                 for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_deep_freeze(item) for item in value)
    return copy.deepcopy(value)


def _normal_path(value: str | Path) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(str(value))))


def _same_path(left: str | Path, right: str | Path) -> bool:
    """String comparison first, then real file identity when both exist."""
    if _normal_path(left) == _normal_path(right):
        return True
    try:
        return fs_identity.same_file(left, right)
    except A6Error:
        return False


@dataclass(frozen=True)
class SealedConfig:
    """Production configuration. Only ``load`` can construct it."""

    path: str
    config_sha256: str
    lock: Mapping[str, Any]
    pins: Pins
    acl_verified: bool = False
    production_eligible: bool = False
    test_only: bool = False
    qualification: QualificationResult | None = None
    declared_production_eligible: bool = False
    declared_acl_verified: bool = False
    _seal: object = None

    def __post_init__(self):
        if self._seal is not _SEAL:
            raise A6Error("SEALED_CONFIG_REQUIRED",
                          "SealedConfig must be created via load()")
        frozen = _deep_freeze(self.lock)
        object.__setattr__(self, "lock", frozen)
        if getattr(self.pins, "lock", None) is not frozen:
            object.__setattr__(self, "pins", Pins(frozen))
        if self.test_only:
            raise A6Error("SEALED_CONFIG_NOT_ALLOWED",
                          "SealedConfig cannot be a TEST_ONLY config")
        if self.production_eligible:
            # Defence in depth: nothing may construct an eligible config while
            # the qualification stage gate is closed.
            if self.qualification is None or not self.qualification.qualified:
                raise A6Error("PRODUCTION_NOT_QUALIFIED",
                              "eligibility requires a qualified authority result")

    @classmethod
    def load(cls, path: str | Path, now) -> "SealedConfig":
        lock, digest = load_deployment_lock(path, now)
        # A6.1-R2: the lock's booleans are evidence of intent, not authority.
        declared_eligible = lock.get("production_eligible") is True
        declared_acl = lock.get("acl_verified") is True
        result = QualificationAuthority.evaluate(lock, config_sha256=digest)
        eligible = bool(result.qualified)
        acl_verified = bool(declared_acl
                            and QualificationAuthority.acl_verification_available())
        frozen = _deep_freeze(lock)
        return cls(str(path), digest, frozen, Pins(frozen), acl_verified,
                   eligible, False, result, declared_eligible, declared_acl, _SEAL)

    @property
    def reviewer_service_key_id(self) -> str:
        return self.lock["reviewer_services"][0]["key_id"]

    def host_pin(self) -> dict:
        return self.pins.host()

    def host_public_key(self):
        """Host key from the sealed pin — never from the caller."""
        from os_identity.protocol import Ed25519Box
        return Ed25519Box.load_public(self.host_pin()["public_key_b64url"])

    def require_production_eligible(self) -> None:
        if not self.production_eligible:
            reason = (self.qualification.reason_code if self.qualification
                      else "NO_QUALIFICATION_RESULT")
            raise A6Error("PRODUCTION_NOT_ELIGIBLE",
                          f"A6.1-R2 configuration is not production eligible ({reason})")
        # Even a forced ``production_eligible=True`` on the dataclass is not
        # enough: qualification is evaluated again, live, from the lock.
        live = QualificationAuthority.evaluate(self.lock,
                                               config_sha256=self.config_sha256)
        if not live.qualified:
            raise A6Error("PRODUCTION_NOT_ELIGIBLE",
                          "live qualification is closed (%s)" % live.reason_code,
                          "live_qualification")

    def require_acl_verified(self) -> None:
        if not self.acl_verified:
            raise A6Error("PRIVATE_KEY_ACL_UNVERIFIED",
                          "owner/ACL verification is only available in A6.2")

    def path_for(self, name: str) -> str:
        if name not in self.lock["paths"]:
            raise A6Error("REVIEWER_DB_PATH_NOT_PINNED", f"path {name} is not pinned")
        return self.lock["paths"][name]

    def evidence_root_path(self) -> str:
        return self.lock["paths"].get("evidence_root") or self.path_for("artifact_store")


@dataclass(frozen=True)
class TestOnlyConfig:
    """Separate TEST_ONLY configuration. Never accepted as production proof."""

    path: str
    config_sha256: str
    lock: Mapping[str, Any]
    pins: Pins
    test_only: bool = True
    production_eligible: bool = False
    acl_verified: bool = False
    _seal: object = None

    def __post_init__(self):
        if self._seal is not _TEST_SEAL:
            raise A6Error("TEST_ONLY_CONFIG_MISMATCH",
                          "TestOnlyConfig must be created via load()")
        frozen = _deep_freeze(self.lock)
        object.__setattr__(self, "lock", frozen)
        if getattr(self.pins, "lock", None) is not frozen:
            object.__setattr__(self, "pins", Pins(frozen))
        if self.test_only is not True:
            raise A6Error("TEST_ONLY_CONFIG_MISMATCH",
                          "TestOnlyConfig must carry test_only=True")
        if self.production_eligible:
            raise A6Error("TEST_ONLY_CONFIG_MISMATCH",
                          "TestOnlyConfig cannot be production eligible")

    @classmethod
    def load(cls, path: str | Path, now) -> "TestOnlyConfig":
        lock, digest = load_test_only_lock(path, now)
        frozen = _deep_freeze(lock)
        return cls(str(path), digest, frozen, Pins(frozen), True, False, False,
                   _TEST_SEAL)

    @property
    def reviewer_service_key_id(self) -> str:
        return self.lock["reviewer_services"][0]["key_id"]

    @property
    def test_only_root(self) -> str:
        return self.lock["test_only_root"]

    def host_pin(self) -> dict:
        return self.pins.host()

    def host_public_key(self):
        from os_identity.protocol import Ed25519Box
        return Ed25519Box.load_public(self.host_pin()["public_key_b64url"])

    def path_for(self, name: str) -> str:
        if name not in self.lock["paths"]:
            raise A6Error("REVIEWER_DB_PATH_NOT_PINNED", f"path {name} is not pinned")
        return self.lock["paths"][name]

    def evidence_root_path(self) -> str:
        return self.lock["paths"].get("evidence_root") or self.path_for("artifact_store")

    @property
    def allowed_submitter_sids(self) -> tuple[str, ...]:
        return tuple(self.lock.get("allowed_submitter_sids") or ())


def _expected_anchors(config) -> dict:
    return {
        "plan_db": config.path_for("plan_db"),
        "ledger_db": config.path_for("ledger_db"),
        "artifact_store": config.path_for("artifact_store"),
        "evidence_root": config.evidence_root_path(),
        "reviewer_db": config.path_for("reviewer_db"),
        "reviewer_key_path": config.path_for("reviewer_key"),
        "reviewer_service_key_id": config.reviewer_service_key_id,
        "inbox_db": config.path_for("inbox_db"),
        "copy_store": config.path_for("copy_store"),
        "host_key_path": config.path_for("attestor_key"),
        "host_key_id": config.host_pin()["key_id"],
    }


def derive_trust_anchors(config, *, plan_db=None, ledger_db=None,
                         artifact_store=None, evidence_root=None,
                         reviewer_db=None, pinned_service_key_path=None,
                         pinned_service_key_id=None, inbox_db=None,
                         copy_store=None, host_public_key=None,
                         host_key_id=None, require_verified=False) -> dict:
    """Return the full anchor set from a sealed config, rejecting overrides.

    In production the caller must not be able to point the gate at another
    PlanStore, Ledger, artifact root, reviewer DB, public key, inbox, copy
    store or Host key. Passing the config itself is allowed; passing a
    conflicting value is not.

    ``require_verified`` additionally demands that every path anchor is
    absolute, canonical (no symlink/junction/subst/8.3 alias) and has a stable
    file identity on this platform. Missing identity is a refusal, never an
    assumption.
    """
    if not isinstance(config, (SealedConfig, TestOnlyConfig)):
        raise A6Error("SEALED_CONFIG_REQUIRED",
                      "trust anchors require a sealed configuration object")
    expected = _expected_anchors(config)
    supplied = {
        "plan_db": plan_db,
        "ledger_db": ledger_db,
        "artifact_store": artifact_store,
        "evidence_root": evidence_root,
        "reviewer_db": reviewer_db,
        "reviewer_key_path": pinned_service_key_path,
        "reviewer_service_key_id": pinned_service_key_id,
        "inbox_db": inbox_db,
        "copy_store": copy_store,
        "host_key_id": host_key_id,
    }
    for name, value in supplied.items():
        if value is None:
            continue
        if name.endswith("key_id"):
            same = str(value) == str(expected[name])
        else:
            same = _same_path(value, expected[name])
        if not same:
            raise A6Error("TRUST_ANCHOR_OVERRIDE_REJECTED",
                          f"caller override for {name} conflicts with sealed config")
    if host_public_key is not None:
        from os_identity.protocol import Ed25519Box
        if str(Ed25519Box.key_id(host_public_key)) != str(expected["host_key_id"]):
            raise A6Error("TRUST_ANCHOR_OVERRIDE_REJECTED",
                          "caller Host key is not the pinned Host key")

    path_anchors = {name: expected[name] for name in _PATH_ANCHORS}
    audit = fs_identity.audit_paths(path_anchors, allow_missing=True)
    overlaps = fs_identity.pairwise_overlaps(
        {name: expected[name] for name in _DISTINCT_ANCHORS})
    if overlaps:
        raise A6Error("RESOURCE_IDENTITY_OVERLAP",
                      f"anchor names share one resource: {overlaps}",
                      "anchor_alias")
    if require_verified and not audit["verified"]:
        # Propagate the concrete identity failure (redirect, alias, relative
        # path) instead of flattening every cause into one generic code.
        causes = {audit["entries"][name].get("error_code")
                  for name in audit["unverified"]}
        causes.discard(None)
        if len(causes) == 1:
            only = next(iter(causes))
            if only != "FS_IDENTITY_UNVERIFIABLE":
                raise A6Error(only,
                              "anchor identity failed: %s"
                              % ", ".join(audit["unverified"]), "anchor_identity")
        raise A6Error("FS_IDENTITY_UNVERIFIABLE",
                      "unverified anchors: %s" % ", ".join(audit["unverified"]),
                      "anchor_unverified")
    anchors = dict(expected)
    anchors["_audit"] = audit
    anchors["_verified"] = bool(audit["verified"])
    anchors["_os_isolation"] = "NOT_VERIFIED"
    return anchors
