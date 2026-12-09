"""TEST_ONLY Ed25519 signing with the frozen A6 domain separation.

The signing bytes are exactly ``<domain-prefix> + canonical_json_bytes(body)``
so a fact produced here verifies with both frozen implementations:

* ``host_authority.protocol`` (hex signature, Host Fact Store path);
* ``os_identity.protocol``    (base64url signature, A6 PlanRunner path).

A single canonical body is signed twice (hex and base64url projections) because
the two frozen verifiers expect different signature encodings in the same field
name.  The projections are not two facts: the body is identical and the launch
id/digests bind them.
"""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass

from .canonical import canonical_json_bytes, sha256_hex
from .errors import (BrokerError, KEY_ID_MISMATCH, KEY_MODE_INVALID,
                     KEY_PROVIDER_MISSING, SCHEMA_INVALID)

try:  # pragma: no cover - import failure is reported, not hidden
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey, Ed25519PublicKey,
    )
    CRYPTO_AVAILABLE = True
    CRYPTO_IMPORT_ERROR = None
except Exception as exc:  # pragma: no cover
    CRYPTO_AVAILABLE = False
    CRYPTO_IMPORT_ERROR = str(exc)
    Ed25519PrivateKey = Ed25519PublicKey = object  # type: ignore
    InvalidSignature = Exception  # type: ignore

DOMAINS = {
    "LAUNCH_GRANT": b"AH-A6-LAUNCH-GRANT\x00",
    "LAUNCH_FACT": b"AH-A6-LAUNCH-FACT\x00",
    "OUTCOME_FACT": b"AH-A6-OUTCOME-FACT\x00",
}

MODE_TEST_ONLY = "TEST_ONLY"
MODE_LOCAL_TRUSTED_OWNER = "LOCAL_TRUSTED_OWNER"
MODE_PRODUCTION = "PRODUCTION"
ALLOWED_KEY_MODES = frozenset({MODE_TEST_ONLY, MODE_LOCAL_TRUSTED_OWNER, MODE_PRODUCTION})
ALGORITHM = "Ed25519"

B64URL_ALPHABET = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)


def _require_provider() -> None:
    if not CRYPTO_AVAILABLE:
        raise BrokerError(KEY_PROVIDER_MISSING,
                          f"cryptography provider unavailable: {CRYPTO_IMPORT_ERROR}")


def b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode("ascii")


def b64url_decode_strict(text: str) -> bytes:
    if not isinstance(text, str) or not text:
        raise BrokerError(KEY_MODE_INVALID, "base64url value must be non-empty")
    if any(ch not in B64URL_ALPHABET for ch in text):
        raise BrokerError(KEY_MODE_INVALID, "illegal base64url character")
    try:
        return base64.urlsafe_b64decode((text + "=" * (-len(text) % 4)).encode("ascii"))
    except (binascii.Error, ValueError) as exc:
        raise BrokerError(KEY_MODE_INVALID, "base64url decode failed") from exc


def public_fingerprint(raw_public: bytes) -> str:
    if not isinstance(raw_public, (bytes, bytearray)) or len(bytes(raw_public)) != 32:
        raise BrokerError(KEY_MODE_INVALID, "Ed25519 public key must be 32 bytes")
    return sha256_hex(bytes(raw_public))


def signing_bytes(body: dict, domain: str) -> bytes:
    try:
        prefix = DOMAINS[domain]
    except KeyError as exc:
        raise BrokerError(SCHEMA_INVALID, f"unknown signing domain {domain}") from exc
    return prefix + canonical_json_bytes(body)


