"""Trusted Authority: the only place that may build a production verifier.

A6.1-R1 let the task caller pass ``attestation_verifier`` into the acceptance
gate and only checked that its ``config`` attribute was the same object.  A
caller could therefore supply its own clock, its own challenge store and a
verification context it controls.

A6.1-R2 makes the production verifier an internal construction:

* the Authority builds ``AttestationVerifier`` with ``TrustedClock`` and a
  challenge store installed through a sealed interface;
* ``build_verifier`` constructs a durable, SQLite-backed challenge store
  internally from the sealed config (no caller injection); an explicitly
  disabled store still fails closed with ``CHALLENGE_STORE_UNVERIFIABLE``;
* the gate rejects any caller-supplied verifier, including a genuine one;
* production acceptance stays hard-closed: qualification is not open, so
  a durable challenge store is necessary but not sufficient for acceptance.

The honest limitation: an in-process Python caller can still monkeypatch this
module.  This is a code-level separation for reviewability, not an OS boundary;
A6.2 moves the Authority into a separate account/service.
"""
from __future__ import annotations

import os
import sys

from .errors import A6Error
from .verifier import AttestationVerifier, ChallengeRecord, ChallengeStore, TrustedClock

_TRUSTED_INSTALLERS = frozenset({"trusted_acceptance", "trust_boundary",
                                 "os_identity.authority"})
_SEAL = object()
AUTHORITY_CONSUMER = "agenthub-trusted-authority"

_STORE: ChallengeStore | None = None
_STORE_ID = "NONE"
_STORE_EXPLICIT_NONE = False  # test hook deliberately disabled the store


class DurableAuthorityChallengeStore(ChallengeStore):
    """Verifier-shaped wrapper over the durable, SQLite-backed challenge store.

    The consumer ID is fixed by the Authority, never by a task caller.  Every
    issue binds purpose + submission binding + authoritative consumer at once;
    there is no raw-store path with an optional consumer in this construction.
    Consumption is atomic and survives a restart because the state lives in
    SQLite.  A challenge consumed before a later transaction fails stays
    CONSUMED: legitimate recovery re-runs the whole verification with a NEW
    challenge, never reuses the burned one.
    """

    def __init__(self, store, *, consumer_id: str = AUTHORITY_CONSUMER):
        self.store = store
        self.consumer_id = consumer_id

    @staticmethod
    def _raise(exc) -> None:
        code = getattr(exc, "code", "CHALLENGE_STORE_UNAVAILABLE")
        raise A6Error(code, str(exc), "durable_challenge_store")

    def issue(self, *, purpose: str, binding: str) -> ChallengeRecord:
        from durable.errors import DurableCoreError
        if not isinstance(purpose, str) or not purpose.strip() \
                or not isinstance(binding, str) or not binding.strip():
            raise A6Error("CHALLENGE_BINDING_INVALID",
                          "purpose and submission binding are mandatory", "issue")
        try:
            record = self.store.issue(
                purpose=purpose, submission_binding=binding,
                consumer_id=self.consumer_id)
        except DurableCoreError as exc:
            self._raise(exc)
        return ChallengeRecord(record.challenge, record.purpose,
                               record.submission_binding, record.state,
                               record.consumer_id)

    def lookup(self, challenge: str) -> ChallengeRecord | None:
        from durable.errors import DurableCoreError
        try:
            record = self.store.lookup(challenge)
        except DurableCoreError as exc:
            self._raise(exc)
        if record is None:
            return None
        return ChallengeRecord(record.challenge, record.purpose,
                               record.submission_binding, record.state,
                               record.consumer_id)

    def consume(self, challenge: str) -> ChallengeRecord:
        from durable.errors import DurableCoreError
        prior = self.lookup(challenge)
        if prior is None:
            raise A6Error("ATTESTATION_CHALLENGE_UNKNOWN",
                          "challenge was not issued", "consume")
        try:
            record = self.store.consume(
                challenge, purpose=prior.purpose,
                submission_binding=prior.submission_binding,
                consumer_id=self.consumer_id)
        except DurableCoreError as exc:
            self._raise(exc)
        return ChallengeRecord(record.challenge, record.purpose,
                               record.submission_binding, record.state,
                               record.consumer_id)

    def is_consumed(self, challenge: str) -> bool:
        from durable.errors import DurableCoreError
        try:
            return self.store.is_consumed(challenge)
        except DurableCoreError as exc:
            self._raise(exc)


