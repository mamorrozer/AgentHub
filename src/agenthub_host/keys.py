"""Production-only P-256 signatures backed by non-exportable Windows CNG keys.

Provisioning is an explicit operator action. Opening never creates a missing key.
Public trust records must arrive through a caller-pinned catalogue, never through
an envelope. Microsoft Software KSP protects keys under the current Windows user;
this primitive does not establish independent principals or host isolation.
"""
from __future__ import annotations

import base64
import copy
import ctypes
import hashlib
import json
import re
import struct
import sys
import time
from enum import Enum


class KeyProviderError(RuntimeError):
    """CNG provisioning/opening/signing failed closed."""


class VerificationError(KeyProviderError):
    """A production envelope or pinned trust record is invalid."""


class KeyPurpose(str, Enum):
    AUTHORITY = "authority"
    HOST = "host"
    REPLAY_ANCHOR = "replay-anchor"


SCHEMA = "agenthub.production.signed/1"
ALGORITHM = "ECDSA_P256_SHA256"
_DOMAIN = b"AgentHub\x00production-signed-envelope\x00v1\x00"
_PROVIDER = "Microsoft Software Key Storage Provider"
_PUBLIC_MAGIC = 0x31534345
_FIELDS = frozenset({"schema", "mode", "algorithm", "purpose", "operation", "key_id",
                     "fingerprint", "issued_at", "expires_at", "payload", "signature"})
_IDENTITY_FIELDS = frozenset({"key_id", "fingerprint", "algorithm", "purpose", "public_key"})
_RECORD_FIELDS = _IDENTITY_FIELDS | {"not_before", "not_after", "revoked"}


def _purpose(value):
    try:
        return KeyPurpose(value)
    except (ValueError, TypeError) as exc:
        raise KeyProviderError("unsupported key purpose") from exc


def _timestamp(value):
    if type(value) is not int or value < 0 or value > 2**53 - 1:
        raise VerificationError("timestamp must be a nonnegative safe integer")
    return value


def _json_value(value, depth=0):
    if depth > 32:
        raise VerificationError("JSON nesting exceeds limit")
    if value is None or type(value) in (str, bool, int):
        if type(value) is int and abs(value) > 2**53 - 1:
            raise VerificationError("JSON integer exceeds interoperable range")
        return
    if type(value) is list:
        for item in value:
            _json_value(item, depth + 1)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for item in value.values():
            _json_value(item, depth + 1)
        return
    raise VerificationError("payload must contain strict JSON without floats")


def _canonical(value):
    _json_value(value)
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, UnicodeError, TypeError) as exc:
        raise VerificationError("invalid canonical JSON") from exc
    if len(encoded) > 1024 * 1024:
        raise VerificationError("envelope exceeds size limit")
    return encoded


def _decode(value, size):
    if type(value) is not str:
        raise VerificationError("base64 must be text")
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, TypeError) as exc:
        raise VerificationError("invalid base64") from exc
    if len(data) != size or base64.b64encode(data).decode("ascii") != value:
        raise VerificationError("noncanonical base64 or wrong size")
    return data


def _identity(public_point, purpose):
    if len(public_point) != 65 or public_point[0] != 4:
        raise VerificationError("invalid uncompressed P-256 public key")
    fingerprint = hashlib.sha256(public_point).hexdigest()
    return {"key_id": "cng-p256-sha256:" + fingerprint, "fingerprint": fingerprint,
            "algorithm": ALGORITHM, "purpose": _purpose(purpose).value,
            "public_key": base64.b64encode(public_point).decode("ascii")}


def _check(status, operation):
    if status != 0:
        raise KeyProviderError(f"{operation} failed: CNG 0x{status & 0xffffffff:08x}")


