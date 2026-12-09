"""Pluggable Ed25519 KeyProvider for Host Broker and Authority signing keys.

This module replaces ephemeral in-memory keys with OS-sealed persistent keys:
* WindowsDpapiKeyProvider: seals Ed25519 private key material using Win32
  DPAPI (CryptProtectData / CryptUnprotectData, CRYPTPROTECT_UI_FORBIDDEN)
  bound to role + host_instance_id entropy.
* PosixLocalKeyProvider: fallback on POSIX with strict 0600 permissions.
* ExternalProductionKeyProvider: fail-closed boundary for enterprise KMS/HSM/CNG
  providers; raises PRODUCTION_KEY_PROVIDER_ABSENT unless a real provider is
  registered by an approved deployment.

Private key bytes are never returned by health(), to_dict(), or logs.
"""
from __future__ import annotations

import base64
import ctypes
import os
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .storage import atomic_write_json, read_json, utc_now

KEY_SCHEMA = "agenthub.sealed-key/1"
MODE_LOCAL_TRUSTED_OWNER = "LOCAL_TRUSTED_OWNER"
MODE_PRODUCTION = "PRODUCTION"


class KeyProviderError(RuntimeError):
    def __init__(self, code: str, detail: str | None = None):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail or code


@dataclass(frozen=True)
class KeyRecord:
    key_id: str
    role: str
    mode: str
    provider_kind: str
    public_key_b64url: str
    created_at: str
    path: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "key_id": self.key_id,
            "role": self.role,
            "mode": self.mode,
            "provider_kind": self.provider_kind,
            "public_key_b64url": self.public_key_b64url,
            "created_at": self.created_at,
            "path": self.path,
        }


def _import_broker_crypto():
    root = Path(__file__).resolve().parents[1]
    ci_src = root / "client_integration" / "src"
    if str(ci_src) not in sys.path:
        sys.path.insert(0, str(ci_src))
    from client_integration import bootstrap  # noqa: F401
    from launch_broker.crypto import PublicKey, SigningKey
    return PublicKey, SigningKey


def _entropy_bytes(host_instance_id: str, role: str) -> bytes:
    if not host_instance_id or not role:
        raise KeyProviderError("KEY_ENTROPY_INVALID", "host_instance_id and role are required")
    return f"agenthub-host-trust/1:{host_instance_id}:{role}".encode("utf-8")


# ----------------------------------------------------------------- Win32 DPAPI
if os.name == "nt":
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    _CRYPTPROTECT_UI_FORBIDDEN = 0x1
    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL

    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL

    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _dpapi_protect(plaintext: bytes, entropy: bytes, description: str) -> bytes:
    if os.name != "nt":
        raise KeyProviderError("KEY_PROVIDER_UNAVAILABLE", "DPAPI is only available on Windows")
    in_buf = (ctypes.c_ubyte * len(plaintext)).from_buffer_copy(plaintext)
    in_blob = _DATA_BLOB(len(plaintext), in_buf)
    ent_buf = (ctypes.c_ubyte * len(entropy)).from_buffer_copy(entropy)
    ent_blob = _DATA_BLOB(len(entropy), ent_buf)
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        description,
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        err = ctypes.get_last_error()
        raise KeyProviderError("KEY_SEAL_FAILED", f"CryptProtectData failed (winerror={err})")
    try:
        return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
    finally:
        _kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes, entropy: bytes) -> bytes:
    if os.name != "nt":
        raise KeyProviderError("KEY_PROVIDER_UNAVAILABLE", "DPAPI is only available on Windows")
    in_buf = (ctypes.c_ubyte * len(ciphertext)).from_buffer_copy(ciphertext)
    in_blob = _DATA_BLOB(len(ciphertext), in_buf)
    ent_buf = (ctypes.c_ubyte * len(entropy)).from_buffer_copy(entropy)
    ent_blob = _DATA_BLOB(len(entropy), ent_buf)
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        err = ctypes.get_last_error()
        raise KeyProviderError("KEY_UNSEAL_FAILED", f"CryptUnprotectData failed (winerror={err})")
    try:
        return bytes(ctypes.string_at(out_blob.pbData, out_blob.cbData))
    finally:
        _kernel32.LocalFree(out_blob.pbData)


