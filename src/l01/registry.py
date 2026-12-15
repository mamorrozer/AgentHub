"""One production registry for the five external worker clients.

This module does not replace `agenthub_workers.adapters`; it adds a stable
front door and proves that merging K01/K02's `__init__.py` increments does not
overwrite any existing adapter.  A duplicate key is a conflict, never a silent
last-writer-wins.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import bootstrap, capabilities


class RegistryConflict(RuntimeError):
    pass


class ClientUnavailable(RuntimeError):
    def __init__(self, code: str, detail: str):
        super().__init__("%s: %s" % (code, detail))
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class ClientSpec:
    key: str
    adapter_id: str
    client_id: str
    family: str
    transport: str
    adapter_module: str
    adapter_class: str
    capabilities: dict = field(default_factory=dict)
    production_eligible: bool = False
    notes: tuple[str, ...] = ()


SPECS = {
    "deepseek": ClientSpec(
        key="deepseek", adapter_id="deepseek-worker-adapter", client_id="deepseek",
        family="deepseek", transport="stdio-jsonl",
        adapter_module="k01.adapter", adapter_class="DeepSeekWorkerAdapter",
    ),
    "codex": ClientSpec(
        key="codex", adapter_id="codex-deep-adapter", client_id="codex-deep",
        family="codex", transport="stdio-jsonl+appserver-jsonrpc",
        adapter_module="agenthub_codex.adapter", adapter_class="CodexDeepAdapter",
    ),
    # R17-B08: point at the adapter that actually ships in this tree.
    # The previous entry routed to l01.adapters/K03WorkerAdapter whose
    # MODULES["doubao"] imports the lab-only "k03a_doubao" package that is not
    # in the distribution, so create_adapter() succeeded but build_argv()
    # raised ModuleNotFoundError. client_id stays "doubao": the bridge, quota,
    # worker profiles and resource binding all match on that key, and changing
    # it would break the authority chain. Verified/eligible stay False.
    "doubao": ClientSpec(
        key="doubao", adapter_id="doubao-cli-adapter", client_id="doubao",
        family="doubao", transport="stdio-json",
        adapter_module="agenthub_workers.adapters.doubao",
        adapter_class="DoubaoWorkerAdapter",
    ),
    "workbuddy": ClientSpec(
        key="workbuddy", adapter_id="k03b-workbuddy-adapter", client_id="workbuddy",
        family="workbuddy", transport="manual-required",
        adapter_module="l01.adapters", adapter_class="K03WorkerAdapter",
    ),
    "workbuddy-intl": ClientSpec(
        key="workbuddy-intl", adapter_id="workbuddy-intl-headless-adapter",
        client_id="workbuddy-intl", family="workbuddy",
        transport="cli-stream-json+acp-v1",
        adapter_module="agenthub_workers.adapters.workbuddy_headless",
        adapter_class="WorkBuddyHeadlessAdapter",
        capabilities={"region": "INTL", "credit_reporting": True,
                      "product_identity_guard": True},
        production_eligible=False,
        notes=("second instance of the WorkBuddy headless adapter, pinned to the "
               "international product identity (workbuddy.ai) and its own quota bucket"),
    ),
    # R17-E02: the domestic Headless route is a first-class Agent Runtime.  It
    # remains disabled/NOT_PROVEN in the bundled profile; this entry only makes
    # the existing adapter reachable through the same L01 broker/authority chain.
    "workbuddy-cn": ClientSpec(
        key="workbuddy-cn", adapter_id="workbuddy-cn-headless-adapter",
        client_id="workbuddy-cn", family="workbuddy",
        transport="cli-stream-json",
        adapter_module="agenthub_workers.adapters.workbuddy_headless",
        adapter_class="WorkBuddyHeadlessAdapter",
        capabilities={"region": "CN", "execution_form": "agent_runtime",
                      "supports_agent_file_edit": True},
        production_eligible=False,
        notes=("domestic WorkBuddy CN headless route; cost boundary stays UNKNOWN "
               "until a signed route-scoped approval exists"),
    ),
    "opencode": ClientSpec(
        key="opencode", adapter_id="k03c-opencode-adapter", client_id="opencode",
        family="opencode", transport="cooldown",
        adapter_module="l01.adapters", adapter_class="K03WorkerAdapter",
    ),
    "antigravity": ClientSpec(
        key="antigravity", adapter_id="antigravity-cli-adapter", client_id="antigravity-cli",
        family="antigravity", transport="stdio-stream-json",
        adapter_module="antigravity_worker.adapter", adapter_class="AntigravityCliWorkerAdapter",
    ),
}

ALIASES = {
    "deepseek": "deepseek",
    "deepseek-cli": "deepseek",
    "codex": "codex",
    "codex-deep": "codex",
    "doubao": "doubao",
    "doubao-k03": "doubao",
    "workbuddy": "workbuddy",
    "workbuddy-k03": "workbuddy",
    "workbuddy-intl": "workbuddy-intl",
    "workbuddy-ai": "workbuddy-intl",
    "workbuddy-intl-headless": "workbuddy-intl",
    "workbuddy-cn": "workbuddy-cn",
    "workbuddy-cn-headless": "workbuddy-cn",
    "opencode": "opencode",
    "opencode-k03": "opencode",
    "antigravity": "antigravity",
    "antigravity-cli": "antigravity",
    "gemini": "antigravity",
    "gemini-cli": "antigravity",
}


def canonical(client_id: str) -> str:
    text = str(client_id or "").strip().lower()
    # The international WorkBuddy must not collapse into the China bucket: it is
    # a different region, credential and credit pool, so match it exactly first.
    if text in {"workbuddy-intl", "workbuddy-ai", "workbuddy-intl-headless"}:
        return "workbuddy-intl"
    # The CN headless route is also its own client: canonical() must not fold it
    # into the legacy manual K03 "workbuddy" bucket.
    if text in {"workbuddy-cn", "workbuddy-cn-headless"}:
        return "workbuddy-cn"
    if text.startswith("deepseek"):
        return "deepseek"
    if text.startswith("codex"):
        return "codex"
    if text.startswith("doubao"):
        return "doubao"
    if text.startswith("workbuddy"):
        return "workbuddy"
    if text.startswith("opencode"):
        return "opencode"
    if text.startswith("antigravity") or text.startswith("gemini"):
        return "antigravity"
    raise ClientUnavailable("UNKNOWN_CLIENT", "%r is not an L01 worker" % client_id)


def spec(client_id: str) -> ClientSpec:
    return SPECS[canonical(client_id)]


def evidence() -> dict:
    return capabilities.load()


def production_view() -> dict:
    doc = evidence()
    out = {}
    for key, item in SPECS.items():
        cap = (doc.get("clients") or {}).get(key) or {}
        out[key] = {
            "adapter_id": item.adapter_id,
            "client_id": item.client_id,
            "family": item.family,
            "transport": item.transport,
            "contract": cap.get("contract", "agenthub.worker-result/1"),
            "execution_verified": bool(cap.get("execution_verified")),
            "runtime_verified": bool(cap.get("runtime_verified")),
            "production_eligible": bool(cap.get("production_eligible")),
            "blockers": list(cap.get("blockers") or []),
            "auto_transport_candidate": bool(
                (cap.get("k03") or {}).get("auto_transport_candidate")),
        }
    return {
        "schema": "agenthub.l01.worker-registry/1",
        "clients": out,
        "aliases": dict(ALIASES),
        "gemini_budget": 0,
    }


def merge_adapter_map(base: dict, *fragments: dict) -> dict:
    """Merge adapter dictionaries without overwriting an existing class."""
    merged = dict(base)
    for fragment in fragments:
        for key, value in dict(fragment).items():
            if key in merged and merged[key] is not value and merged[key] != value:
                raise RegistryConflict("adapter key %r would be overwritten" % key)
            merged.setdefault(key, value)
    return merged


def merge_priority(base: tuple, additions: tuple) -> tuple:
    out = list(base)
    for item in additions:
        if item not in out:
            out.append(item)
    return tuple(out)


def create_adapter(client_id: str, config: dict, broker, state_root):
    spec_value = spec(client_id)
    if spec_value.adapter_module == "l01.adapters":
        from .adapters import K03WorkerAdapter
        return K03WorkerAdapter(config, broker, state_root, client_id=spec_value.client_id)
    try:
        module = __import__(spec_value.adapter_module, fromlist=[spec_value.adapter_class])
        cls = getattr(module, spec_value.adapter_class)
    except Exception as exc:  # noqa: BLE001 - unavailable is a typed refusal
        raise ClientUnavailable(
            "ADAPTER_IMPORT_FAILED",
            "%s: %s" % (spec_value.adapter_module, exc)) from exc
    if spec_value.client_id == "deepseek":
        return cls(config, broker, state_root, client_id=spec_value.client_id)
    if spec_value.client_id == "workbuddy-intl":
        return cls(config, broker, state_root, client_id=spec_value.client_id,
                   adapter_id=spec_value.adapter_id)
    if spec_value.client_id == "workbuddy-cn":
        return cls(config, broker, state_root, client_id=spec_value.client_id,
                   adapter_id=spec_value.adapter_id)
    if spec_value.client_id == "antigravity-cli":
        return cls(config, broker, state_root, client_id=spec_value.client_id)
    return cls(config, broker, state_root)


def available(client_id: str) -> bool:
    spec_value = spec(client_id)
    if spec_value.adapter_module == "l01.adapters":
        return True
    return bootstrap.module_available(spec_value.adapter_module)