class _Cng:
    """Explicit pointer-width prototypes; loaded only on Windows."""
    def __init__(self):
        if sys.platform != "win32":
            raise KeyProviderError("production CNG keys require Windows")
        self.ncrypt = ctypes.WinDLL("ncrypt.dll")
        self.bcrypt = ctypes.WinDLL("bcrypt.dll")
        h, hp = ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)
        d, dp = ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)
        p, w = ctypes.c_void_p, ctypes.c_wchar_p
        signatures = {
            "NCryptOpenStorageProvider": [hp, w, d],
            "NCryptCreatePersistedKey": [h, hp, w, w, d, d],
            "NCryptOpenKey": [h, hp, w, d, d],
            "NCryptSetProperty": [h, w, p, d, d],
            "NCryptGetProperty": [h, w, p, d, dp, d],
            "NCryptFinalizeKey": [h, d],
            "NCryptExportKey": [h, h, w, p, p, d, dp, d],
            "NCryptSignHash": [h, p, p, d, p, d, dp, d],
            "NCryptDeleteKey": [h, d], "NCryptFreeObject": [h],
        }
        for name, arguments in signatures.items():
            function = getattr(self.ncrypt, name)
            function.argtypes, function.restype = arguments, ctypes.c_long
        signatures = {
            "BCryptOpenAlgorithmProvider": [ctypes.POINTER(p), w, w, d],
            "BCryptImportKeyPair": [p, p, w, ctypes.POINTER(p), p, d, d],
            "BCryptVerifySignature": [p, p, p, d, p, d, d],
            "BCryptDestroyKey": [p], "BCryptCloseAlgorithmProvider": [p, d],
        }
        for name, arguments in signatures.items():
            function = getattr(self.bcrypt, name)
            function.argtypes, function.restype = arguments, ctypes.c_long

    def public_point(self, handle):
        size = ctypes.c_uint32()
        _check(self.ncrypt.NCryptExportKey(handle, 0, "ECCPUBLICBLOB", None, None, 0,
                                          ctypes.byref(size), 0), "public export size")
        if size.value != 72:
            raise KeyProviderError("key is not an ECDSA P-256 key")
        output = ctypes.create_string_buffer(size.value)
        _check(self.ncrypt.NCryptExportKey(handle, 0, "ECCPUBLICBLOB", None, output,
                                          size.value, ctypes.byref(size), 0), "public export")
        blob = output.raw
        if struct.unpack("<II", blob[:8]) != (_PUBLIC_MAGIC, 32):
            raise KeyProviderError("unexpected public key type")
        return b"\x04" + blob[8:]

    def verify(self, public_point, digest, signature):
        algorithm, key = ctypes.c_void_p(), ctypes.c_void_p()
        try:
            _check(self.bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(algorithm),
                                                          "ECDSA_P256", None, 0),
                   "open verification algorithm")
            blob = struct.pack("<II", _PUBLIC_MAGIC, 32) + public_point[1:]
            _check(self.bcrypt.BCryptImportKeyPair(algorithm, None, "ECCPUBLICBLOB",
                                                  ctypes.byref(key), blob, len(blob), 0),
                   "import pinned public key")
            status = self.bcrypt.BCryptVerifySignature(key, None, digest, len(digest),
                                                       signature, len(signature), 0)
            if status != 0:
                raise VerificationError("invalid production signature")
        finally:
            if key.value:
                self.bcrypt.BCryptDestroyKey(key)
            if algorithm.value:
                self.bcrypt.BCryptCloseAlgorithmProvider(algorithm, 0)


