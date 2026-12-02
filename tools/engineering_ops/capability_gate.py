"""B02 — capability gate: configured is not the same as usable.

TASK46 can list a client in its registry while WorkBuddy is not logged in, or
while Doubao reports DEGRADED.  Assigning work on configuration alone is how a
run fails after the queue already spent time on it.  This gate resolves
capability from four independent facts and never from "it is configured":

1. **authorization** — is this client allowed for this project at all;
2. **health** — OK / DEGRADED / EXPIRED / UNKNOWN, with the probe time;
3. **subscription** — ACTIVE / CLOSED / UNKNOWN;
4. **capability set** — text, file_write, code, gui, resume, each verified.

A capability is granted only when all four agree.  Health comes from cheap local
probes (fixture or CLI exit code), cached with a TTL so dispatching one task does
not call an online model to ask "are you alive?".

Refusals are explicit: ``BLOCKED`` when no candidate qualifies, with per-client
reasons, instead of silently picking the first configured entry.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Iterable

SCHEMA = "agenthub.effops.capability/1"

CAPABILITIES = ("text", "file_write", "code", "gui", "resume")
HEALTHY = {"OK"}
TOLERABLE = {"DEGRADED"}
DEAD = {"EXPIRED", "UNAUTHORIZED", "UNKNOWN", None}


@dataclass
class Client:
    client_id: str
    authorized: bool = True
    logged_in: bool = True
    health: str = "OK"
    subscription: str = "ACTIVE"
    capabilities: tuple = ("text",)
    readonly_text: bool = False
    gui_verified: bool = False
    shared_service: bool = False
    last_probe_at: float | None = None
    last_error: str | None = None

    def usable(self, required: Iterable[str], *, allow_degraded: bool = False) -> tuple[bool, list[str]]:
        reasons = []
        if not self.authorized:
            reasons.append("NOT_AUTHORIZED")
        if not self.logged_in:
            reasons.append("NOT_LOGGED_IN")
        if self.health in DEAD:
            reasons.append("HEALTH_%s" % (self.health or "UNKNOWN"))
        if self.health in TOLERABLE and not allow_degraded:
            reasons.append("HEALTH_DEGRADED")
        if self.subscription != "ACTIVE":
            reasons.append("SUBSCRIPTION_%s" % self.subscription)
        required = set(required)
        missing = sorted(required - set(self.capabilities))
        if missing:
            reasons.append("MISSING:%s" % ",".join(missing))
        if "file_write" in required and self.readonly_text:
            reasons.append("READONLY_TEXT")
        if "gui" in required and not self.gui_verified:
            reasons.append("GUI_UNVERIFIED")
        return (not reasons, reasons)


@dataclass
class Assignment:
    status: str                     # ASSIGNED | BLOCKED
    client_id: str | None = None
    reasons: dict = field(default_factory=dict)
    probes: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"schema": SCHEMA + ".assignment", "status": self.status,
                "client_id": self.client_id, "reasons": self.reasons, "probes": self.probes}


class ProbeCache:
    """TTL cache for local, non-model probes."""

    def __init__(self, ttl_seconds: float = 30.0, clock: Callable[[], float] = time.monotonic):
        self.ttl = ttl_seconds
        self.clock = clock
        self._entries: dict[str, tuple[float, dict]] = {}
        self.probe_calls = 0

    def get(self, client_id: str) -> dict | None:
        entry = self._entries.get(client_id)
        if not entry:
            return None
        stamp, value = entry
        if self.clock() - stamp > self.ttl:
            return None
        return value

    def probe(self, client: Client, runner: Callable[[Client], dict] | None = None) -> dict:
        cached = self.get(client.client_id)
        if cached is not None:
            return cached
        self.probe_calls += 1
        observed = runner(client) if runner else {"health": client.health,
                                                  "subscription": client.subscription,
                                                  "logged_in": client.logged_in}
        self._entries[client.client_id] = (self.clock(), observed)
        return observed


def apply_probe(client: Client, observed: dict) -> Client:
    """A probe result updates health/login/subscription, never capabilities."""
    client.health = observed.get("health", client.health)
    client.logged_in = observed.get("logged_in", client.logged_in)
    client.subscription = observed.get("subscription", client.subscription)
    client.last_probe_at = observed.get("probed_at", client.last_probe_at)
    client.last_error = observed.get("error")
    return client


def assign(required: Iterable[str], clients: list[Client], *, prefer: Iterable[str] = (),
           cache: ProbeCache | None = None, probe_runner=None,
           allow_degraded: bool = False) -> Assignment:
    """Return the first usable client in preference order, or BLOCKED with reasons."""
    required = list(required)
    order = [c for name in prefer for c in clients if c.client_id == name]
    order += [c for c in clients if c not in order]
    reasons = {}
    probes = {}
    for client in order:
        if cache is not None:
            observed = cache.probe(client, probe_runner)
            apply_probe(client, observed)
            probes[client.client_id] = observed
        ok, why = client.usable(required, allow_degraded=allow_degraded)
        reasons[client.client_id] = why or ["OK"]
        if ok:
            return Assignment("ASSIGNED", client.client_id, reasons, probes)
    return Assignment("BLOCKED", None, reasons, probes)


def match_config_contradictions(clients: list[Client], configured: dict) -> list[dict]:
    """Report clients that are configured but not actually usable."""
    findings = []
    for client in clients:
        entry = configured.get(client.client_id)
        if entry is None:
            continue
        if entry.get("enabled", True) and not client.logged_in:
            findings.append({"client_id": client.client_id, "code": "CONFIGURED_NOT_LOGGED_IN",
                             "detail": "enabled in config but the session is not logged in"})
        if entry.get("health", "OK") != client.health:
            findings.append({"client_id": client.client_id, "code": "HEALTH_MISMATCH",
                             "config_health": entry.get("health"),
                             "observed_health": client.health})
    return findings


def shared_service_timeout(client: Client, *, timeout_seconds: float, elapsed_seconds: float) -> dict:
    """A shared service that exceeds its budget is a capability loss, not silence."""
    if elapsed_seconds <= timeout_seconds:
        return {"degraded": False, "health": client.health}
    client.health = "DEGRADED"
    client.last_error = "SHARED_SERVICE_TIMEOUT"
    return {"degraded": True, "health": "DEGRADED", "reason": "SHARED_SERVICE_TIMEOUT"}
