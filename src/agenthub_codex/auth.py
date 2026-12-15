"""Authentication-mode classification for Codex workers.

Three credential arrangements are materially different and must never be
silently mixed:

``chatgpt_oauth``
    The Codex client is signed in with a ChatGPT account.  Quota belongs to the
    subscription, not to an API key.  The adapter must not inject an API key and
    must not treat a merely "installed" client as logged in.

``api_key``
    The client owns an API key in its own credential store
    (``$CODEX_HOME/auth.json``).  This package never opens that file; it only
    records whether the store exists, and never copies, prints or forwards a
    key.

``third_party_provider``
    A non-OpenAI provider (Azure, OpenRouter, a local gateway) is selected
    through the client's own configuration.  The provider must be declared
    explicitly; otherwise the decision fails closed.

Anything else is ``unknown`` and is refused: guessing an auth mode is the exact
mistake that makes a worker look healthy while every launch fails upstream.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .errors import AuthRefused

MODES = ("chatgpt_oauth", "api_key", "third_party_provider", "unknown")
CREDENTIAL_OWNERS = ("client", "none")

# Environment variable names are the only thing inspected.  Values are never
# read into a decision object, logged, or forwarded.
_API_KEY_ENV_NAMES = ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_API_KEY_FILE")
_PROVIDER_ENV_NAMES = ("OPENAI_BASE_URL", "OPENAI_API_BASE")


@dataclass
class AuthDecision:
    mode: str
    ok: bool
    reasons: list[str] = field(default_factory=list)
    detail: str | None = None
    evidence: dict = field(default_factory=dict)

    def to_dict(self):
        return {
            "schema": "agenthub.codex.auth-decision/1",
            "mode": self.mode,
            "ok": bool(self.ok),
            "reasons": list(self.reasons),
            "detail": self.detail,
            "evidence": dict(self.evidence),
        }

    def require(self):
        if not self.ok:
            raise AuthRefused(self.reasons[0] if self.reasons else "AUTH_REFUSED",
                              self.detail, evidence=self.to_dict())
        return self


def _store_facts(codex_home):
    """Facts about the client's credential store without reading it."""
    if not codex_home:
        return {"store_path_declared": False, "store_present": False, "store_bytes": None}
    path = Path(str(codex_home)) / "auth.json"
    try:
        stat = path.stat()
    except OSError:
        return {"store_path_declared": True, "store_present": False, "store_bytes": None}
    # Existence and size only.  Opening the file would mean touching a secret.
    return {"store_path_declared": True, "store_present": True, "store_bytes": stat.st_size}


def _env_name_present(env, names):
    return sorted(name for name in names if env.get(name))


def classify(config, *, env=None, codex_home=None):
    """Return an :class:`AuthDecision` for the adapter configuration.

    ``config`` fields consumed:
        auth_mode            explicit mode, required
        subscription_status  available / unavailable / unknown
        credential_owner     client (default) or none
        provider             required for third_party_provider
        provider_base_url    optional declared endpoint (not an env value)
        api_key_env          optional declared env *name*, never the value
    """
    env = dict(os.environ if env is None else env)
    config = dict(config or {})
    declared = str(config.get("auth_mode") or "unknown").strip().lower()
    owner = str(config.get("credential_owner") or "client").strip().lower()
    subscription = str(config.get("subscription_status") or "unknown").strip().lower()

    evidence = {
        "declared_mode": declared,
        "credential_owner": owner,
        "subscription_status": subscription,
        "client_store": _store_facts(codex_home or config.get("codex_home")),
        "api_key_env_present": _env_name_present(env, _API_KEY_ENV_NAMES),
        "provider_env_present": _env_name_present(env, _PROVIDER_ENV_NAMES),
    }

    reasons = []
    # "Installed" is not "signed in".  A login is evidenced either by the
    # client's own credential store or by a recorded, still-valid login probe.
    login_evidenced = bool(evidence["client_store"]["store_present"]) or (
        config.get("login_verified") is True
    )
    if declared not in MODES or declared == "unknown":
        return AuthDecision("unknown", False, ["AUTH_MODE_REQUIRED"],
                            "auth_mode must be one of chatgpt_oauth/api_key/"
                            "third_party_provider", evidence)
    if owner not in CREDENTIAL_OWNERS:
        return AuthDecision(declared, False, ["AUTH_CREDENTIAL_OWNER_INVALID"],
                            "credential_owner must be 'client' or 'none'", evidence)

    if declared == "chatgpt_oauth":
        if subscription == "unavailable":
            reasons.append("CODEX_SUBSCRIPTION_UNAVAILABLE")
        elif subscription != "available":
            reasons.append("CODEX_SUBSCRIPTION_UNKNOWN")
        # An injected API key would change which account pays for the turn.
        if evidence["api_key_env_present"]:
            reasons.append("AUTH_MODE_MISMATCH_API_KEY_IN_ENV")
        if not login_evidenced:
            reasons.append("AUTH_LOGIN_UNVERIFIED")
    elif declared == "api_key":
        if owner != "client":
            reasons.append("AUTH_CREDENTIAL_OWNER_INVALID")
        if not login_evidenced:
            reasons.append("AUTH_LOGIN_UNVERIFIED")
        declared_key_env = config.get("api_key_env")
        if declared_key_env and not env.get(str(declared_key_env)):
            reasons.append("AUTH_API_KEY_ENV_MISSING")
    elif declared == "third_party_provider":
        provider = str(config.get("provider") or "").strip()
        if not provider:
            reasons.append("AUTH_PROVIDER_REQUIRED")
        if owner != "client":
            reasons.append("AUTH_CREDENTIAL_OWNER_INVALID")
        if not login_evidenced and not evidence["provider_env_present"]:
            reasons.append("AUTH_PROVIDER_ENDPOINT_UNCONFIGURED")
    else:  # pragma: no cover - guarded by the early return
        reasons.append("AUTH_MODE_REQUIRED")

    if reasons:
        return AuthDecision(declared, False, reasons,
                            "auth mode %s is not usable: %s" % (declared, ", ".join(reasons)),
                            evidence)
    return AuthDecision(declared, True, ["OK"], None, evidence)


def auth_env_for_launch(decision, env=None):
    """Environment additions for one launch.

    Deliberately empty: credentials stay in the client's own store, and the
    worker environment builder already refuses credential-shaped variables.
    """
    decision.require()
    return {}


def redacted_summary(decision):
    """Public summary safe to put in an envelope or evidence file."""
    decision.require()
    return {
        "mode": decision.mode,
        "credential_owner": decision.evidence.get("credential_owner"),
        "subscription_status": decision.evidence.get("subscription_status"),
        "client_store_present": bool(
            (decision.evidence.get("client_store") or {}).get("store_present")
        ),
        # Never include the variable values, only whether a name was present.
        "api_key_env_present": bool(decision.evidence.get("api_key_env_present")),
    }
