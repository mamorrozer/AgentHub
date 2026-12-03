"""Four cost-aware routing strategies over the unified profile.

Modes
-----
``offline``      local only; every online client is excluded even if it has budget.
``saver``        cheapest first; a local deterministic route costs nothing.
``balanced``     success, cost, latency and capability are weighed together.
``performance``  measured success and latency dominate; cost is a tie-breaker.

The strategy never invents a price.  When no verified price exists it falls back
to the *declared* cost tier, labels it ``COST_TIER_ONLY_NOT_PRICE``, and does not
pretend the ranking is monetary.  A time-window price is used only when
:mod:`k09_efficiency.prices` marks it verified.
"""
from __future__ import annotations

from . import efficiency, labels, prices

SCHEMA = "agenthub.k09.strategy/1"
MODES = ("offline", "saver", "balanced", "performance")
LOCAL_CLIENT = "local"
DEAD_HEALTH = {"EXPIRED", "UNAUTHORIZED", "REVOKED"}
DEAD_SUBSCRIPTION = {"CLOSED", "EXPIRED", "SUSPENDED"}
CAPABILITIES = ("text", "file_write", "code", "gui", "resume")
DETERMINISTIC_KINDS = {"format", "formatting", "read", "list", "hash", "lint",
                       "status", "copy", "grep", "validate"}

DEFAULT_TASK = {
    "task_id": "task",
    "goal": "",
    "kind": "build",
    "deterministic_ops": [],
    "modules": 1,
    "independent_tracks": 1,
    "dependency_depth": 1,
    "risk": "low",
    "needs_review": False,
    "has_user_plan": False,
    "important": False,
    "required_capabilities": ["text"],
    "expected_usage": None,
    "deadline_seconds": None,
    "context_blocks": [],
    "tool_calls": [],
    "session_entries": [],
}


def normalise_mode(mode: str) -> str:
    value = str(mode or "balanced").strip().lower()
    if value not in MODES:
        raise ValueError("unknown strategy %r; expected one of %s"
                         % (mode, ", ".join(MODES)))
    return value


def _task(task: dict) -> dict:
    merged = dict(DEFAULT_TASK)
    merged.update(task or {})
    merged["required_capabilities"] = list(merged.get("required_capabilities") or ["text"])
    return merged


def _specs(config, profile):
    """Union of configured clients and clients that actually have history."""
    out = {}
    for spec in config.get("clients") or []:
        if isinstance(spec, dict) and spec.get("client_id"):
            out[spec["client_id"]] = dict(spec)
    for client, block in (profile.get("clients") or {}).items():
        current = out.setdefault(client, {"client_id": client})
        current.setdefault("models", (block.get("capability") or {}).get("models") or [])
        current.setdefault("capabilities", (block.get("capability") or {}).get("capabilities") or [])
        current.setdefault("cost_tier", (block.get("capability") or {}).get("cost_tier"))
        auth = block.get("auth") or {}
        for key in ("authorized", "logged_in", "health", "subscription"):
            if current.get(key) is None:
                current[key] = auth.get(key)
        if block.get("context"):
            current.setdefault("context_chars", block["context"].get("chars"))
    return out


def _model_for(spec, profile_block):
    models = list(spec.get("models") or [])
    if not models:
        models = ((profile_block or {}).get("capability") or {}).get("models") or []
    if spec.get("client_id") == LOCAL_CLIENT:
        return "local/deterministic"
    return models[0] if models else "*"


def _capability_score(required, spec):
    required = set(required or ["text"])
    have = set(spec.get("capabilities") or [])
    if not required:
        return 1.0, []
    missing = sorted(required - have)
    return (len(required) - len(missing)) / float(len(required)), missing


def _is_deterministic(task) -> bool:
    return (str(task.get("kind") or "").lower() in DETERMINISTIC_KINDS
            or bool(task.get("deterministic_ops")))


