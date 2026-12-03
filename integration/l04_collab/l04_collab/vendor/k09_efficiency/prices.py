"""Time-window price and quota policy — verified, never assumed.

The user may configure different prices or call quotas for different time
periods.  A window is allowed to influence a routing decision only when all of
the following hold:

* ``verified`` is true;
* ``verified_at`` parses and is not in the future relative to the decision time;
* an evidence ``source`` is present;
* the optional ``expires_at`` has not passed.

An unverified window is reported (so the user can see it was noticed) but the
base price is used, and ``cheaper_than_base`` stays ``None``.  K09 never says
"this period is cheaper" without a verified price that actually shows it.
"""
from __future__ import annotations

import json
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from . import labels

SCHEMA = "agenthub.k09.prices/1"

DEFAULT_CONFIG = {
    "schema": "agenthub.k09.config/1",
    "timezone_offset": "+08:00",
    "currency": "UNKNOWN",
    "base_prices": {},
    "price_windows": [],
    "quota": {"budget": {}, "windows": []},
    "profile": {"min_samples": 5, "percentiles": [50, 90, 95]},
    "strategy": {
        "offline": {"allow_online": False},
        "saver": {"success": 0.25, "cost": 0.45, "latency": 0.15, "capability": 0.15},
        "balanced": {"success": 0.35, "cost": 0.30, "latency": 0.20, "capability": 0.15},
        "performance": {"success": 0.45, "cost": 0.05, "latency": 0.30, "capability": 0.20},
        "min_samples": 5,
    },
    "clients": [
        {"client_id": "local", "models": ["local/deterministic"],
         "capabilities": ["text", "code", "file_write"], "cost_tier": "none",
         "authorized": True, "logged_in": True, "health": "OK",
         "subscription": "ACTIVE", "readonly_text": False},
        {"client_id": "codex", "models": ["codex-local"],
         "capabilities": ["text", "code", "file_write"], "cost_tier": "standard",
         "authorized": True, "logged_in": True, "health": "OK",
         "subscription": "ACTIVE", "readonly_text": False},
        {"client_id": "doubao", "models": ["client-default"],
         "capabilities": ["text", "code"], "cost_tier": "economy",
         "authorized": True, "logged_in": True, "health": "OK",
         "subscription": "ACTIVE", "readonly_text": False},
    ],
}

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TIER_RANK = {"none": 0, "economy": 1, "standard": 2, "premium": 3,
             "UNKNOWN": 1.5}


def _merge(base: dict, override: dict) -> dict:
    out = json.loads(json.dumps(base))
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path=None) -> dict:
    if not path:
        return json.loads(json.dumps(DEFAULT_CONFIG))
    body = json.loads(Path(path).read_text(encoding="utf-8-sig")) or {}
    return _merge(DEFAULT_CONFIG, body)


def normalise_config(body) -> dict:
    return _merge(DEFAULT_CONFIG, body or {})


def _offset_tz(config: dict):
    raw = str(config.get("timezone_offset") or "+08:00")
    sign = 1 if raw.startswith("+") else -1
    raw = raw.lstrip("+-")
    hours, _, minutes = raw.partition(":")
    return timezone(sign * timedelta(hours=int(hours or 0), minutes=int(minutes or 0)))


def local_now(config: dict, now=None) -> datetime:
    tz = _offset_tz(config)
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=tz)
    return now.astimezone(tz)


def _parse_hhmm(value, default):
    try:
        hour, minute = str(value).split(":")
        return time(int(hour), int(minute))
    except (TypeError, ValueError):
        return default


def _window_time(window: dict):
    return (_parse_hhmm(window.get("start"), time(0, 0)),
            _parse_hhmm(window.get("end"), time(23, 59)))


def _days_match(window: dict, moment: datetime) -> bool:
    days = window.get("days")
    if not days or days == "*" or days == ["*"]:
        return True
    wanted = {str(d).strip().lower()[:3] for d in days}
    return DAY_NAMES[moment.weekday()] in wanted


def _date_match(window: dict, moment: datetime) -> bool:
    for key, op in (("date_from", "ge"), ("date_to", "le")):
        raw = window.get(key)
        if not raw:
            continue
        try:
            bound = datetime.fromisoformat(str(raw)).date()
        except ValueError:
            return False
        if op == "ge" and moment.date() < bound:
            return False
        if op == "le" and moment.date() > bound:
            return False
    return True