@dataclass(frozen=True)
class PublicKey:
    public_bytes: bytes
    key_id: str
    mode: str = MODE_TEST_ONLY
    algorithm: str = ALGORITHM

    @classmethod
    def from_hex(cls, raw_hex: str, *, mode: str = MODE_TEST_ONLY) -> "PublicKey":
        _require_provider()
        if mode not in ALLOWED_KEY_MODES:
            raise BrokerError(KEY_MODE_INVALID, f"unsupported key mode {mode!r}")
        raw = bytes.fromhex(raw_hex)
        if len(raw) != 32:
            raise BrokerError(KEY_MODE_INVALID, "Ed25519 public key must be 32 bytes")
        key_id = public_fingerprint(raw)
        return cls(raw, key_id, mode, ALGORITHM)

    @classmethod
    def from_b64(cls, text: str, *, mode: str = MODE_TEST_ONLY) -> "PublicKey":
        return cls.from_hex(b64url_decode_strict(text).hex(), mode=mode)

    def to_dict(self) -> dict:
        return {
            "algorithm": ALGORITHM,
            "mode": self.mode,
            "key_id": self.key_id,
            "public_key_b64url": b64url_encode(self.public_bytes),
        }

    def _as_provider_key(self):
        _require_provider()
        return Ed25519PublicKey.from_public_bytes(self.public_bytes)

    def verify_hex(self, message: bytes, signature_hex: str) -> bool:
        try:
            signature = bytes.fromhex(signature_hex)
            if len(signature) != 64:
                return False
            self._as_provider_key().verify(signature, bytes(message))
            return True
        except (InvalidSignature, ValueError, TypeError):
            return False

    def verify_b64(self, message: bytes, signature_b64: str) -> bool:
        try:
            signature = b64url_decode_strict(signature_b64)
            if len(signature) != 64:
                return False
            self._as_provider_key().verify(signature, bytes(message))
            return True
        except (InvalidSignature, ValueError, TypeError, BrokerError):
            return False


@dataclass(frozen=True)
class SigningKey:
    private_bytes: bytes
    key_id: str
    mode: str = MODE_TEST_ONLY
    algorithm: str = ALGORITHM

    @classmethod
    def generate(cls, *, mode: str = MODE_TEST_ONLY) -> "SigningKey":
        _require_provider()
        if mode not in ALLOWED_KEY_MODES:
            raise BrokerError(KEY_MODE_INVALID, f"unsupported key mode {mode!r}")
        private = Ed25519PrivateKey.generate()
        raw = private.private_bytes(serialization.Encoding.Raw,
                                   serialization.PrivateFormat.Raw,
                                   serialization.NoEncryption())
        pub = private.public_key().public_bytes(serialization.Encoding.Raw,
                                               serialization.PublicFormat.Raw)
        return cls(raw, public_fingerprint(pub), mode, ALGORITHM)

    @classmethod
    def from_hex(cls, text: str, *, mode: str = MODE_TEST_ONLY) -> "SigningKey":
        _require_provider()
        if mode not in ALLOWED_KEY_MODES:
            raise BrokerError(KEY_MODE_INVALID, f"unsupported key mode {mode!r}")
        raw = bytes.fromhex(text.strip())
        if len(raw) != 32:
            raise BrokerError(KEY_MODE_INVALID, "Ed25519 private key must be 32 bytes")
        private = Ed25519PrivateKey.from_private_bytes(raw)
        pub = private.public_key().public_bytes(serialization.Encoding.Raw,
                                                serialization.PublicFormat.Raw)
        return cls(raw, public_fingerprint(pub), mode, ALGORITHM)

    @property
    def public_key(self) -> PublicKey:
        _require_provider()
        private = Ed25519PrivateKey.from_private_bytes(self.private_bytes)
        pub = private.public_key().public_bytes(serialization.Encoding.Raw,
                                                serialization.PublicFormat.Raw)
        return PublicKey(pub, self.key_id, self.mode, self.algorithm)

    def _sign(self, message: bytes) -> bytes:
        _require_provider()
        return Ed25519PrivateKey.from_private_bytes(self.private_bytes).sign(bytes(message))

    def to_dict(self, *, include_private: bool = False) -> dict:
        out = self.public_key.to_dict()
        if include_private:
            out["private_key_hex"] = self.private_bytes.hex()
        return out

    def to_file_dict(self) -> dict:
        return {
            "schema": "ah-test-only-key/1",
            "mode": MODE_TEST_ONLY,
            "algorithm": ALGORITHM,
            "key_id": self.key_id,
            "private_key_hex": self.private_bytes.hex(),
        }


def sign_hex(body: dict, domain: str, key: SigningKey,
             signature_field: str) -> dict:
    if key.mode not in ALLOWED_KEY_MODES:
        raise BrokerError(KEY_MODE_INVALID, f"unsupported key mode {key.mode!r}")
    if signature_field in body:
        body = {k: v for k, v in body.items() if k != signature_field}
    signed = dict(body)
    signed[signature_field] = key._sign(signing_bytes(body, domain)).hex()
    return signed