def _usable(spec, required, *, offline):
    reasons = []
    client = spec.get("client_id")
    if offline and client != LOCAL_CLIENT:
        return False, ["OFFLINE_MODE_LOCAL_ONLY"]
    if spec.get("authorized") is False:
        reasons.append("NOT_AUTHORIZED")
    if spec.get("logged_in") is False:
        reasons.append("NOT_LOGGED_IN")
    health = str(spec.get("health") or "UNKNOWN").upper()
    if health in DEAD_HEALTH:
        reasons.append("HEALTH_%s" % health)
    subscription = str(spec.get("subscription") or "UNKNOWN").upper()
    if subscription in DEAD_SUBSCRIPTION:
        reasons.append("SUBSCRIPTION_%s" % subscription)
    if health == "UNKNOWN":
        reasons.append("AUTH_HEALTH_UNKNOWN")
    if subscription == "UNKNOWN":
        reasons.append("SUBSCRIPTION_UNKNOWN")
    score, missing = _capability_score(required, spec)
    if missing:
        reasons.append("MISSING:%s" % ",".join(missing))
    if "file_write" in (required or []) and spec.get("readonly_text"):
        reasons.append("READONLY_TEXT")
    if "gui" in (required or []) and not spec.get("gui_verified"):
        reasons.append("GUI_UNVERIFIED")
    hard = [r for r in reasons if r not in ("AUTH_HEALTH_UNKNOWN", "SUBSCRIPTION_UNKNOWN")]
    return (not hard), reasons


def _minmax(values, *, invert=False):
    numbers = [v for v in values if isinstance(v, (int, float))]
    if not numbers:
        return [None for _ in values]
    low, high = min(numbers), max(numbers)
    if high == low:
        return [0.5 if v is not None else None for v in values]
    out = []
    for value in values:
        if value is None:
            out.append(None)
        else:
            ratio = (value - low) / float(high - low)
            out.append(1.0 - ratio if invert else ratio)
    return out


def _weights(config, mode):
    weights = dict((config.get("strategy") or {}).get(mode) or {})
    keep = ("success", "cost", "latency", "capability")
    weights = {k: float(weights.get(k, 0.25)) for k in keep}
    total = sum(weights.values()) or 1.0
    return {k: v / total for k, v in weights.items()}


def _cost_for(spec, block, task, config, price_window, now):
    client = spec.get("client_id")
    model = _model_for(spec, block)
    if client == LOCAL_CLIENT:
        return {
            "amount": 0.0, "currency": config.get("currency"),
            "basis": "ZERO_MODEL_NO_CHARGE", "price_status": "ZERO_MODEL",
            "window_id": None, "source": "local deterministic route",
            "note": "no model request; money estimate is exactly zero by construction",
        }
    price_info = None
    if block:
        price_info = ((block.get("cost") or {}).get("prices") or {}).get(model)
    if not price_info:
        price_info = prices.resolve_price(config, client, model, now)
    usage = (task.get("expected_usage") or None)
    estimate = prices.estimate_amount(usage, price_info) if usage else {
        "amount": None, "currency": price_info.get("currency"),
        "status": labels.UNKNOWN, "missing": ["expected_usage"],
        "price_status": price_info.get("status"),
    }
    if estimate.get("amount") is not None:
        return {
            "amount": estimate["amount"], "currency": estimate.get("currency"),
            "basis": estimate.get("status"), "price_status": price_info.get("status"),
            "window_id": price_info.get("window_id"),
            "source": price_info.get("source"),
            "missing": estimate.get("missing") or [],
            "note": "estimated from expected tokens and configured price",
        }
    tier = spec.get("cost_tier") or "UNKNOWN"
    return {
        "amount": None, "currency": None, "basis": labels.TIER_ONLY,
        "tier": tier, "tier_rank": prices.cost_tier_rank(tier),
        "price_status": price_info.get("status"),
        "window_id": price_info.get("window_id"),
        "source": price_info.get("source"),
        "missing": (estimate.get("missing") or []) + ["verified_price_or_expected_usage"],
        "note": "no verified price; ranking uses the declared cost tier only",
    }


