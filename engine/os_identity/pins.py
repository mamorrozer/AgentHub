"""Deployment lock parsing and pin validation for A6.1."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import A6Error
from .protocol import (b64url_decode_strict, canonical_json_bytes, parse_json_strict,
                       sha256_hex)

REQUIRED_PATHS = {
    "plan_db", "ledger_db", "artifact_store", "reviewer_db", "inbox_db",
    "copy_store", "reviewer_key", "attestor_key", "authority_key",
}
REQUIRED_TEST_ONLY = {"root", "db", "key_namespace", "pin_set"}


def parse_utc(text: str, code: str = "PINNED_KEY_EXPIRED") -> datetime:
    if not isinstance(text, str) or len(text) != 20 or text[19] != "Z":
        raise A6Error("ATTESTATION_TIME_FORMAT_INVALID", f"invalid UTC time {text!r}")
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise A6Error("ATTESTATION_TIME_FORMAT_INVALID", str(exc)) from exc


def _validate_key(entry: dict, now: datetime, seen: set[str]) -> None:
    kid = entry.get("key_id")
    raw_text = entry.get("public_key_b64url")
    if not isinstance(kid, str) or not isinstance(raw_text, str):
        raise A6Error("PINNED_KEY_INVALID", "key_id and public_key_b64url are required")
    raw = b64url_decode_strict(raw_text)
    expected = sha256_hex(raw)
    if kid != expected:
        raise A6Error("PINNED_KEY_FINGERPRINT_MISMATCH",
                      f"key_id {kid} != sha256(pubkey) {expected}")
    if kid in seen:
        raise A6Error("PINNED_KEY_DUPLICATE", f"duplicate key_id {kid}")
    seen.add(kid)
    nb = parse_utc(entry["not_before"])
    na = parse_utc(entry["not_after"])
    if not (nb <= now <= na):
        raise A6Error("PINNED_KEY_EXPIRED", f"key {kid} outside validity window")


@dataclass(frozen=True)
class Pins:
    lock: dict

    def attestor(self, key_id: str) -> dict:
        return self._find("attestors", key_id, "PINNED_KEY_UNKNOWN")

    def host(self, key_id: str | None = None) -> dict:
        """The Host Attestor pin; it signs launch/outcome facts.

        A6.1-R2: the Host key is a trust anchor, so it must come from the pin
        set. A caller-supplied Host key is never the production anchor.
        """
        if key_id is not None:
            return self.attestor(key_id)
        entries = self.lock.get("attestors") or []
        if not entries:
            raise A6Error("HOST_KEY_NOT_PINNED", "no Host Attestor key is pinned")
        return entries[0]

    def reviewer_service(self, key_id: str) -> dict:
        return self._find("reviewer_services", key_id, "TEST_ONLY_KEY_REJECTED")

    def authority(self, key_id: str) -> dict:
        return self._find("authorities", key_id, "PINNED_KEY_UNKNOWN")

    def _find(self, section: str, key_id: str, code: str) -> dict:
        for entry in self.lock[section]:
            if entry["key_id"] == key_id:
                return entry
        raise A6Error(code, f"unknown key_id {key_id} in {section}")

    @property
    def expected_audience(self) -> str:
        return self.lock["expected_audience"]

    @property
    def expected_issuer(self) -> str:
        return self.lock["expected_issuer"]

    @property
    def executor(self) -> dict:
        return self.lock["executor"]

    @property
    def paths(self) -> dict:
        return self.lock["paths"]

    @property
    def test_only(self) -> dict:
        return self.lock["test_only"]


def _validate_anchor_path_shape(paths: dict, *, code: str) -> None:
    """Reject relative spellings and two names for one path string.

    Real file identity (hardlink, junction, subst, 8.3) is checked later by
    ``fs_identity`` where the file can be inspected; this is the cheap check
    that must hold even for paths that do not exist yet.
    """
    seen: dict[str, str] = {}
    for name, value in paths.items():
        if not isinstance(value, str) or not value.strip():
            raise A6Error(code, f"path {name} must be a non-empty string", name)
        if not os.path.isabs(value):
            raise A6Error("PATH_NOT_ABSOLUTE",
                          f"path {name} must be absolute: {value!r}", name)
        key = os.path.normcase(os.path.normpath(value))
        if key in seen:
            raise A6Error("DB_ALIAS_REJECTED",
                          f"{name} and {seen[key]} name the same path", "path_alias")
        seen[key] = name


def load_deployment_lock(path: str | Path, now: datetime) -> tuple[dict, str]:
    """Validate a deployment lock and return (lock, config_sha256).

    The caller must still construct SealedConfig through load(); this function
    never claims owner/ACL verification.
    """
    p = Path(path)
    if not p.is_file():
        raise A6Error("SEALED_CONFIG_REQUIRED", f"deployment lock missing: {p}")
    doc = parse_json_strict(p.read_bytes())
    if not isinstance(doc, dict):
        raise A6Error("SEALED_CONFIG_REQUIRED", "deployment lock must be an object")
    config_sha = doc.get("config_sha256")
    body = {k: v for k, v in doc.items() if k != "config_sha256"}
    computed = sha256_hex(canonical_json_bytes(body))
    if config_sha != computed:
        raise A6Error("SEALED_CONFIG_HASH_MISMATCH",
                      f"declared {config_sha}, computed {computed}")
    if doc.get("schema") != "ah-a6-deployment-lock/1":
        raise A6Error("SEALED_CONFIG_REQUIRED", "unsupported deployment lock schema")

    for section in ("attestors", "reviewer_services", "authorities"):
        entries = doc.get(section)
        if not isinstance(entries, list) or not entries:
            raise A6Error("SEALED_CONFIG_REQUIRED", f"{section} must be non-empty")
    seen: set[str] = set()
    for section in ("attestors", "reviewer_services", "authorities"):
        for entry in doc[section]:
            _validate_key(entry, now, seen)
    if not doc["authorities"][0].get("public_key_b64url"):
        raise A6Error("AUTHORITY_KEY_MISSING", "authority signing key is required")

    paths = doc.get("paths")
    if not isinstance(paths, dict) or not REQUIRED_PATHS.issubset(paths):
        raise A6Error("SEALED_CONFIG_REQUIRED", "paths must contain all 9 required entries")
    _validate_anchor_path_shape(paths, code="SEALED_CONFIG_REQUIRED")
    to = doc.get("test_only")
    if not isinstance(to, dict) or not REQUIRED_TEST_ONLY.issubset(to):
        raise A6Error("TEST_ONLY_NAMESPACE_OVERLAP", "test_only needs 4 independent paths")
    prod_values = {v for k, v in paths.items() if isinstance(v, str)}
    if any(to[k] in prod_values for k in REQUIRED_TEST_ONLY):
        raise A6Error("TEST_ONLY_NAMESPACE_OVERLAP", "test_only path overlaps production")
    if len({to[k] for k in REQUIRED_TEST_ONLY}) != 4:
        raise A6Error("TEST_ONLY_NAMESPACE_OVERLAP", "test_only paths must be distinct")
    if not isinstance(doc.get("expected_audience"), str) or not doc["expected_audience"]:
        raise A6Error("SEALED_CONFIG_REQUIRED", "expected_audience is required")
    if not isinstance(doc.get("expected_issuer"), str) or not doc["expected_issuer"]:
        raise A6Error("SEALED_CONFIG_REQUIRED", "expected_issuer is required")
    if not isinstance(doc.get("executor"), dict):
        raise A6Error("SEALED_CONFIG_REQUIRED", "executor policy is required")
    return doc, computed


def _under_root(root: str, value: str) -> bool:
    norm_root = os.path.normcase(os.path.realpath(os.path.abspath(root)))
    norm_value = os.path.normcase(os.path.realpath(os.path.abspath(value)))
    try:
        return os.path.commonpath([norm_root, norm_value]) == norm_root
    except ValueError:
        return False


def load_test_only_lock(path: str | Path, now: datetime) -> tuple[dict, str]:
    """Validate a separate TEST_ONLY lock.

    This lock schema is intentionally incompatible with the production
    deployment lock. Every path must live under ``test_only_root`` and the
    four TEST_ONLY namespaces must be distinct.
    """
    p = Path(path)
    if not p.is_file():
        raise A6Error("TEST_ONLY_CONFIG_MISMATCH", f"test-only lock missing: {p}")
    doc = parse_json_strict(p.read_bytes())
    if not isinstance(doc, dict):
        raise A6Error("TEST_ONLY_CONFIG_MISMATCH", "test-only lock must be an object")
    if doc.get("schema") != "ah-a6-testonly-lock/1":
        raise A6Error("TEST_ONLY_CONFIG_MISMATCH",
                      "production deployment lock cannot be used as TEST_ONLY config")
    config_sha = doc.get("config_sha256")
    body = {k: v for k, v in doc.items() if k != "config_sha256"}
    computed = sha256_hex(canonical_json_bytes(body))
    if config_sha != computed:
        raise A6Error("SEALED_CONFIG_HASH_MISMATCH",
                      f"declared {config_sha}, computed {computed}")

    for section in ("attestors", "reviewer_services", "authorities"):
        entries = doc.get(section)
        if not isinstance(entries, list) or not entries:
            raise A6Error("TEST_ONLY_CONFIG_MISMATCH", f"{section} must be non-empty")
    seen: set[str] = set()
    for section in ("attestors", "reviewer_services", "authorities"):
        for entry in doc[section]:
            _validate_key(entry, now, seen)

    root = doc.get("test_only_root")
    if not isinstance(root, str) or not root.strip():
        raise A6Error("TEST_ONLY_CONFIG_MISMATCH", "test_only_root is required")
    paths = doc.get("paths")
    if not isinstance(paths, dict) or not REQUIRED_PATHS.issubset(paths):
        raise A6Error("TEST_ONLY_CONFIG_MISMATCH",
                      "paths must contain all 9 required entries")
    _validate_anchor_path_shape(paths, code="TEST_ONLY_CONFIG_MISMATCH")
    for name in REQUIRED_PATHS:
        value = paths[name]
        if not isinstance(value, str) or not _under_root(root, value):
            raise A6Error("TEST_ONLY_NAMESPACE_OVERLAP",
                          f"path {name} escapes test_only_root")
    to = doc.get("test_only")
    if not isinstance(to, dict) or not REQUIRED_TEST_ONLY.issubset(to):
        raise A6Error("TEST_ONLY_NAMESPACE_OVERLAP",
                      "test_only needs 4 independent namespaces")
    if len({to[k] for k in REQUIRED_TEST_ONLY}) != 4:
        raise A6Error("TEST_ONLY_NAMESPACE_OVERLAP",
                      "test_only namespaces must be distinct")
    if not isinstance(doc.get("expected_audience"), str) or not doc["expected_audience"]:
        raise A6Error("TEST_ONLY_CONFIG_MISMATCH", "expected_audience is required")
    if not isinstance(doc.get("expected_issuer"), str) or not doc["expected_issuer"]:
        raise A6Error("TEST_ONLY_CONFIG_MISMATCH", "expected_issuer is required")
    if not isinstance(doc.get("executor"), dict):
        raise A6Error("TEST_ONLY_CONFIG_MISMATCH", "executor policy is required")
    sids = doc.get("allowed_submitter_sids")
    if not isinstance(sids, list) or not sids or not all(
            isinstance(item, str) and item for item in sids):
        raise A6Error("TEST_ONLY_CONFIG_MISMATCH",
                      "allowed_submitter_sids must be a non-empty list")
    return doc, computed
