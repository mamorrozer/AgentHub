# -*- coding: utf-8 -*-
"""Resource classification and the four questions every candidacy must answer.

Four resource classes are kept apart:

* ``FREE``       - no marginal money and no metered quota (local deterministic,
                   or a verified zero-weight free model);
* ``SUBSCRIBED`` - usage is covered by an already-paid subscription;
* ``PAYG``       - metered pay-as-you-go, price may be known or unknown;
* ``UNKNOWN``    - the billing source itself is not established.

A resource is *not* "free" because a catalogue says ``x0.00 credits``: that
price is per model credit, the account still needs a verified login and a
non-expired promotion.  Likewise a subscription with an unknown remaining quota
is not automatically schedulable.

Every check returns a reason code instead of a boolean so the preview can
explain itself.  No network call and no credential read happens here.
"""
from __future__ import annotations

from datetime import datetime, timezone

FREE = "FREE"
SUBSCRIBED = "SUBSCRIBED"
PAYG = "PAYG"
UNKNOWN = "UNKNOWN"
RESOURCE_CLASSES = (FREE, SUBSCRIBED, PAYG, UNKNOWN)

AUTH_VERIFIED = "VERIFIED"
AUTH_UNVERIFIED = "UNVERIFIED"
AUTH_FAILED = "FAILED"
AUTH_NOT_REQUIRED = "NOT_REQUIRED"

QUOTA_FREE = "FREE_TIER"
QUOTA_SUBSCRIPTION = "SUBSCRIPTION"
QUOTA_PAYG = "PAYG"
QUOTA_UNKNOWN = "UNKNOWN"

PRICE_ZERO_WEIGHT = "ZERO_WEIGHT"
PRICE_ZERO_BY_CONSTRUCTION = "ZERO_BY_CONSTRUCTION"
PRICE_INCLUDED = "SUBSCRIPTION_INCLUDED"
PRICE_PER_1K = "PER_1K_TOKENS"
PRICE_PER_CREDIT = "PER_CREDIT"
PRICE_UNKNOWN = "UNKNOWN"

CODE_PREFIX = "MODEL_ROUTER_"

REMEDIATION = {
    "AUTH_UNVERIFIED": "完成一次受控的真实 CLI 登录并保存证据引用；不读取、不复制凭据",
    "AUTH_FAILED": "修复认证失败后重新探测；认证失败期间保持阻断",
    "QUOTA_UNKNOWN": "由owner录入已核实的额度余额、来源、有效期（手工台账，不调用供应商API）",
    "QUOTA_EXHAUSTED": "额度已耗尽；等待周期重置或由owner显式增加预算，不自动付费",
    "QUOTA_EXPIRED": "额度有效期已过；重新核实有效期后再启用",
    "PROMO_EXPIRED": "活动已到期；重新核实免费政策，未核实前保持阻断",
    "PRICE_UNKNOWN": "录入已核实单价；或由用户显式选择并接受价格未知（仅单次，不自动重试）",
    "COST_CLASS_UNKNOWN": "确认计费来源（免费/订阅/按量）后再启用",
    "EXECUTION_NOT_VERIFIED": "完成一次受控真实运行验收并留下artifact证据",
    "CODEX_REQUIRES_EXPLICIT": "Codex仅接受用户显式指定，不参与自动路由",
    "CAPABILITY_MISSING": "该任务能力要求超出此服务；选择具备所需能力的候选",
    "AVAILABILITY_BLOCKED": "服务当前不可用；恢复后重新探测",
    "POOL_SHARING_UNVERIFIED": "确认额度池是否与同账号其他渠道共享；确认前不叠加计数",
    "BUDGET_INSUFFICIENT": "项目预算不足；提高预算或改用已验证的免费/订阅资源，不自动切换付费",
    "LAUNCH_LIMIT": "任务级启动次数已达上限；需用户显式开启新任务",
    "NO_AUTO_RETRY": "上一次尝试未成功；禁止自动重试同一服务",
    "PINNED_UNAVAILABLE": "用户指定的模型当前不可用；阻断而不替换成其他模型",
    "LOCAL_NOT_APPLICABLE": "确定性任务只走Local；模型服务不参与",
    "UNKNOWN_SERVICE": "服务ID不在目录中；先登记该服务，不猜测",
}


def parse_dt(value) -> datetime | None:
    if value in (None, "", "UNKNOWN"):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def now_utc(value=None) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        return parse_dt(value) or datetime.now(timezone.utc)
    return datetime.now(timezone.utc)


