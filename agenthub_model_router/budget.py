# -*- coding: utf-8 -*-
"""Project budget view and per-task cost estimate.

This is not a second ledger.  The *limit* is an owner declaration; the *spent*
side is read from the existing N05 meter (actual invoice when imported, labelled
estimate otherwise, ``UNKNOWN`` when neither exists).  The router never writes a
transaction, never tops up an account and never switches to a paid model because
a free one ran out.

Budget gating applies to automatic selection only.  A user may still explicitly
choose a paid service; that decision is labelled and never retried.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import resources

SCHEMA = "agenthub.model_router.budget/1"

CODE_PREFIX = "MODEL_ROUTER_"


def path_for(project) -> Path:
    return Path(project).resolve() / ".agenthub_personal" / "model_router" / "budget.json"


def load(project, policy=None) -> dict:
    policy = policy or {}
    currency = ((policy.get("budget") or {}).get("currency")
                or (policy.get("pricing") or {}).get("currency") or "CNY")
    path = path_for(project)
    doc = {}
    if path.is_file():
        try:
            doc = json.loads(path.read_text(encoding="utf-8-sig")) or {}
        except (OSError, ValueError, UnicodeDecodeError):
            doc = {}
    limit = doc.get("limit")
    if isinstance(limit, bool) or not isinstance(limit, (int, float)):
        limit = None
    return {
        "schema": SCHEMA,
        "path": str(path),
        "declared": bool(doc),
        "currency": str(doc.get("currency") or currency),
        "limit": float(limit) if limit is not None else None,
        "period": doc.get("period") or ((policy.get("budget") or {}).get("period")),
        "note": doc.get("note"),
        "updated_at": doc.get("updated_at"),
        "basis": "OWNER_DECLARED_LIMIT" if limit is not None else "NO_BUDGET_DECLARED",
    }


def spent(stats: dict, policy=None) -> dict:
    """What has already been consumed, with the evidence label kept."""
    totals = (stats or {}).get("totals") or {}
    bill = totals.get("bill") or {}
    estimate = totals.get("estimate") or {}
    if bill.get("value") is not None and bill.get("basis") == "ACTUAL_BILL":
        return {"value": float(bill["value"]), "basis": "ACTUAL_BILL",
                "currency": (stats or {}).get("currency"),
                "source": "imported_provider_invoice"}
    if estimate.get("value") is not None:
        allow = bool(((policy or {}).get("budget") or {}).get(
            "allow_estimate_as_spent", True))
        if allow:
            return {"value": float(estimate["value"]),
                    "basis": "ESTIMATED" if estimate.get("basis") == "ESTIMATED"
                    else "ESTIMATED_PARTIAL",
                    "currency": estimate.get("currency") or (stats or {}).get("currency"),
                    "source": "verified_price_x_reported_tokens",
                    "note": "estimate, not a bill"}
    return {"value": None, "basis": "UNKNOWN", "currency": None,
            "source": "no_bill_no_verified_price",
            "note": "actual bill and estimate are both unavailable; UNKNOWN is not 0"}


def state(project, stats: dict, policy=None) -> dict:
    declared = load(project, policy)
    consumed = spent(stats, policy)
    limit = declared.get("limit")
    currency = declared.get("currency")
    if consumed.get("value") is not None and consumed.get("currency") \
            and consumed["currency"] != currency:
        remaining = None
        reason = "CURRENCY_MISMATCH"
    elif limit is None or consumed.get("value") is None:
        remaining = None
        reason = "LIMIT_OR_SPENT_UNKNOWN"
    else:
        remaining = round(float(limit) - float(consumed["value"]), 6)
        reason = "OK"
    return {
        "schema": SCHEMA + ".state",
        "currency": currency,
        "limit": limit,
        "spent": consumed,
        "remaining": remaining,
        "remaining_known": remaining is not None,
        "basis": ("KNOWN" if remaining is not None else "UNKNOWN"),
        "reason": reason,
        "declared": declared,
        "note": ("remaining is a planning view; the existing quota ledger still "
                 "owns admission and the provider invoice still owns the bill"),
    }


def estimate_task_cost(service, task, policy=None) -> dict:
    policy = policy or {}
    klass = resources.cost_class(service)
    currency = ((policy.get("budget") or {}).get("currency") or "CNY")
    if klass == resources.FREE:
        return {"known": True, "amount": 0.0, "currency": currency,
                "basis": "ZERO_MARGINAL_COST",
                "detail": "free resource; zero is by construction"}
    price = resources.price_view(service)
    if klass == resources.SUBSCRIBED:
        if price.get("known"):
            return {"known": True, "amount": 0.0, "currency": currency,
                    "basis": "SUBSCRIPTION_INCLUDED",
                    "detail": "covered by subscription; quota units still limited"}
        return {"known": False, "amount": None, "currency": currency,
                "basis": "SUBSCRIPTION_PRICE_UNVERIFIED"}
    declared = service.get("estimated_task_cost")
    if isinstance(declared, dict) and isinstance(declared.get("amount"), (int, float)):
        return {"known": True, "amount": float(declared["amount"]),
                "currency": declared.get("currency") or currency,
                "basis": "OWNER_DECLARED_TASK_ESTIMATE"}
    tokens = (task or {}).get("tokens_estimate")
    if not isinstance(tokens, (int, float)) or float(tokens) <= 0:
        return {"known": False, "amount": None, "currency": currency,
                "basis": "TOKEN_ESTIMATE_MISSING",
                "detail": "no token estimate and no owner-declared task cost"}
    if not price.get("known"):
        return {"known": False, "amount": None,
                "currency": price.get("currency") or currency,
                "basis": price.get("basis") or "UNIT_PRICE_UNVERIFIED",
                "detail": price.get("note")}
    price_currency = price.get("currency") or currency
    if price_currency != currency:
        return {"known": False, "amount": None, "currency": currency,
                "basis": "PRICE_CURRENCY_MISMATCH",
                "detail": "verified price is in %s, budget is %s"
                          % (price_currency, currency)}
    amount = round(float(tokens) / 1000.0 * float(price["amount_per_1k"]), 6)
    return {"known": True, "amount": amount, "currency": currency,
            "basis": "PRICE_X_TOKEN_ESTIMATE",
            "detail": "%.4f per 1k tokens x %s tokens" % (
                float(price["amount_per_1k"]), tokens)}


def check(budget_state: dict, estimate: dict, service, policy=None) -> dict:
    policy = policy or {}
    klass = resources.cost_class(service)
    if klass == resources.FREE:
        return {"decision": "ALLOW", "code": "BUDGET_NOT_APPLICABLE",
                "detail": "free resource; no money to reserve", "margin": None}
    if klass == resources.SUBSCRIBED and estimate.get("known") and \
            float(estimate.get("amount") or 0) == 0:
        return {"decision": "ALLOW", "code": "BUDGET_SUBSCRIPTION_PREPAID",
                "detail": ("subscription is already paid; no marginal money is "
                           "reserved, launch quota stays limited"),
                "remaining": budget_state.get("remaining"), "estimate": estimate}
    currency = budget_state.get("currency")
    if not budget_state.get("remaining_known"):
        return {"decision": "BLOCKED", "code": "BUDGET_UNKNOWN",
                "detail": ("project budget or spent amount is UNKNOWN; paid "
                           "automatic routing is not allowed (%s)"
                           % budget_state.get("reason")),
                "remaining": None, "estimate": estimate}
    if not estimate.get("known"):
        return {"decision": "BLOCKED", "code": "COST_ESTIMATE_UNKNOWN",
                "detail": "per-task cost cannot be estimated: %s"
                          % estimate.get("basis"),
                "remaining": budget_state.get("remaining"), "estimate": estimate}
    if str(estimate.get("currency")) != str(currency):
        return {"decision": "BLOCKED", "code": "BUDGET_CURRENCY_MISMATCH",
                "detail": "estimate in %s, budget in %s"
                          % (estimate.get("currency"), currency),
                "remaining": budget_state.get("remaining"), "estimate": estimate}
    remaining = float(budget_state["remaining"])
    amount = float(estimate["amount"])
    if amount > remaining:
        return {"decision": "BLOCKED", "code": "BUDGET_INSUFFICIENT",
                "detail": ("task cost %.4f %s exceeds remaining %.4f %s; the "
                           "router does not switch to a paid model automatically"
                           % (amount, currency, remaining, currency)),
                "remaining": remaining, "estimate": estimate,
                "shortfall": round(amount - remaining, 6)}
    return {"decision": "ALLOW", "code": "BUDGET_OK",
            "detail": "task cost within the declared project budget",
            "remaining": remaining, "estimate": estimate,
            "margin": round(remaining - amount, 6)}