class KeyProvider(ABC):
    provider_kind: str = ""
    key_mode: str = ""

    @abstractmethod
    def ensure_keypair(self, role: str, host_instance_id: str) -> KeyRecord:
        raise NotImplementedError

    @abstractmethod
    def load_signing_key(self, role: str, host_instance_id: str):
        raise NotImplementedError

    @abstractmethod
    def load_public_key(self, role: str):
        raise NotImplementedError

    @abstractmethod
    def health(self) -> dict[str, Any]:
        raise NotImplementedError


class WindowsDpapiKeyProvider(KeyProvider):
    """Stores Ed25519 keys sealed via Win32 DPAPI (CryptProtectData)."""

    provider_kind = "windows_dpapi"
    key_mode = "LOCAL_SEALED"
    signing_mode = MODE_LOCAL_TRUSTED_OWNER

    def __init__(self, key_dir: Path | str):
        self.key_dir = Path(key_dir).resolve()

    def _key_path(self, role: str) -> Path:
        if role not in {"host", "authority"}:
            raise KeyProviderError("KEY_ROLE_INVALID", f"unsupported key role: {role!r}")
        return self.key_dir / f"{role}.dpapi.json"

    def health(self) -> dict[str, Any]:
        available = os.name == "nt"
        return {
            "provider_kind": self.provider_kind,
            "key_mode": self.key_mode,
            "available": available,
            "key_dir": str(self.key_dir),
            "detail": "Win32 DPAPI user-bound sealing available" if available else "Windows required",
        }

    def ensure_keypair(self, role: str, host_instance_id: str) -> KeyRecord:
        if os.name != "nt":
            raise KeyProviderError("KEY_PROVIDER_UNAVAILABLE", "WindowsDpapiKeyProvider requires Windows")
        path = self._key_path(role)
        if path.is_file():
            key = self.load_signing_key(role, host_instance_id)
            doc = read_json(path) or {}
            return KeyRecord(
                key_id=key.key_id,
                role=role,
                mode=self.key_mode,
                provider_kind=self.provider_kind,
                public_key_b64url=doc["public_key_b64url"],
                created_at=str(doc.get("created_at") or ""),
                path=str(path),
            )
        _, SigningKey = _import_broker_crypto()
        signing_key = SigningKey.generate(mode=self.signing_mode)
        entropy = _entropy_bytes(host_instance_id, role)
        sealed = _dpapi_protect(
            signing_key.private_bytes,
            entropy,
            f"AgentHub {role} key ({host_instance_id})",
        )
        pub_dict = signing_key.public_key.to_dict()
        created_at = utc_now()
        doc = {
            "schema": KEY_SCHEMA,
            "provider_kind": self.provider_kind,
            "mode": self.key_mode,
            "signing_mode": self.signing_mode,
            "role": role,
            "host_instance_id": host_instance_id,
            "key_id": signing_key.key_id,
            "public_key_b64url": pub_dict["public_key_b64url"],
            "ciphertext_b64": base64.b64encode(sealed).decode("ascii"),
            "created_at": created_at,
        }
        atomic_write_json(path, doc)
        return KeyRecord(
            key_id=signing_key.key_id,
            role=role,
            mode=self.key_mode,
            provider_kind=self.provider_kind,
            public_key_b64url=pub_dict["public_key_b64url"],
            created_at=created_at,
            path=str(path),
        )

    def load_signing_key(self, role: str, host_instance_id: str):
        path = self._key_path(role)
        doc = read_json(path)
        if not isinstance(doc, dict) or doc.get("schema") != KEY_SCHEMA:
            raise KeyProviderError("KEY_UNSEAL_FAILED", f"missing or invalid sealed key file: {path}")
        if doc.get("provider_kind") != self.provider_kind:
            raise KeyProviderError("KEY_PROVIDER_MISMATCH", f"unexpected provider_kind in {path}")
        if doc.get("role") != role or doc.get("host_instance_id") != host_instance_id:
            raise KeyProviderError("KEY_UNSEAL_FAILED", "sealed key metadata does not match host_instance_id/role")
        try:
            ciphertext = base64.b64decode(str(doc["ciphertext_b64"]).encode("ascii"), validate=True)
        except Exception as exc:
            raise KeyProviderError("KEY_UNSEAL_FAILED", f"invalid ciphertext encoding: {exc}") from exc
        raw_private = _dpapi_unprotect(ciphertext, _entropy_bytes(host_instance_id, role))
        _, SigningKey = _import_broker_crypto()
        key = SigningKey.from_hex(raw_private.hex(), mode=self.signing_mode)
        if key.key_id != doc.get("key_id"):
            raise KeyProviderError("HOST_KEY_ID_MISMATCH", "unsealed key_id does not match manifest")
        if key.public_key.to_dict()["public_key_b64url"] != doc.get("public_key_b64url"):
            raise KeyProviderError("HOST_KEY_ID_MISMATCH", "unsealed public key mismatch")
        return key

    def load_public_key(self, role: str):
        path = self._key_path(role)
        doc = read_json(path)
        if not isinstance(doc, dict) or doc.get("schema") != KEY_SCHEMA:
            raise KeyProviderError("KEY_UNSEAL_FAILED", f"missing or invalid sealed key file: {path}")
        PublicKey, _ = _import_broker_crypto()
        pub = PublicKey.from_b64(str(doc["public_key_b64url"]), mode=self.signing_mode)
        if pub.key_id != doc.get("key_id"):
            raise KeyProviderError("HOST_KEY_ID_MISMATCH", "public key fingerprint mismatch")
        return pub