def window_matches(window: dict, moment: datetime) -> bool:
    if not _days_match(window, moment) or not _date_match(window, moment):
        return False
    start, end = _window_time(window)
    current = moment.time().replace(second=0, microsecond=0)
    if start <= end:
        return start <= current < end
    # overnight window, e.g. 22:00 -> 06:00
    return current >= start or current < end


def _parse_stamp(value):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def verification(window: dict, now: datetime) -> dict:
    """Return ``verified`` plus the exact reasons a window is not trusted."""
    reasons = []
    if window.get("verified") is not True:
        reasons.append("NOT_MARKED_VERIFIED")
    source = str(window.get("source") or "").strip()
    if not source:
        reasons.append("NO_EVIDENCE_SOURCE")
    verified_at = _parse_stamp(window.get("verified_at"))
    if verified_at is None:
        reasons.append("NO_VERIFIED_AT")
    elif verified_at > now.astimezone(timezone.utc):
        reasons.append("VERIFIED_AT_IN_FUTURE")
    expires_at = _parse_stamp(window.get("expires_at"))
    if expires_at is not None and expires_at <= now.astimezone(timezone.utc):
        reasons.append("VERIFICATION_EXPIRED")
    return {"verified": not reasons, "reasons": reasons,
            "verified_at": window.get("verified_at"), "source": source or None,
            "status": labels.VERIFIED if not reasons else labels.UNVERIFIED}


def _lookup(mapping: dict, client: str, model: str):
    if not isinstance(mapping, dict):
        return None
    for key in (client, "*"):
        block = mapping.get(key)
        if not isinstance(block, dict):
            continue
        for model_key in (model, "*"):
            value = block.get(model_key)
            if isinstance(value, dict):
                return value
    return None


def _normalise_price(raw: dict) -> dict:
    out = {
        "input_per_1k": raw.get("input_per_1k"),
        "output_per_1k": raw.get("output_per_1k"),
        "cache_read_per_1k": raw.get("cache_read_per_1k"),
        "cache_write_per_1k": raw.get("cache_write_per_1k"),
        "currency": raw.get("currency"),
        "zero_model": bool(raw.get("zero_model")),
        "source": raw.get("source"),
        "verified": raw.get("verified") is True,
        "verified_at": raw.get("verified_at"),
        "expires_at": raw.get("expires_at"),
        "note": raw.get("note"),
    }
    for key in ("input_per_1k", "output_per_1k", "cache_read_per_1k",
                "cache_write_per_1k"):
        value = out[key]
        if value is not None:
            try:
                out[key] = float(value)
            except (TypeError, ValueError):
                out[key] = None
    return out


def _blend(price: dict):
    """Blended price for comparison only (70% input / 30% output)."""
    if not price:
        return None
    inp, outp = price.get("input_per_1k"), price.get("output_per_1k")
    if inp is None or outp is None:
        if inp is None and outp is None:
            return None
        return float(inp if inp is not None else outp)
    return float(inp) * 0.7 + float(outp) * 0.3