def decide(task, profile, config=None, *, mode="balanced", now=None,
           override_client=None) -> dict:
    """Return an inspectable routing decision plus the efficiency plan."""
    config = prices.normalise_config(config)
    mode = normalise_mode(mode)
    task = _task(task)
    specs = _specs(config, profile)
    required = task.get("required_capabilities")

    candidates = []
    for client, spec in sorted(specs.items()):
        block = (profile.get("clients") or {}).get(client)
        usable, reasons = _usable(spec, required, offline=(mode == "offline"))
        if (client == LOCAL_CLIENT and not _is_deterministic(task)
                and not task.get("allow_local")):
            usable = False
            reasons = reasons + ["LOCAL_NOT_A_MODEL_WORKER"]
        budget = None
        if block:
            budget = ((block.get("cost") or {}).get("budget"))
        if budget is None:
            budget = prices.budget_view(config, client, "execute", now=now)
        if budget.get("remaining") == 0:
            usable = False
            reasons = reasons + ["BUDGET_ZERO"]
        cost = _cost_for(spec, block, task, config, None, now)
        success = ((block or {}).get("success") or {})
        latency = ((block or {}).get("latency") or {})
        latency_ok = (latency.get("success_only") or {})
        latency_all = (latency.get("all") or {})
        latency_seconds = latency_ok.get("p50_seconds") or latency_all.get("p50_seconds")
        capability_score, missing = _capability_score(required, spec)
        candidates.append({
            "client": client,
            "model": _model_for(spec, block),
            "usable": usable,
            "reasons": reasons,
            "cost": cost,
            "success_rate": success.get("rate") if success.get("status") == labels.MEASURED else None,
            "success_status": success.get("status", labels.UNKNOWN),
            "success_samples": success.get("attempts", 0),
            "latency_seconds": latency_seconds,
            "latency_status": latency_all.get("status", labels.UNKNOWN),
            "latency_samples": latency_all.get("samples", 0),
            "capability_score": capability_score,
            "missing_capabilities": missing,
            "quota": budget,
            "cost_tier": spec.get("cost_tier") or "UNKNOWN",
        })

    usable = [c for c in candidates if c["usable"]]
    if override_client:
        target = next((c for c in candidates if c["client"] == override_client), None)
        if target is None:
            return _blocked(mode, task, candidates, "OVERRIDE_CLIENT_NOT_FOUND",
                            "override client %r is not configured" % override_client, config, now)
        if not target["usable"]:
            return _blocked(mode, task, candidates, "OVERRIDE_CLIENT_UNUSABLE",
                            "override client %r is not usable" % override_client, config, now)
        target["override"] = True

    if not usable:
        reason = ("offline mode has no usable local route"
                  if mode == "offline" else "no client is usable for the required capabilities")
        return _blocked(mode, task, candidates, "NO_USABLE_CLIENT", reason, config, now)

    # min-max normalisation is computed on usable candidates only
    cost_values = [c["cost"].get("amount") for c in usable]
    any_amount = any(v is not None for v in cost_values)
    if any_amount:
        cost_scores = _minmax(cost_values, invert=True)
    else:
        cost_scores = _minmax([c["cost"].get("tier_rank") for c in usable], invert=True)
    success_scores = _minmax([c.get("success_rate") for c in usable])
    latency_scores = _minmax([c.get("latency_seconds") for c in usable], invert=True)
    weights = _weights(config, mode)

    for index, candidate in enumerate(usable):
        cost_score = cost_scores[index]
        success_score = success_scores[index]
        latency_score = latency_scores[index]
        capability = candidate.get("capability_score")
        unknown = []
        if success_score is None:
            unknown.append("success")
        if cost_score is None:
            unknown.append("cost")
        if latency_score is None:
            unknown.append("latency")
        resolved = {
            "success": success_score if success_score is not None else 0.5,
            "cost": cost_score if cost_score is not None else 0.5,
            "latency": latency_score if latency_score is not None else 0.5,
            "capability": capability if capability is not None else 0.5,
        }
        score = sum(weights[key] * resolved[key] for key in weights)
        candidate["components"] = {
            "success": round(resolved["success"], 4),
            "cost": round(resolved["cost"], 4),
            "latency": round(resolved["latency"], 4),
            "capability": round(resolved["capability"], 4),
        }
        candidate["score"] = round(score, 4)
        candidate["unknown_components"] = unknown
        candidate["score_weights"] = weights

    usable.sort(key=lambda c: (-c["score"], prices.cost_tier_rank(c.get("cost_tier")),
                               c["client"]))
    selected = usable[0]
    if override_client:
        selected = next(c for c in usable if c["client"] == override_client)
        usable.remove(selected)
        usable.insert(0, selected)

    for rank, candidate in enumerate(usable, start=1):
        candidate["rank"] = rank

    efficiency_plan = None
    try:
        efficiency_plan = efficiency.build_plan(task, config=config, profile=profile, now=now)
    except Exception as exc:  # noqa: BLE001 - routing must still return a decision
        efficiency_plan = {"schema": "agenthub.k09.efficiency/1", "status": "ERROR",
                           "error": "%s: %s" % (type(exc).__name__, exc)}

    window_caveats = []
    for window in (profile.get("price_window") or {}).get("active_windows") or []:
        if not window.get("verified"):
            window_caveats.append(
                "active %s window %s is UNVERIFIED (%s); it did not change cost or quota"
                % (window.get("kind"), window.get("id"),
                   ",".join(window.get("reasons") or [])))

    cost_basis = selected["cost"].get("basis")
    return {
        "schema": SCHEMA,
        "mode": mode,
        "task_id": task.get("task_id"),
        "selected": selected,
        "decision": "ALLOW",
        "block_reason": None,
        "candidates": candidates,
        "efficiency": efficiency_plan,
        "labels": {
            "success": selected.get("success_status"),
            "latency": selected.get("latency_status"),
            "cost": cost_basis,
            "actual_bill": labels.NO_ACTUAL_BILL,
        },
        "price_window": prices.window_context(config, now),
        "caveats": [
            "cost ranking uses verified price when available; otherwise %s"
            % labels.TIER_ONLY,
            "success and latency come from historical measurements, not this run",
        ] + window_caveats,
        "explain": _explain(mode, selected, usable),
    }


