# -*- coding: utf-8 -*-
"""K09 cost strategy wired into the real dispatch decision.

Order is fixed and not negotiable:

1. **authorization + capability + health** (H01 policy, declared capabilities,
   live health).  A client that cannot legally or technically run never enters
   the ranking.
2. **cost ranking** (K09's own scoring, using verified prices when present and
   declared cost tiers otherwise).
3. **admission** (the single ledger: SQLite quota for billable clients,
   ``ControllerBudget`` for virtual/local launches).

Two K09 behaviours are deliberately corrected here, and the correction is
recorded in every decision document:

* ``UNKNOWN`` never means free.  A candidate with no verified price and no
  declared tier gets ``UNKNOWN_NOT_FREE`` and ranks *after* every candidate
  whose cost is known (zero-model or verified amount) in ``saver`` mode, and
  loses every exact score tie in ``balanced``/``performance``.
* a cheaper candidate cannot bypass the budget or safety gate: quota denial
  removes the candidate from admission, it does not get "retried cheaper" past
  the policy.

The K09 package is vendored with a portable bridge (:mod:`l04_collab.vendor.
k09_efficiency`); its scoring code is unchanged.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from l04_collab import paths, state
from l04_collab.budget import billing_class

SCHEMA = "l04.routing-decision/1"

ROLE_CAPABILITIES = {
    "lead": ("text", "planning"),
    "plan": ("text", "planning"),
    "architect": ("text", "planning"),
    "implement": ("text", "file_write"),
    "tests": ("text", "file_write"),
    "test": ("text", "file_write"),
    "verify": ("run",),
    "review": ("text", "review"),
    "summarize": ("text", "file_write"),
    "deterministic": ("run",),
}

LOCAL_CLIENT = "local"
MODES = ("saver", "balanced", "performance", "offline")


def _k09():
    from l04_collab.vendor.k09_efficiency import strategy  # noqa: WPS433
    return strategy


def vendor_of(spec: dict) -> str:
    """Adapter family, not the client label.

    ``doubao-a`` and ``doubao-b`` are two names for one adapter family and are
    therefore *not* independent reviewers of each other.  An explicit
    ``vendor`` declaration wins; otherwise the part before ``-``/``_`` is used.
    """
    explicit = str((spec or {}).get("vendor") or "").strip().lower()
    if explicit:
        return explicit
    name = str((spec or {}).get("client") or "").strip().lower()
    for sep in ("-", "_"):
        if sep in name:
            return name.split(sep, 1)[0]
    return name


def required_capabilities(role: str) -> tuple:
    return ROLE_CAPABILITIES.get(str(role or "implement").lower(), ("text",))


def _health(spec: dict, runtime: dict) -> str:
    override = (runtime.get("health") or {}).get(spec.get("client"))
    return str(override or spec.get("health") or "OK").upper()


def _stats(project: Path, client: str, min_samples: int = 3) -> dict:
    """Measured per-client success/latency from this project's own step metrics."""
    doc = state.read_state(project)
    samples = []
    for step in doc.get("steps") or []:
        if str(step.get("agent") or "").lower() != client.lower():
            continue
        if not step.get("finished_at"):
            continue
        metrics = step.get("metrics") if isinstance(step.get("metrics"), dict) else {}
        duration = metrics.get("duration_ms")
        if duration is None:
            continue
        samples.append({
            "ok": str(step.get("status")) == "COMPLETED",
            "duration": float(duration) / 1000.0,
        })
    if len(samples) < int(min_samples):
        return {"samples": len(samples), "success": {"status": "UNKNOWN"},
                "latency": {"status": "UNKNOWN"}}
    ok = sum(1 for item in samples if item["ok"])
    durations = sorted(item["duration"] for item in samples)
    return {
        "samples": len(samples),
        "success": {"status": "MEASURED", "rate": round(ok / float(len(samples)), 4),
                    "attempts": len(samples)},
        "latency": {"status": "MEASURED", "samples": len(samples),
                    "success_only": {"p50_seconds": round(_p50(durations), 3)},
                    "all": {"p50_seconds": round(_p50(durations), 3)}},
    }


def _p50(values):
    if not values:
        return 0.0
    index = max(0, min(len(values) - 1, int(math.ceil(len(values) * 0.5)) - 1))
    return values[index]


