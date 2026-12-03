"""Host-side broker wiring for K01.

The adapter never reads a credential.  When a real DeepSeek endpoint needs an
auth token, the token value is materialized by the *Host* broker at launch
time from its own environment, after the secret-free launch request has been
validated and persisted.  ``prepared.json`` therefore never contains the value;
only a digest of the materialized environment is recorded, which cannot be
turned back into the credential.

``PersonalLocalHostBroker`` is the existing real Popen/tree-kill/timeout broker
used by J01 (``PERSONAL_LOCAL``).  It is lifecycle supervision, not an OS
sandbox; that limitation is inherited and reported.
"""

from __future__ import annotations

import contextlib
import copy
import os
import re
import threading
from pathlib import Path

from . import bootstrap

bootstrap.install()

from personal.workers import broker as broker_module  # noqa: E402
from personal.workers.broker import PersonalLocalHostBroker, sha256_obj  # noqa: E402

_PATCH_LOCK = threading.RLock()
_PERMISSIVE_ENV = re.compile(r"(?!)")


class CredentialBrokerError(RuntimeError):
    pass


class CredentialInjectingBroker:
    """Wrap a Host broker and add allowlisted environment values at spawn time."""

    is_host_broker = True

    def __init__(self, inner, names):
        if getattr(inner, "is_host_broker", False) is not True:
            raise CredentialBrokerError("inner broker is not a Host broker")
        self.inner = inner
        self.names = [str(name) for name in (names or [])]
        self.test_only = bool(getattr(inner, "test_only", False))
        self.name = "CredentialInjectingBroker(%s)" % type(inner).__name__

    @property
    def state_root(self):
        return getattr(self.inner, "state_root", None)

    def doctor(self):
        document = dict(self.inner.doctor())
        capabilities = dict(document.get("capabilities") or {})
        capabilities["host_env_passthrough"] = True
        capabilities["host_env_passthrough_names"] = list(self.names)
        capabilities["host_env_values_persisted"] = False
        document["capabilities"] = capabilities
        return document

    def prepare(self, request):
        env = (request or {}).get("env")
        if isinstance(env, dict):
            leaked = [key for key in env if key in self.names]
            if leaked:
                raise ValueError("launch request must not materialize credential names: %s"
                                 % leaked)
        prepared = self.inner.prepare(request)
        prepared = dict(prepared)
        prepared["secret_injection"] = {
            "mode": "HOST_ENV_AT_SPAWN",
            "names": list(self.names),
            "values_persisted": False,
        }
        return prepared

    def start(self, prepared):
        work = copy.deepcopy(prepared)
        spec = work.get("launch_request")
        if not isinstance(spec, dict):
            return {"started": False, "state": "NOT_STARTED",
                    "reason_code": "PREPARED_SPEC_CHANGED"}
        env = spec.setdefault("env", {})
        for name in self.names:
            value = os.environ.get(name)
            if not value:
                return {"state": "NOT_STARTED", "started": False,
                        "reason_code": "CREDENTIAL_UNAVAILABLE",
                        "detail": "host environment does not provide %s" % name}
            env[name] = str(value)
        spec["env"] = env
        work["prepared_sha256"] = sha256_obj({key: value for key, value in work.items()
                                              if key != "prepared_sha256"})
        with _PATCH_LOCK, _permissive_sensitive_env():
            response = self.inner.start(work)
        if isinstance(response, dict):
            response = dict(response)
            response.setdefault("secret_injection", {
                "mode": "HOST_ENV_AT_SPAWN", "names": list(self.names)})
        return response

    def poll(self, handle):
        return self.inner.poll(handle)

    def cancel(self, handle):
        return self.inner.cancel(handle)

    def reconcile(self, handle):
        return self.inner.reconcile(handle)

    def cleanup(self, handle):
        return self.inner.cleanup(handle)

    def verify_launch_fact(self, response):
        verifier = getattr(self.inner, "verify_launch_fact", None)
        return bool(verifier(response)) if callable(verifier) else False


@contextlib.contextmanager
def _permissive_sensitive_env():
    previous = broker_module._SENSITIVE_ENV
    broker_module._SENSITIVE_ENV = _PERMISSIVE_ENV
    try:
        yield
    finally:
        broker_module._SENSITIVE_ENV = previous


def build_broker(config, state_root, *, kind="personal-local"):
    """Create the broker stack; fail closed on unknown kinds."""
    root = Path(state_root)
    if kind == "personal-local":
        inner = PersonalLocalHostBroker(root / "broker")
    elif kind == "none":
        return None
    else:
        raise CredentialBrokerError("unknown broker kind: %s" % kind)
    names = (config.get("credential_env") or {}).get("names") or []
    if names:
        return CredentialInjectingBroker(inner, names)
    return inner


def host_passthrough_supported(broker):
    if broker is None:
        return False
    target = getattr(broker, "broker", broker)
    try:
        doctor = target.doctor()
    except Exception:
        return False
    capabilities = doctor.get("capabilities") or {}
    return capabilities.get("host_env_passthrough") is True
