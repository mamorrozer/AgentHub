"""Durable one-time Canary execution claims and signed Canary evidence.

The Canary authorization is only trustworthy if the *consumption* survives a
crash, a concurrent second caller and a repeated ``provision_canary_sandbox``.
Nothing in this module relies on a ``finally`` block, on a caller-supplied
boolean, or on the owner lease still being removable afterwards:

* ``claim_execution`` creates one immutable claim file per
  ``(data_root, work_dir, model, canary_kind)`` scope with ``O_EXCL`` and an
  ``fsync`` **before** any provider process is launched.  Its mere existence
  closes the gate forever, even if the process dies immediately afterwards.
* ``write_canary_evidence`` records a completed Canary A run signed with the
  same DPAPI/local-sealed Ed25519 authority key that signs Owner Leases and
  Trust Roots.  Canary B resolves evidence from disk and verifies the
  signature, the Host identity, the authority key, the data root and the
  declared scope; an in-memory dict is never accepted as proof.
* ``bind_canary_evidence`` makes one Canary A record usable by at most one
  Canary B scope.

Both stores live under the explicitly supplied data root.  Passing ``None``
raises: this module never falls back to the process default data root.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import host_trust
from .storage import atomic_write_json, path_lock, utc_now

CLAIM_SCHEMA = "agenthub.canary.claim/1"
CLAIM_STATUS_CLAIMED = "CLAIMED"
CLAIM_STATUS_CLOSED = "CLOSED"
CLAIM_STATUS_REJECTED = "REJECTED"

EVIDENCE_SCHEMA = "agenthub.canary.evidence/1"
BINDING_SCHEMA = "agenthub.canary.evidence-binding/1"

DEFAULT_EVIDENCE_TTL_HOURS = 24


class CanaryGateError(RuntimeError):
    """A Canary gate could not be evaluated; callers must fail closed."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__("%s: %s" % (code, detail) if detail else code)
        self.code = code
        self.detail = detail