def _authority_challenge_db_path(config) -> str:
    """Derive the challenge DB from sealed config, never from a task caller."""
    try:
        reviewer_db = config.path_for("reviewer_db")
    except A6Error:
        reviewer_db = config.path_for("plan_db")
    parent = os.path.dirname(os.path.abspath(reviewer_db))
    return os.path.join(parent, "authority_challenges.sqlite3")


def install_durable_challenge_store(config) -> str:
    """Internal construction of the persistent Authority challenge store."""
    from durable.challenge_store import PersistentChallengeStore
    from durable.database import Database
    try:
        path = _authority_challenge_db_path(config)
        store = DurableAuthorityChallengeStore(
            PersistentChallengeStore(Database(path)),
            consumer_id=AUTHORITY_CONSUMER)
        store_id = "DURABLE_AUTHORITY_STORE"
        TrustedAuthority.install_challenge_store(
            store, seal=authority_seal(), store_id=store_id)
        return store_id
    except A6Error:
        raise
    except Exception as exc:
        raise A6Error("CHALLENGE_STORE_UNVERIFIABLE",
                      f"persistent Authority challenge store unavailable: {exc}",
                      "durable_install") from exc


def authority_seal() -> object:
    caller = sys._getframe(1).f_globals.get("__name__")
    if caller not in _TRUSTED_INSTALLERS:
        raise A6Error("TRUSTED_STORE_REQUIRED",
                      f"module {caller!r} may not install a challenge store",
                      "authority_seal")
    return _SEAL


class TrustedAuthority:
    """Constructs the production verifier; callers never do."""

    @staticmethod
    def install_challenge_store(store: ChallengeStore, *, seal: object,
                                store_id: str = "AUTHORITY_STORE") -> None:
        if seal is not _SEAL:
            raise A6Error("TRUSTED_STORE_REQUIRED",
                          "challenge stores need the authority seal", "bad_seal")
        if not isinstance(store, ChallengeStore):
            raise A6Error("TRUSTED_STORE_REQUIRED",
                          "store must implement ChallengeStore", "not_a_store")
        global _STORE, _STORE_ID, _STORE_EXPLICIT_NONE
        _STORE = store
        _STORE_ID = store_id
        _STORE_EXPLICIT_NONE = False

    @staticmethod
    def store_id() -> str:
        return _STORE_ID

    @staticmethod
    def build_verifier(config) -> AttestationVerifier:
        if config is None:
            raise A6Error("SEALED_CONFIG_REQUIRED",
                          "production verifier needs a SealedConfig")
        from gate_config import SealedConfig
        if not isinstance(config, SealedConfig):
            raise A6Error("SEALED_CONFIG_REQUIRED",
                          "production verifier requires a SealedConfig object")
        if _STORE is None:
            if _STORE_EXPLICIT_NONE:
                raise A6Error("CHALLENGE_STORE_UNVERIFIABLE",
                              "no tamper-evident challenge store is installed; "
                              "an in-memory store is not production evidence",
                              "no_store")
            # Internal construction only.  The challenge DB path is derived
            # from the sealed config; task callers cannot inject a store.
            install_durable_challenge_store(config)
        verifier = AttestationVerifier(config, TrustedClock(), _STORE,
                                       test_only=False)
        verifier.authority_built = True
        verifier.authority_store_id = _STORE_ID
        return verifier

    @staticmethod
    def reject_caller_verifier(**supplied) -> None:
        """Any caller-supplied verification input is an injection attempt."""
        for name, value in supplied.items():
            if value is not None:
                code = ("CONTEXT_INJECTION_REJECTED" if name == "verification_context"
                        else "CLOCK_INJECTION_REJECTED" if name == "clock"
                        else "VERIFIER_INJECTION_REJECTED")
                raise A6Error(code,
                              f"production cannot accept a caller-supplied {name}",
                              name)

    # ---- explicit test hooks -------------------------------------------------
    @staticmethod
    def _install_store_for_test(store: ChallengeStore | None,
                                store_id: str = "AUTHORITY_TEST_STORE") -> None:
        global _STORE, _STORE_ID, _STORE_EXPLICIT_NONE
        _STORE = store
        _STORE_ID = store_id if store is not None else "NONE"
        _STORE_EXPLICIT_NONE = store is None