def auth_state(service) -> str:
    auth = (service or {}).get("auth") or {}
    state = str(auth.get("state") or "UNKNOWN").upper()
    if str((service or {}).get("channel_kind") or "").upper() == "LOCAL":
        return AUTH_NOT_REQUIRED
    return state


def auth_check(service) -> dict:
    state = auth_state(service)
    if state == AUTH_NOT_REQUIRED:
        return {"ok": True, "state": state, "code": None}
    if state == AUTH_VERIFIED:
        return {"ok": True, "state": state, "code": None}
    if state == AUTH_FAILED:
        return {"ok": False, "state": state, "code": "AUTH_FAILED",
                "detail": "认证失败；不允许调度"}
    return {"ok": False, "state": state, "code": "AUTH_UNVERIFIED",
            "detail": "认证状态尚未验证；不允许自动调度"}


def cost_class(service) -> str:
    quota = (service or {}).get("quota") or {}
    price = (service or {}).get("price") or {}
    source = str(quota.get("source") or QUOTA_UNKNOWN).upper()
    model = str(price.get("model") or PRICE_UNKNOWN).upper()
    if model == PRICE_ZERO_BY_CONSTRUCTION:
        return FREE
    if source == QUOTA_FREE:
        return FREE
    if source == QUOTA_SUBSCRIPTION:
        return SUBSCRIBED
    if source == QUOTA_PAYG:
        return PAYG
    if model in (PRICE_PER_1K, PRICE_PER_CREDIT):
        return PAYG
    if model == PRICE_ZERO_WEIGHT:
        # A zero credit weight without a free-tier source is still a free model
        # on a metered account; the *quota* remains the unknown part.
        return FREE
    return UNKNOWN


def price_view(service) -> dict:
    """Is a *money* price known, not merely a credit weight?"""
    price = (service or {}).get("price") or {}
    klass = cost_class(service)
    model = str(price.get("model") or PRICE_UNKNOWN).upper()
    currency = price.get("currency")
    money = price.get("money") or {}
    if klass == FREE:
        return {"known": True, "amount_per_1k": 0.0, "currency": "CNY",
                "basis": "ZERO_MARGINAL_COST",
                "model": model, "note": "免费资源；0 是构造值，不是供应商账单"}
    if klass == SUBSCRIBED:
        if model == PRICE_INCLUDED and bool(price.get("verified")):
            return {"known": True, "amount_per_1k": 0.0, "currency": currency,
                    "basis": "SUBSCRIPTION_INCLUDED",
                    "model": model, "note": "订阅已覆盖；边际费用按 0 计，但额度仍有限"}
        return {"known": False, "amount_per_1k": None, "currency": currency,
                "basis": "SUBSCRIPTION_PRICE_UNVERIFIED", "model": model}
    if klass == PAYG:
        value = money.get("per_1k_tokens")
        money_currency = money.get("currency") or currency
        if isinstance(value, (int, float)) and bool(price.get("verified")) and money_currency:
            return {"known": True, "amount_per_1k": float(value),
                    "currency": money_currency, "basis": "VERIFIED_UNIT_PRICE",
                    "model": model}
        note = ("credit weight exists but no verified money price"
                if price.get("credit_weight") is not None
                else "no verified unit price")
        return {"known": False, "amount_per_1k": None, "currency": money_currency,
                "basis": "UNIT_PRICE_UNVERIFIED", "model": model, "note": note}
    return {"known": False, "amount_per_1k": None, "currency": currency,
            "basis": "BILLING_SOURCE_UNKNOWN", "model": model}