def _resolve_root(data_root: Path | str | None) -> Path:
    if data_root is None:
        raise CanaryGateError(
            "DATA_ROOT_UNSET",
            "canary claims and evidence require an explicit data root",
        )
    return Path(data_root).resolve()


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _path_key(value: Path | str) -> str:
    return os.path.normcase(str(Path(value).resolve()))


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _parse_iso(ts: Any) -> datetime | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        parsed = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _write_exclusive_json(path: Path, value: dict[str, Any]) -> Path:
    """Create one durable file; a duplicate creation raises FileExistsError."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (_canonical_json(value) + "\n").encode("utf-8")
    handle = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        view = memoryview(payload)
        while view:
            written = os.write(handle, view)
            if written <= 0:
                raise OSError("short write while creating %s" % path)
            view = view[written:]
        os.fsync(handle)
    finally:
        os.close(handle)
    # Best-effort directory durability (POSIX); Windows has no directory fsync.
    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
    except OSError:
        return path
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)
    return path


def _read_json_dict(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# --------------------------------------------------------------- one-time claim
def scope_fingerprint(
    *,
    data_root: Path | str,
    work_dir: Path | str,
    model: str,
    canary_kind: str,
) -> str:
    body = {
        "data_root": _path_key(data_root),
        "work_dir": _path_key(work_dir),
        "model": str(model or "").strip(),
        "canary_kind": str(canary_kind or "").strip(),
    }
    return hashlib.sha256(_canonical_json(body).encode("utf-8")).hexdigest()


def claims_dir(data_root: Path | str) -> Path:
    return _resolve_root(data_root) / "state" / "canary_claims"


def claim_path(
    *,
    data_root: Path | str,
    work_dir: Path | str,
    model: str,
    canary_kind: str,
) -> Path:
    fingerprint = scope_fingerprint(
        data_root=data_root, work_dir=work_dir, model=model, canary_kind=canary_kind
    )
    return claims_dir(data_root) / (fingerprint + ".json")


def read_claim(
    *,
    data_root: Path | str,
    work_dir: Path | str,
    model: str,
    canary_kind: str,
) -> dict[str, Any] | None:
    """Return the durable claim for this scope, or ``None`` when unused.

    An existing but unreadable/partial claim file is still returned as a
    corrupt marker: existence alone closes the one-time gate after a crash.
    """
    path = claim_path(data_root=data_root, work_dir=work_dir, model=model,
                      canary_kind=canary_kind)
    if not path.is_file():
        return None
    fingerprint = scope_fingerprint(
        data_root=data_root, work_dir=work_dir, model=model, canary_kind=canary_kind
    )
    doc = _read_json_dict(path)
    if doc.get("schema") != CLAIM_SCHEMA or doc.get("fingerprint") != fingerprint:
        return {
            "schema": CLAIM_SCHEMA,
            "status": "CORRUPT",
            "corrupt": True,
            "claim_id": None,
            "fingerprint": fingerprint,
            "path": str(path),
        }
    return doc


def claim_execution(
    *,
    data_root: Path | str,
    work_dir: Path | str,
    model: str,
    canary_kind: str,
    approval_ref: str | None = None,
    host_instance_id: str | None = None,
    authority_key_id: str | None = None,
    lease_id: str | None = None,
    trust_root_id: str | None = None,
) -> dict[str, Any]:
    """Atomically consume the one-time Canary scope.

    The file is created with ``O_EXCL`` and fsynced before returning, so a
    crash, a timeout, a second process or a re-provision cannot reopen it.
    """
    root = _resolve_root(data_root)
    fingerprint = scope_fingerprint(
        data_root=root, work_dir=work_dir, model=model, canary_kind=canary_kind
    )
    path = claims_dir(root) / (fingerprint + ".json")
    record = {
        "schema": CLAIM_SCHEMA,
        "claim_id": "claim-" + fingerprint[:24],
        "fingerprint": fingerprint,
        "status": CLAIM_STATUS_CLAIMED,
        "canary_kind": canary_kind,
        "model": str(model or "").strip(),
        "data_root": str(root),
        "work_dir": _path_key(work_dir),
        "approval_ref": approval_ref,
        "host_instance_id": host_instance_id,
        "authority_key_id": authority_key_id,
        "lease_id": lease_id,
        "trust_root_id": trust_root_id,
        "claimed_at": utc_now(),
        "claimed_by_pid": os.getpid(),
    }
    try:
        _write_exclusive_json(path, record)
    except FileExistsError:
        existing = _read_json_dict(path)
        return {
            "ok": False,
            "code": "CANARY_ALREADY_CONSUMED",
            "detail": "this canary scope already consumed its one-time authorization",
            "claim": existing or None,
            "existing": existing or None,
            "path": str(path),
        }
    except OSError as exc:
        return {
            "ok": False,
            "code": "CLAIM_STORE_UNAVAILABLE",
            "detail": str(exc),
            "claim": None,
            "existing": None,
            "path": str(path),
        }
    return {"ok": True, "code": "CLAIMED", "detail": None, "claim": record,
            "existing": None, "path": str(path)}


def update_claim(
    *,
    data_root: Path | str,
    work_dir: Path | str,
    model: str,
    canary_kind: str,
    status: str,
    outcome: dict[str, Any] | None = None,
) -> bool:
    """Record the terminal outcome on an existing claim; never removes it."""
    path = claim_path(data_root=data_root, work_dir=work_dir, model=model,
                      canary_kind=canary_kind)
    if not path.is_file():
        return False
    try:
        with path_lock(path):
            doc = _read_json_dict(path)
            if doc.get("schema") != CLAIM_SCHEMA:
                return False
            doc["status"] = status
            doc["closed_at"] = utc_now()
            doc["closed_by_pid"] = os.getpid()
            if isinstance(outcome, dict):
                doc["outcome"] = outcome
            atomic_write_json(path, doc)
        return True
    except OSError:
        return False


# ------------------------------------------------------------ signed evidence
def _signing_bytes(payload: dict[str, Any]) -> bytes:
    return b"agenthub.canary.evidence/1\n" + _canonical_json(payload).encode("utf-8")


def evidence_dir(data_root: Path | str) -> Path:
    return _resolve_root(data_root) / "evidence" / "canary"


def bindings_dir(data_root: Path | str) -> Path:
    return _resolve_root(data_root) / "state" / "canary_evidence_bindings"


def evidence_binding_path(data_root: Path | str, evidence_id: str) -> Path:
    return bindings_dir(data_root) / (str(evidence_id) + ".json")


def read_evidence_binding(data_root: Path | str, evidence_id: str) -> dict[str, Any] | None:
    """Read the durable scope binding for one evidence id, if any."""
    if not isinstance(evidence_id, str) or not evidence_id.startswith("canev-"):
        return None
    doc = _read_json_dict(evidence_binding_path(data_root, evidence_id))
    if doc.get("schema") != BINDING_SCHEMA:
        return None
    return doc


def _authority_public_key(trust: dict[str, Any]):
    from .key_provider import key_provider_for_kind
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    kp = key_provider_for_kind(str(trust["key_provider_kind"]),
                               Path(str(trust["key_dir"])))
    pub = kp.load_public_key("authority")
    if pub.key_id != trust.get("authority_key_id"):
        raise CanaryGateError("AUTHORITY_KEY_ID_MISMATCH",
                              "sealed authority key does not match host trust")
    return Ed25519PublicKey.from_public_bytes(pub.public_bytes)


def write_canary_evidence(
    *,
    data_root: Path | str,
    body: dict[str, Any],
    trust: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Sign and persist one Canary evidence record under the data root."""
    root = _resolve_root(data_root)
    verified = trust if isinstance(trust, dict) and trust.get("ok") is True else (
        host_trust.verify_host_trust(root)
    )
    if verified.get("ok") is not True:
        raise CanaryGateError(
            str(verified.get("code") or "HOST_TRUST_NOT_PROVISIONED"),
            str(verified.get("detail") or "host trust is not verified"),
        )
    host_key, auth_key = host_trust.load_trust_keys(verified)
    evidence_id = "canev-" + hashlib.sha256(
        _canonical_json({
            "body": body,
            "host": verified.get("host_instance_id"),
            "authority": verified.get("authority_key_id"),
            "nonce": utc_now(),
            "seq": os.getpid(),
        }).encode("utf-8")
    ).hexdigest()[:24]

    payload = dict(body)
    payload.update({
        "schema": EVIDENCE_SCHEMA,
        "evidence_id": evidence_id,
        "created_at": utc_now(),
        "data_root": str(root),
        "host_instance_id": str(verified["host_instance_id"]),
        "authority_key_id": str(verified["authority_key_id"]),
        "host_key_id": host_key.key_id,
        "test_only": False,
    })
    payload.pop("signature_b64url", None)
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    private = Ed25519PrivateKey.from_private_bytes(auth_key.private_bytes)
    payload["signature_b64url"] = _b64url_encode(private.sign(_signing_bytes(payload)))

    path = evidence_dir(root) / (evidence_id + ".json")
    _write_exclusive_json(path, payload)
    return {
        "ok": True,
        "code": "OK",
        "evidence_id": evidence_id,
        "path": str(path),
        "sha256": hashlib.sha256(
            (_canonical_json(payload) + "\n").encode("utf-8")
        ).hexdigest(),
        "record": payload,
    }


