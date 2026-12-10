# -*- coding: utf-8 -*-
"""The explainable routing decision.

One task in, one decision out.  Every service in the catalogue is evaluated and
appears in the result with the exact reason it was not chosen.  The router:

* prefers Local for deterministic work;
* prefers verified FREE resources for routine work;
* allows an owner-authorized low-cost PAYG service only when the policy and the
  per-service authorization both say so;
* never selects Codex without an explicit request;
* never falls back to a paid service when the budget or a free quota is short;
* never retries a failed or blocked attempt.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import (budget, catalog as catalog_mod, gate, identity, launch,
               policy as policy_mod, resources, stats)

SCHEMA = "agenthub.model_router.preview/1"
CODE_PREFIX = resources.CODE_PREFIX

DETERMINISTIC_KINDS = {
    "test", "tests", "test_run", "tests_run", "benchmark_run", "format",
    "formatting", "hash", "lint", "status", "read", "list", "copy", "grep",
    "verify_run", "deterministic", "local",
}
REVIEW_KINDS = {"review", "code_review", "audit", "security_review"}
UI_KINDS = {"ui", "frontend", "polish"}
FIX_KINDS = {"fix", "debug", "repair"}
INTEGRATION_KINDS = {"integration", "batch", "merge"}
COMPLEX_KINDS = {"architecture", "hard_problem", "hard", "refactor", "design"}


def _int(value, default=1):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def build_task(task: dict) -> dict:
    task = dict(task or {})
    kind = str(task.get("kind") or task.get("task_type") or "build").strip().lower()
    task["kind"] = kind
    task.setdefault("task_id", task.get("step_id") or "TASK")
    task["modules"] = _int(task.get("modules"), 1)
    task["independent_tracks"] = _int(task.get("independent_tracks"),
                                      task["modules"] or 1)
    task["dependency_depth"] = _int(task.get("dependency_depth"), 1)
    task["risk"] = str(task.get("risk") or "low").lower()
    task["files_touched"] = _int(task.get("files_touched"), 1)
    task["needs_review"] = bool(task.get("needs_review"))
    task["acknowledge_unknowns"] = bool(task.get("acknowledge_unknowns"))
    task["allow_over_budget"] = bool(task.get("allow_over_budget"))
    task["explicit_codex"] = bool(task.get("explicit_codex"))
    task["explicit_model"] = str(task.get("explicit_model") or "").strip()
    task["explicit_channel"] = str(task.get("explicit_channel") or "").strip()
    task["explicit_service"] = str(task.get("explicit_service") or "").strip()
    task["pinned_service"] = str(task.get("pinned_service") or "").strip()
    return task


def task_class(task: dict, policy: dict) -> dict:
    kind = task["kind"]
    complexity = policy.get("complexity") or {}
    reasons = []
    if task["explicit_codex"]:
        reasons.append("explicit_codex")
    if task["modules"] >= int(complexity.get("modules_gte") or 2):
        reasons.append("modules>=%s" % complexity.get("modules_gte"))
    if task["independent_tracks"] >= int(complexity.get("independent_tracks_gte") or 2):
        reasons.append("independent_tracks>=%s" % complexity.get("independent_tracks_gte"))
    if task["dependency_depth"] >= int(complexity.get("dependency_depth_gte") or 3):
        reasons.append("dependency_depth>=%s" % complexity.get("dependency_depth_gte"))
    if task["risk"] in set(complexity.get("risk") or []):
        reasons.append("risk=%s" % task["risk"])
    if task["needs_review"] and bool(complexity.get("needs_review")):
        reasons.append("needs_review")
    if kind in COMPLEX_KINDS:
        reasons.append("kind=%s" % kind)

    if kind in DETERMINISTIC_KINDS or task.get("deterministic_ops"):
        name = "deterministic"
    elif kind in REVIEW_KINDS:
        # A review stays a review even when it also looks complex: it needs the
        # review capability, not just text+code.
        name = "review"
    elif task["explicit_codex"] or kind in COMPLEX_KINDS or reasons:
        name = "complex"
    elif kind in UI_KINDS:
        name = "ui"
    elif kind in FIX_KINDS:
        name = "fix"
    elif kind in INTEGRATION_KINDS:
        name = "integration"
    else:
        name = "simple"
    caps = {"deterministic": [], "simple": ["text"], "complex": ["text", "code"],
            "review": ["text", "code", "review"], "ui": ["text", "code"],
            "fix": ["text", "code"], "integration": ["text", "code"]}[name]
    configured = ((policy.get("capabilities") or {}).get(name))
    if isinstance(configured, list):
        caps = [str(item).lower() for item in configured]
    return {"name": name, "reasons": reasons, "required_capabilities": caps,
            "deterministic": name == "deterministic"}


def _matches(services, text, channel=None) -> list:
    """Exact service/model first; family aliases only when nothing exact exists."""
    text = str(text or "").strip().lower()
    channel_key = identity.slug(channel) if channel else ""
    if not text:
        return []
    exact, family = [], []
    for service in services:
        if text == service["service_id"].lower():
            return [service]
        if channel_key and service["channel_id"] != channel_key:
            continue
        if text == service["model_id"].lower():
            exact.append(service)
        elif text == service["model_family"].lower():
            family.append(service)
    return exact or family


def _explicit_target(task, services) -> dict:
    """Resolve an explicit/pinned request, including channel ambiguity."""
    for key, mode in (("pinned_service", "PINNED"), ("explicit_service", "EXPLICIT")):
        text = task.get(key)
        if not text:
            continue
        found = _matches(services, text, task.get("explicit_channel"))
        if not found:
            return {"mode": mode, "text": text, "service": None,
                    "code": "UNKNOWN_SERVICE"}
        if len(found) > 1:
            return {"mode": mode, "text": text, "service": None,
                    "code": "AMBIGUOUS_CHANNEL",
                    "candidates": [item["service_id"] for item in found]}
        return {"mode": mode, "text": text, "service": found[0], "code": None}
    if task.get("explicit_model"):
        found = _matches(services, task["explicit_model"], task.get("explicit_channel"))
        if not found:
            return {"mode": "EXPLICIT", "text": task["explicit_model"],
                    "service": None, "code": "UNKNOWN_SERVICE"}
        if len(found) > 1:
            return {"mode": "EXPLICIT", "text": task["explicit_model"],
                    "service": None, "code": "AMBIGUOUS_CHANNEL",
                    "candidates": [item["service_id"] for item in found]}
        return {"mode": "EXPLICIT", "text": task["explicit_model"],
                "service": found[0], "code": None}
    if task.get("explicit_codex"):
        found = [item for item in services
                 if identity.channel_key(item).startswith("codex")]
        if not found:
            return {"mode": "EXPLICIT", "text": "codex", "service": None,
                    "code": "UNKNOWN_SERVICE"}
        return {"mode": "EXPLICIT", "text": "codex", "service": found[0],
                "code": None, "codex": True}
    return {"mode": None, "service": None, "code": None}


def _cost_rank(policy, klass) -> int:
    order = ((policy.get("selection") or {}).get("cost_order")
             or ["FREE", "SUBSCRIBED", "PAYG", "UNKNOWN"])
    return order.index(klass) if klass in order else len(order)


def _auto_policy_allows(service, klass, policy) -> bool:
    defaults = policy.get("defaults") or {}
    if klass == resources.FREE:
        return True
    if klass == resources.SUBSCRIBED:
        return bool(defaults.get("allow_subscribed_auto"))
    if klass == resources.PAYG:
        return bool(defaults.get("allow_payg_auto")) and bool(
            (service.get("execution") or {}).get("auto_authorized"))
    return False


def _latency_rank(service) -> float:
    value = service.get("latency_ms")
    return float(value) if isinstance(value, (int, float)) else 1e9


def _rank_key(policy, candidate, service):
    klass = candidate["resource_class"]
    return (_cost_rank(policy, klass),
            0 if candidate["capability"]["ok"] else 1,
            _latency_rank(service),
            candidate["service_id"])


def _apply_scope_rules(candidates, services, task_class_info, policy) -> None:
    """Local only for deterministic work; models never replace Local there."""
    deterministic = task_class_info["deterministic"]
    local_only = bool((policy.get("defaults") or {}).get("deterministic_local_only", True))
    by_id = {item["service_id"]: item for item in services}
    for candidate in candidates:
        service = by_id[candidate["service_id"]]
        is_local = str(service.get("channel_kind") or "").upper() == "LOCAL"
        if deterministic and not is_local and local_only:
            candidate["blocks"].append({
                "code": CODE_PREFIX + "LOCAL_NOT_APPLICABLE",
                "detail": "deterministic task is reserved for Local; a model "
                          "service is not selected",
                "severity": gate.HARD})
        if is_local and not deterministic:
            candidate["blocks"].append({
                "code": CODE_PREFIX + "LOCAL_NOT_APPLICABLE",
                "detail": "Local performs deterministic operations only",
                "severity": gate.HARD})


def _recompute_decisions(candidates, task) -> None:
    for candidate in candidates:
        hard = [item for item in candidate["blocks"]
                if item.get("severity") == gate.HARD]
        confirm = [item for item in candidate["blocks"]
                   if item.get("severity") == gate.CONFIRM]
        acknowledged = bool(task.get("acknowledge_unknowns"))
        if hard:
            decision = "BLOCKED"
        elif confirm and not acknowledged:
            decision = "NEEDS_CONFIRMATION"
        elif candidate.get("explicit") or (confirm and acknowledged):
            decision = "ALLOW_EXPLICIT"
        else:
            decision = "ALLOW_AUTO"
        candidate["decision"] = decision
        candidate["auto_eligible"] = decision == "ALLOW_AUTO"
        candidate["explicit_eligible"] = decision in (
            "ALLOW_AUTO", "ALLOW_EXPLICIT", "NEEDS_CONFIRMATION")
        candidate["confirm_required"] = [item["code"] for item in confirm]


def _pool_block(candidates, services, policy) -> None:
    """Do not count two services in one unverified pool as independent budget."""
    pool_policy = policy.get("pool") or {}
    if bool(pool_policy.get("treat_unknown_sharing_as_independent")):
        return
    by_id = {item["service_id"]: item for item in services}
    seen = {}
    for candidate in candidates:
        if candidate["decision"] not in ("ALLOW_AUTO", "ALLOW_EXPLICIT"):
            continue
        service = by_id[candidate["service_id"]]
        pool = identity.pool_key(service)
        if not pool:
            continue
        sharing = str((service.get("quota") or {}).get("sharing") or "UNKNOWN").upper()
        if sharing == "INDEPENDENT":
            continue
        if pool in seen:
            first = seen[pool]
            shared = "verified shared pool" if sharing == "SAME_POOL" \
                else "quota sharing is UNVERIFIED"
            candidate["blocks"].append({
                "code": CODE_PREFIX + "POOL_SHARING_UNVERIFIED",
                "detail": "%s with %s; balances are not additive"
                          % (shared, first),
                "severity": gate.HARD})
        else:
            seen[pool] = candidate["service_id"]


def _explain_candidate(candidate, selected_id) -> dict:
    codes = [item["code"] for item in candidate["blocks"]]
    if candidate["service_id"] == selected_id:
        return {"role": "SELECTED", "codes": codes,
                "detail": "selected by the routing rule"}
    if candidate["decision"] == "BLOCKED":
        return {"role": "REJECTED", "codes": codes,
                "detail": candidate["blocks"][0]["detail"] if candidate["blocks"]
                else "blocked"}
    if candidate["decision"] == "NEEDS_CONFIRMATION":
        return {"role": "NEEDS_CONFIRMATION", "codes": codes,
                "detail": "explicit choice requires confirmation of %s"
                          % ", ".join(candidate.get("confirm_required") or [])}
    if not candidate.get("auto_policy_allowed"):
        return {"role": "EXPLICIT_ONLY",
                "codes": codes + [CODE_PREFIX + "EXPLICIT_ONLY_BY_POLICY"],
                "detail": ("eligible %s resource, but policy only permits it on an "
                           "explicit user choice" % candidate["resource_class"])}
    return {"role": "LOWER_PRIORITY", "codes": codes,
            "detail": "eligible but ranked below the selected service"}


def _suggestions(candidates) -> dict:
    free_ok, explicit_paid, shortfall, blocked_actions = [], [], [], []
    for candidate in candidates:
        if candidate["decision"] == "ALLOW_AUTO" and candidate["resource_class"] == "FREE":
            free_ok.append({"service_id": candidate["service_id"],
                            "resource_class": "FREE",
                            "reason": "eligible free resource"})
        codes = [str(item["code"]) for item in candidate.get("blocks") or []]
        if any(code.endswith("BUDGET_INSUFFICIENT") for code in codes):
            shortfall.append({
                "service_id": candidate["service_id"],
                "resource_class": candidate["resource_class"],
                "requires_user_choice": True,
                "requires_budget_increase": True,
                "estimate": candidate.get("cost"),
                "reason": ("not affordable under the declared budget; raise the "
                           "budget or choose a free resource -- the router will "
                           "not switch to it on its own"),
            })
        if candidate["resource_class"] in ("PAYG", "SUBSCRIBED") and \
                candidate["decision"] in ("ALLOW_AUTO", "ALLOW_EXPLICIT",
                                          "NEEDS_CONFIRMATION") and \
                (not candidate.get("auto_policy_allowed")
                 or candidate["decision"] != "ALLOW_AUTO"):
            explicit_paid.append({
                "service_id": candidate["service_id"],
                "resource_class": candidate["resource_class"],
                "requires_user_choice": True,
                "confirm_required": candidate.get("confirm_required") or [],
                "estimate": candidate.get("cost"),
                "reason": "available only if the user chooses it explicitly",
            })
        for item in gate.remediation(candidate):
            entry = {"service_id": candidate["service_id"], **item}
            if entry not in blocked_actions:
                blocked_actions.append(entry)
    return {
        "free_or_subscribed_alternatives": free_ok,
        "explicit_paid_options": explicit_paid,
        "budget_shortfall_options": shortfall,
        "remediation": blocked_actions,
        "auto_switch": False,
        "rule": ("budget/quotas shortage never switches to a paid model; the owner "
                 "must choose a paid service explicitly"),
    }


def decide(project, task, *, policy=None, catalog=None, services=None,
           overlay=None, now=None, meter_doc=None, launch_root=None,
           explicit_service=None) -> dict:
    project_path = Path(project).resolve() if project else Path(".")
    policy = policy or policy_mod.load(project_path)
    if services is None and catalog is None:
        catalog = catalog_mod.load(project_path, overlay=overlay)
    elif catalog is None:
        catalog = catalog_mod.load(project_path, services=services)
    task = build_task(task)
    if explicit_service:
        task["explicit_service"] = explicit_service
    klass = task_class(task, policy)
    task["required_capabilities"] = klass["required_capabilities"]

    stats_doc = stats.collect(project_path, policy=policy, meter_doc=meter_doc,
                              catalog=catalog)
    budget_state = budget.state(project_path, stats_doc, policy)

    target = _explicit_target(task, catalog["services"])
    explicit_ids = {target["service"]["service_id"]} if target.get("service") else set()
    service_by_id = {item["service_id"]: item for item in catalog["services"]}

    candidates = []
    for service in catalog["services"]:
        explicit = service["service_id"] in explicit_ids
        pinned = bool(target.get("service")) and \
            target["mode"] == "PINNED" and explicit
        launch_state = launch.check(project_path, task_id=task.get("task_id"),
                                    client=service.get("client_id"),
                                    policy=policy, now=now,
                                    launch_root=launch_root, requested=1)
        candidate = gate.evaluate(
            service, task=task, policy=policy, budget_state=budget_state,
            launch_state=launch_state, now=now, explicit=explicit,
            pinned=pinned)
        candidate["auto_policy_allowed"] = _auto_policy_allows(
            service, candidate["resource_class"], policy)
        candidates.append(candidate)

    _apply_scope_rules(candidates, catalog["services"], klass, policy)
    _recompute_decisions(candidates, task)
    ranked = sorted(candidates, key=lambda c: _rank_key(
        policy, c, service_by_id[c["service_id"]]))
    _pool_block(ranked, catalog["services"], policy)
    _recompute_decisions(candidates, task)
    by_id = {item["service_id"]: item for item in candidates}

    selected = None
    selection_code = None
    if target.get("code") == "AMBIGUOUS_CHANNEL":
        decision = "AMBIGUOUS_CHANNEL"
        selection_code = CODE_PREFIX + "AMBIGUOUS_CHANNEL"
        reasons = ["the requested model is served by several channels: %s"
                   % ", ".join(target.get("candidates") or [])]
    elif target.get("code") == "UNKNOWN_SERVICE":
        decision = "BLOCKED"
        selection_code = CODE_PREFIX + "UNKNOWN_SERVICE"
        reasons = ["requested service %r is not in the catalogue" % target.get("text")]
    elif target.get("service"):
        candidate = by_id[target["service"]["service_id"]]
        if candidate["decision"] in ("ALLOW_AUTO", "ALLOW_EXPLICIT"):
            selected = _selected_doc(candidate, target["mode"], policy)
            decision = "ALLOW_EXPLICIT" if target["mode"] == "EXPLICIT" else "ALLOW_PINNED"
            selection_code = CODE_PREFIX + ("SELECTED_EXPLICIT"
                                            if target["mode"] == "EXPLICIT"
                                            else "SELECTED_PINNED")
            reasons = ["user explicitly requested %s" % candidate["service_id"]]
        elif candidate["decision"] == "NEEDS_CONFIRMATION":
            decision = "NEEDS_CONFIRMATION"
            selection_code = CODE_PREFIX + "NEEDS_CONFIRMATION"
            reasons = ["explicit choice requires confirmation: %s"
                       % ", ".join(candidate.get("confirm_required") or [])]
        else:
            decision = "BLOCKED" if target["mode"] != "PINNED" else "PINNED_UNAVAILABLE"
            selection_code = CODE_PREFIX + ("PINNED_UNAVAILABLE"
                                            if target["mode"] == "PINNED"
                                            else "BLOCKED")
            reasons = [item["detail"] for item in candidate["blocks"]]
    elif klass["deterministic"]:
        local = [item for item in ranked
                 if identity.channel_key(service_by_id[item["service_id"]]) == "local"]
        usable = [item for item in local if item["decision"] == "ALLOW_AUTO"]
        if usable:
            selected = _selected_doc(usable[0], "LOCAL_FIRST", policy)
            decision = "ALLOW_AUTO"
            selection_code = CODE_PREFIX + "SELECTED_LOCAL"
            reasons = ["deterministic task: Local runs without a model request"]
        else:
            # Built-in deterministic Local adapter does not require an online
            # catalog entry to execute safely.
            selected = {
                "service_id": "local",
                "channel_id": "local",
                "channel_kind": "LOCAL",
                "model_id": "local",
                "client_id": "local",
                "execution_agent": "local",
                "resource_class": "FREE",
                "decision": "ALLOW_AUTO",
                "selection_mode": "LOCAL_FIRST",
                "auto_eligible": True,
            }
            decision = "ALLOW_AUTO"
            selection_code = CODE_PREFIX + "SELECTED_LOCAL"
            reasons = ["deterministic task: built-in Local adapter runs without a model request"]
    else:
        usable = [item for item in ranked
                  if item["decision"] == "ALLOW_AUTO"
                  and item["auto_policy_allowed"]]
        if usable:
            selected = _selected_doc(usable[0], "FREE_FIRST", policy)
            decision = "ALLOW_AUTO"
            selection_code = (CODE_PREFIX + "SELECTED_FREE_FIRST"
                              if usable[0]["resource_class"] == "FREE"
                              else CODE_PREFIX + "SELECTED_LOW_COST_AUTHORIZED")
            reasons = [
                "resource class %s is the cheapest eligible class"
                % usable[0]["resource_class"],
                "capability fit: %s" % ", ".join(
                    task["required_capabilities"] or ["none"]),
            ]
        else:
            budget_short = [item for item in ranked
                            if any(block["code"].endswith("BUDGET_INSUFFICIENT")
                                   for block in item["blocks"])]
            if budget_short:
                decision = "INSUFFICIENT_BUDGET"
                selection_code = CODE_PREFIX + "BUDGET_INSUFFICIENT"
                reasons = ["no affordable eligible candidate; paid switch is "
                           "forbidden automatically"]
            else:
                decision = "NO_ELIGIBLE_CANDIDATE"
                selection_code = CODE_PREFIX + "NO_ELIGIBLE_CANDIDATE"
                reasons = ["no resource passed auth/quota/price/execution/capability gates"]

    explanations = []
    for candidate in ranked:
        explanation = _explain_candidate(candidate, selected["service_id"]
                                         if selected else "")
        explanation["service_id"] = candidate["service_id"]
        explanation["channel_id"] = candidate["channel_id"]
        explanation["model_id"] = candidate["model_id"]
        explanation["resource_class"] = candidate["resource_class"]
        explanation["decision"] = candidate["decision"]
        explanation["auto_policy_allowed"] = candidate["auto_policy_allowed"]
        explanation["auto_eligible"] = bool(candidate["auto_eligible"]
                                            and candidate["auto_policy_allowed"])
        explanation["remediation"] = gate.remediation(candidate)
        explanations.append(explanation)

    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "project": str(project_path),
        "policy": policy_mod.describe(policy),
        "task": task,
        "task_class": klass,
        "catalog": {"sources": catalog.get("sources"),
                    "counts": catalog.get("counts")},
        "identity_groups": catalog.get("groups") or [],
        "cross_channel_models": catalog.get("cross_channel") or [],
        "decision": decision,
        "code": selection_code,
        "selected": selected,
        "reasons": reasons,
        "candidates": explanations,
        "budget": budget_state,
        "usage": {"totals": stats_doc.get("totals"),
                  "basis": stats_doc.get("basis"),
                  "source": stats_doc.get("source"),
                  "unknown_fields": stats_doc.get("unknown_fields")},
        "suggestions": _suggestions(candidates),
        "constraints": {
            "auto_paid_switch": False,
            "auto_retry": False,
            "offline": True,
            "credential_read": False,
            "second_ledger": False,
        },
        "note": ("selection is a decision record, not a reservation; the existing "
                 "QuotaGate/ControllerBudget still owns admission"),
    }


def _selected_doc(candidate, mode, policy) -> dict:
    local = candidate["resource_class"] == "FREE" and \
        str(candidate.get("channel_id") or "") == "local"
    return {
        "service_id": candidate["service_id"],
        "channel_id": candidate["channel_id"],
        "channel_kind": candidate.get("channel_kind"),
        "model_id": candidate["model_id"],
        "model_family": candidate["model_family"],
        "client_id": candidate["client_id"],
        "execution_agent": candidate["execution_agent"],
        "resource_class": candidate["resource_class"],
        "auth": candidate["auth"],
        "quota": candidate["quota"],
        "price": candidate["price"],
        "cost": candidate["cost"],
        "budget": candidate["budget"],
        "selection_mode": mode,
        "reason_code": candidate["decision"],
        "launch": {
            "workers": 0 if local else 1,
            "model_calls": 0 if local else 1,
            "max_launches": int((policy.get("limits") or {}).get(
                "max_launches_per_task") or 2),
            "no_auto_retry": True,
            "zero_model": local,
        },
        "notes": (["Local deterministic operation; no vendor request"] if local
                  else ["one task, one worker, one model call by default"]),
    }


def preview_json(preview: dict) -> str:
    return json.dumps(preview, ensure_ascii=False, indent=2, sort_keys=False)
