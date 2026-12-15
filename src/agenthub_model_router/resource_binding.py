# -*- coding: utf-8 -*-
"""Read-only bridge between Agent Runtimes and Model Services (R17-A02).

Two different entities are kept apart on purpose:

* **Agent Runtime** - the client / process / session that executes a task
  (Codex CLI, AGY CLI, WorkBuddy, ...).  Facts come from the existing
  ``agenthub_ext.registry`` capability matrix (or its TASK45 export) and from
  the adapter table ``client_integration/configs/clients.json`` (``clients``).
* **Model Service** - a model reachable through a channel, identified by
  ``client_id`` + ``channel_id`` + ``model_id`` in
  ``agenthub_model_router.catalog``.

This module does not copy either registry.  It only *joins* them and explains
the result with stable reason codes.  It is pure: no process launch, no
network, no credential read, no file write.  ``load_inputs`` only reads the
bundled JSON declarations.

Every binding answers four questions, each with a tri-state ``YES`` / ``NO`` /
``UNKNOWN`` (UNKNOWN is never promoted to YES):

1. ``discoverable``       - the service is declared and its runtime is known;
2. ``selectable``         - it is bound to exactly one enabled adapter and the
                            model is declared for that client;
3. ``executable``         - the adapter may really run (real mode, approved
                            preflight, verified auth, known quota, budget);
4. ``execution_verified`` - a real, evidenced run exists on both the catalog
                            entry and the runtime side.

A level can never be better than the level before it.  Joins are exact
(``client_id`` equality, adapter key / ``adapter_kind`` equality); no alias is
guessed, so an unmatched runtime stays UNKNOWN instead of becoming executable.

Minimal compatible schema note: the catalog already carries ``client_id`` and
the adapter table carries ``adapter_kind`` + ``model``; that is enough to bind
without migrating either document.  Registry records are optional input; when
absent, runtime facts stay UNKNOWN (``REGISTRY_RECORD_MISSING``).
"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path

from . import catalog as catalog_mod
from . import resources

SCHEMA = "agenthub.model_router.resource-binding/1"

YES = "YES"
NO = "NO"
UNKNOWN = "UNKNOWN"
LEVELS = ("discoverable", "selectable", "executable", "execution_verified")

# Severity of each reason code: NO (hard blocker), UNKNOWN (fact missing),
# INFO (explanation only, does not change the level state).
REASONS = {
    # discoverable
    "SERVICE_INVALID": (NO, "目录条目无效（缺字段/含凭据形字段/未知取值）"),
    "DUPLICATE_SERVICE_ID": (NO, "service_id 重复；歧义条目全部拒绝"),
    "CHANNEL_CLIENT_CONFLICT": (NO, "同一 channel_id 声明了多个不同 client_id 或与其他客户端渠道冲突"),
    "CHANNEL_UNKNOWN": (UNKNOWN, "channel_id 与该客户端已知渠道不匹配；渠道未知"),
    "MODEL_USED_AS_AGENT": (NO, "client_id 与某个 model_id 相同；模型不能当作 Agent Runtime"),
    "RUNTIME_UNKNOWN": (UNKNOWN, "Registry 与适配器表均无此 client_id；客户端未知"),
    "REGISTRY_CLIENT_DUPLICATE": (NO, "Registry 中同一 client_id 出现多条 code_execution 记录"),
    "RUNTIME_PLANE_MISMATCH": (NO, "Registry 记录不在 code_execution 平面"),
    "RUNTIME_NOT_INSTALLED": (NO, "Registry 报告客户端未安装"),
    # selectable
    "ADAPTER_MISSING": (UNKNOWN, "适配器表中没有该客户端"),
    "ADAPTER_AMBIGUOUS": (NO, "多个适配器声明了同一 client/model；拒绝猜测"),
    "ADAPTER_MODEL_UNBOUND": (UNKNOWN, "存在该客户端适配器，但没有适配器绑定此模型"),
    "ADAPTER_DISABLED": (NO, "适配器 enabled=false"),
    "REGISTRY_CONFIG_DISABLED": (NO, "项目配置已将该客户端路由禁用"),
    "MODEL_NOT_DECLARED_FOR_CLIENT": (NO, "quota_policy.model_catalog 未为该客户端声明此模型"),
    "CLIENT_MODEL_LIST_MISSING": (UNKNOWN, "quota_policy.model_catalog 无该客户端模型列表"),
    "AUTH_FAILED": (NO, "认证失败"),
    "AVAILABILITY_BLOCKED": (NO, "目录声明服务不可用"),
    "EXPLICIT_ONLY_CLIENT": ("INFO", "该客户端只接受用户显式指定，不参与自动路由"),
    "EXPLICIT_ONLY_CHANNEL": ("INFO", "该渠道只接受用户显式指定，不参与自动路由"),
    # executable
    "ADAPTER_REAL_MODE_OFF": (NO, "适配器 real_mode=false（仅手工/模拟）"),
    "ADAPTER_PREFLIGHT_NOT_APPROVED": (NO, "适配器真实预检未批准"),
    "ADAPTER_QUOTA_BLOCKED": (NO, "适配器报告额度阻断"),
    "AUTO_EXECUTION_NOT_DECLARED": (NO, "目录 execution.auto_executable=false"),
    "AUTH_UNVERIFIED": (UNKNOWN, "认证状态未验证"),
    "QUOTA_UNKNOWN": (UNKNOWN, "额度来源或余额未知"),
    "QUOTA_EXHAUSTED": (NO, "额度已耗尽"),
    "QUOTA_EXPIRED": (NO, "额度已过期"),
    "PROMO_EXPIRED": (NO, "活动已到期"),
    "BUDGET_ZERO": (NO, "quota_policy 中该客户端 execute 预算为 0"),
    "BUDGET_UNKNOWN": (UNKNOWN, "quota_policy 中没有该客户端预算"),
    "REGISTRY_MANUAL_REQUIRED": (NO, "Registry 报告需要人工步骤（登录/授权）"),
    "REGISTRY_BLOCKED": (NO, "Registry 报告客户端或环境阻断"),
    "REGISTRY_AVAILABILITY_UNKNOWN": (UNKNOWN, "Registry 可用性取值未知"),
    "REGISTRY_RECORD_MISSING": (UNKNOWN, "Registry 无该客户端记录；运行时事实未知"),
    # execution_verified
    "EXECUTION_NOT_VERIFIED": (UNKNOWN, "目录条目没有已验证的真实执行证据"),
    "RUNTIME_EXECUTION_NOT_VERIFIED": (UNKNOWN, "运行时侧没有已验证的真实执行证据"),
}

_RANK = {YES: 0, UNKNOWN: 1, NO: 2}


def _severity(code: str) -> str:
    return REASONS.get(code, (UNKNOWN, ""))[0]


def _level(own_codes, previous_state=None) -> dict:
    codes = sorted(set(own_codes))
    state = YES
    for code in codes:
        sev = _severity(code)
        if sev in _RANK and _RANK[sev] > _RANK[state]:
            state = sev
    out = {"state": state, "reasons": codes, "blocked_by_previous": False}
    if previous_state is not None and _RANK[previous_state] > _RANK[state]:
        out["state"] = previous_state
        out["blocked_by_previous"] = True
    out["ok"] = out["state"] == YES
    return out


# --------------------------------------------------------------------------
# input normalisation (read-only)
# --------------------------------------------------------------------------

def _registry_records(registry) -> list:
    """Accept a capability matrix (``clients``) or TASK45 export
    (``capabilities``); return records with a ``client_id`` key."""
    if not registry:
        return []
    if isinstance(registry, list):
        raw = registry
    elif isinstance(registry, dict):
        raw = registry.get("clients")
        if raw is None:
            raw = registry.get("capabilities")
    else:
        raw = None
    out = []
    for record in raw or []:
        if not isinstance(record, dict):
            continue
        client_id = str(record.get("client_id") or record.get("id") or "").strip()
        if client_id:
            item = dict(record)
            item["client_id"] = client_id
            out.append(item)
    return out


def _adapters(clients_doc) -> dict:
    if not isinstance(clients_doc, dict):
        return {}
    table = clients_doc.get("clients") if "clients" in clients_doc else clients_doc
    if not isinstance(table, dict):
        return {}
    return {str(key): value for key, value in table.items() if isinstance(value, dict)}


def _services(catalog) -> list:
    """Return ``(index, service_or_None, error)`` tuples from a catalogue dict
    or a raw list of service entries (raw lists may contain duplicates)."""
    if isinstance(catalog, dict):
        raw = catalog.get("services") or []
    else:
        raw = list(catalog or [])
    out = []
    for index, entry in enumerate(raw):
        source = "explicit"
        if isinstance(entry, dict) and isinstance(entry.get("provenance"), dict):
            source = entry["provenance"].get("source") or source
        try:
            out.append((index, catalog_mod.normalize(copy.deepcopy(entry),
                                                     source=source), None))
        except catalog_mod.CatalogError as exc:
            out.append((index, None, str(exc)))
    return out


def _configs_dir(base: Path) -> Path:
    primary = base / "adapters" / "client_integration" / "configs"
    return primary if primary.is_dir() else base / "client_integration" / "configs"


def _read(path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _merged_clients(base: Path) -> dict:
    """Merge every bundled adapter declaration into one ``clients`` table.

    R17-E02 moved the domestic routes into their own service descriptors
    (``workbuddy-cn*.service.json``, ``domestic_runtimes.json``).  The binding
    join must see them without a per-product loader branch.  Later files may
    add entries; a duplicate key is an error, never last-writer-wins.
    """
    directory = _configs_dir(base)
    table: dict = {}
    for name in ("clients.json", "workbuddy-cn.service.json",
                 "workbuddy-cn-http.service.json", "domestic_runtimes.json"):
        doc = _read(directory / name)
        entries = doc.get("clients") if isinstance(doc, dict) else None
        if not isinstance(entries, dict):
            continue
        for key, value in entries.items():
            if key in table and table[key] != value:
                raise ValueError("duplicate adapter declaration: %s" % key)
            table[key] = value
    return {"schema": "agenthub.client-integration.clients/1", "clients": table}


def load_inputs(root=None) -> dict:
    """Read bundled declarations only. No discovery is run (discovery spawns
    processes), so ``registry`` is ``None`` unless the caller supplies one."""
    base = Path(root).resolve() if root else catalog_mod.module_root()
    return {
        "catalog": catalog_mod.load(root=base, apply_manual=False),
        "clients": _merged_clients(base),
        "quota_policy": _read(base / "config" / "quota_policy.json"),
        "registry": None,
    }


# --------------------------------------------------------------------------
# binding
# --------------------------------------------------------------------------

def _bind_adapter(service, adapters):
    client_id = service["client_id"]
    channel_id = service["channel_id"]
    allowed_names = {client_id}
    if channel_id == "%s-cli" % client_id:
        allowed_names.add(channel_id)
    candidates = sorted(key for key, value in adapters.items()
                        if key in allowed_names
                        or str(value.get("adapter_kind") or "") in allowed_names)
    if not candidates:
        return None, [], "ADAPTER_MISSING"
    matching = [key for key in candidates
                if str(adapters[key].get("model") or "") == service["model_id"]]
    if len(matching) == 1:
        return matching[0], candidates, None
    if len(matching) > 1:
        return None, candidates, "ADAPTER_AMBIGUOUS"
    return None, candidates, "ADAPTER_MODEL_UNBOUND"


def _channel_issue(service, adapter_id, adapter, registry_by_client, adapters):
    client_id = service["client_id"]
    channel_id = service["channel_id"]
    own_channels = {client_id, "%s-cli" % client_id}
    if adapter_id:
        own_channels.add(adapter_id)
    if adapter and adapter.get("adapter_kind"):
        own_channels.add(str(adapter["adapter_kind"]))
    if channel_id in own_channels:
        return None
    other_names = set()
    for cid in registry_by_client:
        if cid != client_id:
            other_names.add(cid)
            other_names.add("%s-cli" % cid)
    for key, value in adapters.items():
        kind = str(value.get("adapter_kind") or "")
        if key not in own_channels and kind not in own_channels:
            other_names.add(key)
            if kind:
                other_names.add(kind)
    if channel_id in other_names:
        return "CHANNEL_CLIENT_CONFLICT"
    return "CHANNEL_UNKNOWN"


def _runtime_verified(record, adapter) -> bool:
    if record and (record.get("verified") or {}).get("execute") is True:
        return True
    if adapter and str(adapter.get("real_status") or "") == "VERIFIED_REAL_REQUEST":
        return True
    return False


def _positive_number(value):
    return (type(value) is int and value > 0
            or type(value) is float and math.isfinite(value) and value > 0)


def _dispatch_facts(service, budget, quota):
    """Stricter facts for automatic launch; keep historical preview levels."""
    execution = service["execution"]
    evidence = execution.get("evidence")
    raw = service["quota"]
    limit = raw.get("limit")
    balance = raw.get("remaining")
    unlimited = type(limit) is int and limit == -1
    measured = _positive_number(balance) and (
        limit is None or (_positive_number(limit) and balance <= limit)
    )
    valid_dates = all(raw.get(k) is None or resources.parse_dt(raw[k]) is not None
                      for k in ("expires_at", "promo_end"))
    quota_known = service["channel_kind"] == "LOCAL" or (
        raw.get("source") in (resources.QUOTA_FREE, resources.QUOTA_SUBSCRIPTION, resources.QUOTA_PAYG)
        and valid_dates and (unlimited or measured)
        and quota["state"] in ("AVAILABLE", "UNLIMITED")
    )
    return {
        "available": service["availability"] == "AVAILABLE",
        "auto_executable": execution.get("auto_executable") is True,
        "verified": execution["verified"] is True,
        "evidenced": isinstance(evidence, list) and bool(evidence)
        and all(isinstance(ref, str) and ref.strip() for ref in evidence),
        "quota_known": quota_known,
        "budget_positive": _positive_number(budget),
    }


def _bind_one(service, *, index, dup_ids, channel_conflicts, model_ids,
              registry_by_client, adapters, quota_policy, explicit_only,
              explicit_only_channels, now):
    client_id = service["client_id"]
    records = registry_by_client.get(client_id) or []
    code_records = [r for r in records if r.get("plane", "code_execution") == "code_execution"]
    record = code_records[0] if len(code_records) == 1 else None
    adapter_id, adapter_candidates, adapter_issue = _bind_adapter(service, adapters)
    adapter = adapters.get(adapter_id) if adapter_id else None

    # 1. discoverable -----------------------------------------------------
    d = []
    if service["service_id"] in dup_ids:
        d.append("DUPLICATE_SERVICE_ID")
    if service["channel_id"] in channel_conflicts:
        d.append("CHANNEL_CLIENT_CONFLICT")
    ch_issue = _channel_issue(service, adapter_id, adapter,
                              registry_by_client, adapters)
    if ch_issue:
        d.append(ch_issue)
    if client_id in model_ids:
        d.append("MODEL_USED_AS_AGENT")
    if not records and not adapter_candidates:
        d.append("RUNTIME_UNKNOWN")
    elif len(code_records) > 1:
        d.append("REGISTRY_CLIENT_DUPLICATE")
    elif records and not code_records:
        d.append("RUNTIME_PLANE_MISMATCH")
    elif record and str(record.get("availability") or "").upper() == "NOT_INSTALLED":
        d.append("RUNTIME_NOT_INSTALLED")
    discoverable = _level(d)

    # 2. selectable -------------------------------------------------------
    s = []
    if adapter_issue:
        s.append(adapter_issue)
    elif adapter is not None and adapter.get("enabled") is not True:
        s.append("ADAPTER_DISABLED")
    if record and str(record.get("availability") or "").upper() == "CONFIG_DISABLED":
        s.append("REGISTRY_CONFIG_DISABLED")
    model_catalog = (quota_policy or {}).get("model_catalog") or {}
    declared = model_catalog.get(client_id)
    if not isinstance(declared, list):
        s.append("CLIENT_MODEL_LIST_MISSING")
    elif service["model_id"] not in declared:
        s.append("MODEL_NOT_DECLARED_FOR_CLIENT")
    auth = resources.auth_check(service)
    if auth.get("code") == "AUTH_FAILED":
        s.append("AUTH_FAILED")
    if not resources.availability_view(service)["ok"]:
        s.append("AVAILABILITY_BLOCKED")
    if client_id in explicit_only:
        s.append("EXPLICIT_ONLY_CLIENT")
    if service["channel_id"] in explicit_only_channels:
        s.append("EXPLICIT_ONLY_CHANNEL")
    selectable = _level(s, discoverable["state"])

    # 3. executable -------------------------------------------------------
    e = []
    if adapter is not None:
        if adapter.get("real_mode") is not True:
            e.append("ADAPTER_REAL_MODE_OFF")
        if adapter.get("real_preflight_approved") is not True:
            e.append("ADAPTER_PREFLIGHT_NOT_APPROVED")
        if str(adapter.get("real_status") or "").upper() == "QUOTA_BLOCKED":
            e.append("ADAPTER_QUOTA_BLOCKED")
    execution = resources.execution_view(service)
    if not execution["auto_executable"]:
        e.append("AUTO_EXECUTION_NOT_DECLARED")
    if auth.get("code") == "AUTH_UNVERIFIED":
        e.append("AUTH_UNVERIFIED")
    quota = resources.quota_view(service, now=now)
    e.append({"UNKNOWN": "QUOTA_UNKNOWN", "EXHAUSTED": "QUOTA_EXHAUSTED",
              "EXPIRED": "QUOTA_EXPIRED", "PROMO_EXPIRED": "PROMO_EXPIRED"}
             .get(quota["state"], ""))
    budgets = (quota_policy or {}).get("budgets") or {}
    budget = (budgets.get(client_id) or {}).get("execute") \
        if isinstance(budgets.get(client_id), dict) else None
    if not isinstance(budget, (int, float)) or isinstance(budget, bool):
        e.append("BUDGET_UNKNOWN")
    elif budget == 0:
        e.append("BUDGET_ZERO")
    if record is None:
        if not code_records:
            e.append("REGISTRY_RECORD_MISSING")
    else:
        availability = str(record.get("availability") or "").upper()
        if availability == "MANUAL_REQUIRED":
            e.append("REGISTRY_MANUAL_REQUIRED")
        elif availability == "BLOCKED":
            e.append("REGISTRY_BLOCKED")
        elif availability not in ("AVAILABLE", "CONFIG_DISABLED", "NOT_INSTALLED"):
            e.append("REGISTRY_AVAILABILITY_UNKNOWN")
    executable = _level([c for c in e if c], selectable["state"])

    # 4. execution_verified -------------------------------------------------
    v = []
    if not execution["verified"]:
        v.append("EXECUTION_NOT_VERIFIED")
    if not _runtime_verified(record, adapter):
        v.append("RUNTIME_EXECUTION_NOT_VERIFIED")
    verified = _level(v, executable["state"])

    levels = {"discoverable": discoverable, "selectable": selectable,
              "executable": executable, "execution_verified": verified}
    all_codes = sorted({code for lv in levels.values() for code in lv["reasons"]})
    return {
        "binding_key": "%s#%d" % (service["service_id"], index)
        if service["service_id"] in dup_ids else service["service_id"],
        "model_service": {
            "service_id": service["service_id"],
            "client_id": client_id,
            "channel_id": service["channel_id"],
            "model_id": service["model_id"],
            "model_family": service.get("model_family"),
            "channel_kind": service.get("channel_kind"),
            "auth_state": auth["state"],
            "quota_state": quota["state"],
            "execution_scope": execution["scope"],
        },
        "agent_runtime": {
            "client_id": client_id,
            "execution_agent": service.get("execution_agent"),
            "registry_record": bool(record),
            "registry_availability": (record or {}).get("availability") or UNKNOWN,
            "registry_execute_verified": bool(
                record and (record.get("verified") or {}).get("execute") is True),
            "adapter_id": adapter_id,
            "adapter_candidates": adapter_candidates,
            "adapter_enabled": (adapter or {}).get("enabled") is True,
            "adapter_real_mode": (adapter or {}).get("real_mode") is True,
            "adapter_real_status": (adapter or {}).get("real_status") or UNKNOWN,
            "adapter_execution_tier": (adapter or {}).get("execution_tier"),
            "authorization_mode": (adapter or {}).get("authorization_mode"),
            # R17-E02: capability facts used by the execution-class resolver.
            # They are copied verbatim from the declaration; a missing field
            # stays None and never defaults to an executable claim.
            "adapter_kind": (adapter or {}).get("adapter_kind") or (
                (adapter or {}).get("client_id")),
            "execution_form": (adapter or {}).get("execution_form"),
            "supports_agent_file_edit": (adapter or {}).get("supports_agent_file_edit"),
            "manual_handoff": (adapter or {}).get("manual_handoff"),
            "handoff": (adapter or {}).get("handoff"),
            "owner_preflight": (adapter or {}).get("owner_preflight"),
            "cost_boundary": copy.deepcopy((adapter or {}).get("cost_boundary") or {}),
            "adapter_config": copy.deepcopy(adapter or {}),
        },
        "dispatch_facts": _dispatch_facts(service, budget, quota),
        "levels": levels,
        "reasons": all_codes,
    }


def build_bindings(*, catalog, registry=None, clients=None, quota_policy=None,
                   policy=None, now=None) -> dict:
    """Join catalogue services with runtime facts.  Pure and deterministic
    (pass ``now`` for reproducible quota-expiry evaluation)."""
    entries = _services(catalog)
    valid = [(index, svc) for index, svc, err in entries if svc is not None]
    invalid = [{"index": index, "error": err, "levels": {
        name: _level(["SERVICE_INVALID"]) for name in LEVELS},
        "reasons": ["SERVICE_INVALID"]}
        for index, svc, err in entries if svc is None]

    seen, dup_ids = {}, set()
    channel_clients = {}
    for _, svc in valid:
        seen[svc["service_id"]] = seen.get(svc["service_id"], 0) + 1
        channel_clients.setdefault(svc["channel_id"], set()).add(svc["client_id"])
    dup_ids = {sid for sid, count in seen.items() if count > 1}
    channel_conflicts = {ch for ch, ids in channel_clients.items() if len(ids) > 1}
    model_ids = {svc["model_id"] for _, svc in valid}

    registry_by_client = {}
    for record in _registry_records(registry):
        registry_by_client.setdefault(record["client_id"], []).append(record)
    adapters = _adapters(clients)
    selection = ((policy or {}).get("selection") or {}) if policy else {}
    explicit_only = set(selection.get("explicit_only_clients") or ["codex"])
    explicit_only_channels = set(selection.get("explicit_only_channels") or [])

    bindings = [
        _bind_one(svc, index=index, dup_ids=dup_ids,
                  channel_conflicts=channel_conflicts, model_ids=model_ids,
                  registry_by_client=registry_by_client, adapters=adapters,
                  quota_policy=quota_policy, explicit_only=explicit_only,
                  explicit_only_channels=explicit_only_channels, now=now)
        for index, svc in valid
    ]
    bindings.sort(key=lambda item: item["binding_key"])
    counts = {name: {YES: 0, NO: 0, UNKNOWN: 0} for name in LEVELS}
    for item in bindings:
        for name in LEVELS:
            counts[name][item["levels"][name]["state"]] += 1
    return {
        "schema": SCHEMA,
        "bindings": bindings,
        "invalid": invalid,
        "counts": counts,
        "runtimes": runtime_view(registry=registry, clients=clients),
        # R17-E02: the resolved adapter table is part of the snapshot so the
        # execution-class resolver never has to guess an adapter from a name.
        "adapters": copy.deepcopy(adapters),
    }


# --------------------------------------------------------------------------
# runtime view and explanations
# --------------------------------------------------------------------------

def runtime_view(*, registry=None, clients=None) -> list:
    """Agent Runtimes alone (no model). Automatic execution is YES only with an
    enabled, real-mode, preflight-approved adapter that has a verified real
    request; installation or a desktop app never implies CLI/ACP execution."""
    out = {}
    for record in _registry_records(registry):
        entry = out.setdefault(record["client_id"], {
            "runtime_id": record["client_id"], "sources": [], "adapters": [],
            "registry_availability": UNKNOWN, "registry_execute_verified": False})
        entry["sources"].append("registry")
        entry["registry_availability"] = record.get("availability") or UNKNOWN
        entry["registry_execute_verified"] = \
            (record.get("verified") or {}).get("execute") is True
    for key, adapter in sorted(_adapters(clients).items()):
        runtime_id = str(adapter.get("adapter_kind") or key)
        entry = out.setdefault(runtime_id, {
            "runtime_id": runtime_id, "sources": [], "adapters": [],
            "registry_availability": UNKNOWN, "registry_execute_verified": False})
        if "adapters" not in entry["sources"]:
            entry["sources"].append("adapters")
        entry["adapters"].append({
            "adapter_id": key,
            "enabled": adapter.get("enabled") is True,
            "real_mode": adapter.get("real_mode") is True,
            "real_preflight_approved": adapter.get("real_preflight_approved") is True,
            "real_status": adapter.get("real_status") or UNKNOWN,
            "auto_execution": _adapter_auto_execution(adapter),
        })
    for entry in out.values():
        states = [a["auto_execution"] for a in entry["adapters"]]
        if YES in states:
            entry["auto_execution"] = YES
        elif "MANUAL_REQUIRED" in states or \
                str(entry["registry_availability"]).upper() == "MANUAL_REQUIRED":
            entry["auto_execution"] = "MANUAL_REQUIRED"
        elif states and all(s == NO for s in states):
            entry["auto_execution"] = NO
        else:
            entry["auto_execution"] = UNKNOWN
    return [out[key] for key in sorted(out)]


def _adapter_auto_execution(adapter) -> str:
    if adapter.get("enabled") is not True:
        return NO
    if adapter.get("real_mode") is not True:
        return "MANUAL_REQUIRED" if adapter.get("handoff") else NO
    if adapter.get("real_preflight_approved") is not True:
        return NO
    if str(adapter.get("real_status") or "") == "VERIFIED_REAL_REQUEST":
        return YES
    return UNKNOWN


def explain(result: dict, query) -> dict:
    """Explain why one model service is usable or not.  ``query`` is a
    service_id (exact, case-insensitive) or a unique model_id."""
    text = str(query or "").strip().lower()
    bindings = result.get("bindings") or []
    hits = [b for b in bindings if b["model_service"]["service_id"].lower() == text]
    if not hits:
        hits = [b for b in bindings if b["model_service"]["model_id"].lower() == text]
    if not hits:
        return {"found": False, "query": query, "state": UNKNOWN,
                "reasons": ["MODEL_UNKNOWN"],
                "message": "目录中没有该服务或模型；保持 UNKNOWN，不猜测"}
    if len(hits) > 1:
        return {"found": False, "query": query, "state": UNKNOWN,
                "reasons": ["MODEL_AMBIGUOUS"],
                "candidates": sorted(b["binding_key"] for b in hits),
                "message": "匹配到多个服务；请用 service_id 指定"}
    binding = hits[0]
    lines = []
    for name in LEVELS:
        level = binding["levels"][name]
        detail = "; ".join("%s(%s)" % (code, REASONS.get(code, ("", ""))[1])
                           for code in level["reasons"]) or "-"
        suffix = " [受上一级限制]" if level["blocked_by_previous"] else ""
        lines.append("%s=%s%s: %s" % (name, level["state"], suffix, detail))
    return {"found": True, "query": query, "binding_key": binding["binding_key"],
            "state": binding["levels"]["execution_verified"]["state"],
            "levels": {name: binding["levels"][name]["state"] for name in LEVELS},
            "reasons": binding["reasons"], "lines": lines}
