"""A6.1 launch protocol schemas and verification (no process execution)."""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

from os_identity.errors import A6Error
from os_identity.pins import parse_utc
from os_identity.protocol import (Ed25519Box, canonical_json_bytes,
                                  parse_json_strict, sha256_hex)

GRANT_FIELDS = (
    "grant_id", "authority_key_id", "run_id", "attempt_id", "argv_sha256",
    "env_sha256", "cwd", "executor_sid", "issued_at", "expires_at", "nonce",
)
LAUNCH_FACT_FIELDS = (
    "launch_id", "grant_id", "grant_sha256", "run_id", "attempt_id",
    "argv_sha256", "executor_sid", "executor_pid", "process_start_time_utc",
    "started", "host_instance_id", "host_key_id", "issued_at",
)
OUTCOME_FACT_FIELDS = (
    "launch_id", "run_id", "attempt_id", "executor_pid",
    "process_start_time_utc", "outcome", "exit_code", "tree_empty",
    "stdout_sha256", "stderr_sha256", "artifact_sha256",
    "host_instance_id", "host_key_id", "issued_at",
)


def _require(obj: dict, fields, schema_code: str) -> None:
    missing = [f for f in fields if f not in obj]
    if missing:
        raise A6Error(schema_code, f"missing fields: {missing}")


def grant_body_sha256(grant_body: dict) -> str:
    return sha256_hex(canonical_json_bytes(grant_body))


def sign_grant(grant: dict, private_key) -> dict:
    _require(grant, GRANT_FIELDS, "LAUNCH_GRANT_SCHEMA")
    return Ed25519Box.sign(grant, "LAUNCH_GRANT", private_key, "authority_signature")


def verify_grant(signed: dict, public_key) -> dict:
    _require(signed, GRANT_FIELDS + ("authority_signature",), "LAUNCH_GRANT_SCHEMA")
    body = Ed25519Box.verify(signed, "LAUNCH_GRANT", public_key,
                             "authority_signature", "LAUNCH_GRANT_SIGNATURE_INVALID")
    return body


def sign_launch_fact(fact: dict, host_key) -> dict:
    _require(fact, LAUNCH_FACT_FIELDS, "LAUNCH_FACT_SCHEMA")
    return Ed25519Box.sign(fact, "LAUNCH_FACT", host_key, "host_signature")


def verify_launch_fact(signed: dict, host_public_key) -> dict:
    if not isinstance(signed, dict):
        raise A6Error("SUPERVISOR_FACT_INVALID", "launch fact must be an object")
    if "host_signature" not in signed:
        # An adapter dictionary is not a fact, even if it says trusted=True.
        raise A6Error("SUPERVISOR_FACT_NOT_SIGNED", "adapter dictionaries are not facts")
    _require(signed, LAUNCH_FACT_FIELDS + ("host_signature",), "LAUNCH_FACT_SCHEMA")
    return Ed25519Box.verify(signed, "LAUNCH_FACT", host_public_key,
                             "host_signature", "LAUNCH_FACT_SIGNATURE_INVALID")


def verify_host_launch_fact(signed: dict, host_public_key, *, run_id=None,
                            attempt_id=None, grant_body=None) -> dict:
    """Consume-side verification of a Host-signed launch fact.

    The adapter dictionary path is deliberately rejected before any field is
    read. The host key id must be the pinned fingerprint, and the fact must
    bind the requested run/attempt (and grant when supplied).
    """
    body = verify_launch_fact(signed, host_public_key)
    if body.get("host_key_id") != Ed25519Box.key_id(host_public_key):
        raise A6Error("SUPERVISOR_FACT_INVALID", "host_key_id is not the pinned host")
    if run_id is not None and body.get("run_id") != run_id:
        raise A6Error("SUPERVISOR_FACT_INVALID", "launch fact binds another run")
    if attempt_id is not None and body.get("attempt_id") != attempt_id:
        raise A6Error("SUPERVISOR_FACT_INVALID", "launch fact binds another attempt")
    if grant_body is not None:
        if body.get("grant_id") != grant_body.get("grant_id"):
            raise A6Error("SUPERVISOR_FACT_INVALID", "launch fact names another grant")
        bind_fact_to_grant(body, grant_body)
    try:
        parse_utc(body.get("issued_at", ""))
        parse_utc(body.get("process_start_time_utc", ""))
    except A6Error as exc:
        raise A6Error("SUPERVISOR_FACT_INVALID", "launch fact time is invalid") from exc
    started = body.get("started")
    pid = body.get("executor_pid")
    if not isinstance(started, bool) or not isinstance(pid, int):
        raise A6Error("SUPERVISOR_FACT_INVALID", "started/executor_pid are invalid")
    if started and pid <= 0:
        raise A6Error("SUPERVISOR_FACT_INVALID", "a started fact needs a real pid")
    if not started and pid > 0:
        raise A6Error("SUPERVISOR_FACT_INVALID", "a non-started fact cannot name a pid")
    if body.get("executor_pid") == 0 and started:
        raise A6Error("SUPERVISOR_FACT_INVALID", "pid zero cannot prove a start")
    return body


def sign_outcome_fact(fact: dict, host_key) -> dict:
    _require(fact, OUTCOME_FACT_FIELDS, "OUTCOME_FACT_SCHEMA")
    return Ed25519Box.sign(fact, "OUTCOME_FACT", host_key, "host_signature")


def verify_outcome_fact(signed: dict, host_public_key) -> dict:
    if not isinstance(signed, dict):
        raise A6Error("OUTCOME_FACT_SCHEMA", "outcome fact must be an object")
    if "host_signature" not in signed:
        raise A6Error("OUTCOME_FACT_SIGNATURE_INVALID", "unsigned outcome fact")
    _require(signed, OUTCOME_FACT_FIELDS + ("host_signature",), "OUTCOME_FACT_SCHEMA")
    return Ed25519Box.verify(signed, "OUTCOME_FACT", host_public_key,
                             "host_signature", "OUTCOME_FACT_SIGNATURE_INVALID")


def bind_fact_to_grant(fact_body: dict, grant_body: dict) -> None:
    expected = grant_body_sha256(grant_body)
    if fact_body.get("grant_sha256") != expected:
        raise A6Error("LAUNCH_GRANT_HASH_MISMATCH", "fact does not bind this grant")
    for field in ("argv_sha256", "executor_sid", "run_id", "attempt_id"):
        if fact_body.get(field) != grant_body.get(field):
            code = {"argv_sha256": "LAUNCH_ARGV_HASH_MISMATCH",
                    "executor_sid": "LAUNCH_EXECUTOR_SID_MISMATCH"}.get(
                        field, "SUPERVISOR_FACT_INVALID")
            raise A6Error(code, f"fact field {field} does not match grant")


def is_not_started(fact_body: dict) -> bool:
    """Only a signed fact with started=False proves NOT_STARTED.

    UNKNOWN, missing fact and adapter dictionaries never release budget.
    """
    return bool(fact_body and fact_body.get("started") is False
                and isinstance(fact_body.get("executor_pid"), int)
                and fact_body.get("executor_pid", -1) <= 0)


class ReplayGuard:
    def __init__(self):
        self._lock = threading.Lock()
        self._grant_ids: set[str] = set()
        self._nonces: set[str] = set()

    def consume(self, grant_body: dict) -> None:
        gid, nonce = grant_body["grant_id"], grant_body["nonce"]
        with self._lock:
            if gid in self._grant_ids or nonce in self._nonces:
                raise A6Error("LAUNCH_GRANT_REPLAYED", "grant_id or nonce already used")
            self._grant_ids.add(gid)
            self._nonces.add(nonce)
