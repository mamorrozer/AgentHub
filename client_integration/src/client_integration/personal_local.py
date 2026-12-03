# -*- coding: utf-8 -*-
"""PERSONAL_LOCAL adapter interface and policy.

PERSONAL_LOCAL means: the operator's own logged-in client on this machine,
one launch per attempt through the verified Host broker, no credential read,
no privilege change, no cross-account access and no competition platform.
Clients without a verified non-interactive interface stay on manual handoff.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from client_integration import bootstrap  # noqa: F401

from agenthub_workers.adapters import OpenCodeWorkerAdapter, create_adapter

DEFAULT_CONFIG = Path(bootstrap.ROOT) / "configs" / "clients.json"
DEFAULT_POLICY = Path(bootstrap.ROOT) / "configs" / "personal_local.json"


def _antigravity_broker_integration():
    """Import the TASK33 factory lazily to avoid a circular import.

    ``antigravity_worker.broker_integration`` imports ``PersonalLocalPolicy``
    from this module, so importing it at module scope would create a cycle.
    The Antigravity package lives beside ``client_integration`` in the main
    line; no absolute path is assumed.
    """
    src = Path(__file__).resolve().parents[3] / "antigravity" / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from antigravity_worker import broker_integration  # noqa: WPS433
    return broker_integration


class PersonalLocalPolicy:
    def __init__(self, document: dict | None = None):
        if document is None:
            document = json.loads(DEFAULT_POLICY.read_text(encoding="utf-8"))
        self.document = document
        if document.get("mode") != "PERSONAL_LOCAL":
            raise ValueError("policy mode must be PERSONAL_LOCAL")
        self.allowed = set(document.get("allowed_adapters") or [])
        self.forbidden = set(document.get("forbidden") or [])
        self.manual = set(document.get("manual_handoff_adapters") or [])
        dispatch = document.get("dispatch") or {}
        if dispatch.get("requires_host_launch_broker") is not True:
            raise ValueError("PERSONAL_LOCAL requires the Host launch broker")
        if dispatch.get("requires_verified_host_launch_fact") is not True:
            raise ValueError("PERSONAL_LOCAL requires a verified launch fact")
        if dispatch.get("max_launches_per_attempt") != 1:
            raise ValueError("PERSONAL_LOCAL allows exactly one launch per attempt")

    def assert_allowed(self, client_id: str) -> None:
        if client_id in self.forbidden:
            raise PermissionError("client is forbidden in PERSONAL_LOCAL: %s" % client_id)
        if client_id not in self.allowed:
            raise PermissionError("client is not approved in PERSONAL_LOCAL: %s" % client_id)

    def is_manual(self, client_id: str) -> bool:
        return client_id in self.manual

    def describe(self) -> dict:
        result = dict(self.document)
        result["asserted_allowed"] = sorted(self.allowed)
        result["asserted_forbidden"] = sorted(self.forbidden)
        return result


def _parse_clients_json(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except ValueError:
        # configs/clients.json historically shipped with trailing commas; read it
        # leniently instead of failing every client, and mark the repair.
        repaired = re.sub(r",\s*([}\]])", r"\1", text)
        document = json.loads(repaired)
        document.setdefault("notes", []).append("CLIENTS_JSON_TRAILING_COMMAS_TOLERATED")
        return document


def load_clients(path: Path | str | None = None) -> dict:
    base = Path(path or DEFAULT_CONFIG)
    document = _parse_clients_json(base)
    # Sidecar services (e.g. workbuddy-intl) are additive: an existing key is
    # never overwritten, so a user's own registration always wins.
    for sidecar in sorted(base.parent.glob("*.service.json")):
        extra = json.loads(sidecar.read_text(encoding="utf-8"))
        for key, value in (extra.get("clients") or {}).items():
            document.setdefault("clients", {}).setdefault(key, value)
    return document


def build_client_config(clients: dict, client_id: str) -> dict:
    """Merge the shared executable profile into one client adapter profile."""
    entry = dict(clients["clients"][client_id])
    kind = entry.get("adapter_kind")
    if kind in {"antigravity-cli", "antigravity-local"}:
        # Delegate to the TASK33 factory; it merges the shared Antigravity
        # profile plus the per-interface base without touching doubao/opencode.
        return _antigravity_broker_integration().build_antigravity_config(clients, client_id)
    if kind in {"opencode-cli", "doubao-cli"}:
        base = dict(clients[entry["adapter_kind"].split("-")[0]])
        for key, value in base.items():
            entry.setdefault(key, value)
    entry["enabled"] = entry.get("enabled") is True
    return entry


def create_personal_local_adapter(client_id, clients, policy, broker, state_root):
    """Create one adapter after enforcing PERSONAL_LOCAL policy."""
    policy.assert_allowed(client_id)
    config = build_client_config(clients, client_id)
    if config.get("enabled") is not True:
        raise PermissionError("client is disabled: %s (%s)" % (
            client_id, config.get("reason_code")))
    if config.get("adapter_kind") in {"antigravity-cli", "antigravity-local"}:
        return _antigravity_broker_integration().create_antigravity_adapter(
            client_id, clients, policy, broker, state_root)
    if client_id == "opencode-cli-b":
        return OpenCodeWorkerAdapter(config, broker, state_root,
                                     adapter_id="opencode-cli-b-adapter",
                                     client_id="opencode-cli-b")
    return create_adapter(config["adapter_kind"], config, broker, state_root)


def unavailable_handoffs(clients: dict) -> dict:
    """Clients that cannot be integrated keep an explicit human handoff."""
    out = {}
    for client_id, entry in clients["clients"].items():
        if entry.get("enabled") is True:
            continue
        out[client_id] = {
            "reason_code": entry.get("reason_code", "CLIENT_UNAVAILABLE"),
            "handoff": entry.get("handoff", "manual_review"),
            "automatic_dispatch": False,
        }
    return out
