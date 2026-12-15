# -*- coding: utf-8 -*-
"""One candidate, every reason.

``evaluate`` answers two different questions:

* may this service be picked **automatically** by the router?
* may the user **explicitly** pick it, and what has to be confirmed first?

The distinction matters.  An owner can consciously choose a metered model with
an unknown price for one task; the router must never make that choice on its
own, and it must never retry it.  Both are recorded as decisions, not booleans.
"""
from __future__ import annotations

from . import budget, identity, resources

CODE_PREFIX = resources.CODE_PREFIX

HARD = "HARD"
CONFIRM = "CONFIRM"


def _add(items, code, detail, severity=HARD):
    items.append({"code": CODE_PREFIX + code, "detail": detail,
                  "severity": severity})


def _explicit_only(service, policy) -> bool:
    selection = (policy or {}).get("selection") or {}
    client = str(service.get("client_id") or "").lower()
    family = identity.channel_key(service).split("-")[0]
    clients = {str(item).lower() for item in selection.get("explicit_only_clients") or []}
    channels = {str(item).lower() for item in selection.get("explicit_only_channels") or []}
    return client in clients or family in clients or \
        str(service.get("channel_id") or "").lower() in channels


def evaluate(service, *, task, policy, budget_state, launch_state=None,
             now=None, explicit=False, pinned=False, pool_conflict=None) -> dict:
    task = task or {}
    policy = policy or {}
    defaults = policy.get("defaults") or {}
    blocks, warnings = [], []
    klass = resources.cost_class(service)
    price = resources.price_view(service)
    quota = resources.quota_view(service, now=now)
    auth = resources.auth_check(service)
    availability = resources.availability_view(service)
    execution = resources.execution_view(service)
    capability = resources.capability_fit(service,
                                          task.get("required_capabilities"))
    cost = budget.estimate_task_cost(service, task, policy)
    budget_check = budget.check(budget_state, cost, service, policy)

    # --- authentication -------------------------------------------------
    if not auth["ok"]:
        _add(blocks, auth["code"], auth["detail"])

    # --- availability ---------------------------------------------------
    if not availability["ok"]:
        _add(blocks, availability["code"],
             "service is %s" % availability["state"])
    if availability.get("warning"):
        warnings.append({"code": "MODEL_ROUTER_" + availability["warning"],
                         "detail": "availability is not verified",
                         "severity": "WARN"})

    # --- quota ----------------------------------------------------------
    state = quota.get("state")
    if state in ("EXPIRED", "PROMO_EXPIRED"):
        _add(blocks, "QUOTA_EXPIRED" if state == "EXPIRED" else state,
             "quota window ended (%s)"
             % (quota.get("expires_at") or quota.get("promo_end")))
    elif state == "EXHAUSTED":
        _add(blocks, "QUOTA_EXHAUSTED", "measured remaining is 0")
    elif state == "UNKNOWN":
        if explicit:
            _add(blocks, "QUOTA_UNKNOWN",
                 "remaining quota is unknown; confirm before use", CONFIRM)
        else:
            _add(blocks, "QUOTA_UNKNOWN",
                 "remaining quota is unknown; automatic routing is refused")
    if quota.get("promo_end") in (None, "", "UNKNOWN") and klass == resources.FREE:
        warnings.append({"code": "MODEL_ROUTER_PROMO_END_UNKNOWN",
                         "detail": "free-tier promotion end date is UNKNOWN",
                         "severity": "WARN"})

    # --- price / billing source -----------------------------------------
    if klass == resources.UNKNOWN:
        if explicit:
            _add(blocks, "COST_CLASS_UNKNOWN",
                 "billing source is not established; confirm before use", CONFIRM)
        else:
            _add(blocks, "COST_CLASS_UNKNOWN",
                 "billing source is not established; automatic routing is refused")
    if not price.get("known") and klass != resources.FREE:
        if explicit and bool(defaults.get("allow_explicit_unknowns", True)):
            _add(blocks, "PRICE_UNKNOWN",
                 "money price is unknown (%s); confirm before use"
                 % price.get("basis"), CONFIRM)
        else:
            _add(blocks, "PRICE_UNKNOWN",
                 "money price is unknown (%s); automatic routing is refused"
                 % price.get("basis"))

    # --- execution readiness --------------------------------------------
    if not execution["verified"] and bool(defaults.get("execution_verified_required", True)):
        _add(blocks, "EXECUTION_NOT_VERIFIED",
             "no verified real execution evidence; scope=%s" % execution["scope"])

    # --- capability ------------------------------------------------------
    if not capability["ok"]:
        _add(blocks, "CAPABILITY_MISSING",
             "missing capabilities: %s" % ", ".join(capability["missing"]))

    # --- Codex is explicit-only by construction --------------------------
    if _explicit_only(service, policy) and not explicit:
        _add(blocks, "CODEX_REQUIRES_EXPLICIT",
             "this client is only entered on an explicit user choice")

    # --- shared quota pool ----------------------------------------------
    if pool_conflict:
        _add(blocks, "POOL_SHARING_UNVERIFIED", pool_conflict)

    # --- budget ----------------------------------------------------------
    if budget_check["decision"] == "BLOCKED" and klass != resources.FREE:
        code = budget_check["code"].replace(CODE_PREFIX, "")
        if explicit and (task.get("allow_over_budget")
                         or code in ("BUDGET_UNKNOWN", "COST_ESTIMATE_UNKNOWN")):
            _add(blocks, code,
                 budget_check["detail"] + "; explicit confirmation required",
                 CONFIRM)
        else:
            _add(blocks, code, budget_check["detail"])

    # --- launch limits from the existing records -------------------------
    launch = launch_state or {}
    if launch.get("decision") == "BLOCKED":
        code = str(launch.get("code") or "LAUNCH_LIMIT").replace(CODE_PREFIX, "")
        _add(blocks, code, "; ".join(launch.get("reasons") or ["launch limit reached"]))
        if task.get("prior_attempt") or launch.get("prior_attempt"):
            _add(blocks, "NO_AUTO_RETRY",
                 "a previous attempt exists; automatic retry is forbidden")
    elif str(task.get("prior_status") or "").upper() in ("FAILED", "CANCELLED",
                                                        "UNCERTAIN", "UNKNOWN"):
        _add(blocks, "NO_AUTO_RETRY",
             "previous attempt status %s; automatic retry is forbidden"
             % task.get("prior_status"))

    # --- decide ----------------------------------------------------------
    hard = [item for item in blocks if item["severity"] == HARD]
    confirm = [item for item in blocks if item["severity"] == CONFIRM]
    acknowledged = bool(task.get("acknowledge_unknowns"))
    if hard:
        decision = "BLOCKED"
    elif confirm and not acknowledged:
        decision = "NEEDS_CONFIRMATION"
    elif explicit or (confirm and acknowledged):
        decision = "ALLOW_EXPLICIT"
    else:
        decision = "ALLOW_AUTO"

    if pinned and decision == "BLOCKED":
        for block in blocks:
            block["code"] = block["code"]

    return {
        "schema": "agenthub.model_router.candidate/1",
        "service_id": service.get("service_id"),
        "channel_id": service.get("channel_id"),
        "channel_kind": service.get("channel_kind"),
        "model_id": service.get("model_id"),
        "model_family": service.get("model_family"),
        "client_id": service.get("client_id"),
        "execution_agent": service.get("execution_agent"),
        "resource_class": klass,
        "auth": {"state": auth["state"], "ok": auth["ok"],
                 "code": None if auth["ok"] else CODE_PREFIX + auth["code"]},
        "quota": quota,
        "price": price,
        "cost": cost,
        "budget": budget_check,
        "execution": execution,
        "capability": capability,
        "decision": decision,
        "auto_eligible": decision == "ALLOW_AUTO",
        "explicit_eligible": decision in ("ALLOW_AUTO", "ALLOW_EXPLICIT",
                                          "NEEDS_CONFIRMATION"),
        "blocks": blocks,
        "warnings": warnings,
        "confirm_required": [item["code"] for item in confirm],
        "pinned": bool(pinned),
        "explicit": bool(explicit),
    }


def reasons_for(candidate) -> list:
    out = [item["detail"] for item in candidate.get("blocks") or []]
    out.extend(item["detail"] for item in candidate.get("warnings") or [])
    return out


def remediation(candidate) -> list:
    codes = {str(item["code"]).replace(CODE_PREFIX, "")
             for item in candidate.get("blocks") or []}
    out = []
    for code in sorted(codes):
        text = resources.REMEDIATION.get(code)
        if text:
            out.append({"code": CODE_PREFIX + code, "action": text})
    return out