def resolve_price(config: dict, client: str, model: str, now=None) -> dict:
    """Resolve the effective price, with an explicit verification state."""
    config = normalise_config(config)
    moment = local_now(config, now)
    utc_now = moment.astimezone(timezone.utc)
    base = _lookup(config.get("base_prices") or {}, client, model)
    base = _normalise_price(base) if base else None

    matched = []
    for window in config.get("price_windows") or []:
        if not window_matches(window, moment):
            continue
        price = _lookup(window.get("prices") or {}, client, model)
        if not price:
            continue
        matched.append((window, price))
    matched.sort(key=lambda item: (0 if model in (item[1] or {}) else 1,
                                   str(item[0].get("id") or "")))

    chosen = None
    ignored = []
    for window, price in matched:
        state = verification(window, utc_now)
        if state["verified"]:
            chosen = (window, _normalise_price(price), state)
            break
        ignored.append({"id": window.get("id"), "status": state["status"],
                        "reasons": state["reasons"], "source": state["source"]})

    if chosen:
        window, price, state = chosen
        price["verified"] = True
        price["verified_at"] = state["verified_at"]
        cheaper = None
        basis = "not_computable_without_both_blends"
        if base is not None:
            wb, bb = _blend(price), _blend(base)
            if wb is not None and bb is not None:
                cheaper = wb < bb
                basis = "computed_from_configured_per_1k"
        return {
            "schema": SCHEMA + ".resolution",
            "client": client, "model": model,
            "status": "VERIFIED_WINDOW",
            "window_id": window.get("id"),
            "price": price,
            "base_price": base,
            "currency": price.get("currency") or config.get("currency"),
            "verified": True,
            "verified_at": state["verified_at"],
            "source": state["source"],
            "cheaper_than_base": cheaper,
            "cheaper_basis": basis,
            "ignored_windows": ignored,
            "note": "verified window price applied",
        }

    if base is not None:
        base_state = verification(base, utc_now)
        status = ("BASE_VERIFIED" if base_state["verified"] else "BASE_UNVERIFIED")
        if ignored:
            status += "_WITH_UNVERIFIED_WINDOW"
        return {
            "schema": SCHEMA + ".resolution",
            "client": client, "model": model,
            "status": status,
            "window_id": None,
            "price": base,
            "base_price": base,
            "currency": base.get("currency") or config.get("currency"),
            "verified": base_state["verified"],
            "verified_at": base.get("verified_at"),
            "source": base.get("source"),
            # An unverified window is never allowed to claim it is cheaper.
            "cheaper_than_base": None,
            "cheaper_basis": "UNVERIFIED_WINDOW_NOT_USED" if ignored else "NO_WINDOW",
            "ignored_windows": ignored,
            "note": ("matched window(s) were not verified; base price used"
                     if ignored else "base price used; no window matched"),
        }
    return {
        "schema": SCHEMA + ".resolution",
        "client": client, "model": model,
        "status": labels.UNKNOWN,
        "window_id": None, "price": None, "base_price": None,
        "currency": config.get("currency"),
        "verified": False, "verified_at": None, "source": None,
        "cheaper_than_base": None,
        "cheaper_basis": "NO_PRICE_CONFIGURED",
        "ignored_windows": ignored,
        "note": "no configured price; cost stays UNKNOWN",
    }


def _usage_int(usage: dict, key: str):
    value = (usage or {}).get(key)
    return value if isinstance(value, int) else None


def estimate_amount(usage: dict, price_info: dict) -> dict:
    """Estimate money from *reported* tokens and a price.  Never an invoice."""
    price = (price_info or {}).get("price")
    currency = (price_info or {}).get("currency")
    if not usage:
        return {"amount": None, "currency": currency, "status": labels.UNKNOWN,
                "covered": [], "missing": [], "price_status": (price_info or {}).get("status"),
                "note": "no token usage reported"}
    if not price:
        return {"amount": None, "currency": currency, "status": labels.UNKNOWN,
                "covered": [], "missing": ["price"], "price_status": (price_info or {}).get("status"),
                "note": "no verified price; amount stays UNKNOWN"}
    if price.get("zero_model"):
        return {"amount": 0.0, "currency": currency, "status": "ZERO_MODEL_NO_CHARGE",
                "covered": [], "missing": [], "price_status": (price_info or {}).get("status"),
                "note": "local deterministic route sends no model request"}
    if (price_info or {}).get("verified") is not True:
        return {"amount": None, "currency": currency, "status": labels.UNKNOWN,
                "covered": [], "missing": ["verified_price"],
                "price_status": (price_info or {}).get("status"),
                "note": "price is not verified; no monetary estimate is produced"}

    components = [
        ("input_tokens", "input_per_1k", "input"),
        ("output_tokens", "output_per_1k", "output"),
        ("cache_read_tokens", "cache_read_per_1k", "cache_read"),
        ("cache_write_tokens", "cache_write_per_1k", "cache_write"),
    ]
    amount = 0.0
    covered, missing, unknown_usage = [], [], []
    for token_key, price_key, name in components:
        tokens = _usage_int(usage, token_key)
        unit = price.get(price_key)
        if tokens is None:
            if (usage or {}).get(token_key) is not None:
                unknown_usage.append(token_key)
            continue
        if unit is None:
            if tokens:
                missing.append(name)
            continue
        amount += (float(tokens) / 1000.0) * float(unit)
        covered.append(name)

    if not covered:
        return {"amount": None, "currency": currency, "status": labels.UNKNOWN,
                "covered": [], "missing": missing + unknown_usage,
                "price_status": (price_info or {}).get("status"),
                "note": "no token component has both a reported value and a configured unit price"}
    status = labels.ESTIMATED if not missing and not unknown_usage else labels.ESTIMATED_PARTIAL
    return {
        "amount": round(amount, 6),
        "currency": currency,
        "status": status,
        "covered": covered,
        "missing": missing + unknown_usage,
        "price_status": (price_info or {}).get("status"),
        "price_source": (price_info or {}).get("source"),
        "window_id": (price_info or {}).get("window_id"),
        "note": ("estimated from reported tokens and configured price; not a bill"
                 if status == labels.ESTIMATED else
                 "partial estimate; some components are missing"),
    }


