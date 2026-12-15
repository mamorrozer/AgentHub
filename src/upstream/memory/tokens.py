"""Size accounting with a hard rule: never invent Token counts.

Only characters/bytes are measured locally.  A Token figure is recorded solely
when a caller supplies an actual measurement (provider usage report, tokenizer
run, etc.).  Otherwise the field stays "UNKNOWN", matching the rest of
AgentHub's telemetry contract.
"""
from __future__ import annotations

from typing import Any

from . import config as C
from .util import canonical_json


def measurement(tokens: int | None, method: str, source: str = "") -> dict | None:
    """Declare a *measured* token count.  Invalid input yields None (=> UNKNOWN)."""
    if tokens is None:
        return None
    try:
        value = int(tokens)
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    return {"tokens": value, "method": method or "unspecified", "source": source, "measured": True}


def apply(pack: dict, measured: dict | None, note: str = "") -> dict:
    if measured and measured.get("measured"):
        pack["tokens"] = int(measured["tokens"])
        pack["token_note"] = f"measured via {measured['method']}" + (f" ({measured['source']})" if measured.get("source") else "")
    else:
        pack["tokens"] = C.TOKEN_UNKNOWN
        pack["token_note"] = note or C.TOKEN_NOTE
    return pack


def text_size(text: str) -> dict:
    return {
        "chars": len(text or ""),
        "bytes": len((text or "").encode("utf-8")),
        "lines": (text or "").count("\n") + 1 if text else 0,
    }


def json_size(payload: Any) -> dict:
    return text_size(canonical_json(payload))


def ratio(packed: dict, raw: dict) -> float:
    raw_chars = max(1, int(raw.get("chars", 0) or 0))
    return round(int(packed.get("chars", 0) or 0) / raw_chars, 4)


def compact_ratio(packed_chars: int, raw_chars: int) -> float:
    return round(float(packed_chars) / float(max(1, raw_chars)), 4)
