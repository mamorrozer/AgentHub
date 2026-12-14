"""Owner-provisioned Host Trust manifest and fail-closed verification.

Replaces ad-hoc ephemeral TEST_ONLY broker keys with a durable, OS-measured
trust root stored under ``<data_root>/config/host_trust.json`` and sealed
Ed25519 keys under ``<data_root>/keys/host_trust/``.

Two explicit trust profiles exist:
* ``LOCAL_TRUSTED_OWNER``: personal workstation mode. Uses Win32 DPAPI-sealed
  Host + Authority keys, OS-measured SID, and Job Object / Restricted Token
  lifecycle control. Explicitly acknowledges that Job Object / Restricted Token
  is NOT a filesystem/network security sandbox.
* ``PRODUCTION_MULTI_PRINCIPAL``: enterprise mode requiring dedicated OS
  principal, verified FS/network boundaries, and an external HSM/KMS/CNG
  KeyProvider. Remains fail-closed (``PRODUCTION_KEY_PROVIDER_ABSENT``).
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from .key_provider import (
    KeyProviderError,
    default_local_key_provider,
    key_provider_for_kind,
)
from .storage import atomic_write_json, read_json, utc_now

TRUST_SCHEMA = "agenthub.host-trust/1"
PROFILE_LOCAL_OWNER = "LOCAL_TRUSTED_OWNER"
PROFILE_PRODUCTION = "PRODUCTION_MULTI_PRINCIPAL"

BACKEND_ACKS = {
    "windows-job": "LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX",
    "windows-restricted-token": "LOCAL_OWNER_RESTRICTED_TOKEN_NOT_A_SANDBOX",
    "posix-process-group": "LOCAL_OWNER_PROCESS_GROUP_NOT_A_SANDBOX",
}

DEFAULT_CONSUMER_ID = "AH-PERSONAL-OWNER"


def _root_dir() -> Path:
    return Path(__file__).resolve().parents[1]


def _resolve_data_root(data_root: Path | str | None = None) -> Path:
    if data_root is not None:
        return Path(data_root).resolve()
    root = _root_dir()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import agenthub_data_root
    return agenthub_data_root.resolve("host_trust")


def _import_launch_broker():
    ci_src = _root_dir() / "client_integration" / "src"
    if str(ci_src) not in sys.path:
        sys.path.insert(0, str(ci_src))
    from client_integration import bootstrap  # noqa: F401
    from launch_broker.backends import winapi
    from launch_broker.backends.windows_job import WindowsJobBackend
    from launch_broker.backends.windows_restricted import WindowsRestrictedTokenBackend
    from launch_broker.backends.posix import PosixProcessBackend
    return winapi, WindowsJobBackend, WindowsRestrictedTokenBackend, PosixProcessBackend


def _canonical_sha256(body: dict[str, Any]) -> str:
    encoded = json.dumps(
        body,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _os_username() -> str:
    """Measure current OS username without trusting spoofable env vars."""
    if os.name == "nt":
        try:
            advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
            size = ctypes.c_uint32(256)
            buf = ctypes.create_unicode_buffer(size.value)
            if advapi32.GetUserNameW(buf, ctypes.byref(size)):
                return str(buf.value)
        except Exception:
            pass
    else:
        try:
            import pwd
            return pwd.getpwuid(os.getuid()).pw_name
        except Exception:
            pass
    return f"UID:{os.getuid()}" if hasattr(os, "getuid") else "UNKNOWN"


def _measure_host_sid() -> str:
    if os.name == "nt":
        winapi, _, _, _ = _import_launch_broker()
        return str(winapi.measure_current_process()["sid"])
    return f"UID:{os.getuid()}"


def _probe_backend(backend_name: str):
    _, WindowsJobBackend, WindowsRestrictedTokenBackend, PosixProcessBackend = _import_launch_broker()
    if backend_name == "windows-job":
        if os.name != "nt":
            return False, "BACKEND_UNAVAILABLE", "windows-job requires Windows", None
        backend = WindowsJobBackend()
        cap = backend.probe()
        return bool(cap.supported), cap.code, cap.detail, cap.measured_sid
    if backend_name == "windows-restricted-token":
        if os.name != "nt":
            return False, "BACKEND_UNAVAILABLE", "windows-restricted-token requires Windows", None
        backend = WindowsRestrictedTokenBackend()
        cap = backend.probe()
        return bool(cap.supported), cap.code, cap.detail, cap.measured_sid
    if backend_name == "posix-process-group":
        if os.name == "nt":
            return False, "BACKEND_UNAVAILABLE", "posix-process-group requires POSIX", None
        backend = PosixProcessBackend()
        cap = backend.probe()
        return bool(cap.supported), cap.code, cap.detail, cap.measured_sid
    return False, "BACKEND_UNAVAILABLE", f"unknown backend {backend_name!r}", None


def trust_manifest_path(data_root: Path | str | None = None) -> Path:
    return _resolve_data_root(data_root) / "config" / "host_trust.json"


def _default_key_dir(data_root: Path) -> Path:
    return data_root / "keys" / "host_trust"


def expected_acknowledgement(backend_name: str) -> str:
    return BACKEND_ACKS.get(backend_name, "")


def provision_local_owner_trust(
    data_root: Path | str | None = None,
    *,
    backend: str | None = None,
    allowed_providers: list[str] | tuple[str, ...] = ("antigravity-cli", "codex"),
    host_instance_id: str | None = None,
    acknowledgement: str = "",
) -> dict[str, Any]:
    """Provision LOCAL_TRUSTED_OWNER host trust with DPAPI/local-sealed keys."""
    resolved_root = _resolve_data_root(data_root)
    backend_name = backend or ("windows-job" if os.name == "nt" else "posix-process-group")
    if backend_name not in BACKEND_ACKS:
        raise ValueError(f"unsupported backend for local-owner trust: {backend_name!r}")
    expected_ack = BACKEND_ACKS[backend_name]
    if str(acknowledgement or "").strip() != expected_ack:
        raise PermissionError(
            f"ISOLATION_ACK_REQUIRED: must acknowledge {expected_ack!r}"
        )

    ok, code, detail, measured_sid = _probe_backend(backend_name)
    if not ok:
        raise RuntimeError(f"BACKEND_UNAVAILABLE ({code}): {detail}")

    manifest_file = trust_manifest_path(resolved_root)
    existing = read_json(manifest_file) if manifest_file.is_file() else None
    instance_id = host_instance_id or (
        str(existing.get("host_instance_id"))
        if isinstance(existing, dict) and existing.get("host_instance_id")
        else f"AH-HOST-OWNER-{uuid.uuid4().hex[:12].upper()}"
    )

    key_dir = _default_key_dir(resolved_root)
    provider = default_local_key_provider(key_dir)
    host_rec = provider.ensure_keypair("host", instance_id)
    auth_rec = provider.ensure_keypair("authority", instance_id)

    normalized_providers = sorted(
        {str(item).strip() for item in (allowed_providers or []) if str(item).strip()}
    )
    if not normalized_providers:
        raise ValueError("at least one allowed provider must be specified")

    body: dict[str, Any] = {
        "schema": TRUST_SCHEMA,
        "trust_profile": PROFILE_LOCAL_OWNER,
        "execution_mode": "LOCAL_TRUSTED_OWNER",
        "isolation_claim": expected_ack,
        "isolation_acknowledgement": expected_ack,
        "backend_id": backend_name,
        "key_provider_kind": provider.provider_kind,
        "key_mode": provider.key_mode,
        "key_dir_rel": "keys/host_trust",
        "host_instance_id": instance_id,
        "consumer_id": DEFAULT_CONSUMER_ID,
        "owner_identity": _os_username(),
        "host_sid": measured_sid or _measure_host_sid(),
        "host_key_id": host_rec.key_id,
        "host_public_key_b64url": host_rec.public_key_b64url,
        "authority_key_id": auth_rec.key_id,
        "authority_public_key_b64url": auth_rec.public_key_b64url,
        "allowed_providers": normalized_providers,
        "provisioned_at": utc_now(),
    }
    doc = dict(body)
    doc["manifest_sha256"] = _canonical_sha256(body)
    atomic_write_json(manifest_file, doc)
    return verify_host_trust(resolved_root)


def _fail(code: str, detail: str, *, manifest_path: Path, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "code": code,
        "detail": detail,
        "manifest_path": str(manifest_path),
        "trust_profile": extra.pop("trust_profile", None),
        "execution_mode": extra.pop("execution_mode", None),
        "isolation_claim": extra.pop("isolation_claim", None),
        "backend_id": extra.pop("backend_id", None),
        "key_provider_kind": extra.pop("key_provider_kind", None),
        "host_instance_id": extra.pop("host_instance_id", None),
        "consumer_id": extra.pop("consumer_id", None),
        "host_key_id": extra.pop("host_key_id", None),
        "authority_key_id": extra.pop("authority_key_id", None),
        "allowed_providers": extra.pop("allowed_providers", []),
        "key_dir": extra.pop("key_dir", None),
        "host_sid": extra.pop("host_sid", None),
    }
    out.update(extra)
    return out


def verify_host_trust(
    data_root: Path | str | None = None,
    *,
    provider: str | None = None,
) -> dict[str, Any]:
    """Fail-closed verification of Host Trust manifest, backend, and sealed keys."""
    try:
        resolved_root = _resolve_data_root(data_root)
    except Exception as exc:
        err_text = str(exc)
        err_code = getattr(exc, "code", None)
        if not err_code:
            for cand in ("DATA_ROOT_PATH_CONFLICT", "DATA_ROOT_UNSET", "DATA_ROOT_INVALID"):
                if cand in err_text:
                    err_code = cand
                    break
        return _fail(
            str(err_code or "HOST_TRUST_NOT_PROVISIONED"),
            f"data root unavailable: {err_text}",
            manifest_path=Path("config/host_trust.json"),
        )

    manifest_file = trust_manifest_path(resolved_root)
    if not manifest_file.is_file():
        return _fail(
            "HOST_TRUST_NOT_PROVISIONED",
            f"missing {manifest_file}; run provider_cli trust init",
            manifest_path=manifest_file,
        )

    try:
        doc = read_json(manifest_file)
    except Exception as exc:
        return _fail(
            "HOST_TRUST_INVALID",
            f"unreadable host trust manifest: {exc}",
            manifest_path=manifest_file,
        )
    if not isinstance(doc, dict) or doc.get("schema") != TRUST_SCHEMA:
        return _fail(
            "HOST_TRUST_INVALID",
            "invalid host trust schema",
            manifest_path=manifest_file,
        )

    recorded_sha = doc.get("manifest_sha256")
    body = {k: v for k, v in doc.items() if k != "manifest_sha256"}
    if not isinstance(recorded_sha, str) or _canonical_sha256(body) != recorded_sha:
        return _fail(
            "HOST_TRUST_TAMPERED",
            "host_trust.json manifest_sha256 mismatch",
            manifest_path=manifest_file,
        )

    profile = doc.get("trust_profile")
    if profile == PROFILE_PRODUCTION:
        return _fail(
            "PRODUCTION_KEY_PROVIDER_ABSENT",
            "PRODUCTION_MULTI_PRINCIPAL requires an approved external HSM/KMS KeyProvider",
            manifest_path=manifest_file,
            trust_profile=profile,
        )
    if profile != PROFILE_LOCAL_OWNER:
        return _fail(
            "HOST_TRUST_INVALID",
            f"unknown trust_profile {profile!r}",
            manifest_path=manifest_file,
        )

    backend_id = str(doc.get("backend_id") or "")
    expected_ack = BACKEND_ACKS.get(backend_id)
    if not expected_ack or doc.get("isolation_acknowledgement") != expected_ack:
        return _fail(
            "ISOLATION_ACK_REQUIRED",
            "isolation_acknowledgement missing or does not match backend",
            manifest_path=manifest_file,
            trust_profile=profile,
            backend_id=backend_id,
        )

    ok, bcode, bdetail, measured_sid = _probe_backend(backend_id)
    if not ok:
        return _fail(
            "BACKEND_UNAVAILABLE",
            f"backend {backend_id} unavailable ({bcode}): {bdetail}",
            manifest_path=manifest_file,
            trust_profile=profile,
            backend_id=backend_id,
        )

    current_sid = measured_sid or _measure_host_sid()
    if doc.get("host_sid") and doc.get("host_sid") != current_sid:
        return _fail(
            "HOST_TRUST_INVALID",
            "host SID changed since provisioning",
            manifest_path=manifest_file,
            trust_profile=profile,
            backend_id=backend_id,
        )

    key_dir_rel = str(doc.get("key_dir_rel") or "keys/host_trust")
    key_dir = (resolved_root / key_dir_rel).resolve()
    try:
        key_dir.relative_to(resolved_root)
    except ValueError:
        return _fail(
            "HOST_TRUST_TAMPERED",
            "key_dir_rel escapes data root",
            manifest_path=manifest_file,
        )

    kp_kind = str(doc.get("key_provider_kind") or "")
    host_instance_id = str(doc.get("host_instance_id") or "")
    try:
        kp = key_provider_for_kind(kp_kind, key_dir)
        host_key = kp.load_signing_key("host", host_instance_id)
        auth_key = kp.load_signing_key("authority", host_instance_id)
    except KeyProviderError as exc:
        return _fail(
            exc.code,
            exc.detail,
            manifest_path=manifest_file,
            trust_profile=profile,
            backend_id=backend_id,
            key_provider_kind=kp_kind,
        )

    if host_key.key_id != doc.get("host_key_id") or auth_key.key_id != doc.get("authority_key_id"):
        return _fail(
            "HOST_KEY_ID_MISMATCH",
            "sealed key_id does not match host_trust.json",
            manifest_path=manifest_file,
            trust_profile=profile,
            backend_id=backend_id,
            key_provider_kind=kp_kind,
        )

    allowed = list(doc.get("allowed_providers") or [])
    if provider is not None:
        canonical = (
            "codex" if provider in {"codex", "codex-cli", "codex-deep"}
            else "antigravity-cli" if provider in {"antigravity", "antigravity-cli"}
            else provider
        )
        if provider not in allowed and canonical not in allowed:
            return _fail(
                "PROVIDER_NOT_ALLOWED_BY_HOST_TRUST",
                f"provider {provider!r} is not in host_trust.allowed_providers ({allowed})",
                manifest_path=manifest_file,
                trust_profile=profile,
                backend_id=backend_id,
                key_provider_kind=kp_kind,
                allowed_providers=allowed,
            )

    return {
        "ok": True,
        "code": "OK",
        "detail": "host trust verified",
        "manifest_path": str(manifest_file),
        "data_root": str(resolved_root),
        "trust_profile": profile,
        "execution_mode": "LOCAL_TRUSTED_OWNER",
        "isolation_claim": expected_ack,
        "backend_id": backend_id,
        "key_provider_kind": kp_kind,
        "key_mode": doc.get("key_mode"),
        "host_instance_id": host_instance_id,
        "consumer_id": str(doc.get("consumer_id") or DEFAULT_CONSUMER_ID),
        "owner_identity": str(doc.get("owner_identity") or _os_username()),
        "host_key_id": host_key.key_id,
        "authority_key_id": auth_key.key_id,
        "allowed_providers": allowed,
        "key_dir": str(key_dir),
        "host_sid": current_sid,
    }


def load_trust_keys(trust: dict[str, Any]):
    """Load verified (host_signing_key, authority_signing_key) from a trust dict."""
    if not isinstance(trust, dict) or trust.get("ok") is not True:
        raise KeyProviderError("HOST_TRUST_NOT_PROVISIONED", "verified trust context required")
    kp = key_provider_for_kind(str(trust["key_provider_kind"]), Path(str(trust["key_dir"])))
    host_instance_id = str(trust["host_instance_id"])
    host_key = kp.load_signing_key("host", host_instance_id)
    auth_key = kp.load_signing_key("authority", host_instance_id)
    if host_key.key_id != trust.get("host_key_id") or auth_key.key_id != trust.get("authority_key_id"):
        raise KeyProviderError("HOST_KEY_ID_MISMATCH", "loaded key IDs do not match trust context")
    return host_key, auth_key


__all__ = [
    "BACKEND_ACKS",
    "DEFAULT_CONSUMER_ID",
    "PROFILE_LOCAL_OWNER",
    "PROFILE_PRODUCTION",
    "TRUST_SCHEMA",
    "expected_acknowledgement",
    "load_trust_keys",
    "provision_local_owner_trust",
    "trust_manifest_path",
    "verify_host_trust",
]
