"""Ed25519-signed owner session leases for low-friction LOCAL_TRUSTED_OWNER runs.

Once the owner provisions Host Trust and grants a time-bounded lease for a
specific project root and provider, subsequent launches inside that project
verify the cryptographic signature against the DPAPI-sealed authority public
key instead of prompting for a per-attempt ``RUN ... att-...`` TTY challenge.

Fail-closed guarantees remain intact: any missing, expired, tampered,
untrusted, or out-of-scope lease returns ``None`` and falls back to the
strict per-attempt TTY confirmation.
"""
from __future__ import annotations

import base64
import json
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import host_trust
from .storage import atomic_write_json, utc_now

LEASE_SCHEMA = "agenthub.owner-lease/1"
LEASE_STORE_SCHEMA = "agenthub.owner-leases/1"

_PROVIDER_ALIASES = {
    "antigravity": "antigravity-cli",
    "antigravity-cli": "antigravity-cli",
    "antigravity-cli-adapter": "antigravity-cli",
    "antigravity-cli-complex": "antigravity-cli",
    "antigravity-cli-review": "antigravity-cli",
    "antigravity-cli-test": "antigravity-cli",
    "codex": "codex",
    "codex-cli": "codex",
    "codex-deep": "codex",
    "workbuddy-cn": "workbuddy-cn",
    "workbuddy-cn-headless-adapter": "workbuddy-cn",
    "workbuddy-headless": "workbuddy-cn",
    "workbuddy-cn-http": "workbuddy-cn-http",
    "workbuddy-cn-http-adapter": "workbuddy-cn-http",
    "workbuddy-http": "workbuddy-cn-http",
}


def canonical_provider(name: str | None) -> str:
    raw = str(name or "").strip().lower()
    return _PROVIDER_ALIASES.get(raw, raw)


def lease_store_path(data_root: Path | str | None = None) -> Path | None:
    try:
        resolved = host_trust._resolve_data_root(data_root)
    except Exception:
        return None
    return resolved / "config" / "owner_leases.json"