def _resolve_evidence_path(
    root: Path,
    *,
    evidence_path: Path | str | None,
    evidence_id: str | None,
) -> Path | None:
    target: Path | None = None
    if evidence_id:
        if not isinstance(evidence_id, str) or not evidence_id.startswith("canev-"):
            return None
        target = evidence_dir(root) / (evidence_id + ".json")
    elif evidence_path:
        target = Path(str(evidence_path)).resolve()
        try:
            target.relative_to(evidence_dir(root))
        except ValueError:
            # An evidence file outside the explicit data root is not ours.
            return None
    return target


def verify_canary_evidence(
    *,
    data_root: Path | str,
    evidence_path: Path | str | None = None,
    evidence_id: str | None = None,
    expected_canary_kind: str | None = None,
    expected_model: str | None = None,
    max_age_hours: int = DEFAULT_EVIDENCE_TTL_HOURS,
) -> dict[str, Any]:
    """Load, authenticate and scope-check one Canary evidence record."""
    try:
        root = _resolve_root(data_root)
    except CanaryGateError as exc:
        return {"ok": False, "code": exc.code, "detail": exc.detail, "evidence": None}
    trust = host_trust.verify_host_trust(root)
    if trust.get("ok") is not True:
        return {"ok": False,
                "code": str(trust.get("code") or "HOST_TRUST_NOT_PROVISIONED"),
                "detail": trust.get("detail"), "evidence": None}
    try:
        public_key = _authority_public_key(trust)
    except Exception as exc:
        return {"ok": False, "code": "AUTHORITY_KEY_UNAVAILABLE",
                "detail": str(exc), "evidence": None}

    path = _resolve_evidence_path(root, evidence_path=evidence_path,
                                  evidence_id=evidence_id)
    if path is None:
        return {"ok": False, "code": "EVIDENCE_NOT_FOUND",
                "detail": "no Canary evidence inside the explicit data root",
                "evidence": None}
    doc = _read_json_dict(path)
    if doc.get("schema") != EVIDENCE_SCHEMA:
        return {"ok": False, "code": "EVIDENCE_INVALID",
                "detail": "invalid evidence schema", "evidence": None}
    signature = doc.get("signature_b64url")
    if not isinstance(signature, str) or not signature:
        return {"ok": False, "code": "EVIDENCE_UNSIGNED",
                "detail": "evidence carries no signature", "evidence": None}
    payload = {key: value for key, value in doc.items() if key != "signature_b64url"}
    try:
        from cryptography.exceptions import InvalidSignature
        public_key.verify(_b64url_decode(signature), _signing_bytes(payload))
    except (InvalidSignature, ValueError, TypeError):
        return {"ok": False, "code": "EVIDENCE_SIGNATURE_INVALID",
                "detail": "evidence signature does not verify", "evidence": None}
    if doc.get("host_instance_id") != trust.get("host_instance_id"):
        return {"ok": False, "code": "EVIDENCE_HOST_MISMATCH",
                "detail": "evidence was produced by another host instance",
                "evidence": None}
    if doc.get("authority_key_id") != trust.get("authority_key_id"):
        return {"ok": False, "code": "EVIDENCE_AUTHORITY_MISMATCH",
                "detail": "evidence was signed by another authority key",
                "evidence": None}
    evidence_root = doc.get("data_root")
    if not isinstance(evidence_root, str) or not evidence_root.strip():
        return {"ok": False, "code": "EVIDENCE_DATA_ROOT_MISMATCH",
                "detail": "evidence carries no data root", "evidence": None}
    if _path_key(evidence_root) != _path_key(root):
        return {"ok": False, "code": "EVIDENCE_DATA_ROOT_MISMATCH",
                "detail": "evidence belongs to a different data root",
                "evidence": None}
    if doc.get("test_only") is not False:
        return {"ok": False, "code": "EVIDENCE_TEST_ONLY",
                "detail": "synthetic evidence cannot qualify a real Canary",
                "evidence": None}
    if expected_canary_kind and doc.get("canary_kind") != expected_canary_kind:
        return {"ok": False, "code": "EVIDENCE_KIND_MISMATCH",
                "detail": "evidence canary_kind does not match", "evidence": None}
    if expected_model and str(doc.get("model") or "") != str(expected_model):
        return {"ok": False, "code": "EVIDENCE_MODEL_MISMATCH",
                "detail": "evidence model does not match", "evidence": None}
    created = _parse_iso(doc.get("created_at"))
    if created is None:
        return {"ok": False, "code": "EVIDENCE_INVALID",
                "detail": "evidence has no usable created_at", "evidence": None}
    if datetime.now(timezone.utc) - created > timedelta(hours=max_age_hours):
        return {"ok": False, "code": "EVIDENCE_EXPIRED",
                "detail": "evidence is older than %d hours" % max_age_hours,
                "evidence": None}
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        return {"ok": False, "code": "EVIDENCE_READ_FAILED",
                "detail": str(exc), "evidence": None}
    return {"ok": True, "code": "OK", "detail": None, "evidence": doc,
            "path": str(path), "sha256": digest}


