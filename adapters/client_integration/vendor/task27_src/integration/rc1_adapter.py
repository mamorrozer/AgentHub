"""Read/write bridge to the frozen TASK29 RC1 Host authority stores.

This module imports the frozen RC1 packages by path; it never modifies them.
The bridge mirrors a Grant into RC1 ``launch_grants``/``grant_evidence`` and
records the hex-projected LaunchFact/OutcomeFact through RC1 ``HostFactStore``.
It is an integration adapter, not a second source of execution truth.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# Dev-only RC1 shim: the vendored copy must not carry a machine-specific path.
# Set AGENTHUB_RC1_ROOT to point at an RC1 checkout; otherwise it degrades to
# the current working directory and the imports below simply fail closed.
RC1_ROOT = Path(os.environ.get("AGENTHUB_RC1_ROOT") or Path.cwd()).resolve()
RC1_SRC = RC1_ROOT / "src"


def _ensure_paths() -> None:
    for path in (str(RC1_ROOT), str(RC1_SRC)):
        if path not in sys.path:
            sys.path.insert(0, path)


def rc1_public(public):
    _ensure_paths()
    from host_authority.crypto_ed25519 import PublicKey as Rc1PublicKey
    return Rc1PublicKey(public_bytes=public.public_bytes,
                        key_id=public.key_id,
                        mode=public.mode, algorithm=public.algorithm)


class Rc1FactBridge:
    def __init__(self, db_path: str, *, host_public, authority_public,
                 host_instance_id: str, consumer_id: str):
        _ensure_paths()
        from host_authority.database import Database
        from host_authority.fact_store import HostFactStore
        from host_authority.grant_store import AuthorityGrantStore

        self.db = Database(db_path)
        self.host_public = rc1_public(host_public)
        self.authority_public = rc1_public(authority_public)
        self.host_instance_id = host_instance_id
        self.consumer_id = consumer_id
        self.grants = AuthorityGrantStore(self.db,
                                          authority_public=self.authority_public)
        self.facts = HostFactStore(self.db, host_public=self.host_public,
                                   authority_public=self.authority_public,
                                   consumer_id=consumer_id)
        self.facts.register_host_instance(host_instance_id=host_instance_id,
                                          host_key=self.host_public)

    def ingest_and_consume_grant(self, signed_grant: dict, *, expected: dict):
        self.grants.issue(signed_grant)
        return self.grants.consume(signed_grant["grant_id"], expected=expected,
                                   consumer_id=self.consumer_id)

    def record_launch(self, signed_hex_fact: dict):
        return self.facts.record_launch_fact(signed_hex_fact)

    def record_outcome(self, signed_hex_fact: dict):
        return self.facts.record_outcome_fact(signed_hex_fact)


def a6_public(public):
    _ensure_paths()
    from os_identity.protocol import Ed25519Box
    return Ed25519Box.load_public(public.public_bytes)


def verify_with_a6_launch_protocol(signed_b64_fact: dict, host_public, *,
                                   run_id: str, attempt_id: str,
                                   grant_body: dict):
    _ensure_paths()
    from launch_protocol import verify_host_launch_fact
    return verify_host_launch_fact(signed_b64_fact, a6_public(host_public),
                                   run_id=run_id, attempt_id=attempt_id,
                                   grant_body=grant_body)
