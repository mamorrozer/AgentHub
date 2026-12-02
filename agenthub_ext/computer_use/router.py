"""Computer-use router.

Two planes are kept strictly separate:

* ``code_execution`` -> shell/CLI agents (Codex, WorkBuddy, Doubao)
* ``desktop_control`` -> GUI automation

Routing order for ``desktop_control``:

1. **Local API** - if every requested primitive is implemented locally and the
   target window is on the allow-list, use it.  This is the default and the
   fastest path; it never needs a model subscription.
2. **Verified client** - only if the Local API cannot express the operation *and*
   the client's computer-use capability was verified by a real probe.
3. **BLOCKED** - otherwise.  No client is asked to "try" a GUI action it has
   never demonstrated.

Every GUI route requires the exclusive desktop lock; the router reports
``lock_required`` and the caller acquires :class:`DesktopSession`.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..paths import config_dir
from . import driver
from .lock import DesktopLock

POLICY_SCHEMA = "agenthub.external-workers.computer-use/1"


def load_policy(path=None):
    target = Path(path) if path else config_dir() / "computer_use.json"
    policy = json.loads(target.read_text(encoding="utf-8"))
    if policy.get("schema") != POLICY_SCHEMA:
        raise ValueError("unexpected computer-use policy schema")
    return policy


def _window_allowed(inner, title_fragment):
    allowed = (inner or {}).get("allowed_windows") or []
    return any(prefix.lower() in str(title_fragment or "").lower() for prefix in allowed)


def route(request, *, policy=None, registry=None):
    """Return a routing decision without performing any GUI action."""
    policy = policy or load_policy()
    request = dict(request or {})
    capability = request.get("capability") or "desktop_control"
    decision = {
        "schema": "agenthub.external-workers.cu-route/1",
        "capability": capability,
        "route": None,
        "client": None,
        "reasons": [],
        "lock_required": False,
        "allowed_window": None,
        "fallback": None,
    }
    if capability != "desktop_control":
        decision.update({"route": "not_computer_use",
                         "reasons": ["capability_is_code_execution"]})
        return decision

    primitives = request.get("primitives") or []
    title = request.get("window_title") or ""
    inner = policy.get("policy") or policy
    decision["allowed_window"] = _window_allowed(inner, title)
    if title and not decision["allowed_window"]:
        decision.update({"route": "blocked",
                         "reasons": ["WINDOW_NOT_ALLOWLISTED"]})
        return decision
    if not title:
        decision["reasons"].append("WINDOW_TITLE_MISSING")
    if not primitives:
        decision["reasons"].append("PRIMITIVES_NOT_SPECIFIED")

    if request.get("exclusive_desktop", inner.get("require_exclusive_desktop", True)):
        decision["lock_required"] = True

    if primitives and inner.get("prefer_local_api", True) and driver.supports(primitives):
        decision.update({"route": "local_api", "client": "local_api",
                         "reasons": ["LOCAL_API_COVERS_PRIMITIVES"]})
        return decision

    allow = policy.get("client_order") or ["local_api", "workbuddy", "doubao", "codex"]
    verified = (registry or {}).get("clients") or {}
    if isinstance(verified, list):
        verified = {entry.get("client_id"): entry for entry in verified
                    if isinstance(entry, dict) and entry.get("client_id")}
    for client in allow:
        if client == "local_api":
            continue
        entry = (verified.get(client) or {}).get("computer_use") or {}
        if entry.get("verified") is True and entry.get("desktop_gui") is True:
            decision.update({"route": "client", "client": client,
                             "reasons": ["CLIENT_COMPUTER_USE_VERIFIED"]})
            return decision

    decision.update({"route": "blocked",
                     "reasons": decision["reasons"] + ["NO_VERIFIED_DESKTOP_PATH"],
                     "fallback": (request.get("fallback_if_unverified")
                                  or "local_api_requires_new_primitive")})
    return decision


class DesktopSession:
    """Exclusive lock + Local API primitives for one desktop."""

    def __init__(self, *, owner, lock_path=None, ttl_seconds=120, policy=None):
        self.policy = policy or load_policy()
        ttl = int((self.policy.get("policy") or {}).get("lock_ttl_seconds", ttl_seconds))
        self.lock = DesktopLock(lock_path or self.default_lock_path(), owner, ttl_seconds=ttl)
        self.owner = owner

    @staticmethod
    def default_lock_path():
        return Path.home() / ".agenthub" / "locks" / "desktop-default.lock"

    def __enter__(self):
        acquired, holder = self.lock.try_acquire()
        if not acquired:
            raise TimeoutError("DESKTOP_LOCK_HELD_BY:%s" % (holder or {}).get("owner"))
        return self

    def __exit__(self, *exc):
        self.lock.release()

    # Local API operations (each one is logged by the caller)
    def list_windows(self):
        return driver.list_windows()

    def find_window(self, title):
        return driver.find_window(title)

    def focus(self, hwnd):
        return driver.focus_window(hwnd)

    def type_into(self, hwnd, text):
        return driver.post_text(hwnd, text)

    def press(self, hwnd, key):
        return driver.post_key(hwnd, key)

    def capture(self, hwnd, path):
        return driver.screenshot(hwnd, path)