def quota_view(service, *, now=None) -> dict:
    quota = (service or {}).get("quota") or {}
    source = str(quota.get("source") or QUOTA_UNKNOWN).upper()
    unit = str(quota.get("unit") or "UNKNOWN")
    remaining = quota.get("remaining")
    limit = quota.get("limit")
    if str((service or {}).get("channel_kind") or "").upper() == "LOCAL":
        return {"state": "UNLIMITED", "remaining": None, "limit": None,
                "unit": "launch", "basis": "LOCAL_ZERO_MODEL"}
    now_dt = now_utc(now)
    expires = parse_dt(quota.get("expires_at"))
    if expires and expires < now_dt:
        return {"state": "EXPIRED", "remaining": remaining, "limit": limit,
                "unit": unit, "expires_at": str(quota.get("expires_at")),
                "basis": "MANUAL_OR_VENDOR_FACT"}
    promo_end = quota.get("promo_end")
    if promo_end not in (None, "", "UNKNOWN"):
        end = parse_dt(promo_end)
        if end and end < now_dt:
            return {"state": "PROMO_EXPIRED", "remaining": remaining, "limit": limit,
                    "unit": unit, "promo_end": str(promo_end),
                    "basis": "PROMOTION_END_DATE"}
    if source == QUOTA_UNKNOWN:
        return {"state": "UNKNOWN", "remaining": None, "limit": None,
                "unit": unit, "basis": "BILLING_SOURCE_UNKNOWN"}
    if isinstance(limit, int) and limit == -1:
        return {"state": "UNLIMITED", "remaining": None, "limit": -1,
                "unit": unit, "basis": "UNLIMITED_BY_POLICY"}
    if not isinstance(remaining, (int, float)):
        return {"state": "UNKNOWN", "remaining": None, "limit": limit,
                "unit": unit, "basis": quota.get("basis") or "NO_MEASURED_BALANCE"}
    if float(remaining) <= 0:
        return {"state": "EXHAUSTED", "remaining": float(remaining), "limit": limit,
                "unit": unit, "basis": quota.get("basis") or "MEASURED_BALANCE"}
    return {"state": "AVAILABLE", "remaining": float(remaining), "limit": limit,
            "unit": unit, "basis": quota.get("basis") or "MEASURED_BALANCE"}


def availability_view(service) -> dict:
    availability = str((service or {}).get("availability") or "UNKNOWN").upper()
    if availability in ("UNAVAILABLE", "BLOCKED", "DOWN"):
        return {"ok": False, "state": availability, "code": "AVAILABILITY_BLOCKED"}
    if availability == "DEGRADED":
        return {"ok": True, "state": availability, "warning": "DEGRADED"}
    if availability == "AVAILABLE":
        return {"ok": True, "state": availability}
    return {"ok": True, "state": "UNKNOWN", "warning": "AVAILABILITY_UNVERIFIED"}


def execution_view(service) -> dict:
    execution = (service or {}).get("execution") or {}
    verified = bool(execution.get("verified"))
    return {"verified": verified,
            "scope": execution.get("scope") or "NOT_VERIFIED",
            "auto_executable": bool(execution.get("auto_executable", verified)),
            "evidence": execution.get("evidence") or [],
            "code": None if verified else "EXECUTION_NOT_VERIFIED"}


def capability_fit(service, required) -> dict:
    have = {str(item).lower() for item in (service or {}).get("capabilities") or []}
    need = {str(item).lower() for item in required or []}
    missing = sorted(need - have)
    return {"ok": not missing, "missing": missing,
            "code": None if not missing else "CAPABILITY_MISSING"}


def latency_view(service) -> dict:
    value = (service or {}).get("latency_ms")
    if isinstance(value, (int, float)):
        return {"known": True, "p50_ms": int(value)}
    return {"known": False, "p50_ms": None, "warning": "LATENCY_UNKNOWN"}


def card(service, *, now=None) -> dict:
    """One resource-status card; everything UNKNOWN stays visible."""
    klass = cost_class(service)
    auth = auth_check(service)
    quota = quota_view(service, now=now)
    price = price_view(service)
    availability = availability_view(service)
    execution = execution_view(service)
    quota_data = service.get("quota") or {}
    return {
        "schema": "agenthub.model_router.resource-card/1",
        "service_id": service.get("service_id") or "",
        "channel_id": service.get("channel_id"),
        "channel_kind": service.get("channel_kind"),
        "client_id": service.get("client_id"),
        "execution_agent": service.get("execution_agent"),
        "model_id": service.get("model_id"),
        "model_family": service.get("model_family"),
        "display_name": service.get("display_name") or service.get("service_id"),
        "region": service.get("region") or "UNKNOWN",
        "resource_class": klass,
        "auth": {"state": auth["state"], "ok": auth["ok"],
                 "evidence": (service.get("auth") or {}).get("evidence")},
        "quota": quota,
        "quota_source": quota_data.get("source") or QUOTA_UNKNOWN,
        "quota_sharing": quota_data.get("sharing") or "UNKNOWN",
        "quota_pool": quota_data.get("pool_id"),
        "price": price,
        "price_model": (service.get("price") or {}).get("model") or PRICE_UNKNOWN,
        "capabilities": list(service.get("capabilities") or []),
        "latency": latency_view(service),
        "availability": availability,
        "execution": execution,
        "provenance": service.get("provenance") or {},
        "notes": list(service.get("notes") or []),
    }