class PosixLocalKeyProvider(KeyProvider):
    """POSIX 0600 local key store (non-Windows fallback for local owner mode)."""

    provider_kind = "posix_mode0600_local"
    key_mode = "LOCAL_SEALED"
    signing_mode = MODE_LOCAL_TRUSTED_OWNER

    def __init__(self, key_dir: Path | str):
        self.key_dir = Path(key_dir).resolve()

    def _key_path(self, role: str) -> Path:
        if role not in {"host", "authority"}:
            raise KeyProviderError("KEY_ROLE_INVALID", f"unsupported key role: {role!r}")
        return self.key_dir / f"{role}.local.json"

    def health(self) -> dict[str, Any]:
        return {
            "provider_kind": self.provider_kind,
            "key_mode": self.key_mode,
            "available": os.name != "nt",
            "key_dir": str(self.key_dir),
            "detail": "POSIX 0600 local key store" if os.name != "nt" else "POSIX only",
        }

    def ensure_keypair(self, role: str, host_instance_id: str) -> KeyRecord:
        path = self._key_path(role)
        if path.is_file():
            key = self.load_signing_key(role, host_instance_id)
            doc = read_json(path) or {}
            return KeyRecord(
                key_id=key.key_id,
                role=role,
                mode=self.key_mode,
                provider_kind=self.provider_kind,
                public_key_b64url=doc["public_key_b64url"],
                created_at=str(doc.get("created_at") or ""),
                path=str(path),
            )
        _, SigningKey = _import_broker_crypto()
        signing_key = SigningKey.generate(mode=self.signing_mode)
        pub_dict = signing_key.public_key.to_dict()
        created_at = utc_now()
        doc = {
            "schema": KEY_SCHEMA,
            "provider_kind": self.provider_kind,
            "mode": self.key_mode,
            "signing_mode": self.signing_mode,
            "role": role,
            "host_instance_id": host_instance_id,
            "key_id": signing_key.key_id,
            "public_key_b64url": pub_dict["public_key_b64url"],
            "private_key_hex": signing_key.private_bytes.hex(),
            "created_at": created_at,
        }
        atomic_write_json(path, doc)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return KeyRecord(
            key_id=signing_key.key_id,
            role=role,
            mode=self.key_mode,
            provider_kind=self.provider_kind,
            public_key_b64url=pub_dict["public_key_b64url"],
            created_at=created_at,
            path=str(path),
        )

    def load_signing_key(self, role: str, host_instance_id: str):
        path = self._key_path(role)
        doc = read_json(path)
        if not isinstance(doc, dict) or doc.get("schema") != KEY_SCHEMA:
            raise KeyProviderError("KEY_UNSEAL_FAILED", f"missing or invalid key file: {path}")
        if doc.get("role") != role or doc.get("host_instance_id") != host_instance_id:
            raise KeyProviderError("KEY_UNSEAL_FAILED", "key metadata mismatch")
        _, SigningKey = _import_broker_crypto()
        key = SigningKey.from_hex(str(doc.get("private_key_hex") or ""), mode=self.signing_mode)
        if key.key_id != doc.get("key_id"):
            raise KeyProviderError("HOST_KEY_ID_MISMATCH", "key_id mismatch")
        return key

    def load_public_key(self, role: str):
        path = self._key_path(role)
        doc = read_json(path)
        if not isinstance(doc, dict) or doc.get("schema") != KEY_SCHEMA:
            raise KeyProviderError("KEY_UNSEAL_FAILED", f"missing or invalid key file: {path}")
        PublicKey, _ = _import_broker_crypto()
        pub = PublicKey.from_b64(str(doc["public_key_b64url"]), mode=self.signing_mode)
        if pub.key_id != doc.get("key_id"):
            raise KeyProviderError("HOST_KEY_ID_MISMATCH", "public key fingerprint mismatch")
        return pub


