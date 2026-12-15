# -*- coding: utf-8 -*-
"""Authority-signed cost-boundary approvals for the WorkBuddy CN routes (R17-D03).

A10-R5 let a caller unlock a real run by passing
``{"server_side_cap_verified": True}`` or
``{"owner_accepted_unbounded_risk": True, "approval_ref": "..."}`` in a plain
dictionary.  A boolean is not evidence: the caller that wants to execute is the
same party that writes the boolean.

This module replaces that with a signed approval record that lives under the
explicit data root:

* ``write_cost_boundary_approval`` signs the record with the same
  DPAPI/local-sealed Ed25519 authority key that signs Owner Leases, Trust Roots
  and Canary evidence, and stores it with ``O_EXCL``.
* ``verify_cost_boundary_approval`` re-verifies the signature, the host
  instance, the authority key, the data root, the channel/client binding, the
  model pin and the expiry.
* ``resolve_cost_boundary`` takes the caller's *claim*, ignores every boolean in
  it, and reports what the signed record actually authorises.  Supplying a
  boolean that contradicts the record is reported as
  ``COST_BOUNDARY_CLAIM_MISMATCH`` instead of being believed.

Nothing here ever reads a provider-reported request count or cost.  A verified
server-side cap is a *contract fact* supplied by the owner; the request count
and cost of a real run stay ``UNKNOWN`` until a provider supplies its own
metering.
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

APPROVAL_SCHEMA = "agenthub.cost_boundary.approval/1"

CHANNEL_MODEL_ONLY_HTTP = "model_only_http"
CHANNEL_AGENT_RUNTIME_CLI = "agent_runtime_cli"

EXECUTION_FORMS = frozenset({"model_only", "agent_runtime"})

MODE_VERIFIED_SERVER_CAP = "VERIFIED_SERVER_CAP"
MODE_OWNER_RISK_WAIVER = "OWNER_RISK_WAIVER"
MODE_UNKNOWN = "UNKNOWN"

CAP_KINDS = frozenset({"requests", "tokens", "usd"})

DEFAULT_MAX_AGE_HOURS = 168

_CLAIM_FACT_KEYS = (
    "server_side_cap_verified",
    "owner_accepted_unbounded_risk",
    "max_requests",
    "max_cost_usd",
)


class CostBoundaryError(RuntimeError):
    """A cost-boundary approval could not be written or authenticated."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__("%s: %s" % (code, detail) if detail else code)
        self.code = code
        self.detail = detail


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _signing_bytes(payload: dict[str, Any]) -> bytes:
    return b"agenthub.cost_boundary.approval/1\n" + _canonical_json(payload).encode("utf-8")


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _path_key(value: Path | str) -> str:
    return os.path.normcase(str(Path(value).resolve()))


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


def _utc_now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _resolve_root(data_root: Path | str | None) -> Path:
    if data_root is None:
        raise CostBoundaryError(
            "COST_BOUNDARY_DATA_ROOT_UNSET",
            "cost-boundary approvals require an explicit data root",
        )
    return Path(data_root).resolve()


def approval_dir(data_root: Path | str) -> Path:
    return _resolve_root(data_root) / "approvals" / "cost_boundary"


def approval_path(data_root: Path | str, approval_id: str) -> Path:
    return approval_dir(data_root) / (str(approval_id) + ".json")


