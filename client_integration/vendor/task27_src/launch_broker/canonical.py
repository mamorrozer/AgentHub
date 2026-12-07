"""Canonical JSON, digests and UTC timestamps.

The canonical form is byte-identical to the frozen A6/Host-authority encoders:

* sorted object keys, compact separators, UTF-8, no NaN/Infinity;
* only dict / list / str / bool / int / None (no floats);
* 256 KiB and depth-8 bounds.

Facts use second-precision timestamps (``YYYY-MM-DDTHH:MM:SSZ``) because both
the frozen A6 ``os_identity.pins.parse_utc`` (exactly 20 chars) and the frozen
Host-authority ``common.parse_utc`` (must end in ``Z``) accept that shape.
Local store columns use microsecond precision for ordering.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from .errors import BrokerError, NON_CANONICAL_BYTES, SCHEMA_INVALID

MAX_CANONICAL_BYTES = 256 * 1024
MAX_FIELD_CHARS = 4096
MAX_DEPTH = 8


def sha256_hex(data: bytes) -> str:
    if not isinstance(data, (bytes, bytearray)):
        raise BrokerError(SCHEMA_INVALID, "sha256 input must be bytes")
    return hashlib.sha256(bytes(data)).hexdigest()


def _walk(obj: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise BrokerError(SCHEMA_INVALID, "JSON depth exceeds 8")
    if isinstance(obj, dict):
        for key, value in obj.items():
            if not isinstance(key, str) or len(key) > MAX_FIELD_CHARS:
                raise BrokerError(SCHEMA_INVALID, "invalid JSON key")
            _walk(value, depth + 1)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            _walk(value, depth + 1)
    elif isinstance(obj, (bool, int)) or obj is None:
        return
    elif isinstance(obj, str):
        if len(obj) > MAX_FIELD_CHARS:
            raise BrokerError(SCHEMA_INVALID, "string field too long")
    else:
        raise BrokerError(SCHEMA_INVALID,
                          f"unsupported canonical JSON type {type(obj).__name__}")


def canonical_json_bytes(obj: Any) -> bytes:
    _walk(obj)
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(raw) > MAX_CANONICAL_BYTES:
        raise BrokerError(SCHEMA_INVALID, "canonical payload exceeds 256 KiB")
    return raw


def _reject_pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise BrokerError(SCHEMA_INVALID, f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def _reject_constant(value):
    raise BrokerError(SCHEMA_INVALID, f"illegal JSON constant {value}")


def parse_json_strict(raw: bytes) -> Any:
    if not isinstance(raw, (bytes, bytearray)):
        raise BrokerError(SCHEMA_INVALID, "payload must be bytes")
    if len(raw) > MAX_CANONICAL_BYTES:
        raise BrokerError(SCHEMA_INVALID, "payload exceeds 256 KiB")
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BrokerError(NON_CANONICAL_BYTES, "payload is not UTF-8") from exc
    try:
        return json.loads(text, object_pairs_hook=_reject_pairs,
                          parse_constant=_reject_constant)
    except BrokerError:
        raise
    except ValueError as exc:
        raise BrokerError(NON_CANONICAL_BYTES, f"invalid JSON: {exc}") from exc


def parse_json_canonical(raw: bytes) -> Any:
    obj = parse_json_strict(raw)
    if canonical_json_bytes(obj) != bytes(raw):
        raise BrokerError(NON_CANONICAL_BYTES,
                          "transmitted bytes are not the canonical encoding")
    return obj


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_sec(value: datetime | None = None) -> str:
    """20-character UTC timestamp accepted by both frozen parsers."""
    value = value or utc_now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_micro(value: datetime | None = None) -> str:
    value = value or utc_now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z")


def parse_utc_sec(text: str) -> datetime:
    if not isinstance(text, str) or len(text) != 20 or text[19] != "Z":
        raise BrokerError("FACT_TIME_INVALID", f"invalid UTC timestamp {text!r}")
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise BrokerError("FACT_TIME_INVALID", str(exc)) from exc


def parse_utc_any(text: str) -> datetime:
    if not isinstance(text, str) or not text.endswith("Z"):
        raise BrokerError("FACT_TIME_INVALID", f"invalid UTC timestamp {text!r}")
    try:
        return datetime.fromisoformat(text[:-1] + "+00:00").astimezone(timezone.utc)
    except ValueError as exc:
        raise BrokerError("FACT_TIME_INVALID", str(exc)) from exc


def require_fields(obj: dict, fields, code: str = SCHEMA_INVALID) -> None:
    if not isinstance(obj, dict):
        raise BrokerError(code, "object must be a mapping")
    missing = [name for name in fields if name not in obj]
    if missing:
        raise BrokerError(code, f"missing fields: {missing}")