def sign_b64(body: dict, domain: str, key: SigningKey,
             signature_field: str) -> dict:
    if key.mode not in ALLOWED_KEY_MODES:
        raise BrokerError(KEY_MODE_INVALID, f"unsupported key mode {key.mode!r}")
    if signature_field in body:
        body = {k: v for k, v in body.items() if k != signature_field}
    signed = dict(body)
    signed[signature_field] = b64url_encode(
        key._sign(signing_bytes(body, domain)))
    return signed


def verify_hex(signed: dict, domain: str, public: PublicKey,
               signature_field: str, code: str) -> dict:
    if not isinstance(signed, dict):
        raise BrokerError(code, "signed object must be a mapping")
    if signature_field not in signed or not isinstance(signed[signature_field], str):
        raise BrokerError(code, f"missing {signature_field}")
    body = {k: v for k, v in signed.items() if k != signature_field}
    if not public.verify_hex(signing_bytes(body, domain), signed[signature_field]):
        raise BrokerError(code, "Ed25519 signature verification failed")
    return body


def verify_b64(signed: dict, domain: str, public: PublicKey,
               signature_field: str, code: str) -> dict:
    if not isinstance(signed, dict):
        raise BrokerError(code, "signed object must be a mapping")
    if signature_field not in signed or not isinstance(signed[signature_field], str):
        raise BrokerError(code, f"missing {signature_field}")
    body = {k: v for k, v in signed.items() if k != signature_field}
    if not public.verify_b64(signing_bytes(body, domain), signed[signature_field]):
        raise BrokerError(code, "Ed25519 signature verification failed")
    return body


def require_declared_mode(body: dict) -> str:
    mode = body.get("mode")
    if mode not in ALLOWED_KEY_MODES:
        raise BrokerError(KEY_MODE_INVALID, f"unknown mode {mode!r}")
    test_only = body.get("test_only")
    if mode == MODE_TEST_ONLY:
        if test_only is not True:
            raise BrokerError(TEST_ONLY_ESCALATION,
                              "TEST_ONLY artifact must carry test_only=true")
    else:
        if test_only is not False:
            raise BrokerError(TEST_ONLY_ESCALATION,
                              f"{mode} artifact must carry test_only=false")
    return mode


def require_test_only_mode(body: dict) -> None:
    if body.get("mode") != MODE_TEST_ONLY:
        raise BrokerError(MODE_INVALID,
                          "this build only supports mode=TEST_ONLY")
    if body.get("test_only") is not True:
        raise BrokerError(TEST_ONLY_ESCALATION,
                          "TEST_ONLY artifact must carry test_only=true")


def assert_key_id(body: dict, public: PublicKey, field: str = "authority_key_id") -> None:
    if body.get(field) != public.key_id:
        raise BrokerError(KEY_ID_MISMATCH,
                          f"{field} is not the pinned key fingerprint")
    if public.key_id != public_fingerprint(public.public_bytes):
        raise BrokerError(KEY_ID_MISMATCH, "pinned key id is not its fingerprint")


def load_signing_key_file(path: str) -> SigningKey:
    from .canonical import parse_json_strict
    with open(path, "rb") as handle:
        doc = parse_json_strict(handle.read())
    if not isinstance(doc, dict) or doc.get("mode") != MODE_TEST_ONLY:
        raise BrokerError(KEY_MODE_INVALID, "key file is not marked TEST_ONLY")
    value = doc.get("private_key_hex")
    if not isinstance(value, str) or not value:
        raise BrokerError(KEY_MODE_INVALID, "private_key_hex is missing")
    key = SigningKey.from_hex(value)
    if doc.get("key_id") and doc["key_id"] != key.key_id:
        raise BrokerError(KEY_ID_MISMATCH, "key file id does not match the key")
    return key


def load_public_key_file(path: str) -> PublicKey:
    from .canonical import parse_json_strict
    with open(path, "rb") as handle:
        doc = parse_json_strict(handle.read())
    if not isinstance(doc, dict) or doc.get("mode") != MODE_TEST_ONLY:
        raise BrokerError(KEY_MODE_INVALID, "key file is not marked TEST_ONLY")
    value = doc.get("public_key_b64url")
    if not isinstance(value, str) or not value:
        raise BrokerError(KEY_MODE_INVALID, "public_key_b64url is missing")
    key = PublicKey.from_b64(value)
    if doc.get("key_id") and doc["key_id"] != key.key_id:
        raise BrokerError(KEY_ID_MISMATCH, "key file id does not match the key")
    return key
