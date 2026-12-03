# -*- coding: utf-8 -*-
"""Model identity is not service identity.

A *model* is a vendor artifact (``deepseek-v4.1-flash``).  A *service* is one
concrete way to reach it: a direct API account, the WorkBuddy international
bundle, the WorkBuddy China bundle, a subscription CLI, and so on.  The same
model can therefore appear in several services with different credentials,
different quota pools, different prices, different latency and different
execution readiness.

This module is the only place that composes or decomposes those identities.
It never merges services automatically and never treats two channels as one
budget: a shared pool is reported as a *risk*, not silently subtracted twice.
"""
from __future__ import annotations

import re

SERVICE_SCHEMA = "agenthub.model_router.service/1"
IDENTITY_SCHEMA = "agenthub.model_router.identity/1"

CHANNEL_KINDS = (
    "DIRECT_API",       # vendor HTTP endpoint with its own key/billing
    "CLI",              # vendor CLI authenticated by an account
    "DESKTOP_BUNDLE",   # desktop app + bundled CLI, shared account
    "LOCAL",            # in-process deterministic work, no vendor
)

REGIONS = ("CN", "INTL", "LOCAL", "GLOBAL", "UNKNOWN")

_SLUG = re.compile(r"[^a-z0-9.+_-]+")


def slug(text) -> str:
    value = str(text or "").strip().lower().replace(" ", "-")
    value = _SLUG.sub("-", value).strip("-")
    return value or "unknown"


def model_family(model_id, explicit=None) -> str:
    """Stable family key for cross-channel comparison.

    An explicit ``model_family`` always wins.  Otherwise the model id itself is
    the family: this code deliberately refuses to guess that two differently
    named ids are the same vendor model.  A wrong merge would hide a real price
    or quota difference, so a missing mapping stays visible.
    """
    if explicit:
        return slug(explicit)
    return slug(model_id)


def service_id(channel_id, model_id) -> str:
    return "%s/%s" % (slug(channel_id), slug(model_id))


def service_key(service: dict) -> str:
    return str((service or {}).get("service_id")
               or service_id((service or {}).get("channel_id"),
                             (service or {}).get("model_id")))


def model_key(service: dict) -> str:
    """Identity of the *model* alone (vendor artifact, channel independent)."""
    return str((service or {}).get("model_id") or "")


def channel_key(service: dict) -> str:
    return str((service or {}).get("channel_id") or "")


def pool_key(service: dict) -> str:
    quota = (service or {}).get("quota") or {}
    return str(quota.get("pool_id") or "")


def describe(service: dict) -> dict:
    service = service or {}
    quota = service.get("quota") or {}
    price = service.get("price") or {}
    auth = service.get("auth") or {}
    return {
        "schema": SERVICE_SCHEMA,
        "service_id": service_key(service),
        "channel_id": channel_key(service),
        "channel_kind": service.get("channel_kind"),
        "client_id": service.get("client_id"),
        "execution_agent": service.get("execution_agent"),
        "model_id": model_key(service),
        "model_family": model_family(model_key(service), service.get("model_family")),
        "region": service.get("region") or "UNKNOWN",
        "display_name": service.get("display_name") or service_key(service),
        "auth_state": auth.get("state") or "UNKNOWN",
        "quota_source": quota.get("source") or "UNKNOWN",
        "quota_unit": quota.get("unit") or "UNKNOWN",
        "price_model": price.get("model") or "UNKNOWN",
        "capabilities": list(service.get("capabilities") or []),
        "execution_verified": bool((service.get("execution") or {}).get("verified")),
    }


def groups(services) -> list:
    """Group services by model family, exposing same-model/different-channel."""
    buckets = {}
    for service in services or []:
        family = model_family(model_key(service), service.get("model_family"))
        buckets.setdefault(family, []).append(service)
    out = []
    for family, items in sorted(buckets.items()):
        channels = sorted({channel_key(item) for item in items})
        regions = sorted({str(item.get("region") or "UNKNOWN") for item in items})
        pools = sorted({pool_key(item) for item in items if pool_key(item)})
        out.append({
            "schema": IDENTITY_SCHEMA + ".group",
            "model_family": family,
            "model_ids": sorted({model_key(item) for item in items}),
            "channels": channels,
            "regions": regions,
            "services": [service_key(item) for item in items],
            "cross_channel": len(channels) > 1,
            "quota_pools": pools,
            "quota_sharing": ("UNKNOWN" if len(pools) > 1 else
                              _sharing_of(items)),
            "note": ("same model reached through different services; credentials, "
                     "quota pools, prices and execution readiness are separate "
                     "until verified otherwise"),
        })
    return out


def _sharing_of(items) -> str:
    values = {str(((item.get("quota") or {}).get("sharing")) or "UNKNOWN")
              for item in items}
    return values.pop() if len(values) == 1 else "UNKNOWN"


def cross_channel_models(services) -> list:
    return [group for group in groups(services) if group["cross_channel"]]


def same_pool(services, service) -> list:
    pool = pool_key(service)
    if not pool:
        return []
    return [item for item in services or []
            if pool_key(item) == pool and service_key(item) != service_key(service)]


def pool_relationship(service, other) -> str:
    """How two services share quota, with UNKNOWN kept as UNKNOWN."""
    left = service.get("quota") or {}
    right = other.get("quota") or {}
    if pool_key(service) != pool_key(other) or not pool_key(service):
        return "SEPARATE_POOL"
    sharing = str(left.get("sharing") or "UNKNOWN").upper()
    if sharing in ("INDEPENDENT", "SEPARATE"):
        return "SEPARATE_POOL"
    if sharing in ("SAME_POOL", "SHARED", "SAME_ACCOUNT"):
        return "SAME_POOL"
    return "UNKNOWN"