class CngKeyProvider:
    """Current-user persisted, signing-only, non-exportable ECDSA P-256 key."""
    def __init__(self, local_name, purpose, cng, provider, key):
        self.local_name, self.purpose = local_name, purpose
        self._cng, self._provider, self._key = cng, provider, key

    @classmethod
    def _acquire(cls, local_name, purpose, create):
        purpose = _purpose(purpose)
        if type(local_name) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", local_name):
            raise KeyProviderError("local key name must be a simple explicit identifier")
        cng = _Cng()
        provider, key = ctypes.c_size_t(), ctypes.c_size_t()
        name = f"AgentHub.Production.v1.{purpose.value}.{local_name}"
        created = False
        try:
            _check(cng.ncrypt.NCryptOpenStorageProvider(ctypes.byref(provider), _PROVIDER, 0),
                   "open key provider")
            if create:
                _check(cng.ncrypt.NCryptCreatePersistedKey(provider, ctypes.byref(key),
                                                          "ECDSA_P256", name, 0, 0),
                       "explicit provision (never overwrite)")
                created = True
                for prop, value in (("Export Policy", 0), ("Key Usage", 2)):
                    number = ctypes.c_uint32(value)
                    _check(cng.ncrypt.NCryptSetProperty(key, prop, ctypes.byref(number), 4, 0),
                           "set " + prop)
                _check(cng.ncrypt.NCryptFinalizeKey(key, 0), "finalize key")
            else:
                _check(cng.ncrypt.NCryptOpenKey(provider, ctypes.byref(key), name, 0, 0),
                       "open existing key (no automatic recreation)")
            for prop, expected in (("Export Policy", 0), ("Key Usage", 2)):
                value, size = ctypes.c_uint32(), ctypes.c_uint32()
                _check(cng.ncrypt.NCryptGetProperty(key, prop, ctypes.byref(value), 4,
                                                   ctypes.byref(size), 0), "read " + prop)
                if size.value != 4 or value.value != expected:
                    raise KeyProviderError("key protection policy mismatch: " + prop)
            cng.public_point(key)
            return cls(local_name, purpose, cng, provider, key)
        except BaseException:
            if key.value:
                if created:
                    status = cng.ncrypt.NCryptDeleteKey(key, 0)
                    if status != 0:
                        cng.ncrypt.NCryptFreeObject(key)
                else:
                    cng.ncrypt.NCryptFreeObject(key)
            if provider.value:
                cng.ncrypt.NCryptFreeObject(provider)
            raise

    @classmethod
    def provision(cls, local_name, purpose):
        return cls._acquire(local_name, purpose, True)

    @classmethod
    def open(cls, local_name, purpose):
        return cls._acquire(local_name, purpose, False)

    def _require_open(self):
        if not self._key.value:
            raise KeyProviderError("key handle is closed")

    def public_identity(self):
        self._require_open()
        return _identity(self._cng.public_point(self._key), self.purpose)

    def trust_record(self, *, not_before, not_after, revoked=False):
        if _timestamp(not_before) >= _timestamp(not_after) or type(revoked) is not bool:
            raise VerificationError("invalid trust validity or revocation")
        return dict(self.public_identity(), not_before=not_before, not_after=not_after,
                    revoked=revoked)

    def sign_envelope(self, payload, *, operation, issued_at, expires_at):
        self._require_open()
        if type(payload) is not dict or type(operation) is not str or not re.fullmatch(
                r"[a-z][a-z0-9-]{0,79}", operation):
            raise KeyProviderError("payload must be an object and operation a domain name")
        if _timestamp(issued_at) >= _timestamp(expires_at):
            raise KeyProviderError("invalid envelope lifetime")
        identity = self.public_identity()
        envelope = {"schema": SCHEMA, "mode": "PRODUCTION", "algorithm": ALGORITHM,
                    "purpose": self.purpose.value, "operation": operation,
                    "key_id": identity["key_id"], "fingerprint": identity["fingerprint"],
                    "issued_at": issued_at, "expires_at": expires_at,
                    "payload": copy.deepcopy(payload)}
        digest = hashlib.sha256(_DOMAIN + _canonical(envelope)).digest()
        signature, size = ctypes.create_string_buffer(64), ctypes.c_uint32()
        _check(self._cng.ncrypt.NCryptSignHash(self._key, None, digest, len(digest),
                                              signature, 64, ctypes.byref(size), 0), "sign")
        if size.value != 64:
            raise KeyProviderError("unexpected P-256 signature size")
        envelope["signature"] = base64.b64encode(signature.raw).decode("ascii")
        return envelope

    def private_export_is_forbidden(self):
        """Query refusal only: never allocates or receives private key bytes."""
        self._require_open()
        size = ctypes.c_uint32()
        status = self._cng.ncrypt.NCryptExportKey(self._key, 0, "ECCPRIVATEBLOB", None,
                                                 None, 0, ctypes.byref(size), 0)
        if status == 0:
            raise KeyProviderError("private export unexpectedly allowed")
        # NTE_PERM / NTE_NOT_SUPPORTED are documented non-exportable refusals.
        if status & 0xffffffff not in (0x80090010, 0x80090029, 0x8009000B):
            raise KeyProviderError(f"unexpected export refusal 0x{status & 0xffffffff:08x}")
        return True

    def delete_disposable_for_test(self):
        """Only random keys reserved for REAL primitive tests can be deleted here."""
        if not re.fullmatch(r"disposable-test-[0-9a-f]{32}", self.local_name):
            raise KeyProviderError("deletion is restricted to disposable test keys")
        if self._key.value:
            _check(self._cng.ncrypt.NCryptDeleteKey(self._key, 0), "delete disposable key")
            self._key.value = 0  # NCryptDeleteKey already frees the handle.
        self.close()

    def close(self):
        if self._key.value:
            self._cng.ncrypt.NCryptFreeObject(self._key)
            self._key.value = 0
        if self._provider.value:
            self._cng.ncrypt.NCryptFreeObject(self._provider)
            self._provider.value = 0

    def __enter__(self):
        self._require_open()
        return self

    def __exit__(self, *_):
        self.close()

    def __del__(self):
        if hasattr(self, "_key"):
            self.close()