def _quota_remaining(project: Path, client: str, role: str):
    try:
        from personal import quota  # noqa: WPS433
        snap = quota.snapshot(project)
    except Exception:  # noqa: BLE001 - a missing DB is "no data", not "free"
        return None
    for bucket in snap.get("buckets") or []:
        if bucket.get("client") == client and bucket.get("role") == role:
            return bucket.get("remaining")
    return None


def _config_for(workflow: dict, eligible: list, project: Path, role: str,
                mode: str) -> dict:
    prices = dict(workflow.get("prices") or {})
    base_prices = dict(prices.get("base_prices") or {})
    # Local zero-model is the only price L04 asserts by construction.
    base_prices.setdefault("local", {"local/deterministic": {
        "zero_model": True, "verified": True, "verified_at": "2026-01-01T00:00:00+00:00",
        "source": "local deterministic route", "currency": prices.get("currency", "UNKNOWN")}})
    config = {
        "schema": "agenthub.k09.config/1",
        "timezone_offset": prices.get("timezone_offset", "+08:00"),
        "currency": prices.get("currency", "UNKNOWN"),
        "base_prices": base_prices,
        "price_windows": prices.get("price_windows") or [],
        "quota": {"budget": {}, "windows": []},
        "strategy": {
            "saver": {"success": 0.25, "cost": 0.45, "latency": 0.15, "capability": 0.15},
            "balanced": {"success": 0.35, "cost": 0.30, "latency": 0.20, "capability": 0.15},
            "performance": {"success": 0.45, "cost": 0.05, "latency": 0.30, "capability": 0.20},
        },
        "clients": [],
    }
    for spec in eligible:
        client = spec["client"]
        caps = list(spec.get("capabilities") or ["text"])
        entry = {
            "client_id": client,
            "models": [str(spec.get("model") or "client-default")],
            "capabilities": caps,
            "cost_tier": str(spec.get("cost_tier") or "UNKNOWN"),
            "authorized": True,
            "logged_in": True,
            "health": _health(spec, workflow.get("runtime") or {}),
            "subscription": "ACTIVE" if billing_class(spec) == "billable" else "N/A",
            "readonly_text": False,
            "zero_model": billing_class(spec) == "none",
        }
        config["clients"].append(entry)
    # A zero remainder removes the candidate inside K09 (``BUDGET_ZERO``) via
    # the *profile* budget block, which carries the real remaining count.
    # ``config["quota"]`` is intentionally left empty: a limit alone cannot
    # compute a remainder without a spent count, and pretending otherwise
    # would make an exhausted bucket look available.
    return config


def _profile(project: Path, eligible: list, workflow: dict, role: str) -> dict:
    clients = {}
    min_samples = int(((workflow.get("runtime") or {}).get("min_samples")) or 3)
    for spec in eligible:
        client = spec["client"]
        stats = _stats(project, client, min_samples)
        remaining = _quota_remaining(project, client, role) if billing_class(spec) == "billable" else None
        clients[client] = {
            "client_id": client,
            "auth": {"authorized": True, "logged_in": True, "health": "OK",
                     "subscription": "ACTIVE"},
            "capability": {
                "models": [str(spec.get("model") or "client-default")],
                "capabilities": list(spec.get("capabilities") or ["text"]),
                "cost_tier": str(spec.get("cost_tier") or "UNKNOWN"),
            },
            "cost": {
                "tier": str(spec.get("cost_tier") or "UNKNOWN"),
                "budget": ({"remaining": remaining, "status": "CONFIGURED"}
                           if remaining is not None else
                           {"remaining": None, "status": "UNKNOWN"}),
            },
            "success": stats["success"],
            "latency": stats["latency"],
            "samples": stats["samples"],
        }
    return {"schema": "agenthub.k09.profile/1", "clients": clients}


def _confidence(cost: dict) -> tuple:
    basis = str((cost or {}).get("basis") or "")
    if basis == "ZERO_MODEL_NO_CHARGE":
        return 4, "ZERO_MODEL_VERIFIED"
    if (cost or {}).get("amount") is not None:
        return 3, "VERIFIED_AMOUNT"
    tier = str((cost or {}).get("tier") or "UNKNOWN").upper()
    if tier and tier != "UNKNOWN":
        return 2, "DECLARED_TIER_ONLY"
    return 1, "UNKNOWN_NOT_FREE"


