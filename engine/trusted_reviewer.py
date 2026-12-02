"""Ed25519 reviewer verification and atomic nonce/review recording.

The ``test_only`` mode exists solely for synthetic tests. This module does not
create an OS security boundary; production use requires a separately operated
service and protected registry database.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from sqlite_init import connect as sqlite_connect


SCHEMA = "ah-trusted-review/1"
REQUEST_SCHEMA = "ah-review-request/1"
_FIELDS = (
    "schema", "issuer", "key_id", "reviewer_subject", "producer_subject",
    "plan_id", "step_id", "attempt_id", "run_id", "plan_sha256",
    "prompt_sha256", "artifact_sha256", "review_evidence_sha256",
    "finding_set_sha256", "remediation_sha256",
    "revalidation_evidence_sha256", "conclusion", "issued_at", "expires_at",
    "audience", "nonce",
)
_REQUEST_FIELDS = (
    "schema", "issuer", "key_id", "reviewer_subject", "producer_subject",
    "plan_id", "step_id", "attempt_id", "run_id", "plan_sha256",
    "prompt_sha256", "artifact_sha256", "review_evidence_sha256",
    "finding_set_sha256", "remediation_sha256",
    "revalidation_evidence_sha256", "policy_id", "policy_sha256",
    "issued_at", "expires_at", "audience", "nonce",
)
_SIGNED_KEYS = frozenset(_FIELDS)
_CREDENTIAL_KEYS = _SIGNED_KEYS | {"signature"}
_REQUEST_SIGNED_KEYS = frozenset(_REQUEST_FIELDS)
_REQUEST_KEYS = _REQUEST_SIGNED_KEYS | {"signature"}
_REQUEST_BINDING_KEYS = _REQUEST_SIGNED_KEYS - frozenset(
    ("key_id", "issued_at", "expires_at", "nonce"))
_EXPECTED_BINDING_KEYS = _SIGNED_KEYS - frozenset(("key_id", "issued_at", "expires_at", "nonce"))
_HASH_FIELDS = frozenset(("plan_sha256", "prompt_sha256", "artifact_sha256",
                          "review_evidence_sha256", "finding_set_sha256"))
_OPTIONAL_HASH_FIELDS = frozenset(("remediation_sha256", "revalidation_evidence_sha256"))
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z\Z")
CONCLUSION_TO_ENVELOPE = {
    "ACCEPT": "ACCEPTED", "REJECT": "REJECTED",
    "REVIEW_REQUIRED": "REVIEW_REQUIRED",
}


class CredentialError(ValueError):
    """A signed review is malformed, untrusted, stale, or incorrectly bound."""


def canonical_json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _pairs_no_duplicates(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise CredentialError("duplicate JSON key: %s" % key)
        value[key] = item
    return value


def _parse_time(value):
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        raise CredentialError("timestamps must be canonical UTC with microseconds")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise CredentialError("invalid timestamp") from exc


def _stamp(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class TrustedReviewerService:
    """Read-only key verifier with a protected SQLite replay/decision ledger."""

    def __init__(self, database, *, issuer, audience, test_only=False):
        if (not isinstance(issuer, str) or not issuer.strip()
                or not isinstance(audience, str) or not audience.strip()):
            raise ValueError("issuer and audience are required")
        self.database = database
        self.issuer = issuer
        self.audience = audience
        self.test_only = bool(test_only)
        parent = os.path.dirname(os.path.abspath(database))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        self._init_db()

    def _connect(self):
        return sqlite_connect(self.database, timeout=30)

    def _init_db(self):
        conn = self._connect()
        try:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS reviewer_keys (
                    issuer TEXT NOT NULL, key_id TEXT NOT NULL,
                    reviewer_subject TEXT NOT NULL, public_key BLOB NOT NULL,
                    not_before TEXT NOT NULL, not_after TEXT NOT NULL,
                    revoked_at TEXT, revoke_reason TEXT,
                    PRIMARY KEY (issuer, key_id));
                CREATE TABLE IF NOT EXISTS nonces (
                    issuer TEXT NOT NULL, audience TEXT NOT NULL, nonce TEXT NOT NULL,
                    expires_at TEXT NOT NULL, state TEXT NOT NULL,
                    consumed_at TEXT,
                    UNIQUE (issuer, audience, nonce));
                CREATE TABLE IF NOT EXISTS review_records (
                    review_id TEXT PRIMARY KEY, issuer TEXT NOT NULL,
                    audience TEXT NOT NULL, nonce TEXT NOT NULL,
                    conclusion TEXT NOT NULL, reviewer_subject TEXT NOT NULL,
                    producer_subject TEXT NOT NULL, plan_id TEXT NOT NULL,
                    step_id TEXT NOT NULL, attempt_id TEXT NOT NULL, run_id TEXT NOT NULL,
                    credential_sha256 TEXT NOT NULL UNIQUE, payload_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    UNIQUE (issuer, audience, nonce));
                CREATE TABLE IF NOT EXISTS review_outbox (
                    outbox_id TEXT PRIMARY KEY, review_id TEXT NOT NULL UNIQUE,
                    payload_json TEXT NOT NULL, delivered_at TEXT,
                    FOREIGN KEY (review_id) REFERENCES review_records(review_id));
                CREATE TRIGGER IF NOT EXISTS reviewer_keys_no_key_change
                    BEFORE UPDATE OF issuer,key_id,reviewer_subject,public_key
                    ON reviewer_keys BEGIN
                        SELECT RAISE(ABORT, 'reviewer key identity is immutable');
                    END;
                CREATE TRIGGER IF NOT EXISTS reviewer_keys_no_unrevoke
                    BEFORE UPDATE OF revoked_at ON reviewer_keys
                    WHEN OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS NULL BEGIN
                        SELECT RAISE(ABORT, 'reviewer key revocation is irreversible');
                    END;
                CREATE TRIGGER IF NOT EXISTS reviewer_keys_no_delete
                    BEFORE DELETE ON reviewer_keys BEGIN
                        SELECT RAISE(ABORT, 'reviewer keys cannot be deleted');
                    END;
                CREATE TRIGGER IF NOT EXISTS nonces_no_reset
                    BEFORE UPDATE OF state ON nonces
                    WHEN OLD.state = 'CONSUMED' AND NEW.state != 'CONSUMED' BEGIN
                        SELECT RAISE(ABORT, 'consumed nonce cannot be reset');
                    END;
                CREATE TRIGGER IF NOT EXISTS nonces_no_delete
                    BEFORE DELETE ON nonces BEGIN
                        SELECT RAISE(ABORT, 'review nonces cannot be deleted');
                    END;
            """)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(reviewer_keys)")}
            if "role" not in columns:
                conn.execute("ALTER TABLE reviewer_keys ADD COLUMN role TEXT NOT NULL DEFAULT 'REVIEWER'")
            conn.commit()
        finally:
            conn.close()

    def issue_nonce(self, *, issuer, audience, ttl_seconds=600, now=None):
        if (issuer != self.issuer or not isinstance(audience, str)
                or audience != self.audience):
            raise CredentialError("nonce issuer or audience is invalid")
        if not isinstance(ttl_seconds, int) or not 1 <= ttl_seconds <= 3600:
            raise CredentialError("nonce lifetime must be between 1 and 3600 seconds")
        moment = now or datetime.now(timezone.utc)
        expiry = moment + timedelta(seconds=ttl_seconds)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            while True:
                nonce = secrets.token_urlsafe(32)
                try:
                    conn.execute("INSERT INTO nonces(issuer,audience,nonce,expires_at,state) "
                                 "VALUES(?,?,?,?, 'ISSUED')",
                                 (issuer, audience, nonce, _stamp(expiry)))
                    break
                except sqlite3.IntegrityError:
                    continue
            conn.commit()
            return nonce
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def submit(self, credential_json, expected_bindings, *, review_evidence_bytes,
               now=None, projection=None):
        """Verify and atomically consume a nonce plus insert decision and outbox."""
        if not isinstance(credential_json, (bytes, bytearray)):
            raise CredentialError("credential must be canonical UTF-8 JSON bytes")
        try:
            raw = bytes(credential_json)
            credential = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs_no_duplicates,
                                    parse_constant=lambda _: (_ for _ in ()).throw(
                                        CredentialError("non-finite JSON value")))
        except CredentialError:
            raise
        except (UnicodeError, ValueError, TypeError) as exc:
            raise CredentialError("credential is not strict UTF-8 JSON") from exc
        if not isinstance(credential, dict) or set(credential) != _CREDENTIAL_KEYS:
            raise CredentialError("credential fields are missing or extra")
        if canonical_json_bytes(credential) != raw:
            raise CredentialError("credential JSON is not canonical")
        if not isinstance(review_evidence_bytes, (bytes, bytearray)):
            raise CredentialError("exact review evidence bytes are required")
        if hashlib.sha256(bytes(review_evidence_bytes)).hexdigest() != credential.get(
                "review_evidence_sha256"):
            raise CredentialError("review evidence bytes do not match the signed digest")
        if (not isinstance(expected_bindings, dict)
                or set(expected_bindings) != _EXPECTED_BINDING_KEYS):
            raise CredentialError("complete authoritative task and evidence bindings are required")
        if (credential.get("schema") != SCHEMA or credential.get("issuer") != self.issuer
                or credential.get("audience") != self.audience
                or credential.get("conclusion") not in ("ACCEPTED", "REJECTED")):
            raise CredentialError("schema, issuer, or conclusion is invalid")
        for field in _FIELDS:
            value = credential[field]
            if field in _OPTIONAL_HASH_FIELDS:
                if value is not None and (not isinstance(value, str) or not _HEX64.fullmatch(value)):
                    raise CredentialError("%s must be null or lowercase SHA-256" % field)
            elif field in _HASH_FIELDS:
                if not isinstance(value, str) or not _HEX64.fullmatch(value):
                    raise CredentialError("%s must be lowercase SHA-256" % field)
            elif field in ("schema", "issuer", "key_id", "reviewer_subject", "producer_subject",
                           "plan_id", "step_id", "attempt_id", "run_id", "conclusion",
                           "audience", "nonce"):
                if not isinstance(value, str) or not value.strip():
                    raise CredentialError("%s must be a non-empty string" % field)
        if credential["reviewer_subject"] == credential["producer_subject"]:
            raise CredentialError("self-review is forbidden")
        if ((credential["remediation_sha256"] is None)
                != (credential["revalidation_evidence_sha256"] is None)):
            raise CredentialError("remediation and revalidation evidence must be bound together")
        for field, expected in expected_bindings.items():
            if credential[field] != expected:
                raise CredentialError("binding mismatch: %s" % field)
        if projection is not None:
            if not isinstance(projection, dict):
                raise CredentialError("outbox projection must be an object")
            for field in ("plan_id", "step_id", "attempt_id", "run_id", "plan_sha256",
                          "artifact_sha256", "conclusion", "reviewer_subject",
                          "producer_subject", "finding_set_sha256"):
                if projection.get(field) != credential[field]:
                    raise CredentialError("outbox projection mismatch: %s" % field)
            findings = projection.get("finding_ids")
            if (not isinstance(findings, list)
                    or any(not isinstance(item, str) or not item.strip() for item in findings)
                    or findings != sorted(set(findings))
                    or hashlib.sha256(canonical_json_bytes(findings)).hexdigest()
                    != credential["finding_set_sha256"]):
                raise CredentialError("outbox finding set is not bound to the signed digest")
            if credential["conclusion"] == "REJECTED" and not findings:
                raise CredentialError("a rejection requires at least one finding")
            if credential["conclusion"] == "ACCEPTED" and findings:
                raise CredentialError("an acceptance must have an empty finding set")
            if (projection.get("review_evidence_sha256") != credential["review_evidence_sha256"]
                    or not isinstance(projection.get("review_evidence_path"), str)
                    or not projection["review_evidence_path"].strip()
                    or not isinstance(projection.get("reason"), str)
                    or not projection["reason"].strip()):
                raise CredentialError("outbox projection evidence metadata is invalid")
        sig_text = credential["signature"]
        if not isinstance(sig_text, str) or not re.fullmatch(r"[A-Za-z0-9_-]{86}\Z", sig_text):
            raise CredentialError("Ed25519 signature encoding is malformed")
        try:
            signature = base64.urlsafe_b64decode(sig_text + "==")
        except (ValueError, TypeError) as exc:
            raise CredentialError("Ed25519 signature encoding is malformed") from exc
        if len(signature) != 64:
            raise CredentialError("Ed25519 signature must be 64 bytes")

        moment = now or datetime.now(timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        moment = moment.astimezone(timezone.utc)
        issued = _parse_time(credential["issued_at"])
        expires = _parse_time(credential["expires_at"])
        if issued > moment or expires <= moment or expires <= issued:
            raise CredentialError("credential is future-dated or expired")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            key = conn.execute("SELECT * FROM reviewer_keys WHERE issuer=? AND key_id=?",
                               (credential["issuer"], credential["key_id"])).fetchone()
            if (key is None or key["revoked_at"] is not None
                    or key["reviewer_subject"] != credential["reviewer_subject"]):
                raise CredentialError("unknown, revoked, or incorrectly bound reviewer key")
            if "role" in key.keys() and key["role"] != "REVIEWER":
                raise CredentialError("key is not bound to the REVIEWER role")
            not_before, not_after = _parse_time(key["not_before"]), _parse_time(key["not_after"])
            if issued < not_before or moment > not_after or expires > not_after:
                raise CredentialError("reviewer key is outside its validity interval")
            nonce = conn.execute("SELECT * FROM nonces WHERE issuer=? AND audience=? AND nonce=?",
                                 (credential["issuer"], credential["audience"],
                                  credential["nonce"])).fetchone()
            if (nonce is None or nonce["state"] != "ISSUED"
                    or _parse_time(nonce["expires_at"]) <= moment
                    or expires > _parse_time(nonce["expires_at"])):
                raise CredentialError("nonce is unknown, expired, or already consumed")
            unsigned = {k: credential[k] for k in _SIGNED_KEYS}
            try:
                Ed25519PublicKey.from_public_bytes(bytes(key["public_key"])).verify(
                    signature, canonical_json_bytes(unsigned))
            except (InvalidSignature, ValueError) as exc:
                raise CredentialError("Ed25519 signature verification failed") from exc
            conn.execute("UPDATE nonces SET state='CONSUMED',consumed_at=? "
                         "WHERE issuer=? AND audience=? AND nonce=? AND state='ISSUED'",
                         (_stamp(moment), credential["issuer"], credential["audience"],
                          credential["nonce"]))
            if conn.execute("SELECT changes()").fetchone()[0] != 1:
                raise CredentialError("nonce was concurrently consumed")
            credential_sha = hashlib.sha256(raw).hexdigest()
            review_id = secrets.token_hex(16)
            record = {"review_id": review_id, "credential_sha256": credential_sha,
                      **unsigned, "recorded_at": _stamp(moment)}
            conn.execute("""INSERT INTO review_records
                (review_id,issuer,audience,nonce,conclusion,reviewer_subject,producer_subject,
                 plan_id,step_id,attempt_id,run_id,credential_sha256,payload_json,recorded_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (review_id, credential["issuer"], credential["audience"],
                          credential["nonce"], credential["conclusion"],
                          credential["reviewer_subject"], credential["producer_subject"],
                          credential["plan_id"], credential["step_id"], credential["attempt_id"],
                          credential["run_id"], credential_sha, canonical_json_bytes(record).decode(),
                          _stamp(moment)))
            outbox_id = secrets.token_hex(16)
            outbox_record = {**record, "outbox_id": outbox_id,
                             "credential_json": raw.decode("utf-8"),
                             "projection": projection}
            conn.execute("INSERT INTO review_outbox(outbox_id,review_id,payload_json) VALUES(?,?,?)",
                         (outbox_id, review_id, canonical_json_bytes(outbox_record).decode()))
            conn.commit()
            return {**record, "outbox_id": outbox_id}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def submit_request(self, request_json, expected_bindings, *,
                       review_evidence_bytes, conclusion_document,
                       conclusion_bytes, now=None, projection=None):
        """Verify a caller's *review request* and record a service-derived conclusion.

        The request has no conclusion field.  The service computes the
        conclusion from authoritative data, signs it separately and records it
        alongside the sealed request.  This is the normal RC2 entry; the legacy
        ``submit`` above remains only for historical fixtures.
        """
        if not isinstance(request_json, (bytes, bytearray)):
            raise CredentialError("review request must be canonical UTF-8 JSON bytes")
        if not isinstance(conclusion_bytes, (bytes, bytearray)):
            raise CredentialError("signed review conclusion raw bytes are required")
        try:
            raw = bytes(request_json)
            request = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs_no_duplicates,
                                 parse_constant=lambda _: (_ for _ in ()).throw(
                                     CredentialError("non-finite JSON value")))
        except CredentialError:
            raise
        except (UnicodeError, ValueError, TypeError) as exc:
            raise CredentialError("review request is not strict UTF-8 JSON") from exc
        if not isinstance(request, dict) or set(request) != _REQUEST_KEYS:
            raise CredentialError("review request fields are missing or extra")
        if "conclusion" in request:
            raise CredentialError(
                "CALLER_CONCLUSION_FORBIDDEN: the reviewer request cannot select a conclusion")
        if canonical_json_bytes(request) != raw:
            raise CredentialError("review request JSON is not canonical")
        if not isinstance(review_evidence_bytes, (bytes, bytearray)):
            raise CredentialError("exact review evidence bytes are required")
        if hashlib.sha256(bytes(review_evidence_bytes)).hexdigest() != request.get(
                "review_evidence_sha256"):
            raise CredentialError("review evidence bytes do not match the signed digest")
        if (not isinstance(expected_bindings, dict)
                or set(expected_bindings) != _REQUEST_BINDING_KEYS):
            raise CredentialError("complete authoritative task and evidence bindings are required")
        if (request.get("schema") != REQUEST_SCHEMA or request.get("issuer") != self.issuer
                or request.get("audience") != self.audience):
            raise CredentialError("review request schema, issuer, or audience is invalid")
        for field in _REQUEST_FIELDS:
            value = request[field]
            if field in _OPTIONAL_HASH_FIELDS:
                if value is not None and (not isinstance(value, str) or not _HEX64.fullmatch(value)):
                    raise CredentialError("%s must be null or lowercase SHA-256" % field)
            elif field in _HASH_FIELDS or field == "policy_sha256":
                if not isinstance(value, str) or not _HEX64.fullmatch(value):
                    raise CredentialError("%s must be lowercase SHA-256" % field)
            else:
                if not isinstance(value, str) or not value.strip():
                    raise CredentialError("%s must be a non-empty string" % field)
        if request["reviewer_subject"] == request["producer_subject"]:
            raise CredentialError("self-review is forbidden")
        if ((request["remediation_sha256"] is None)
                != (request["revalidation_evidence_sha256"] is None)):
            raise CredentialError("remediation and revalidation evidence must be bound together")
        for field, expected in expected_bindings.items():
            if request[field] != expected:
                raise CredentialError("binding mismatch: %s" % field)

        if not isinstance(conclusion_document, dict):
            raise CredentialError("review conclusion must be an object")
        conclusion = conclusion_document.get("conclusion")
        if conclusion not in ("ACCEPT", "REJECT", "REVIEW_REQUIRED"):
            raise CredentialError("service review conclusion is invalid")
        if conclusion_document.get("business_accept_decided") is not False:
            raise CredentialError("review conclusion must not claim a business decision")
        if conclusion_document.get("schema") != "ah-review-conclusion/1":
            raise CredentialError("review conclusion schema is invalid")
        if canonical_json_bytes(conclusion_document) != bytes(conclusion_bytes):
            raise CredentialError("review conclusion bytes are not canonical")
        conclusion_sha = hashlib.sha256(bytes(conclusion_bytes)).hexdigest()
        for field in ("plan_id", "step_id", "attempt_id", "run_id", "plan_sha256",
                      "prompt_sha256", "artifact_sha256", "review_evidence_sha256",
                      "finding_set_sha256", "remediation_sha256",
                      "revalidation_evidence_sha256", "reviewer_subject",
                      "producer_subject", "policy_id", "policy_sha256"):
            if conclusion_document.get(field) != request.get(field):
                raise CredentialError("review conclusion binding mismatch: %s" % field)
        if conclusion_document.get("finding_ids") is not None:
            ids = conclusion_document.get("finding_ids")
            if (not isinstance(ids, list)
                    or any(not isinstance(item, str) or not item.strip() for item in ids)
                    or ids != sorted(set(ids))
                    or hashlib.sha256(canonical_json_bytes(ids)).hexdigest()
                    != request["finding_set_sha256"]):
                raise CredentialError("review conclusion finding set is not bound")

        sig_text = request["signature"]
        if not isinstance(sig_text, str) or not re.fullmatch(r"[A-Za-z0-9_-]{86}\Z", sig_text):
            raise CredentialError("Ed25519 signature encoding is malformed")
        try:
            signature = base64.urlsafe_b64decode(sig_text + "==")
        except (ValueError, TypeError) as exc:
            raise CredentialError("Ed25519 signature encoding is malformed") from exc
        if len(signature) != 64:
            raise CredentialError("Ed25519 signature must be 64 bytes")

        moment = now or datetime.now(timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        moment = moment.astimezone(timezone.utc)
        issued = _parse_time(request["issued_at"])
        expires = _parse_time(request["expires_at"])
        if issued > moment or expires <= moment or expires <= issued:
            raise CredentialError("review request is future-dated or expired")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            key = conn.execute("SELECT * FROM reviewer_keys WHERE issuer=? AND key_id=?",
                               (request["issuer"], request["key_id"])).fetchone()
            if (key is None or key["revoked_at"] is not None
                    or key["reviewer_subject"] != request["reviewer_subject"]):
                raise CredentialError("unknown, revoked, or incorrectly bound reviewer key")
            if "role" in key.keys() and key["role"] != "REVIEWER":
                raise CredentialError("key is not bound to the REVIEWER role")
            not_before, not_after = _parse_time(key["not_before"]), _parse_time(key["not_after"])
            if issued < not_before or moment > not_after or expires > not_after:
                raise CredentialError("reviewer key is outside its validity interval")
            nonce = conn.execute("SELECT * FROM nonces WHERE issuer=? AND audience=? AND nonce=?",
                                 (request["issuer"], request["audience"],
                                  request["nonce"])).fetchone()
            if (nonce is None or nonce["state"] != "ISSUED"
                    or _parse_time(nonce["expires_at"]) <= moment
                    or expires > _parse_time(nonce["expires_at"])):
                raise CredentialError("nonce is unknown, expired, or already consumed")
            unsigned = {k: request[k] for k in _REQUEST_SIGNED_KEYS}
            try:
                Ed25519PublicKey.from_public_bytes(bytes(key["public_key"])).verify(
                    signature, canonical_json_bytes(unsigned))
            except (InvalidSignature, ValueError) as exc:
                raise CredentialError("Ed25519 signature verification failed") from exc
            conn.execute("UPDATE nonces SET state='CONSUMED',consumed_at=? "
                         "WHERE issuer=? AND audience=? AND nonce=? AND state='ISSUED'",
                         (_stamp(moment), request["issuer"], request["audience"],
                          request["nonce"]))
            if conn.execute("SELECT changes()").fetchone()[0] != 1:
                raise CredentialError("nonce was concurrently consumed")
            credential_sha = hashlib.sha256(raw).hexdigest()
            review_id = secrets.token_hex(16)
            mapped = CONCLUSION_TO_ENVELOPE[conclusion]
            record = {"review_id": review_id, "credential_sha256": credential_sha,
                      **unsigned, "conclusion": mapped,
                      "request_schema": REQUEST_SCHEMA,
                      "review_conclusion": conclusion_document,
                      "review_conclusion_sha256": conclusion_sha,
                      "recorded_at": _stamp(moment)}
            payload = canonical_json_bytes(record).decode()
            conn.execute("""INSERT INTO review_records
                (review_id,issuer,audience,nonce,conclusion,reviewer_subject,producer_subject,
                 plan_id,step_id,attempt_id,run_id,credential_sha256,payload_json,recorded_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (review_id, request["issuer"], request["audience"],
                          request["nonce"], mapped, request["reviewer_subject"],
                          request["producer_subject"], request["plan_id"],
                          request["step_id"], request["attempt_id"], request["run_id"],
                          credential_sha, payload, _stamp(moment)))
            outbox_id = secrets.token_hex(16)
            outbox_record = {**record, "outbox_id": outbox_id,
                             "credential_json": raw.decode("utf-8"),
                             "projection": projection}
            conn.execute("INSERT INTO review_outbox(outbox_id,review_id,payload_json) VALUES(?,?,?)",
                         (outbox_id, review_id, canonical_json_bytes(outbox_record).decode()))
            conn.commit()
            return {**record, "outbox_id": outbox_id, "envelope_conclusion": mapped}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def pending_outbox(self):
        conn = self._connect()
        try:
            rows = conn.execute("SELECT outbox_id,payload_json FROM review_outbox "
                                "WHERE delivered_at IS NULL ORDER BY rowid").fetchall()
        finally:
            conn.close()
        return [{"outbox_id": row["outbox_id"], **json.loads(row["payload_json"])}
                for row in rows]

    def acknowledge_outbox(self, outbox_id):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("UPDATE review_outbox SET delivered_at=COALESCE(delivered_at,?) "
                         "WHERE outbox_id=?", (_stamp(datetime.now(timezone.utc)), outbox_id))
            if conn.execute("SELECT changes()").fetchone()[0] not in (0, 1):
                raise CredentialError("outbox acknowledgement is not idempotent")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


class ReviewerRegistryAdmin:
    """Separate registry writer surface; tests can obtain it only in TEST_ONLY mode."""

    def __init__(self, service, capability):
        if (not isinstance(service, TrustedReviewerService) or not service.test_only
                or capability != "TEST_ONLY_ADMIN"):
            raise PermissionError("reviewer registry is not writable by the executor")
        self._service = service

    @classmethod
    def for_test_only(cls, service, *, capability):
        return cls(service, capability)

    def register_key(self, key_id, reviewer_subject, public_key, *, not_before, not_after,
                     role="REVIEWER"):
        if (not isinstance(public_key, bytes) or len(public_key) != 32
                or not isinstance(key_id, str) or not key_id.strip()
                or not isinstance(reviewer_subject, str) or not reviewer_subject.strip()):
            raise ValueError("valid Ed25519 public key and reviewer binding required")
        if role not in ("REVIEWER",):
            raise ValueError("only the REVIEWER role may be enrolled through this surface")
        start, end = _parse_time(not_before), _parse_time(not_after)
        if end <= start:
            raise ValueError("key validity interval is empty")
        conn = self._service._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO reviewer_keys(issuer,key_id,reviewer_subject,public_key,"
                         "not_before,not_after,role) VALUES(?,?,?,?,?,?,?)",
                         (self._service.issuer, key_id, reviewer_subject, public_key,
                          not_before, not_after, role))
            conn.commit()
            return key_id
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def revoke_key(self, key_id, *, reason):
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("revocation reason required")
        conn = self._service._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            changed = conn.execute("UPDATE reviewer_keys SET revoked_at=?,revoke_reason=? "
                                   "WHERE issuer=? AND key_id=? AND revoked_at IS NULL",
                                   (_stamp(datetime.now(timezone.utc)), reason,
                                    self._service.issuer, key_id)).rowcount
            if changed != 1:
                raise ValueError("reviewer key does not exist or is already revoked")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def rotate_key(self, old_key_id, new_key_id, reviewer_subject, public_key, *,
                   not_before, not_after):
        start, end = _parse_time(not_before), _parse_time(not_after)
        if end <= start or len(public_key) != 32:
            raise ValueError("invalid rotated reviewer key")
        conn = self._service._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT reviewer_subject,revoked_at FROM reviewer_keys "
                               "WHERE issuer=? AND key_id=?",
                               (self._service.issuer, old_key_id)).fetchone()
            if old is None or old["revoked_at"] is not None or old["reviewer_subject"] != reviewer_subject:
                raise ValueError("rotation source key is unavailable")
            conn.execute("UPDATE reviewer_keys SET revoked_at=?,revoke_reason=? "
                         "WHERE issuer=? AND key_id=?",
                         (_stamp(datetime.now(timezone.utc)), "rotated to " + new_key_id,
                          self._service.issuer, old_key_id))
            conn.execute("INSERT INTO reviewer_keys(issuer,key_id,reviewer_subject,public_key,"
                         "not_before,not_after) VALUES(?,?,?,?,?,?)",
                         (self._service.issuer, new_key_id, reviewer_subject, public_key,
                          not_before, not_after))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
