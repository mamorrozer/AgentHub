# -*- coding: utf-8 -*-
"""R17-E06 domestic resource descriptors and E02 hand-off export.

This module is deliberately read-only.  It loads a bundled declaration, rejects
credential-shaped fields, and can emit two derived views:

* ``to_e02_descriptors`` - one flat descriptor per resource/model that E02 can
  consume without re-parsing the discovery narrative;
* ``catalog_candidates`` - model-service entries that pass the existing
  ``agenthub_model_router.catalog.normalize`` contract, forced to
  ``availability=UNKNOWN`` and ``execution.verified=false`` so importing them
  can never enable an adapter.

It performs no network call, no process launch and no credential read.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path

SCHEMA = "agenthub.r17.e06.domestic-resources/1"
E02_SCHEMA = "agenthub.r17.e02.domestic-resource-descriptor/1"
CATALOG_VIEW_SCHEMA = "agenthub.r17.e02.domestic-catalog-candidates/1"

RESOURCE_CLASSES = {"MODEL_SERVICE", "AGENT_RUNTIME", "HUMAN_HANDOFF"}
ELIGIBILITIES = {
    "ELIGIBLE_MODEL_SERVICE",
    "RUNTIME_CANDIDATE",
    "UNVERIFIED_CHANNEL",
    "NOT_CONFIGURED",
    "MANUAL_ONLY",
    "DO_NOT_INTEGRATE",
}
READINESS = {
    "MODEL_ONLY_READY",
    "RUNTIME_CANDIDATE",
    "UNVERIFIED_CHANNEL",
    "NOT_CONFIGURED",
    "MANUAL_HANDOFF",
    "DO_NOT_INTEGRATE",
}
CHANNEL_KINDS = {"DIRECT_API", "CLI", "DESKTOP_BUNDLE", "LOCAL"}
AUTH_STATES = {"VERIFIED", "UNVERIFIED", "FAILED", "NOT_REQUIRED", "UNKNOWN"}

SECRET_KEYS = (
    "api_key", "apikey", "secret", "password", "cookie", "authorization",
    "bearer", "private_key", "access_token", "refresh_token", "session_token",
)
SECRET_VALUE_RE = re.compile(r"(?:sk-[A-Za-z0-9_-]{16,}|Bearer\s+[A-Za-z0-9._-]{16,})")
ABS_WINDOWS_PATH_RE = re.compile(r"(?i)\b[A-Z]:\\")


class DomesticResourceError(ValueError):
    """The declaration is malformed or violates the credential boundary."""


def module_root() -> Path:
    return Path(__file__).resolve().parents[2]


def default_path(root=None) -> Path:
    return (Path(root).resolve() if root else module_root()) / "config" / "r17_e06_domestic_resources.json"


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
    elif isinstance(value, str) and SECRET_VALUE_RE.search(value):
        hits.append("%s(secret-shaped value)" % path if path else "(secret-shaped value)")
    return hits


def load(path=None, root=None) -> dict:
    target = Path(path) if path else default_path(root)
    try:
        document = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise DomesticResourceError("cannot read %s: %s" % (target, exc)) from exc
    return validate(document)


def _require(mapping, key, where):
    if not isinstance(mapping, dict):
        raise DomesticResourceError("%s must be an object" % where)
    value = mapping.get(key)
    if value is None or value == "" or value == []:
        raise DomesticResourceError("%s is missing %s" % (where, key))
    return value


def validate(document: dict) -> dict:
    if not isinstance(document, dict):
        raise DomesticResourceError("document must be an object")
    if document.get("schema") != SCHEMA:
        raise DomesticResourceError("unexpected schema %r" % (document.get("schema"),))
    for key in ("generated_at", "baseline", "resources", "catalog_services", "local_http_observations"):
        _require(document, key, "document")

    secret_hits = _contains_secret(document)
    if secret_hits:
        raise DomesticResourceError("credential-shaped fields or values: %s" % ", ".join(secret_hits))

    resources = document["resources"]
    if not isinstance(resources, list) or not resources:
        raise DomesticResourceError("resources must be a non-empty list")

    seen = set()
    for index, resource in enumerate(resources):
        where = "resources[%d]" % index
        for key in ("resource_id", "display_name", "vendor", "resource_class",
                    "eligibility", "channel_kind", "transports", "client_id",
                    "capabilities", "auth", "quota", "readiness",
                    "recommended_tasks", "not_recommended_tasks",
                    "acceptance_preconditions", "unknowns", "evidence"):
            _require(resource, key, where)
        rid = str(resource["resource_id"]).strip()
        if rid in seen:
            raise DomesticResourceError("duplicate resource_id %r" % rid)
        seen.add(rid)
        if resource["resource_class"] not in RESOURCE_CLASSES:
            raise DomesticResourceError("%s has unknown resource_class %r" % (where, resource["resource_class"]))
        if resource["eligibility"] not in ELIGIBILITIES:
            raise DomesticResourceError("%s has unknown eligibility %r" % (where, resource["eligibility"]))
        if resource["readiness"] not in READINESS:
            raise DomesticResourceError("%s has unknown readiness %r" % (where, resource["readiness"]))
        if resource["channel_kind"] not in CHANNEL_KINDS:
            raise DomesticResourceError("%s has unknown channel_kind %r" % (where, resource["channel_kind"]))
        if not isinstance(resource["transports"], list) or not resource["transports"]:
            raise DomesticResourceError("%s transports must be a non-empty list" % where)
        if not isinstance(resource.get("models"), list):
            raise DomesticResourceError("%s models must be a list" % where)
        if resource["resource_class"] == "MODEL_SERVICE" and not resource["models"]:
            raise DomesticResourceError("%s is a MODEL_SERVICE without models" % where)
        for m_index, model in enumerate(resource["models"]):
            if not isinstance(model, dict):
                raise DomesticResourceError("%s.models[%d] must be an object" % (where, m_index))
            if not str(model.get("model_id") or "").strip():
                raise DomesticResourceError("%s.models[%d] is missing model_id" % (where, m_index))
        auth = resource["auth"]
        if not isinstance(auth, dict) or str(auth.get("state") or "").upper() not in AUTH_STATES:
            raise DomesticResourceError("%s has unknown auth.state" % where)
        if not isinstance(resource["quota"], dict):
            raise DomesticResourceError("%s quota must be an object" % where)
        if resource["eligibility"] == "DO_NOT_INTEGRATE" and not str(resource.get("reason") or "").strip():
            raise DomesticResourceError("%s is DO_NOT_INTEGRATE without reason" % where)
        if resource["readiness"] in {
            "MODEL_ONLY_READY", "RUNTIME_CANDIDATE", "UNVERIFIED_CHANNEL",
            "NOT_CONFIGURED", "MANUAL_HANDOFF",
        } and not resource["acceptance_preconditions"]:
            raise DomesticResourceError("%s has no acceptance_preconditions" % where)
        if not resource["unknowns"]:
            raise DomesticResourceError("%s must name at least one unknown field" % where)

    services = document["catalog_services"]
    if not isinstance(services, list):
        raise DomesticResourceError("catalog_services must be a list")
    service_keys = set()
    for index, service in enumerate(services):
        where = "catalog_services[%d]" % index
        for key in ("channel_id", "client_id", "model_id", "channel_kind",
                    "capabilities", "auth", "quota", "price", "execution", "availability"):
            _require(service, key, where)
        key = (service["channel_id"], service["model_id"])
        if key in service_keys:
            raise DomesticResourceError("duplicate catalog service %r" % (key,))
        service_keys.add(key)
        if service["availability"] == "AVAILABLE" or service["execution"].get("verified") is True \
                or service["execution"].get("auto_executable") is True:
            raise DomesticResourceError("%s is marked available/verified; discovery output must stay inactive" % where)

    observations = document["local_http_observations"]
    if not isinstance(observations, list):
        raise DomesticResourceError("local_http_observations must be a list")
    for index, observation in enumerate(observations):
        where = "local_http_observations[%d]" % index
        if not str(observation.get("endpoint") or "").startswith("http://127.0.0.1:"):
            raise DomesticResourceError("%s endpoint must be loopback HTTP" % where)
        if observation.get("eligibility") == "DO_NOT_INTEGRATE" and not str(observation.get("reason") or "").strip():
            raise DomesticResourceError("%s is DO_NOT_INTEGRATE without reason" % where)

    serialized = json.dumps(document, ensure_ascii=False)
    if ABS_WINDOWS_PATH_RE.search(serialized):
        raise DomesticResourceError("document contains an absolute Windows path; use env-relative evidence instead")

    return document


def to_e02_descriptors(document: dict) -> dict:
    """Flat, model-level view for E02; unsupported channels are excluded."""
    validate(document)
    out = []
    for resource in document["resources"]:
        if resource["eligibility"] == "DO_NOT_INTEGRATE":
            continue
        models = resource["models"] or [None]
        for model in models:
            model_id = str(model.get("model_id")) if model else None
            descriptor_id = resource["resource_id"] + ("#" + model_id if model_id else "")
            out.append({
                "descriptor_id": descriptor_id,
                "resource_id": resource["resource_id"],
                "display_name": resource["display_name"],
                "vendor": resource["vendor"],
                "resource_class": resource["resource_class"],
                "eligibility": resource["eligibility"],
                "channel_kind": resource["channel_kind"],
                "transports": list(resource["transports"]),
                "client_id": resource["client_id"],
                "execution_agent": resource.get("execution_agent"),
                "model_id": model_id,
                "model_display_name": model.get("display_name") if model else None,
                "model_source": model.get("source") if model else None,
                "capabilities": copy.deepcopy(resource["capabilities"]),
                "auth": copy.deepcopy(resource["auth"]),
                "quota": copy.deepcopy(resource["quota"]),
                "cost": copy.deepcopy(resource.get("cost") or {}),
                "readiness": resource["readiness"],
                "eligible_for_e02": resource["readiness"] in {
                    "MODEL_ONLY_READY", "RUNTIME_CANDIDATE", "MANUAL_HANDOFF",
                },
                "requires_manual_step": resource["resource_class"] == "HUMAN_HANDOFF"
                or resource["readiness"] in {"MANUAL_HANDOFF", "NOT_CONFIGURED", "UNVERIFIED_CHANNEL"}
                or str(resource["auth"].get("state")) != "VERIFIED",
                "acceptance_preconditions": list(resource["acceptance_preconditions"]),
                "unknowns": list(resource["unknowns"]),
                "evidence_ref": "config/r17_e06_domestic_resources.json#" + resource["resource_id"],
            })
    out.sort(key=lambda item: (item["resource_id"], item["model_id"] or ""))
    return {
        "schema": E02_SCHEMA,
        "generated_at": document["generated_at"],
        "baseline": document["baseline"],
        "source_schema": SCHEMA,
        "resources": out,
    }


def catalog_candidates(document: dict) -> dict:
    """Return normalized catalog entries that are safe to merge but inactive.

    The existing catalog rejects credential-shaped fields and unknown channel
    kinds.  We reuse it instead of duplicating its validation, then force the
    discovery entries back to UNKNOWN / not verified.
    """
    validate(document)
    from agenthub_model_router import catalog as catalog_mod  # local import keeps the module usable standalone

    items = []
    for service in document["catalog_services"]:
        candidate = copy.deepcopy(service)
        candidate["availability"] = "UNKNOWN"
        candidate["execution"] = dict(candidate.get("execution") or {})
        candidate["execution"]["verified"] = False
        candidate["execution"]["auto_executable"] = False
        candidate["execution"]["scope"] = "DISCOVERY_ONLY"
        normalized = catalog_mod.normalize(candidate, source="r17-e06-discovery")
        normalized["availability"] = "UNKNOWN"
        normalized["execution"]["verified"] = False
        normalized["execution"]["auto_executable"] = False
        items.append(normalized)
    items.sort(key=lambda item: item["service_id"])
    return {
        "schema": CATALOG_VIEW_SCHEMA,
        "generated_at": document["generated_at"],
        "baseline": document["baseline"],
        "services": items,
    }


def summary(document: dict) -> dict:
    validate(document)
    by_class = {}
    by_readiness = {}
    for resource in document["resources"]:
        by_class[resource["resource_class"]] = by_class.get(resource["resource_class"], 0) + 1
        by_readiness[resource["readiness"]] = by_readiness.get(resource["readiness"], 0) + 1
    return {
        "schema": "agenthub.r17.e06.domestic-resource-summary/1",
        "resources": len(document["resources"]),
        "models": sum(len(item["models"]) for item in document["resources"]),
        "catalog_services": len(document["catalog_services"]),
        "local_http_observations": len(document["local_http_observations"]),
        "by_resource_class": by_class,
        "by_readiness": by_readiness,
        "do_not_integrate": sum(1 for item in document["resources"] if item["eligibility"] == "DO_NOT_INTEGRATE")
        + sum(1 for item in document["local_http_observations"] if item["eligibility"] == "DO_NOT_INTEGRATE"),
    }


def _write(payload, path):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Validate and export R17-E06 domestic resource descriptors (read-only).")
    parser.add_argument("--file", help="descriptor JSON (default: config/r17_e06_domestic_resources.json)")
    parser.add_argument("--validate", action="store_true", help="validate only")
    parser.add_argument("--summary", action="store_true", help="print a small summary")
    parser.add_argument("--export-e02", action="store_true", help="emit the flat E02 descriptor view")
    parser.add_argument("--catalog", action="store_true", help="emit normalized catalog candidates")
    parser.add_argument("--output", help="write the selected view to this path instead of stdout")
    args = parser.parse_args(argv)

    try:
        document = load(args.file)
    except DomesticResourceError as exc:
        print("INVALID: %s" % exc, file=sys.stderr)
        return 2

    if args.export_e02:
        payload = to_e02_descriptors(document)
    elif args.catalog:
        payload = catalog_candidates(document)
    elif args.summary or not args.validate:
        payload = summary(document)
    else:
        payload = {"ok": True, "schema": document["schema"], "resources": len(document["resources"])}

    if args.output:
        target = _write(payload, args.output)
        print("WROTE %s" % target)
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())