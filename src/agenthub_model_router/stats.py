# -*- coding: utf-8 -*-
"""Usage statistics with the bill/estimate boundary kept intact.

The router does not own a meter.  It reads N05's ``agenthub_cost.meter`` when
that package is installed; if it is absent, a small read-only SQLite reader
reports the same fields with a ``FALLBACK`` basis.  In both cases:

* **bill** is money actually invoiced (only an imported provider statement);
* **estimate** is verified unit price x reported tokens (never a bill);
* **UNKNOWN** stays ``None`` and is never shown as 0.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import identity

SCHEMA = "agenthub.model_router.stats/1"
UNKNOWN = "UNKNOWN"
NO_BILL = "NO_ACTUAL_BILL_IMPORTED"


def _unit(value=None, basis=UNKNOWN):
    return {"value": value, "basis": basis}


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return default


def _n05_policy(policy) -> dict:
    pricing = (policy or {}).get("pricing") or {}
    return {"pricing": {"currency": pricing.get("currency")
                        or ((policy or {}).get("budget") or {}).get("currency")
                        or "CNY",
                        "verified_prices": pricing.get("verified_prices") or {},
                        "default_per_1k_tokens": None},
            "buckets": {"aliases": {"codex-deep": "codex"}}}


def _normalize_rows(rows) -> list:
    out = []
    for row in rows or []:
        item = {"client": str(row.get("client") or "").lower(),
                "bucket": row.get("bucket") or row.get("client")}
        for unit in ("launch", "provider_request", "token", "bill", "estimate"):
            source = row.get(unit)
            if isinstance(source, dict):
                item[unit] = {"value": source.get("value"),
                              "basis": source.get("basis") or UNKNOWN}
            else:
                item[unit] = _unit()
        item["notes"] = list(row.get("notes") or [])
        out.append(item)
    return out


def _totals(rows) -> dict:
    result = {}
    for unit in ("launch", "provider_request", "token", "bill", "estimate"):
        values = [row[unit]["value"] for row in rows if row[unit]["value"] is not None]
        if not values:
            result[unit] = _unit()
            continue
        bases = {row[unit]["basis"] for row in rows if row[unit]["value"] is not None}
        basis = bases.pop() if len(bases) == 1 else "MIXED_BASIS"
        if any(row[unit]["value"] is None for row in rows):
            basis = "PARTIAL_" + basis if not basis.startswith("PARTIAL") else basis
        result[unit] = {"value": round(sum(float(v) for v in values), 6),
                        "basis": basis}
    return result


def _fallback(project: Path, policy) -> dict:
    db = project / ".agenthub_personal" / "state" / "quota.sqlite3"
    rows = []
    if db.is_file():
        try:
            conn = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True)
            conn.row_factory = sqlite3.Row
            try:
                buckets = [dict(item) for item in conn.execute(
                    'SELECT client, role, "limit", reserved, spent FROM quota_buckets')]
                reservations = [dict(item) for item in conn.execute(
                    "SELECT reservation_id, client, role, state, model, "
                    "operation_kind, consumes_quota FROM reservations")]
                usage = [dict(item) for item in conn.execute(
                    "SELECT reservation_id, input_tokens, output_tokens, "
                    "cache_read_tokens, cache_write_tokens, usage_status "
                    "FROM usage_records")]
            finally:
                conn.close()
        except sqlite3.Error as exc:
            return {"schema": SCHEMA, "rows": [], "totals": _totals([]),
                    "basis": "FALLBACK_READONLY", "error": str(exc),
                    "labels": {"bill": NO_BILL, "token": UNKNOWN}}
        clients = {}
        for bucket in buckets:
            if int(bucket.get("limit") or 0) or int(bucket.get("spent") or 0):
                clients.setdefault(str(bucket["client"]).lower(), {
                    "launch": 0, "tokens": 0, "reported": 0, "unknown": 0})
        by_reservation = {int(item["reservation_id"]): item for item in usage}
        for reservation in reservations:
            client = str(reservation.get("client") or "").lower()
            row = clients.setdefault(client, {"launch": 0, "tokens": 0,
                                              "reported": 0, "unknown": 0})
            if reservation.get("state") == "COMMITTED":
                row["launch"] += 1
            usage_row = by_reservation.get(int(reservation.get("reservation_id") or -1))
            if usage_row and usage_row.get("usage_status") == "REPORTED":
                row["reported"] += 1
                row["tokens"] += sum(int(usage_row.get(key) or 0) for key in (
                    "input_tokens", "output_tokens", "cache_read_tokens",
                    "cache_write_tokens"))
            elif usage_row:
                row["unknown"] += 1
        for client, values in sorted(clients.items()):
            rows.append({
                "client": client, "bucket": client,
                "launch": _unit(values["launch"], "HISTORICAL_RECOMPUTE"),
                "provider_request": _unit(),
                "token": (_unit(values["tokens"], "REPORTED" if values["reported"]
                                else UNKNOWN)),
                "bill": _unit(None, NO_BILL),
                "estimate": _unit(),
                "notes": [] if values["reported"] else ["no client reported token usage"],
            })
        basis = "FALLBACK_READONLY"
    else:
        basis = "FALLBACK_READONLY_NO_QUOTA_DB"
    return {"schema": SCHEMA, "rows": rows, "totals": _totals(rows),
            "basis": basis,
            "labels": {"bill": NO_BILL, "token": UNKNOWN},
            "boundary": boundary()}


def boundary() -> dict:
    return {
        "launch": "one worker start; recomputed from existing receipts, not tokens",
        "provider_request": "vendor HTTP requests; UNKNOWN unless a client reports",
        "token": "REPORTED usage only; characters are never converted",
        "bill": "provider invoice only; absent an import the boundary is %s" % NO_BILL,
        "estimate": "verified price x reported tokens; never presented as a bill",
    }


def collect(project, *, policy=None, meter_doc=None, catalog=None) -> dict:
    project = Path(project).resolve() if project else Path(".")
    source = "INJECTED"
    if isinstance(meter_doc, dict):
        rows = _normalize_rows(meter_doc.get("rows") or [])
        basis = str(meter_doc.get("basis") or "INJECTED")
        labels = meter_doc.get("labels") or {}
    else:
        try:
            from agenthub_cost import meter as n05_meter
            doc = n05_meter.collect(project, policy=_n05_policy(policy))
            rows = _normalize_rows(doc.get("rows") or [])
            basis = "N05_METER"
            labels = doc.get("labels") or {}
            source = "agenthub_cost.meter"
        except Exception:  # noqa: BLE001 - fallback is read-only, not a bypass
            doc = _fallback(project, policy)
            rows = doc["rows"]
            basis = doc["basis"]
            labels = doc.get("labels") or {}
            source = "readonly_sqlite"

    channels = {}
    if catalog:
        for service in catalog.get("services") or []:
            channels.setdefault(str(service.get("client_id") or "").lower(),
                                []).append(service["service_id"])
    for row in rows:
        mapped = channels.get(row["client"]) or []
        row["channel_services"] = mapped
        row["attribution"] = ("SINGLE_SERVICE" if len(mapped) == 1 else
                              ("CHANNEL_LEVEL" if mapped else "UNMAPPED"))

    totals = _totals(rows)
    unknown_fields = []
    for row in rows:
        for unit in ("launch", "provider_request", "token", "bill", "estimate"):
            if row[unit]["value"] is None:
                unknown_fields.append("%s.%s=%s" % (row["client"], unit,
                                                    row[unit]["basis"]))

    return {
        "schema": SCHEMA,
        "project": str(project),
        "source": source,
        "basis": basis,
        "currency": (labels or {}).get("currency")
        or ((policy or {}).get("budget") or {}).get("currency") or "CNY",
        "rows": rows,
        "totals": totals,
        "unknown_fields": unknown_fields,
        "labels": {"launch": (labels or {}).get("launch") or basis,
                   "provider_request": (labels or {}).get("provider_request") or UNKNOWN,
                   "token": (labels or {}).get("token") or UNKNOWN,
                   "bill": (labels or {}).get("bill") or NO_BILL,
                   "estimate": (labels or {}).get("estimate") or UNKNOWN},
        "boundary": boundary(),
        "note": ("bill and estimate are separate fields; a missing measurement is "
                 "UNKNOWN, never zero"),
    }


def by_service(stats: dict, catalog: dict) -> dict:
    """Attribute channel rows to a service only when the channel has exactly one."""
    out = {}
    for row in stats.get("rows") or []:
        services = row.get("channel_services") or []
        if len(services) != 1:
            key = "%s/*" % row["client"]
        else:
            key = services[0]
        current = out.setdefault(key, {"service_id": key if services else None,
                                       "client": row["client"],
                                       "launch": _unit(), "token": _unit(),
                                       "bill": _unit(), "estimate": _unit()})
        for unit in ("launch", "token", "bill", "estimate"):
            if row[unit]["value"] is not None:
                if current[unit]["value"] is None:
                    current[unit] = {"value": 0, "basis": row[unit]["basis"]}
                current[unit]["value"] = round(
                    float(current[unit]["value"]) + float(row[unit]["value"]), 6)
                if current[unit]["basis"] != row[unit]["basis"]:
                    current[unit]["basis"] = "MIXED_BASIS"
    return out