def _order_key(candidate: dict, mode: str):
    conf, _ = _confidence(candidate.get("cost") or {})
    amount = (candidate.get("cost") or {}).get("amount")
    score = candidate.get("score") if candidate.get("score") is not None else 0.5
    from l04_collab.vendor.k09_efficiency import prices  # noqa: WPS433
    tier_rank = prices.cost_tier_rank(candidate.get("cost_tier"))
    if mode in ("saver", "offline"):
        return (
            0 if conf == 4 else 1,          # zero-model first
            -conf,                          # verified amount, then tier, then unknown
            tier_rank,
            amount if amount is not None else float("inf"),
            -score,
            candidate.get("client") or "",
        )
    # balanced / performance: K09's score leads; known cost wins exact ties,
    # then the declared tier, then the client name (deterministic).
    return (-score, -conf, tier_rank, candidate.get("client") or "")


def _eligibility(project: Path, workflow: dict, spec: dict, role: str,
                 runtime: dict, *, implementer_vendors=()) -> dict:
    client = spec["client"]
    cls = billing_class(spec)
    reasons = []
    if role not in (spec.get("roles") or []):
        reasons.append("ROLE_NOT_DECLARED")
    required = required_capabilities(role)
    have = set(spec.get("capabilities") or [])
    missing = [cap for cap in required if cap not in have]
    if missing:
        reasons.append("MISSING:%s" % ",".join(missing))
    health = _health(spec, runtime)
    if health in ("DOWN", "DEAD", "UNAVAILABLE"):
        reasons.append("HEALTH_%s" % health)
    if implementer_vendors and role == "review" and vendor_of(spec) in implementer_vendors:
        reasons.append("SAME_ADAPTER_FAMILY_AS_IMPLEMENTER")
    execution = str(workflow.get("execution") or "lab").lower()
    if cls == "virtual" and execution == "production":
        reasons.append("VIRTUAL_CLIENT_IN_PRODUCTION")
    if cls == "none" and str(client).lower() != LOCAL_CLIENT:
        reasons.append("UNKNOWN_BILLING_CLASS")

    authorization = None
    if cls == "billable":
        from l04_collab.budget import QuotaGate  # noqa: WPS433
        gate = QuotaGate(project)
        authorization = gate.preflight(client=client, role=role,
                                       model=spec.get("model"),
                                       capabilities=required)
        if not authorization.get("allowed"):
            reasons.append(str(authorization.get("code") or "CLIENT_UNAUTHORIZED"))
    elif str(client).lower() == LOCAL_CLIENT:
        from personal import authority  # noqa: WPS433
        authorization = authority.evaluate(project=project, client=LOCAL_CLIENT,
                                           entrypoint="controller", role=role,
                                           model=None, explicit_local=True,
                                           required_capabilities=required)
        if not authorization.get("allowed"):
            reasons.append(str(authorization.get("code") or "CLIENT_UNAUTHORIZED"))
    return {"client": client, "billing": cls, "eligible": not reasons,
            "reasons": reasons, "authorization": authorization,
            "vendor": vendor_of(spec), "required_capabilities": list(required)}