def actual_bill(record: dict = None) -> dict:
    """Actual billing is only known when an invoice was explicitly imported."""
    record = record or {}
    amount = record.get("actual_bill_amount")
    evidence = str(record.get("actual_bill_source") or "").strip()
    if isinstance(amount, (int, float)) and evidence:
        return {"amount": float(amount), "currency": record.get("currency"),
                "status": labels.ACTUAL_BILL, "source": evidence}
    return {"amount": None, "currency": record.get("currency"),
            "status": labels.NO_ACTUAL_BILL,
            "note": "no invoice imported; the estimate must not be called a bill"}


def budget_view(config: dict, client: str, role: str = "execute", *,
                spent_calls=None, now=None) -> dict:
    """Configured call quota, optionally overridden by a verified window."""
    config = normalise_config(config)
    moment = local_now(config, now)
    utc_now = moment.astimezone(timezone.utc)
    quota = config.get("quota") or {}
    base = ((quota.get("budget") or {}).get(client) or {}).get(role)
    limit = base if isinstance(base, (int, float)) else None
    window_id = None
    ignored = []
    for window in quota.get("windows") or []:
        if not window_matches(window, moment):
            continue
        limits = ((window.get("limits") or {}).get(client) or {})
        if role not in limits:
            continue
        state = verification(window, utc_now)
        if state["verified"]:
            limit = limits.get(role)
            window_id = window.get("id")
            break
        ignored.append({"id": window.get("id"), "status": state["status"],
                        "reasons": state["reasons"]})

    if limit is None:
        return {"client": client, "role": role, "limit": None, "spent": spent_calls,
                "remaining": None, "window_id": window_id,
                "status": labels.UNKNOWN, "ignored_windows": ignored,
                "note": "no configured quota; remaining stays UNKNOWN"}
    limit = int(limit) if float(limit).is_integer() else limit
    if limit == -1:
        remaining = -1
    elif spent_calls is None:
        remaining = None
    else:
        remaining = max(0, int(limit) - int(spent_calls))
    status = labels.CONFIGURED if limit != -1 else "UNLIMITED"
    if remaining is None:
        status = labels.UNKNOWN if limit != -1 else "UNLIMITED"
    return {"client": client, "role": role, "limit": limit, "spent": spent_calls,
            "remaining": remaining, "window_id": window_id,
            "status": status, "ignored_windows": ignored,
            "note": ("spent call count is required to compute remaining"
                     if remaining is None and limit != -1 else "configured quota")}


def cost_tier_rank(tier: str) -> float:
    return TIER_RANK.get(str(tier or "UNKNOWN"), TIER_RANK["UNKNOWN"])


def window_context(config: dict, now=None) -> dict:
    """Read-only view of which windows are active and whether they are trusted."""
    config = normalise_config(config)
    moment = local_now(config, now)
    utc_now = moment.astimezone(timezone.utc)
    active = []
    for window in config.get("price_windows") or []:
        if window_matches(window, moment):
            state = verification(window, utc_now)
            active.append({"id": window.get("id"), "kind": "price",
                           "verified": state["verified"], "reasons": state["reasons"],
                           "source": state["source"]})
    for window in (config.get("quota") or {}).get("windows") or []:
        if window_matches(window, moment):
            state = verification(window, utc_now)
            active.append({"id": window.get("id"), "kind": "quota",
                           "verified": state["verified"], "reasons": state["reasons"],
                           "source": state["source"]})
    return {"schema": SCHEMA + ".window-context",
            "local_time": moment.isoformat(timespec="seconds"),
            "timezone_offset": config.get("timezone_offset"),
            "active_windows": active,
            "note": "unverified windows are listed but cannot change cost or quota"}
