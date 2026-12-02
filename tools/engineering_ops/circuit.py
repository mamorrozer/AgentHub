"""B03 — failure classification, cooldown and safe fallback.

AgentHub's real failure modes are not interchangeable: a 429 is not an auth
failure, and an auth failure is not a model that does not exist.  Treating them
alike is how a broken session gets retried until the quota is gone.

The policy encoded here:

* classify every failure into one of six classes;
* two same-class failures inside a short window open a cooldown for that
  (client, class) pair — not for the whole subsystem;
* a credible reset time from the provider extends the cooldown to that instant;
* recovery is half-open: exactly one probe attempt is allowed, and success
  closes the breaker;
* a new attempt is created only after the previous attempt is reconciled;
* an ambiguous result (we do not know whether the client wrote files) is
  ``UNKNOWN``: no automatic retry, no automatic replay;
* fallback goes to Codex / Local / other available clients, never straight back
  to Gemini.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

SCHEMA = "agenthub.effops.circuit/1"
PROBE_SCHEMA = "agenthub.effops.circuit.gate/1"

RATE_LIMIT = "RATE_LIMIT"
AUTH = "AUTH"
MODEL_NOT_FOUND = "MODEL_NOT_FOUND"
DETERMINISTIC = "DETERMINISTIC"
TIMEOUT = "TIMEOUT"
UNKNOWN = "UNKNOWN"

FAILURE_CLASSES = (RATE_LIMIT, AUTH, MODEL_NOT_FOUND, DETERMINISTIC, TIMEOUT, UNKNOWN)
RETRYABLE = {RATE_LIMIT, TIMEOUT}
NEVER_RETRY = {AUTH, MODEL_NOT_FOUND, DETERMINISTIC, UNKNOWN}

CLOSED, OPEN, HALF_OPEN = "CLOSED", "OPEN", "HALF_OPEN"

CLASS_PATTERNS = (
    (RATE_LIMIT, re.compile(r"429|too many requests|rate.?limit|quota", re.I)),
    (AUTH, re.compile(r"401|403|unauthor|forbidden|not logged in|login required|invalid token", re.I)),
    (MODEL_NOT_FOUND, re.compile(r"model.?not.?found|unknown model|404 model|does not exist", re.I)),
    (TIMEOUT, re.compile(r"timeout|timed out|deadline exceeded", re.I)),
)


def classify(error: str | None, *, status_code: int | None = None,
             same_error_before: bool = False, files_uncertain: bool = False) -> str:
    if files_uncertain:
        return UNKNOWN
    if status_code == 429:
        return RATE_LIMIT
    if status_code in (401, 403):
        return AUTH
    text = error or ""
    for name, pattern in CLASS_PATTERNS:
        if pattern.search(text):
            return name
    if same_error_before:
        return DETERMINISTIC
    return UNKNOWN


@dataclass
class Breaker:
    client_id: str
    threshold: int = 2
    window_seconds: float = 60.0
    cooldown_seconds: float = 120.0
    state: str = CLOSED
    failures: list = field(default_factory=list)
    opened_at: float | None = None
    reset_at: float | None = None
    last_class: str | None = None
    probe_in_flight: bool = False

    def record_failure(self, failure_class: str, now: float, *, reset_at: float | None = None) -> dict:
        self.failures = [(t, c) for t, c in self.failures if now - t <= self.window_seconds]
        self.failures.append((now, failure_class))
        self.last_class = failure_class
        if reset_at:
            self.reset_at = reset_at
        same_class = [f for f in self.failures if f[1] == failure_class]
        if failure_class in NEVER_RETRY:
            self._open(now, cooldown=self.cooldown_seconds * 4)
        elif len(same_class) >= self.threshold:
            self._open(now)
        return self.snapshot(now)

    def _open(self, now: float, *, cooldown: float | None = None) -> None:
        self.state = OPEN
        self.opened_at = now
        duration = cooldown if cooldown is not None else self.cooldown_seconds
        self.reset_at = max(self.reset_at or 0.0, now + duration)

    def allow(self, now: float) -> dict:
        if self.state == CLOSED:
            return {"allowed": True, "state": CLOSED, "reason": "closed"}
        if self.state == HALF_OPEN:
            if self.probe_in_flight:
                return {"allowed": False, "state": HALF_OPEN, "reason": "probe_in_flight"}
            self.probe_in_flight = True
            return {"allowed": True, "state": HALF_OPEN, "reason": "single_probe"}
        if self.reset_at is not None and now < self.reset_at:
            return {"allowed": False, "state": OPEN, "reason": "cooldown",
                    "retry_after": round(self.reset_at - now, 3)}
        self.state = HALF_OPEN
        self.probe_in_flight = True
        return {"allowed": True, "state": HALF_OPEN, "reason": "cooldown_elapsed_single_probe"}

    def record_success(self) -> dict:
        self.state = CLOSED
        self.failures.clear()
        self.opened_at = None
        self.reset_at = None
        self.probe_in_flight = False
        self.last_class = None
        return self.snapshot(0.0)

    def record_probe_failure(self, now: float, failure_class: str = TIMEOUT) -> dict:
        self.probe_in_flight = False
        self._open(now, cooldown=self.cooldown_seconds * 2)
        self.last_class = failure_class
        return self.snapshot(now)

    def snapshot(self, now: float) -> dict:
        return {"schema": SCHEMA, "client_id": self.client_id, "state": self.state,
                "last_class": self.last_class, "failures_in_window": len(self.failures),
                "retry_after": round(self.reset_at - now, 3) if self.reset_at and now < self.reset_at else 0.0,
                "reset_at": self.reset_at}


def retry_decision(failure_class: str, *, reconciled: bool, attempt_started: bool,
                   breaker_allowed: bool) -> dict:
    if not reconciled and attempt_started:
        return {"allow_new_attempt": False, "code": "PENDING_RECONCILIATION",
                "reason": "previous attempt not reconciled; do not replay"}
    if failure_class in NEVER_RETRY:
        return {"allow_new_attempt": False, "code": "NO_AUTO_RETRY",
                "reason": "%s must not be retried automatically" % failure_class}
    if not breaker_allowed:
        return {"allow_new_attempt": False, "code": "COOLDOWN", "reason": "breaker open"}
    return {"allow_new_attempt": True, "code": "SAFE_RETRY", "reason": "classified retryable"}


FALLBACK_ORDER = ("codex", "local", "workbuddy", "doubao")


def fallback_order(available: list[str], *, exclude: tuple = ("gemini", "antigravity")) -> list[str]:
    """Prefer local/Codex/other clients; never bounce straight back to Gemini."""
    return [name for name in FALLBACK_ORDER if name in available and name not in exclude]


def subscription_gate(subscription: str) -> dict:
    return {"usable": subscription == "ACTIVE", "code": "SUBSCRIPTION_CLOSED" if subscription != "ACTIVE"
            else "OK", "subscription": subscription}
