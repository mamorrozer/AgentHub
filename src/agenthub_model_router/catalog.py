# -*- coding: utf-8 -*-
"""Service catalogue: bundled facts, owner overrides, manual verified entries.

The catalogue is a *declaration*, never a live ledger.  It merges, in order:

1. ``config/model_resources.json`` (bundled, evidence-cited facts);
2. ``<project>/.agenthub_personal/model_router/resources.json`` (owner edits);
3. an explicit overlay path (tests/acceptance fixtures);
4. ``<project>/.agenthub_personal/model_router/quota_manual.json`` (manual
   verified quota/auth entries, with provenance and expiry).

Nothing here calls a vendor API, reads a key or creates a second quota ledger.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

from . import identity, intake, resources

SCHEMA = "agenthub.model_router.catalog/1"

REQUIRED = ("channel_id", "model_id", "client_id")
SECRET_KEYS = ("api_key", "apikey", "secret", "password", "cookie",
               "authorization", "bearer", "private_key", "access_token",
               "refresh_token", "session_token")


class CatalogError(ValueError):
    pass


def module_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _read(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _contains_secret(value, path="") -> list:
    hits = []
    if isinstance(value, dict):
        for key, item in value.items():
            lowered = str(key).lower()
            if any(token in lowered for token in SECRET_KEYS):
                hits.append("%s.%s" % (path, key) if path else str(key))
            hits.extend(_contains_secret(item, "%s.%s" % (path, key) if path else str(key)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            hits.extend(_contains_secret(item, "%s[%d]" % (path, index)))
    return hits


def _merge_service(base: dict, overlay: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge_service(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def normalize(service: dict, *, source="bundled") -> dict:
    if not isinstance(service, dict):
        raise CatalogError("service entry must be an object")
    secret_hits = _contains_secret(service)
    if secret_hits:
        raise CatalogError("service %r carries credential-shaped fields: %s"
                           % (service.get("service_id") or service.get("model_id"),
                              ", ".join(secret_hits)))
    for key in REQUIRED:
        if not str(service.get(key) or "").strip():
            raise CatalogError("service is missing %s" % key)
    item = copy.deepcopy(service)
    channel = identity.slug(item["channel_id"])
    model = identity.slug(item["model_id"])
    item["channel_id"] = channel
    item["model_id"] = str(item["model_id"]).strip()
    item["service_id"] = identity.service_id(channel, item["model_id"])
    item["model_family"] = identity.model_family(item["model_id"],
                                                 item.get("model_family"))
    item["channel_kind"] = str(item.get("channel_kind") or "CLI").upper()
    if item["channel_kind"] not in identity.CHANNEL_KINDS:
        raise CatalogError("service %r has unknown channel_kind %r"
                           % (item["service_id"], item["channel_kind"]))
    item["region"] = str(item.get("region") or "UNKNOWN").upper()
    item["client_id"] = str(item["client_id"]).strip()
    item["execution_agent"] = str(item.get("execution_agent")
                                  or item["client_id"]).strip()
    item["capabilities"] = sorted({str(cap).lower()
                                   for cap in item.get("capabilities") or []})
    item["auth"] = item.get("auth") if isinstance(item.get("auth"), dict) else {
        "state": resources.AUTH_UNVERIFIED}
    item["auth"]["state"] = str(item["auth"].get("state") or
                                resources.AUTH_UNVERIFIED).upper()
    if item["auth"]["state"] not in (resources.AUTH_VERIFIED,
                                     resources.AUTH_UNVERIFIED,
                                     resources.AUTH_FAILED,
                                     resources.AUTH_NOT_REQUIRED,
                                     "UNKNOWN"):
        raise CatalogError("service %r has unknown auth state %r"
                           % (item["service_id"], item["auth"]["state"]))
    item["quota"] = item.get("quota") if isinstance(item.get("quota"), dict) else {}
    item["quota"]["source"] = str(item["quota"].get("source") or "UNKNOWN").upper()
    item["quota"]["sharing"] = str(item["quota"].get("sharing") or "UNKNOWN").upper()
    item["price"] = item.get("price") if isinstance(item.get("price"), dict) else {}
    item["price"]["model"] = str(item["price"].get("model") or "UNKNOWN").upper()
    item["execution"] = item.get("execution") if isinstance(item.get("execution"), dict) else {}
    item["execution"]["verified"] = item["execution"].get("verified") is True
    item["availability"] = str(item.get("availability") or "UNKNOWN").upper()
    item["provenance"] = {"source": source,
                          "grade": item.get("provenance", {}).get("grade")
                          if isinstance(item.get("provenance"), dict) else None}
    if isinstance(service.get("provenance"), dict):
        item["provenance"] = {**service["provenance"], "source": source}
    return item


def _from_document(doc: dict, *, source) -> list:
    services = doc.get("services") if isinstance(doc, dict) else None
    if services is None and isinstance(doc, dict) and doc.get("service_id"):
        services = [doc]
    if not isinstance(services, list):
        return []
    out = []
    for entry in services:
        if isinstance(entry, dict) and entry.get("remove") is True:
            continue
        out.append(normalize(entry, source=source))
    return out


def _merge_list(base: list, overlay: list) -> list:
    index = {item["service_id"]: pos for pos, item in enumerate(base)}
    out = list(base)
    for item in overlay:
        sid = item["service_id"]
        if sid in index:
            out[index[sid]] = _merge_service(out[index[sid]], item)
        else:
            index[sid] = len(out)
            out.append(item)
    return out


def load(project=None, *, overlay=None, services=None, root=None,
         apply_manual=True) -> dict:
    sources = []
    if services is not None:
        items = [normalize(entry, source="explicit") for entry in services]
        sources.append("explicit")
    else:
        base = Path(root).resolve() if root else module_root()
        bundled = base / "config" / "model_resources.json"
        items = _from_document(_read(bundled), source=str(bundled)) \
            if bundled.is_file() else []
        if bundled.is_file():
            sources.append(str(bundled))

        if project:
            owner = (Path(project).resolve() / ".agenthub_personal"
                     / "model_router" / "resources.json")
            if owner.is_file():
                items = _merge_list(items, _from_document(_read(owner), source=str(owner)))
                sources.append(str(owner))

        if overlay:
            paths = overlay if isinstance(overlay, (list, tuple)) else [overlay]
            for path in paths:
                p = Path(path)
                if p.is_file():
                    items = _merge_list(items, _from_document(_read(p), source=str(p)))
                    sources.append(str(p))

        if project and apply_manual:
            manual = intake.load(Path(project))
            if manual.get("entries"):
                items = intake.apply(items, manual)
                sources.append(manual.get("path"))

    _validate(items)
    items.sort(key=lambda item: item["service_id"])
    return {
        "schema": SCHEMA,
        "version": "1.0.0",
        "sources": sources,
        "services": items,
        "index": {item["service_id"]: item for item in items},
        "groups": identity.groups(items),
        "cross_channel": identity.cross_channel_models(items),
        "counts": {"services": len(items),
                   "channels": len({item["channel_id"] for item in items}),
                   "model_families": len({item["model_family"] for item in items})},
    }


def _validate(items) -> None:
    seen = set()
    for item in items:
        sid = item["service_id"]
        if sid in seen:
            raise CatalogError("duplicate service_id %r" % sid)
        seen.add(sid)
        quota = item.get("quota") or {}
        source = str(quota.get("source") or "UNKNOWN").upper()
        if source not in ("FREE_TIER", "SUBSCRIPTION", "PAYG", "UNKNOWN",
                          "NONE"):
            raise CatalogError("service %r has unknown quota source %r" % (sid, source))
        remaining = quota.get("remaining")
        if remaining is not None and not isinstance(remaining, (int, float)):
            raise CatalogError("service %r remaining must be a number or null" % sid)
        unlimited = bool(quota.get("limit") == -1) or \
            str(item.get("channel_kind") or "").upper() == "LOCAL"
        if isinstance(remaining, (int, float)) and remaining < 0 and not unlimited:
            raise CatalogError("service %r remaining must not be negative" % sid)
        for key in ("expires_at", "promo_end"):
            value = quota.get(key)
            if value not in (None, "", "UNKNOWN") and resources.parse_dt(value) is None:
                raise CatalogError("service %r has unparseable %s %r"
                                   % (sid, key, value))


def find(catalog: dict, service_or_model) -> dict | None:
    text = str(service_or_model or "").strip()
    if not text:
        return None
    index = catalog.get("index") or {}
    if text in index:
        return index[text]
    lowered = text.lower()
    for item in catalog.get("services") or []:
        if item["service_id"].lower() == lowered:
            return item
    matches = [item for item in catalog.get("services") or []
               if item["model_id"].lower() == lowered
               or item["model_family"].lower() == lowered]
    if len(matches) == 1:
        return matches[0]
    return None


def describe(catalog: dict) -> dict:
    return {
        "schema": SCHEMA,
        "sources": catalog.get("sources"),
        "counts": catalog.get("counts"),
        "services": [identity.describe(item) for item in catalog.get("services") or []],
        "groups": catalog.get("groups"),
    }
