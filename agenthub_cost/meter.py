# -*- coding: utf-8 -*-
"""Four units, four labels: launch, provider request, token, bill.

The most common cost-reporting mistake is to add numbers that measure
different things.  N05 refuses to do that:

* **launch** - one worker process start.  Observed from OS launch facts or
  recorded attempts; it says nothing about how many requests the CLI sent.
* **provider_request** - one HTTP request to the vendor.  ``UNKNOWN`` unless a
  client reports it; a CLI may send zero or many requests per launch.
* **token** - input/output/cache tokens.  ``REPORTED`` only when the client
  supplied usage; otherwise ``UNKNOWN``.  Characters are never converted into
  tokens here.
* **bill** - money actually invoiced.  ``UNKNOWN`` until an owner imports a
  provider statement; an estimate is always a separate, labelled field.

No number below is ever defaulted to zero.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import buckets, labels, limits

SCHEMA = "agenthub.cost_mode.meter/1"


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return default


def quota_snapshot(project) -> dict:
    """Read-only snapshot of the existing quota SQLite; never creates it."""
    db = Path(project).resolve() / ".agenthub_personal" / "state" / "quota.sqlite3"
    if not db.is_file():
        return {"available": False, "reason": "NO_QUOTA_DB", "buckets": [],
                "reservations": [], "usage": []}
    out = {"available": True, "path": str(db), "buckets": [], "reservations": [],
           "usage": []}
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True)
        conn.row_factory = sqlite3.Row
        try:
            for row in conn.execute(
                    'SELECT client, role, "limit", reserved, spent FROM quota_buckets'):
                item = dict(row)
                limit = int(item["limit"])
                item["remaining"] = (None if limit == -1 else int(
                    limit - item["reserved"] - item["spent"]))
                out["buckets"].append(item)
            for row in conn.execute(
                    "SELECT reservation_id, client, role, state, model, session_id, "
                    "operation_kind, consumes_quota FROM reservations"):
                out["reservations"].append(dict(row))
            for row in conn.execute(
                    "SELECT reservation_id, input_tokens, output_tokens, "
                    "cache_read_tokens, cache_write_tokens, usage_status, "
                    "observed_model FROM usage_records"):
                out["usage"].append(dict(row))
        finally:
            conn.close()
    except sqlite3.Error as exc:  # pragma: no cover - corrupt/locked database
        out["available"] = False
        out["reason"] = "SQLITE_%s" % type(exc).__name__
    return out


def _session_entries(project) -> dict:
    return _read_json(Path(project).resolve() / ".agenthub_personal" / "sessions"
                      / "client_sessions.json", {}) or {}


def _bill_document(project, root=None) -> dict:
    candidates = [Path(project).resolve() / ".agenthub_personal" / "billing.json"]
    if root:
        candidates.append(Path(root) / "config" / "billing.json")
    for path in candidates:
        if path.is_file():
            doc = _read_json(path, {})
            if isinstance(doc, dict) and doc.get("invoices"):
                return {"available": True, "path": str(path), "document": doc}
    return {"available": False, "reason": labels.NO_ACTUAL_BILL}


def _empty_unit(basis=labels.UNKNOWN) -> dict:
    return {"value": None, "basis": basis}


def collect(project, *, policy=None, launch_root=None, root=None,
            pricing=None) -> dict:
    project = Path(project).resolve()
    policy = policy or {}
    quota = quota_snapshot(project)
    sessions = _session_entries(project)
    launch_counts = limits.collect(project, launch_root=launch_root, policy=policy)
    bill_doc = _bill_document(project, root)
    price_table = (pricing or (policy.get("pricing") or {})).get("verified_prices") or {}
    currency = (pricing or (policy.get("pricing") or {})).get("currency")
    default_price = (pricing or (policy.get("pricing") or {})).get("default_per_1k_tokens")

    clients = set()
    for name in (quota.get("buckets") or []):
        # A bucket that was never granted and never spent carries no information;
        # showing it would just add another UNKNOWN row.
        if (int(name.get("limit") or 0) != 0 or int(name.get("spent") or 0)
                or int(name.get("reserved") or 0)):
            clients.add(str(name.get("client") or "").lower())
    for name in launch_counts["by_client"]:
        if name and str(name).lower() != "unknown":
            clients.add(str(name).lower())
    for entry in sessions.get("entries") or []:
        if entry.get("client_id"):
            clients.add(str(entry["client_id"]).lower())
    clients.discard("")

    rows = []
    for client in sorted(clients):
        canonical = buckets.bucket_for(client, policy)
        row = {"client": client, "bucket": canonical,
               "launch": _empty_unit(), "provider_request": _empty_unit(),
               "token": _empty_unit(), "bill": _empty_unit(),
               "estimate": _empty_unit(), "notes": []}

        # launch: strongest existing record, recomputed not measured by us
        value = launch_counts["by_client"].get(client)
        if value is None:
            value = launch_counts["by_client"].get(canonical)
        if value is not None:
            row["launch"] = {"value": int(value), "basis": launch_counts["basis"]}

        # provider requests: only a client-reported number counts
        reported_requests = 0
        reported_any = False
        # usage.extra_json is not projected by the small snapshot query; read it
        # directly, still in SQLite read-only mode.
        db = project / ".agenthub_personal" / "state" / "quota.sqlite3"
        if db.is_file():
            try:
                conn = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True)
                conn.row_factory = sqlite3.Row
                try:
                    for item in conn.execute(
                            "SELECT reservation_id, client, extra_json FROM usage_records "
                            "JOIN reservations USING (reservation_id)"):
                        if buckets.bucket_for(item["client"], policy) != canonical:
                            continue
                        extra = {}
                        if item["extra_json"]:
                            try:
                                extra = json.loads(item["extra_json"]) or {}
                            except ValueError:
                                extra = {}
                        if isinstance(extra.get("provider_requests"), int):
                            reported_requests += int(extra["provider_requests"])
                            reported_any = True
                finally:
                    conn.close()
            except sqlite3.Error:
                reported_any = False
        if reported_any:
            row["provider_request"] = {"value": reported_requests,
                                       "basis": labels.REPORTED}
        else:
            row["notes"].append("provider request count not reported by the client")

        # tokens: only REPORTED usage rows; partial when some rows are unknown
        input_tokens = output_tokens = cache_read = cache_write = 0
        reported_rows = 0
        unknown_rows = 0
        for item in quota.get("usage") or []:
            reservation = next((r for r in quota.get("reservations") or []
                                if r.get("reservation_id") == item.get("reservation_id")),
                               None)
            client_of_row = buckets.bucket_for(
                (reservation or {}).get("client") or client, policy)
            if client_of_row != canonical:
                continue
            if item.get("usage_status") == "REPORTED":
                reported_rows += 1
                input_tokens += int(item.get("input_tokens") or 0)
                output_tokens += int(item.get("output_tokens") or 0)
                cache_read += int(item.get("cache_read_tokens") or 0)
                cache_write += int(item.get("cache_write_tokens") or 0)
            else:
                unknown_rows += 1
        if reported_rows:
            total = input_tokens + output_tokens + cache_read + cache_write
            row["token"] = {"value": total, "basis": labels.merge(
                reported_rows, unknown_rows, complete=labels.REPORTED,
                partial=labels.PARTIAL),
                "input": input_tokens, "output": output_tokens,
                "cache_read": cache_read, "cache_write": cache_write}
            price = price_table.get(client) or price_table.get(canonical) or default_price
            if price:
                amount = round(total / 1000.0 * float(price), 6)
                row["estimate"] = {"value": amount, "basis": labels.ESTIMATED,
                                   "currency": currency,
                                   "source": "verified_price_x_reported_tokens"}
            else:
                row["estimate"] = {"value": None, "basis": labels.UNKNOWN,
                                   "currency": currency,
                                   "missing": ["verified_price"]}
        else:
            row["notes"].append("no client reported token usage")

        # bill: only an imported provider statement
        if bill_doc.get("available"):
            invoices = bill_doc["document"].get("invoices") or []
            amount = 0.0
            matched = 0
            for invoice in invoices:
                if buckets.bucket_for(invoice.get("client"), policy) != canonical:
                    continue
                matched += 1
                amount += float(invoice.get("amount") or 0)
            if matched:
                row["bill"] = {"value": round(amount, 6), "basis": labels.ACTUAL_BILL,
                               "currency": invoice_currency(invoices, currency)}
            else:
                row["bill"] = {"value": None, "basis": labels.NO_ACTUAL_BILL}
        else:
            row["bill"] = {"value": None, "basis": labels.NO_ACTUAL_BILL}

        rows.append(row)

    unknown_fields = []
    for row in rows:
        for unit in ("launch", "provider_request", "token", "bill"):
            if row[unit]["value"] is None:
                unknown_fields.append("%s.%s=%s" % (row["client"], unit,
                                                    row[unit]["basis"]))

    return {
        "schema": SCHEMA,
        "project": str(project),
        "currency": currency,
        "rows": rows,
        "totals": _totals(rows),
        "unknown_fields": unknown_fields,
        "boundary": {
            "launch": ("one worker start; measured from launch facts or recorded "
                       "attempts; never derived from tokens"),
            "provider_request": ("vendor HTTP requests; UNKNOWN unless reported; "
                                 "one launch may be zero or many requests"),
            "token": ("REPORTED usage only; character counts are NOT converted"),
            "bill": ("provider invoice only; absent an imported statement the "
                     "boundary is %s" % labels.NO_ACTUAL_BILL),
        },
        "labels": {"launch": launch_counts["basis"],
                   "provider_request": labels.UNKNOWN,
                   "token": labels.UNKNOWN,
                   "bill": labels.NO_ACTUAL_BILL},
        "quota_available": quota.get("available", False),
        "quota_reason": quota.get("reason"),
    }


def invoice_currency(invoices, fallback):
    for invoice in invoices or []:
        if invoice.get("currency"):
            return invoice["currency"]
    return fallback


def _totals(rows) -> dict:
    def total(unit):
        values = [row[unit]["value"] for row in rows
                  if row[unit]["value"] is not None]
        if not values:
            return {"value": None, "basis": labels.UNKNOWN}
        bases = {row[unit]["basis"] for row in rows if row[unit]["value"] is not None}
        basis = bases.pop() if len(bases) == 1 else "MIXED_BASIS"
        if any(row[unit]["value"] is None for row in rows):
            basis = labels.PARTIAL if basis == labels.MEASURED else "PARTIAL_" + basis
        return {"value": sum(values), "basis": basis}

    return {"launch": total("launch"), "provider_request": total("provider_request"),
            "token": total("token"), "bill": total("bill")}


def estimate_total(meter: dict) -> dict:
    values = [row["estimate"]["value"] for row in meter.get("rows") or []
              if row["estimate"]["value"] is not None]
    if not values:
        return {"value": None, "basis": labels.UNKNOWN, "currency": meter.get("currency")}
    return {"value": round(sum(values), 6), "basis": labels.ESTIMATED_PARTIAL
            if len(values) < len(meter.get("rows") or []) else labels.ESTIMATED,
            "currency": meter.get("currency"),
            "covered_clients": len(values), "total_clients": len(meter.get("rows") or [])}