def bind_canary_evidence(
    *,
    data_root: Path | str,
    evidence_id: str,
    scope: str,
    bound_by: str | None = None,
) -> dict[str, Any]:
    """Bind one Canary A record to at most one Canary B scope."""
    root = _resolve_root(data_root)
    if not isinstance(evidence_id, str) or not evidence_id.startswith("canev-"):
        return {"ok": False, "code": "EVIDENCE_NOT_FOUND", "detail": "invalid evidence id"}
    if not (evidence_dir(root) / (evidence_id + ".json")).is_file():
        return {"ok": False, "code": "EVIDENCE_NOT_FOUND",
                "detail": "no signed evidence with this id under the explicit data root"}
    path = evidence_binding_path(root, evidence_id)
    record = {
        "schema": BINDING_SCHEMA,
        "evidence_id": evidence_id,
        "scope": scope,
        "bound_by": bound_by,
        "bound_at": utc_now(),
    }
    try:
        _write_exclusive_json(path, record)
    except FileExistsError:
        existing = _read_json_dict(path)
        if existing.get("scope") == scope:
            return {"ok": True, "code": "ALREADY_BOUND_TO_SCOPE",
                    "detail": None, "binding": existing}
        return {"ok": False, "code": "CANARY_A_EVIDENCE_ALREADY_BOUND",
                "detail": "this Canary A evidence already authorized another scope",
                "binding": existing}
    except OSError as exc:
        return {"ok": False, "code": "BINDING_STORE_UNAVAILABLE", "detail": str(exc)}
    return {"ok": True, "code": "BOUND", "detail": None, "binding": record}


__all__ = [
    "BINDING_SCHEMA",
    "CLAIM_SCHEMA",
    "CLAIM_STATUS_CLAIMED",
    "CLAIM_STATUS_CLOSED",
    "CLAIM_STATUS_REJECTED",
    "CanaryGateError",
    "DEFAULT_EVIDENCE_TTL_HOURS",
    "EVIDENCE_SCHEMA",
    "bind_canary_evidence",
    "claim_execution",
    "claim_path",
    "claims_dir",
    "evidence_binding_path",
    "evidence_dir",
    "read_claim",
    "read_evidence_binding",
    "scope_fingerprint",
    "update_claim",
    "verify_canary_evidence",
    "write_canary_evidence",
]
