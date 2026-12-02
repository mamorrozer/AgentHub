"""Canonical JSON, strict base64url and Ed25519 primitives for A6.1.

All cryptographic operations use the installed ``cryptography`` library.
No custom curve arithmetic, no HMAC substitute.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .errors import A6Error

B64URL_ALPHABET = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)

DOMAINS = {
    "ATTESTATION": b"AH-A6-ATTESTATION\x00",
    "ENVELOPE_V3": b"AH-A6-ENVELOPE-V3\x00",
    "LAUNCH_GRANT": b"AH-A6-LAUNCH-GRANT\x00",
    "LAUNCH_FACT": b"AH-A6-LAUNCH-FACT\x00",
    "OUTCOME_FACT": b"AH-A6-OUTCOME-FACT\x00",
}

MAX_CANONICAL_BYTES = 256 * 1024
MAX_FIELD_CHARS = 4096
MAX_DEPTH = 8


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_decode_strict(text: str) -> bytes:
    """Strict URL-safe base64url: no padding, no whitespace, no '+'/'/'."""
    if not isinstance(text, str) or not text:
        raise A6Error("PINNED_KEY_INVALID", "base64url value must be a non-empty string")
    if any(ch not in B64URL_ALPHABET for ch in text):
        raise A6Error("PINNED_KEY_INVALID", "base64url contains illegal characters")
    pad = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode((text + pad).encode("ascii"))
    except (binascii.Error, ValueError) as exc:
        raise A6Error("PINNED_KEY_INVALID", f"base64url decode failed: {exc}") from exc


def _reject_pairs(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise A6Error("ATTESTATION_DUPLICATE_KEY", f"duplicate key {k!r}")
        out[k] = v
    return out


def _reject_constant(value):
    raise A6Error("ATTESTATION_NUMERIC_INVALID", f"illegal JSON constant {value}")


def parse_json_strict(raw: bytes) -> Any:
    """Parse with duplicate-key rejection and no NaN/Infinity."""
    if not isinstance(raw, (bytes, bytearray)):
        raise A6Error("ATTESTATION_NOT_CANONICAL", "input must be bytes")
    if len(raw) > MAX_CANONICAL_BYTES:
        raise A6Error("ATTESTATION_TOO_LARGE", "payload exceeds 256 KiB")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise A6Error("ATTESTATION_NOT_CANONICAL", "payload is not UTF-8") from exc
    try:
        return json.loads(text, object_pairs_hook=_reject_pairs,
                          parse_constant=_reject_constant)
    except A6Error:
        raise
    except ValueError as exc:
        raise A6Error("ATTESTATION_NOT_CANONICAL", f"invalid JSON: {exc}") from exc


def _walk(obj, depth=0):
    if depth > MAX_DEPTH:
        raise A6Error("ATTESTATION_TOO_LARGE", "JSON depth exceeds 8")
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str):
                raise A6Error("ATTESTATION_NOT_CANONICAL", "non-string key")
            if len(k) > MAX_FIELD_CHARS:
                raise A6Error("ATTESTATION_TOO_LARGE", "key too long")
            _walk(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            _walk(v, depth + 1)
    elif isinstance(obj, bool) or obj is None:
        return
    elif isinstance(obj, int):
        return
    elif isinstance(obj, str):
        if len(obj) > MAX_FIELD_CHARS:
            raise A6Error("ATTESTATION_TOO_LARGE", "string field too long")
        return
    else:
        raise A6Error("ATTESTATION_NUMERIC_INVALID",
                      f"non-integer numeric or unsupported type {type(obj).__name__}")


def canonical_json_bytes(obj: Any) -> bytes:
    """Canonical form: sorted keys, compact separators, UTF-8, integers only."""
    _walk(obj)
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(raw) > MAX_CANONICAL_BYTES:
        raise A6Error("ATTESTATION_TOO_LARGE", "canonical payload exceeds 256 KiB")
    return raw


def signing_bytes(obj: dict, domain: str) -> bytes:
    try:
        prefix = DOMAINS[domain]
    except KeyError as exc:
        raise ValueError(f"unknown signing domain: {domain}") from exc
    return prefix + canonical_json_bytes(obj)


def strip_signature(obj: dict, field: str) -> dict:
    return {k: v for k, v in obj.items() if k != field}


class Ed25519Box:
    """Thin wrapper over cryptography Ed25519 with explicit domain separation."""

    @staticmethod
    def generate_test_only_key() -> Ed25519PrivateKey:
        return Ed25519PrivateKey.generate()

    @staticmethod
    def public_bytes(key: Ed25519PrivateKey | Ed25519PublicKey) -> bytes:
        pub = key.public_key() if isinstance(key, Ed25519PrivateKey) else key
        return pub.public_bytes(Encoding.Raw, PublicFormat.Raw)  # 32 RFC 8032 bytes

    @staticmethod
    def key_id(key) -> str:
        return sha256_hex(Ed25519Box.public_bytes(key))

    @staticmethod
    def sign(obj: dict, domain: str, private_key: Ed25519PrivateKey,
             signature_field: str) -> dict:
        body = strip_signature(obj, signature_field)
        sig = private_key.sign(signing_bytes(body, domain))
        out = dict(body)
        out[signature_field] = b64url_encode(sig)
        return out

    @staticmethod
    def verify(signed_obj: dict, domain: str, public_key: Ed25519PublicKey,
               signature_field: str, code: str = "ATTESTATION_SIGNATURE_INVALID") -> dict:
        if signature_field not in signed_obj:
            raise A6Error(code, f"missing {signature_field}", "signature_field_missing")
        sig_text = signed_obj[signature_field]
        try:
            sig = b64url_decode_strict(sig_text)
        except A6Error as exc:
            raise A6Error(code, "malformed signature encoding", "signature_decode") from exc
        body = strip_signature(signed_obj, signature_field)
        try:
            public_key.verify(sig, signing_bytes(body, domain))
        except A6Error:
            raise  # canonical/schema errors keep their own precise reason code
        except Exception as exc:
            raise A6Error(code, "Ed25519 verification failed", "ed25519_verify") from exc
        return body

    @staticmethod
    def load_public(raw_or_b64) -> Ed25519PublicKey:
        if isinstance(raw_or_b64, Ed25519PrivateKey):
            raw = Ed25519Box.public_bytes(raw_or_b64)
        elif isinstance(raw_or_b64, Ed25519PublicKey):
            raw = Ed25519Box.public_bytes(raw_or_b64)
        elif isinstance(raw_or_b64, str):
            raw = b64url_decode_strict(raw_or_b64)
        else:
            raw = raw_or_b64
        if len(raw) != 32:
            raise A6Error("PINNED_KEY_INVALID", "public key must be 32 bytes")
        return Ed25519PublicKey.from_public_bytes(raw)