def _explain(mode, selected, usable):
    reasons = []
    if mode == "offline":
        reasons.append("Offline 模式只允许 Local 直通，在线客户端不参与排序")
    if mode == "saver":
        reasons.append("Saver 模式成本权重最高，优先零模型调用或最低档")
    if mode == "balanced":
        reasons.append("Balanced 模式在成功率、成本、耗时和能力之间取平衡")
    if mode == "performance":
        reasons.append("Performance 模式优先实测成功率与耗时，成本仅作次级因素")
    if selected.get("override"):
        reasons.append("本次为显式覆盖，未经自动升级")
    if selected.get("unknown_components"):
        reasons.append("未知维度 %s 按中性值处理并已标记"
                       % ",".join(selected["unknown_components"]))
    if len(usable) > 1:
        reasons.append("共 %d 个可用候选，按加权得分排序" % len(usable))
    return reasons


def _blocked(mode, task, candidates, code, reason, config, now):
    return {
        "schema": SCHEMA,
        "mode": mode,
        "task_id": task.get("task_id"),
        "selected": None,
        "decision": "BLOCKED",
        "block_code": code,
        "block_reason": reason,
        "candidates": candidates,
        "efficiency": None,
        "labels": {"success": labels.UNKNOWN, "latency": labels.UNKNOWN,
                   "cost": labels.UNKNOWN, "actual_bill": labels.NO_ACTUAL_BILL},
        "price_window": prices.window_context(config, now),
        "caveats": ["no route was selected; no model call is authorised"],
        "explain": [reason],
    }