class ExternalProductionKeyProvider(KeyProvider):
    """Fail-closed placeholder for enterprise HSM/KMS/CNG key providers."""

    provider_kind = "external_production_kms"
    key_mode = "PRODUCTION_SEALED"

    def health(self) -> dict[str, Any]:
        return {
            "provider_kind": self.provider_kind,
            "key_mode": self.key_mode,
            "available": False,
            "code": "PRODUCTION_KEY_PROVIDER_ABSENT",
            "detail": "no enterprise HSM/KMS/CNG KeyProvider is provisioned in this build",
        }

    def ensure_keypair(self, role: str, host_instance_id: str) -> KeyRecord:
        raise KeyProviderError(
            "PRODUCTION_KEY_PROVIDER_ABSENT",
            "no production KeyProvider is configured for PRODUCTION_MULTI_PRINCIPAL",
        )

    def load_signing_key(self, role: str, host_instance_id: str):
        raise KeyProviderError(
            "PRODUCTION_KEY_PROVIDER_ABSENT",
            "no production KeyProvider is configured for PRODUCTION_MULTI_PRINCIPAL",
        )

    def load_public_key(self, role: str):
        raise KeyProviderError(
            "PRODUCTION_KEY_PROVIDER_ABSENT",
            "no production KeyProvider is configured for PRODUCTION_MULTI_PRINCIPAL",
        )


def default_local_key_provider(key_dir: Path | str) -> KeyProvider:
    if os.name == "nt":
        return WindowsDpapiKeyProvider(key_dir)
    return PosixLocalKeyProvider(key_dir)


def key_provider_for_kind(kind: str, key_dir: Path | str) -> KeyProvider:
    if kind == "windows_dpapi":
        return WindowsDpapiKeyProvider(key_dir)
    if kind == "posix_mode0600_local":
        return PosixLocalKeyProvider(key_dir)
    if kind == "external_production_kms":
        return ExternalProductionKeyProvider()
    raise KeyProviderError("KEY_PROVIDER_UNAVAILABLE", f"unknown key provider kind: {kind!r}")


__all__ = [
    "ExternalProductionKeyProvider",
    "KEY_SCHEMA",
    "KeyProvider",
    "KeyProviderError",
    "KeyRecord",
    "MODE_LOCAL_TRUSTED_OWNER",
    "MODE_PRODUCTION",
    "PosixLocalKeyProvider",
    "WindowsDpapiKeyProvider",
    "default_local_key_provider",
    "key_provider_for_kind",
]