def _signing_bytes(payload: dict[str, Any]) -> bytes:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return b"agenthub.owner-lease/1\n" + body.encode("utf-8")


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def _parse_iso(ts: str | None) -> datetime | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        dt = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _load_store(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(doc, dict) or doc.get("schema") != LEASE_STORE_SCHEMA:
        return []
    items = doc.get("leases")
    return [dict(item) for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _save_store(path: Path, leases: list[dict[str, Any]]) -> None:
    atomic_write_json(path, {
        "schema": LEASE_STORE_SCHEMA,
        "updated_at": utc_now(),
        "leases": leases,
    })


def grant_lease(
    project: Path | str,
    providers: tuple[str, ...] | list[str] = ("antigravity-cli",),
    *,
    hours: int = 8,
    data_root: Path | str | None = None,
) -> dict[str, Any]:
    if type(hours) is not int or not 1 <= hours <= 24:
        raise ValueError("lease hours must be an integer between 1 and 24")
    proj_root = Path(project).resolve()
    if not proj_root.is_dir():
        raise FileNotFoundError(f"project directory does not exist: {proj_root}")

    normalized = sorted({canonical_provider(p) for p in providers if canonical_provider(p)})
    if not normalized:
        raise ValueError("at least one valid provider is required")

    trust = host_trust.verify_host_trust(data_root)
    if not trust.get("ok"):
        raise PermissionError(f"{trust.get('code') or 'HOST_TRUST_NOT_PROVISIONED'}: {trust.get('detail')}")

    _, auth_key = host_trust.load_trust_keys(trust)
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=hours)
    payload = {
        "schema": LEASE_SCHEMA,
        "lease_id": f"lease-{secrets.token_hex(8)}",
        "host_instance_id": str(trust["host_instance_id"]),
        "authority_key_id": str(trust["authority_key_id"]),
        "project_root": str(proj_root),
        "allowed_providers": normalized,
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": expires.isoformat().replace("+00:00", "Z"),
    }
    priv = Ed25519PrivateKey.from_private_bytes(auth_key.private_bytes)
    sig_b64 = _b64url_encode(priv.sign(_signing_bytes(payload)))
    record = dict(payload, signature_b64url=sig_b64)

    store_path = lease_store_path(data_root)
    if store_path is None:
        raise RuntimeError("DATA_ROOT_UNSET: cannot store owner leases without a data root")
    existing = [
        item for item in _load_store(store_path)
        if str(item.get("project_root") or "").casefold() != str(proj_root).casefold()
    ]
    existing.append(record)
    _save_store(store_path, existing)
    return record


def list_leases(data_root: Path | str | None = None) -> list[dict[str, Any]]:
    path = lease_store_path(data_root)
    if path is None:
        return []
    now = datetime.now(timezone.utc)
    out: list[dict[str, Any]] = []
    for item in _load_store(path):
        exp = _parse_iso(item.get("expires_at"))
        active = bool(exp is not None and exp > now)
        out.append({
            "lease_id": item.get("lease_id"),
            "project_root": item.get("project_root"),
            "allowed_providers": item.get("allowed_providers") or [],
            "issued_at": item.get("issued_at"),
            "expires_at": item.get("expires_at"),
            "active": active,
        })
    return out


def _lease_contains(item: dict[str, Any], target: Path) -> bool:
    """True when the lease root is the target or one of its ancestors.

    ``verify_active_lease`` accepts any cwd below the granted root, so
    revocation must use the same containment rule instead of exact equality.
    """
    raw = item.get("project_root")
    if not isinstance(raw, str) or not raw:
        return False
    try:
        Path(raw).resolve()
        target.relative_to(Path(raw).resolve())
        return True
    except (OSError, ValueError):
        return False


def revoke_lease(
    project: Path | str | None = None,
    *,
    data_root: Path | str | None = None,
    lease_id: str | None = None,
) -> dict[str, Any]:
    """Revoke one exact lease, or every lease covering ``project``.

    Passing ``lease_id`` is the preferred path: it cannot be confused by a
    caller running from a subdirectory.  A missing lease is reported as a
    failure (``ok=False``) rather than a silent success.
    """
    path = lease_store_path(data_root)
    if path is None:
        return {"ok": False, "revoked": 0, "remaining": 0,
                "detail": "DATA_ROOT_UNSET"}
    leases = _load_store(path)
    if lease_id is not None:
        wanted = str(lease_id)
        kept = [item for item in leases if str(item.get("lease_id") or "") != wanted]
        revoked = len(leases) - len(kept)
        if revoked:
            _save_store(path, kept)
        return {
            "ok": revoked > 0,
            "revoked": revoked,
            "remaining": len(kept),
            "lease_id": wanted,
            "detail": None if revoked else "LEASE_NOT_FOUND",
        }
    if project is None:
        _save_store(path, [])
        return {"ok": True, "revoked": len(leases), "remaining": 0}
    target = Path(project).resolve()
    kept = [item for item in leases if not _lease_contains(item, target)]
    _save_store(path, kept)
    return {"ok": True, "revoked": len(leases) - len(kept), "remaining": len(kept)}


def verify_active_lease(
    *,
    cwd: Path | str | None,
    provider: str | None,
    data_root: Path | str | None = None,
) -> dict[str, Any] | None:
    if not cwd or not provider:
        return None
    prov = canonical_provider(provider)
    if not prov:
        return None
    store_path = lease_store_path(data_root)
    if store_path is None or not store_path.is_file():
        return None
    try:
        cwd_resolved = Path(str(cwd)).resolve()
    except OSError:
        return None

    trust = host_trust.verify_host_trust(data_root, provider=prov)
    if not trust.get("ok"):
        return None

    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from .key_provider import key_provider_for_kind
        kp = key_provider_for_kind(str(trust["key_provider_kind"]), Path(str(trust["key_dir"])))
        pub = kp.load_public_key("authority")
        if pub.key_id != trust.get("authority_key_id"):
            return None
        pub_key = Ed25519PublicKey.from_public_bytes(pub.public_bytes)
    except Exception:
        return None

    now = datetime.now(timezone.utc)
    for item in reversed(_load_store(store_path)):
        if item.get("schema") != LEASE_SCHEMA:
            continue
        if item.get("host_instance_id") != trust.get("host_instance_id"):
            continue
        if item.get("authority_key_id") != trust.get("authority_key_id"):
            continue
        allowed = item.get("allowed_providers")
        if not isinstance(allowed, list) or prov not in allowed:
            continue
        exp = _parse_iso(item.get("expires_at"))
        if exp is None or exp <= now:
            continue
        proj_str = item.get("project_root")
        if not isinstance(proj_str, str) or not proj_str:
            continue
        try:
            proj_root = Path(proj_str).resolve()
            cwd_resolved.relative_to(proj_root)
        except (OSError, ValueError):
            continue
        sig_b64 = item.get("signature_b64url")
        if not isinstance(sig_b64, str) or not sig_b64:
            continue
        payload = {k: v for k, v in item.items() if k != "signature_b64url"}
        try:
            pub_key.verify(_b64url_decode(sig_b64), _signing_bytes(payload))
        except (InvalidSignature, ValueError, TypeError):
            continue
        return dict(item)
    return None


__all__ = [
    "LEASE_SCHEMA",
    "LEASE_STORE_SCHEMA",
    "canonical_provider",
    "grant_lease",
    "lease_store_path",
    "list_leases",
    "revoke_lease",
    "verify_active_lease",
]