def _read_json_dict(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _write_exclusive_json(path: Path, value: dict[str, Any]) -> Path:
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


def _authority_public_key(trust: dict[str, Any]):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from .key_provider import key_provider_for_kind

    kp = key_provider_for_kind(str(trust["key_provider_kind"]),
                               Path(str(trust["key_dir"])))
    pub = kp.load_public_key("authority")
    if pub.key_id != trust.get("authority_key_id"):
        raise CostBoundaryError("AUTHORITY_KEY_ID_MISMATCH",
                                "sealed authority key does not match host trust")
    return Ed25519PublicKey.from_public_bytes(pub.public_bytes)


def _normalise_cap(raw: Any) -> dict[str, Any] | None:
    """Return a validated server-side cap, or ``None`` when it is unusable."""
    if not isinstance(raw, dict):
        return None
    if raw.get("verified") is not True:
        return None
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in CAP_KINDS:
        return None
    value = raw.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not (value > 0):
        return None
    evidence_ref = str(raw.get("evidence_ref") or "").strip()
    if not evidence_ref:
        return None
    return {
        "verified": True,
        "kind": kind,
        "value": value,
        "evidence_ref": evidence_ref,
    }


def write_cost_boundary_approval(
    *,
    data_root: Path | str,
    channel: str,
    client_id: str,
    approved_by: str,
    expires_in_hours: int = DEFAULT_MAX_AGE_HOURS,
    server_side_cap: dict[str, Any] | None = None,
    owner_accepted_unbounded_risk: bool = False,
    max_requests: int | None = None,
    max_cost_usd: float | None = None,
    model: str | None = None,
    execution_form: str | None = None,
    note: str | None = None,
    trust: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Sign and persist one cost-boundary approval under the explicit data root.

    Only the holder of the sealed authority key can produce this record, so the
    file itself is the proof that the owner (not the caller) approved the
    boundary.  Refuses to sign a record that authorises nothing.
    """
    root = _resolve_root(data_root)
    channel = str(channel or "").strip()
    if channel not in {CHANNEL_MODEL_ONLY_HTTP, CHANNEL_AGENT_RUNTIME_CLI}:
        raise CostBoundaryError("COST_BOUNDARY_CHANNEL_INVALID",
                                "unsupported channel %r" % channel)
    if not str(client_id or "").strip():
        raise CostBoundaryError("COST_BOUNDARY_CLIENT_REQUIRED", "client_id is required")
    if not str(approved_by or "").strip():
        raise CostBoundaryError("COST_BOUNDARY_APPROVER_REQUIRED",
                                "an explicit owner identity is required")
    form = str(execution_form).strip() if execution_form else None
    if form is not None and form not in EXECUTION_FORMS:
        raise CostBoundaryError("COST_BOUNDARY_EXECUTION_FORM_INVALID",
                                "unsupported execution_form %r" % form)

    cap = _normalise_cap(server_side_cap)
    if cap is None and not owner_accepted_unbounded_risk:
        raise CostBoundaryError(
            "COST_BOUNDARY_APPROVAL_EMPTY",
            "an approval must declare a verified server-side cap or an explicit owner risk waiver",
        )

    verified = trust if isinstance(trust, dict) and trust.get("ok") is True else (
        host_trust.verify_host_trust(root)
    )
    if verified.get("ok") is not True:
        raise CostBoundaryError(
            str(verified.get("code") or "HOST_TRUST_NOT_PROVISIONED"),
            str(verified.get("detail") or "host trust is not verified"),
        )

    now = _utc_now_dt()
    body = {
        "schema": APPROVAL_SCHEMA,
        "channel": channel,
        "client_id": str(client_id),
        "model": str(model) if model else None,
        "execution_form": form,
        "approved_by": str(approved_by),
        "approved_at": now.isoformat(),
        "expires_at": (now + timedelta(hours=int(expires_in_hours))).isoformat(),
        "server_side_cap": cap,
        "owner_accepted_unbounded_risk": bool(owner_accepted_unbounded_risk),
        "max_requests": int(max_requests) if max_requests is not None else None,
        "max_cost_usd": float(max_cost_usd) if max_cost_usd is not None else None,
        "note": str(note) if note else None,
    }
    approval_id = "cbappr-" + hashlib.sha256(
        _canonical_json({
            "body": body,
            "host": verified.get("host_instance_id"),
            "authority": verified.get("authority_key_id"),
        }).encode("utf-8")
    ).hexdigest()[:24]

    payload = dict(body)
    payload.update({
        "approval_id": approval_id,
        "data_root": str(root),
        "host_instance_id": str(verified["host_instance_id"]),
        "authority_key_id": str(verified["authority_key_id"]),
    })

    # Import lazily so the module stays importable without cryptography installed.
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    _, auth_key = host_trust.load_trust_keys(verified)
    private = Ed25519PrivateKey.from_private_bytes(auth_key.private_bytes)
    payload["signature_b64url"] = _b64url_encode(private.sign(_signing_bytes(payload)))

    path = approval_path(root, approval_id)
    _write_exclusive_json(path, payload)
    return {
        "ok": True,
        "code": "OK",
        "detail": None,
        "approval_id": approval_id,
        "path": str(path),
        "sha256": hashlib.sha256(
            (_canonical_json(payload) + "\n").encode("utf-8")
        ).hexdigest(),
        "record": payload,
    }


def verify_cost_boundary_approval(
    *,
    data_root: Path | str,
    approval_id: str,
    channel: str,
    client_id: str | None = None,
    model: str | None = None,
    execution_form: str | None = None,
    max_age_hours: int | None = None,
) -> dict[str, Any]:
    """Authenticate one cost-boundary approval and bind it to one channel."""
    try:
        root = _resolve_root(data_root)
    except CostBoundaryError as exc:
        return {"ok": False, "code": exc.code, "detail": exc.detail, "record": None}
    if not isinstance(approval_id, str) or not approval_id.startswith("cbappr-"):
        return {"ok": False, "code": "COST_BOUNDARY_APPROVAL_REQUIRED",
                "detail": "a cbappr- approval id is required", "record": None}

    path = approval_path(root, approval_id)
    if not path.is_file():
        return {"ok": False, "code": "COST_BOUNDARY_APPROVAL_NOT_FOUND",
                "detail": "no signed cost-boundary approval under this data root",
                "record": None}

    trust = host_trust.verify_host_trust(root)
    if trust.get("ok") is not True:
        return {"ok": False,
                "code": str(trust.get("code") or "HOST_TRUST_NOT_PROVISIONED"),
                "detail": trust.get("detail"), "record": None}
    try:
        public_key = _authority_public_key(trust)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "code": "AUTHORITY_KEY_UNAVAILABLE",
                "detail": str(exc), "record": None}

    doc = _read_json_dict(path)
    if doc.get("schema") != APPROVAL_SCHEMA:
        return {"ok": False, "code": "COST_BOUNDARY_APPROVAL_INVALID",
                "detail": "invalid approval schema", "record": None}
    signature = doc.get("signature_b64url")
    if not isinstance(signature, str) or not signature:
        return {"ok": False, "code": "COST_BOUNDARY_APPROVAL_UNSIGNED",
                "detail": "approval carries no signature", "record": None}
    payload = {k: v for k, v in doc.items() if k != "signature_b64url"}
    try:
        from cryptography.exceptions import InvalidSignature
        public_key.verify(_b64url_decode(signature), _signing_bytes(payload))
    except (InvalidSignature, ValueError, TypeError):
        return {"ok": False, "code": "COST_BOUNDARY_SIGNATURE_INVALID",
                "detail": "approval signature does not verify", "record": None}

    if doc.get("host_instance_id") != trust.get("host_instance_id"):
        return {"ok": False, "code": "COST_BOUNDARY_HOST_MISMATCH",
                "detail": "approval was produced by another host instance", "record": None}
    if doc.get("authority_key_id") != trust.get("authority_key_id"):
        return {"ok": False, "code": "COST_BOUNDARY_AUTHORITY_MISMATCH",
                "detail": "approval was signed by another authority key", "record": None}
    record_root = doc.get("data_root")
    if not isinstance(record_root, str) or _path_key(record_root) != _path_key(root):
        return {"ok": False, "code": "COST_BOUNDARY_DATA_ROOT_MISMATCH",
                "detail": "approval belongs to a different data root", "record": None}

    if str(doc.get("channel") or "") != str(channel or ""):
        return {"ok": False, "code": "COST_BOUNDARY_CHANNEL_MISMATCH",
                "detail": "approval was issued for channel %r" % doc.get("channel"),
                "record": None}
    if client_id is not None and str(doc.get("client_id") or "") != str(client_id):
        return {"ok": False, "code": "COST_BOUNDARY_CLIENT_MISMATCH",
                "detail": "approval was issued for client %r" % doc.get("client_id"),
                "record": None}
    pinned_model = doc.get("model")
    if pinned_model and model is not None and str(pinned_model) != str(model):
        return {"ok": False, "code": "COST_BOUNDARY_MODEL_MISMATCH",
                "detail": "approval is pinned to model %r" % pinned_model, "record": None}
    pinned_form = doc.get("execution_form")
    if pinned_form and execution_form is not None and str(pinned_form) != str(execution_form):
        return {"ok": False, "code": "COST_BOUNDARY_EXECUTION_FORM_MISMATCH",
                "detail": "approval was issued for execution_form %r" % pinned_form,
                "record": None}

    now = _utc_now_dt()
    approved_at = _parse_iso(doc.get("approved_at"))
    expires_at = _parse_iso(doc.get("expires_at"))
    if expires_at is None:
        return {"ok": False, "code": "COST_BOUNDARY_APPROVAL_INVALID",
                "detail": "approval has no usable expires_at", "record": None}
    if now > expires_at:
        return {"ok": False, "code": "COST_BOUNDARY_APPROVAL_EXPIRED",
                "detail": "approval expired at %s" % doc.get("expires_at"), "record": None}
    age_limit = DEFAULT_MAX_AGE_HOURS if max_age_hours is None else int(max_age_hours)
    if approved_at is None or (now - approved_at) > timedelta(hours=age_limit):
        return {"ok": False, "code": "COST_BOUNDARY_APPROVAL_STALE",
                "detail": "approval is missing or older than %d hours" % age_limit,
                "record": None}

    return {"ok": True, "code": "OK", "detail": None, "record": doc,
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def resolve_cost_boundary(
    *,
    data_root: Path | str | None,
    channel: str,
    claim: Any = None,
    client_id: str | None = None,
    model: str | None = None,
    execution_form: str | None = None,
) -> dict[str, Any]:
    """Decide what the *signed* approval authorises, ignoring caller booleans.

    ``claim`` is whatever the caller passed in (``None``, a dict, or the loaded
    content of ``cost_boundary_path``).  Its only meaningful field is
    ``approval_id``; any boolean or numeric fact in it is compared against the
    signed record and a contradiction fails closed.
    """
    claim_doc = claim if isinstance(claim, dict) else {}
    approval_id = claim_doc.get("approval_id")

    def _fail(code: str, detail: str, **extra: Any) -> dict[str, Any]:
        out = {
            "ok": False,
            "code": code,
            "detail": detail,
            "mode": MODE_UNKNOWN,
            "approval_id": approval_id if isinstance(approval_id, str) else None,
            "server_side_cap_verified": False,
            "server_side_cap": None,
            "owner_accepted_unbounded_risk": False,
            "max_requests": None,
            "max_cost_usd": None,
            "channel": channel,
            "claims_rejected": [],
        }
        out.update(extra)
        return out

    if data_root is None:
        return _fail("COST_BOUNDARY_DATA_ROOT_UNSET",
                     "cost-boundary verification needs the explicit data root")
    if not isinstance(approval_id, str) or not approval_id.strip():
        return _fail("COST_BOUNDARY_APPROVAL_REQUIRED",
                     "a signed cbappr- approval id is required; caller booleans are not proof")

    verified = verify_cost_boundary_approval(
        data_root=data_root,
        approval_id=approval_id.strip(),
        channel=channel,
        client_id=client_id,
        model=model,
        execution_form=execution_form,
    )
    degraded = {
        "COST_BOUNDARY_APPROVAL_NOT_FOUND": "COST_BOUNDARY_UNKNOWN",
        "COST_BOUNDARY_APPROVAL_INVALID": "COST_BOUNDARY_UNKNOWN",
        "COST_BOUNDARY_APPROVAL_UNSIGNED": "COST_BOUNDARY_UNKNOWN",
        "COST_BOUNDARY_SIGNATURE_INVALID": "COST_BOUNDARY_UNKNOWN",
        "COST_BOUNDARY_APPROVAL_EXPIRED": "COST_BOUNDARY_UNKNOWN",
        "COST_BOUNDARY_APPROVAL_STALE": "COST_BOUNDARY_UNKNOWN",
    }
    if verified.get("ok") is not True:
        return _fail(
            degraded.get(str(verified.get("code")), str(verified.get("code")
                                                       or "COST_BOUNDARY_UNKNOWN")),
            str(verified.get("detail") or "cost-boundary approval is not verifiable"),
            upstream_code=verified.get("code"),
        )

    record = verified["record"]
    cap = _normalise_cap(record.get("server_side_cap"))
    waiver = record.get("owner_accepted_unbounded_risk") is True
    max_requests = record.get("max_requests")
    max_cost_usd = record.get("max_cost_usd")
    if isinstance(max_requests, bool) or not isinstance(max_requests, int) or max_requests < 1:
        max_requests = None
    if isinstance(max_cost_usd, bool) or not isinstance(max_cost_usd, (int, float)) \
            or not (max_cost_usd > 0):
        max_cost_usd = None

    if cap is not None:
        mode = MODE_VERIFIED_SERVER_CAP
    elif waiver:
        mode = MODE_OWNER_RISK_WAIVER
    else:
        return _fail("COST_BOUNDARY_UNKNOWN",
                     "the signed approval authorises neither a server-side cap nor a risk waiver")

    facts = {
        "server_side_cap_verified": cap is not None,
        "server_side_cap": cap,
        "owner_accepted_unbounded_risk": waiver,
        "max_requests": max_requests,
        "max_cost_usd": max_cost_usd,
    }
    rejected = [
        key for key in _CLAIM_FACT_KEYS
        if key in claim_doc and claim_doc.get(key) != facts[key]
    ]
    if rejected:
        return _fail(
            "COST_BOUNDARY_CLAIM_MISMATCH",
            "caller-supplied %s contradict the signed approval" % ",".join(rejected),
            claims_rejected=rejected,
        )

    return {
        "ok": True,
        "code": "OK",
        "detail": None,
        "mode": mode,
        "approval_id": record.get("approval_id"),
        "approved_by": record.get("approved_by"),
        "approved_at": record.get("approved_at"),
        "expires_at": record.get("expires_at"),
        "channel": record.get("channel"),
        "client_id": record.get("client_id"),
        "model": record.get("model"),
        "execution_form": record.get("execution_form"),
        "server_side_cap_verified": cap is not None,
        "server_side_cap": cap,
        "owner_accepted_unbounded_risk": waiver,
        "max_requests": max_requests,
        "max_cost_usd": max_cost_usd,
        "claims_rejected": [],
        "provider_metering": "UNKNOWN",
        "zero_cost_assumed": False,
    }


__all__ = [
    "APPROVAL_SCHEMA",
    "CHANNEL_AGENT_RUNTIME_CLI",
    "CHANNEL_MODEL_ONLY_HTTP",
    "CostBoundaryError",
    "DEFAULT_MAX_AGE_HOURS",
    "MODE_OWNER_RISK_WAIVER",
    "MODE_UNKNOWN",
    "MODE_VERIFIED_SERVER_CAP",
    "approval_dir",
    "approval_path",
    "resolve_cost_boundary",
    "verify_cost_boundary_approval",
    "write_cost_boundary_approval",
]