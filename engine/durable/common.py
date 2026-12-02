"""Canonical JSON, deterministic hashes and small validation helpers.

TEST_ONLY / MOCK_PASS.  Canonical form: UTF-8 JSON, recursively sorted keys,
no insignificant whitespace, ensure_ascii=False.  Every persisted payload is
hashed over this exact byte string, never over Python ``repr`` or dict order.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Mapping, Union

from .errors import INVALID_ARGUMENT, DurableCoreError

Payload = Union[Mapping[str, Any], bytes, str]

MAX_TTL_SECONDS = 86400


def canonical_bytes(payload: Payload) -> bytes:
    """Return canonical UTF-8 bytes for a JSON-compatible payload or bytes."""
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, str):
        return payload.encode("utf-8")
    try:
        text = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise DurableCoreError(INVALID_ARGUMENT, f"payload is not canonical JSON: {exc}") from exc
    return text.encode("utf-8")


def canonical_hash(payload: Payload) -> str:
    """SHA-256 of the canonical byte representation."""
    return hashlib.sha256(canonical_bytes(payload)).hexdigest()


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def require_nonempty(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DurableCoreError(INVALID_ARGUMENT, f"{name} must be a non-empty string")
    return value


def require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise DurableCoreError(INVALID_ARGUMENT, f"{name} must be a bool")
    return value


def require_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise DurableCoreError(INVALID_ARGUMENT, f"{name} must be a positive int")
    return value


def validate_ttl(ttl_seconds: Any) -> int:
    ttl = require_positive_int(ttl_seconds, "ttl_seconds")
    if ttl > MAX_TTL_SECONDS:
        raise DurableCoreError(INVALID_ARGUMENT, "ttl_seconds exceeds TEST_ONLY maximum")
    return ttl


def json_dump(payload: Payload) -> str:
    """Lossless text for storage; canonical hash is computed independently."""
    if isinstance(payload, bytes):
        return payload.decode("utf-8", errors="strict")
    if isinstance(payload, str):
        return payload
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def json_load(text: str) -> Any:
    return json.loads(text)


def call_crash_hook(hook: Any, point: str) -> None:
    """Test-only crash/fault hook.  Exceptions are never swallowed."""
    if hook is not None:
        hook(point)