class TrustCatalogue:
    """Validated snapshot of caller-pinned public records; no trust-on-first-use."""
    def __init__(self, records):
        self._records = {}
        for source in records:
            record = copy.deepcopy(source)
            if type(record) is not dict or set(record) != _RECORD_FIELDS:
                raise VerificationError("invalid pinned trust record fields")
            try:
                identity = _identity(_decode(record["public_key"], 65), record["purpose"])
            except KeyProviderError as exc:
                raise VerificationError("invalid pinned key identity") from exc
            if any(record[field] != identity[field] for field in _IDENTITY_FIELDS):
                raise VerificationError("pinned public key fingerprint/identity mismatch")
            if _timestamp(record["not_before"]) >= _timestamp(record["not_after"]):
                raise VerificationError("invalid pinned key validity")
            if type(record["revoked"]) is not bool or record["key_id"] in self._records:
                raise VerificationError("invalid revocation or duplicate pinned key")
            self._records[record["key_id"]] = record

    def pins_fingerprint(self, fingerprint, *, purpose, now=None) -> bool:
        """Return true only for a current, non-revoked record of the exact purpose."""
        try:
            expected = _purpose(purpose).value
            current = _timestamp(int(time.time()) if now is None else now)
        except (KeyProviderError, TypeError, ValueError):
            return False
        if type(fingerprint) is not str:
            return False
        return any(
            record["fingerprint"] == fingerprint
            and record["purpose"] == expected
            and record["revoked"] is False
            and record["not_before"] <= current < record["not_after"]
            for record in self._records.values()
        )


def verify_envelope(envelope, catalogue, *, expected_purpose, expected_operation, now=None,
                    max_lifetime=None):
    """Verify domain, purpose, validity and signature against pinned public trust."""
    if not isinstance(catalogue, TrustCatalogue):
        raise VerificationError("caller-pinned TrustCatalogue is required")
    if type(envelope) is not dict or set(envelope) != _FIELDS:
        raise VerificationError("invalid production envelope fields")
    envelope = copy.deepcopy(envelope)
    try:
        expected_purpose = _purpose(expected_purpose).value
    except KeyProviderError as exc:
        raise VerificationError("invalid expected purpose") from exc
    if (envelope["schema"] != SCHEMA or envelope["mode"] != "PRODUCTION"
            or envelope["algorithm"] != ALGORITHM or envelope["purpose"] != expected_purpose
            or envelope["operation"] != expected_operation or type(envelope["payload"]) is not dict):
        raise VerificationError("production domain, purpose or operation mismatch")
    if type(envelope["key_id"]) is not str:
        raise VerificationError("invalid key identity")
    record = catalogue._records.get(envelope["key_id"])
    if record is None or record["revoked"] or record["purpose"] != expected_purpose:
        raise VerificationError("unknown, revoked or wrong-purpose key")
    if envelope["fingerprint"] != record["fingerprint"]:
        raise VerificationError("envelope fingerprint mismatch")
    now = _timestamp(int(time.time()) if now is None else now)
    issued, expiry = _timestamp(envelope["issued_at"]), _timestamp(envelope["expires_at"])
    if max_lifetime is not None:
        if type(max_lifetime) is not int or max_lifetime <= 0:
            raise VerificationError("invalid maximum envelope lifetime")
        if expiry - issued > max_lifetime:
            raise VerificationError("envelope exceeds maximum lifetime")
    if not record["not_before"] <= issued <= now < expiry <= record["not_after"]:
        raise VerificationError("envelope or pinned key outside validity interval")
    signature = _decode(envelope.pop("signature"), 64)
    digest = hashlib.sha256(_DOMAIN + _canonical(envelope)).digest()
    try:
        _Cng().verify(_decode(record["public_key"], 65), digest, signature)
    except VerificationError:
        raise
    except KeyProviderError as exc:
        raise VerificationError("native signature verification unavailable") from exc
    return copy.deepcopy(envelope["payload"])