def route(project, workflow: dict, *, role: str, mode=None, candidates=None,
          task_id="", task_kind=None, implementer_vendors=(), allow_local=None) -> dict:
    """Return one inspectable routing decision; reserves nothing."""
    project = Path(project).resolve()
    runtime = workflow.get("runtime") or {}
    mode = str(mode or workflow.get("mode") or "balanced").lower()
    if mode not in MODES:
        mode = "balanced"
    specs = list(workflow.get("clients") or [])
    if candidates is not None:
        wanted = {str(c).strip().lower() for c in candidates}
        specs = [s for s in specs if str(s.get("client")).lower() in wanted]
    if not specs:
        return {"schema": SCHEMA, "decision": "BLOCKED",
                "block_reason": "NO_DECLARED_CLIENT", "role": role,
                "mode": mode, "evaluated": [], "selected": None, "ranked": []}

    evaluated = [_eligibility(project, workflow, spec, role, runtime,
                              implementer_vendors=implementer_vendors)
                 for spec in specs]
    eligible = [spec for spec, ev in zip(specs, evaluated) if ev["eligible"]]
    if allow_local is False:
        eligible = [s for s in eligible if str(s.get("client")).lower() != LOCAL_CLIENT]
        for spec, ev in zip(specs, evaluated):
            if str(spec.get("client")).lower() == LOCAL_CLIENT:
                ev["reasons"].append("LOCAL_NOT_A_REVIEWER")
                ev["eligible"] = False
    if not eligible:
        return {"schema": SCHEMA, "decision": "BLOCKED",
                "block_reason": "NO_ELIGIBLE_CLIENT", "role": role, "mode": mode,
                "task_id": task_id, "evaluated": evaluated,
                "selected": None, "ranked": [],
                "ordering": "authorization+capability first; cost never bypasses it"}

    kind = str(task_kind or workflow.get("task", {}).get("kind") or "build")
    task = {
        "task_id": task_id or "%s.%s" % (workflow.get("name") or "workflow", role),
        "kind": kind,
        "required_capabilities": list(required_capabilities(role)),
        "allow_local": str(role).lower() in ("verify", "deterministic") or bool(allow_local),
        "deterministic_ops": kind in ("format", "read", "list", "hash", "lint",
                                      "status", "copy", "grep"),
    }
    config = _config_for(workflow, eligible, project, role, mode)
    profile = _profile(project, eligible, workflow, role)
    strategy = _k09()
    decision = strategy.decide(task, profile, config, mode=mode)

    ranked = list(decision.get("candidates") or [])
    usable = [c for c in ranked if c.get("usable")]
    if not usable:
        return {"schema": SCHEMA, "decision": "BLOCKED",
                "block_reason": "NO_USABLE_CLIENT", "role": role, "mode": mode,
                "task_id": task_id, "evaluated": evaluated,
                "selected": None, "ranked": ranked, "k09": decision,
                "note": "K09 found no usable candidate after the safety filter"}

    ordered = sorted(usable, key=lambda c: _order_key(c, mode))
    k09_initial = decision.get("selected") or {}
    selected = ordered[0]
    override = None
    if k09_initial.get("client") and k09_initial["client"] != selected.get("client"):
        override = {
            "k09_initial_client": k09_initial.get("client"),
            "applied_client": selected.get("client"),
            "reason_code": "UNKNOWN_COST_IS_NOT_FREE",
            "detail": ("K09's score tie let an UNKNOWN-cost candidate outrank a "
                       "candidate with known cost (zero-model or verified amount); "
                       "L04 applies the cost-confidence order"),
        }
    for rank, candidate in enumerate(ordered, start=1):
        candidate["l04_rank"] = rank
        conf, label = _confidence(candidate.get("cost") or {})
        candidate["cost_confidence"] = conf
        candidate["cost_confidence_label"] = label
        candidate["unknown_cost_not_zero"] = (
            (candidate.get("cost") or {}).get("amount") is None
            and (candidate.get("cost") or {}).get("basis") != "ZERO_MODEL_NO_CHARGE")

    unknown = [c["client"] for c in ordered if c["unknown_cost_not_zero"]]
    verdict = {
        "schema": SCHEMA,
        "decision": "ALLOW",
        "role": role,
        "mode": mode,
        "task_id": task_id,
        "ordering": ["authorization", "capability", "health", "cost", "admission"],
        "selected": selected,
        "ranked": ordered,
        "evaluated": evaluated,
        "k09_initial_selected": k09_initial.get("client"),
        "override": override,
        "cost_guard": {
            "unknown_treated_as": "NOT_FREE_NEUTRAL_SCORE",
            "unknown_clients": unknown,
            "policy": ("an unknown price or tier never ranks as zero cost; in saver "
                       "mode a zero-model or verified-amount candidate always wins"),
        },
        "budget_gate": {
            "authority": "SQLite quota (billable) / ControllerBudget (non-billable)",
            "reserved_here": False,
            "note": "routing never reserves; admission happens after the dispatch claim",
        },
        "k09": {
            "mode": decision.get("mode"),
            "labels": decision.get("labels"),
            "caveats": decision.get("caveats"),
            "efficiency_status": (decision.get("efficiency") or {}).get("status"),
        },
        "generated_at": state.now(),
    }
    path = state.l04_dir(project) / "routing" / ("%s.json" % (task_id or role))
    state.write_json_atomic(path, verdict)
    return verdict


def compensation(verdict: dict, spec_by_client: dict) -> dict:
    """Where the verdict's implied launch should be admitted."""
    selected = verdict.get("selected") or {}
    spec = spec_by_client.get(selected.get("client")) or {}
    return {"client": selected.get("client"), "billing": billing_class(spec)}


def load_prices(path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig")) or {}
    except (OSError, ValueError):
        return {}
