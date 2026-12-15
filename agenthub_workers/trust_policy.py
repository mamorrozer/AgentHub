"""Permanent signed trust-root registry and three-tier risk/cost authorization.

Replaces repetitive per-project 8h leases with:
  * One-time owner-signed ``trust-root`` directories (e.g. a workspace parent)
    stored under ``<data_root>/config/trust_roots.json`` and signed by the
    DPAPI/local-sealed Ed25519 authority key.
  * Tier 0 (auto-allow, no TTY): read-only tools and read-only cross-model
    reviews inside a verified trust-root using ``auto_allow_models`` within
    ``daily_auto_limit``.
  * Tier 1 (auto-allow + audit, no TTY): routine coding/repair inside a
    verified trust-root with ``auto_allow_models`` within ``daily_auto_limit``,
    logging every grant to ``<data_root>/audit/tier_auth_audit.jsonl``.
  * Tier 2 (strict fail-closed TTY_REQUIRED): anything outside trust-root,
    symlink/junction/traversal escapes, heavy/unlisted models, exhausted daily
    auto-budget, sensitive/protected paths, external network, or remote push /
    dangerous commands.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import fs_security, host_trust, owner_lease
from .manifest import _sensitive
from .storage import atomic_write_json, path_lock, utc_now

TRUST_ROOT_SCHEMA = "agenthub.trust-root/1"
TRUST_ROOT_STORE_SCHEMA = "agenthub.trust-roots/1"
DAILY_BUDGET_SCHEMA = "agenthub.daily-auto-budget/1"
TIER_AUDIT_SCHEMA = "agenthub.tier-auth-audit/1"

TIER_0 = "TIER_0"
TIER_1 = "TIER_1"
TIER_2 = "TIER_2"

DEFAULT_DAILY_AUTO_LIMIT = 50
MAX_DAILY_AUTO_LIMIT = 500

DEFAULT_AUTO_ALLOW_MODELS: dict[str, list[str]] = {
    "antigravity-cli": [
        "gemini-4-hydrogen-medium",
        "gemini-4-neon-medium",
        "gemini-4-carbon-medium",
        "claude-sonnet-5-5-medium",
    ],
    "codex": [
        "gpt-6.1-sol",
        "codex-local",
    ],
}

READONLY_REVIEW_EXTENSIONS = {".md", ".markdown", ".txt", ".json", ".sarif", ".csv"}

_DANGEROUS_PATTERNS = (
    re.compile(r"(?i)\bgit\s+push\b"),
    re.compile(r"(?i)\bgh\s+pr\s+create\b"),
    re.compile(r"(?i)\brm\s+-rf\b"),
    re.compile(r"(?i)\bdel\s+/[fq]\b"),
    re.compile(r"(?i)\bformat\s+[a-z]:"),
    re.compile(r"(?i)\b(?:curl|wget|invoke-webrequest|iwr)\b"),
    re.compile(r"(?i)\bpowershell(?:\.exe)?\b[^\n]*\s-(?:e|enc|encodedcommand)\b"),
    re.compile(r"(?i)\b(?:ssh|scp|sftp)\b"),
)


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _signing_bytes(payload: dict[str, Any]) -> bytes:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return b"agenthub.trust-root/1\n" + body.encode("utf-8")


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def trust_roots_path(data_root: Path | str | None = None) -> Path | None:
    try:
        resolved = host_trust._resolve_data_root(data_root)
    except Exception:
        return None
    return resolved / "config" / "trust_roots.json"


def daily_budget_path(data_root: Path | str | None = None) -> Path | None:
    try:
        resolved = host_trust._resolve_data_root(data_root)
    except Exception:
        return None
    return resolved / "state" / "daily_auto_budget.json"


def audit_log_path(data_root: Path | str | None = None) -> Path | None:
    try:
        resolved = host_trust._resolve_data_root(data_root)
    except Exception:
        return None
    return resolved / "audit" / "tier_auth_audit.jsonl"


def _load_store(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(doc, dict) or doc.get("schema") != TRUST_ROOT_STORE_SCHEMA:
        return []
    items = doc.get("roots")
    return [dict(item) for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _save_store(path: Path, roots: list[dict[str, Any]]) -> None:
    atomic_write_json(path, {
        "schema": TRUST_ROOT_STORE_SCHEMA,
        "updated_at": utc_now(),
        "roots": roots,
    })


def _validate_real_root_dir(raw_dir: Path | str) -> Path:
    text = str(raw_dir or "").strip()
    if not text:
        raise ValueError("TRUST_ROOT_INVALID: directory path is required")
    norm_text = text.replace("\\", "/")
    if norm_text.startswith("//?/") or norm_text.startswith("//./") or norm_text.startswith("//"):
        raise ValueError(f"TRUST_ROOT_INVALID: UNC or device paths are not allowed: {raw_dir!r}")
    if ".." in Path(text).parts:
        raise ValueError(f"TRUST_ROOT_INVALID: '..' traversal is not allowed: {raw_dir!r}")

    abs_path = Path(os.path.abspath(text))
    if not abs_path.is_dir():
        raise FileNotFoundError(f"TRUST_ROOT_NOT_FOUND: directory does not exist: {abs_path}")

    # Refuse drive/filesystem roots (e.g. C:\ or /).
    resolved = abs_path.resolve()
    if resolved.parent == resolved:
        raise ValueError(f"TRUST_ROOT_TOO_BROAD: refusing filesystem/drive root {resolved}")

    # Refuse symlinks/junctions anywhere along the root path.
    cursor = abs_path
    while True:
        kind = fs_security.reparse_kind(cursor)
        if kind is not None:
            raise PermissionError(f"TRUST_ROOT_SYMLINK_REFUSED: {cursor} is a {kind}")
        if cursor.parent == cursor:
            break
        cursor = cursor.parent
    return resolved


def default_models_for_providers(providers: list[str] | tuple[str, ...]) -> list[str]:
    models: list[str] = []
    for prov in providers:
        for m in DEFAULT_AUTO_ALLOW_MODELS.get(owner_lease.canonical_provider(prov), []):
            if m not in models:
                models.append(m)
    return models


def add_trust_root(
    root_dir: Path | str,
    *,
    providers: tuple[str, ...] | list[str] = ("antigravity-cli",),
    auto_allow_models: list[str] | tuple[str, ...] | None = None,
    daily_auto_limit: int = DEFAULT_DAILY_AUTO_LIMIT,
    allow_tier0_readonly_review: bool = True,
    allow_tier1_coding: bool = True,
    data_root: Path | str | None = None,
) -> dict[str, Any]:
    if type(daily_auto_limit) is not int or not 1 <= daily_auto_limit <= MAX_DAILY_AUTO_LIMIT:
        raise ValueError(f"daily_auto_limit must be an integer between 1 and {MAX_DAILY_AUTO_LIMIT}")

    resolved_dir = _validate_real_root_dir(root_dir)
    normalized_providers = sorted(
        {owner_lease.canonical_provider(p) for p in providers if owner_lease.canonical_provider(p)}
    )
    if not normalized_providers:
        raise ValueError("at least one valid provider is required")

    if auto_allow_models is None:
        models_list = default_models_for_providers(normalized_providers)
    else:
        models_list = []
        for item in auto_allow_models:
            m = str(item or "").strip()
            if m and m not in models_list:
                models_list.append(m)

    trust = host_trust.verify_host_trust(data_root)
    if not trust.get("ok"):
        raise PermissionError(f"{trust.get('code') or 'HOST_TRUST_NOT_PROVISIONED'}: {trust.get('detail')}")

    _, auth_key = host_trust.load_trust_keys(trust)
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    payload = {
        "schema": TRUST_ROOT_SCHEMA,
        "root_id": f"troot-{secrets.token_hex(8)}",
        "host_instance_id": str(trust["host_instance_id"]),
        "authority_key_id": str(trust["authority_key_id"]),
        "root_dir": str(resolved_dir),
        "allowed_providers": normalized_providers,
        "auto_allow_models": models_list,
        "daily_auto_limit": int(daily_auto_limit),
        "allow_tier0_readonly_review": bool(allow_tier0_readonly_review),
        "allow_tier1_coding": bool(allow_tier1_coding),
        "created_at": utc_now(),
    }
    priv = Ed25519PrivateKey.from_private_bytes(auth_key.private_bytes)
    sig_b64 = _b64url_encode(priv.sign(_signing_bytes(payload)))
    record = dict(payload, signature_b64url=sig_b64)

    store_path = trust_roots_path(data_root)
    if store_path is None:
        raise RuntimeError("DATA_ROOT_UNSET: cannot store trust roots without a data root")

    target_canon = fs_security.canonical(resolved_dir)
    existing = [
        item for item in _load_store(store_path)
        if fs_security.canonical(item.get("root_dir") or "") != target_canon
    ]
    existing.append(record)
    _save_store(store_path, existing)
    return record


def remove_trust_root(
    root_dir: Path | str | None = None,
    *,
    data_root: Path | str | None = None,
) -> dict[str, Any]:
    store_path = trust_roots_path(data_root)
    if store_path is None:
        return {"ok": True, "removed": 0, "remaining": 0}
    roots = _load_store(store_path)
    if root_dir is None:
        _save_store(store_path, [])
        return {"ok": True, "removed": len(roots), "remaining": 0}
    target_canon = fs_security.canonical(os.path.abspath(str(root_dir)))
    kept = [
        item for item in roots
        if fs_security.canonical(item.get("root_dir") or "") != target_canon
    ]
    _save_store(store_path, kept)
    return {"ok": True, "removed": len(roots) - len(kept), "remaining": len(kept)}


def _verify_record_signature(item: dict[str, Any], trust: dict[str, Any], pub_key: Any) -> bool:
    if item.get("schema") != TRUST_ROOT_SCHEMA:
        return False
    if item.get("host_instance_id") != trust.get("host_instance_id"):
        return False
    if item.get("authority_key_id") != trust.get("authority_key_id"):
        return False
    sig_b64 = item.get("signature_b64url")
    if not isinstance(sig_b64, str) or not sig_b64:
        return False
    payload = {k: v for k, v in item.items() if k != "signature_b64url"}
    try:
        from cryptography.exceptions import InvalidSignature
        pub_key.verify(_b64url_decode(sig_b64), _signing_bytes(payload))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def _load_authority_verifier(data_root: Path | str | None, *, provider: str | None = None):
    trust = host_trust.verify_host_trust(data_root, provider=provider)
    if not trust.get("ok"):
        return None, None
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from .key_provider import key_provider_for_kind
        kp = key_provider_for_kind(str(trust["key_provider_kind"]), Path(str(trust["key_dir"])))
        pub = kp.load_public_key("authority")
        if pub.key_id != trust.get("authority_key_id"):
            return None, None
        return trust, Ed25519PublicKey.from_public_bytes(pub.public_bytes)
    except Exception:
        return None, None


def list_trust_roots(data_root: Path | str | None = None) -> list[dict[str, Any]]:
    path = trust_roots_path(data_root)
    if path is None:
        return []
    trust, pub_key = _load_authority_verifier(data_root)
    out: list[dict[str, Any]] = []
    for item in _load_store(path):
        verified = bool(trust and pub_key and _verify_record_signature(item, trust, pub_key))
        limit = int(item.get("daily_auto_limit") or DEFAULT_DAILY_AUTO_LIMIT)
        root_id = str(item.get("root_id") or "")
        budget = inspect_daily_budget(root_id, limit, data_root=data_root)
        out.append({
            "root_id": root_id,
            "root_dir": item.get("root_dir"),
            "allowed_providers": list(item.get("allowed_providers") or []),
            "auto_allow_models": list(item.get("auto_allow_models") or []),
            "daily_auto_limit": limit,
            "daily_used": budget["used"],
            "daily_remaining": budget["remaining"],
            "allow_tier0_readonly_review": bool(item.get("allow_tier0_readonly_review", True)),
            "allow_tier1_coding": bool(item.get("allow_tier1_coding", True)),
            "created_at": item.get("created_at"),
            "verified": verified,
        })
    return out


def _lexical_under(root_dir: Path, target_abs: Path) -> bool:
    r = os.path.normcase(str(root_dir)).rstrip("\\/")
    t = os.path.normcase(str(target_abs))
    return t == r or t.startswith(r + os.sep)


def match_trust_root(
    target_path: Path | str | None,
    *,
    provider: str | None = None,
    data_root: Path | str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Match ``target_path`` against verified signed trust roots, refusing escapes.

    Returns ``(matched_root, escape_error_code)``.
    """
    if not target_path:
        return None, None
    raw_text = str(target_path).strip()
    if not raw_text:
        return None, None

    store_path = trust_roots_path(data_root)
    if store_path is None or not store_path.is_file():
        return None, None

    prov = owner_lease.canonical_provider(provider) if provider else None
    trust, pub_key = _load_authority_verifier(data_root, provider=prov)
    if not trust or not pub_key:
        return None, None

    raw_parts = Path(raw_text).parts
    has_dotdot = ".." in raw_parts
    abs_target = Path(os.path.abspath(raw_text))

    best_root: dict[str, Any] | None = None
    best_len = -1

    for item in _load_store(store_path):
        if not _verify_record_signature(item, trust, pub_key):
            continue
        root_str = item.get("root_dir")
        if not isinstance(root_str, str) or not root_str:
            continue
        root_path = Path(root_str)
        if not root_path.is_dir():
            continue
        if fs_security.reparse_kind(root_path) is not None:
            continue

        # Check lexical prefix first to catch symlink/junction escape from inside root.
        lexical_inside = _lexical_under(root_path, abs_target)
        real_inside = fs_security.containment(root_path, abs_target)

        if lexical_inside and not real_inside:
            return None, "TRUST_ROOT_SYMLINK_ESCAPE"
        if lexical_inside or real_inside:
            try:
                fs_security.assert_no_links_in_chain(
                    root_path, abs_target, code="TRUST_ROOT_SYMLINK_ESCAPE"
                )
            except fs_security.PathSafetyError:
                return None, "TRUST_ROOT_SYMLINK_ESCAPE"
        else:
            continue

        if has_dotdot and not real_inside:
            return None, "PATH_TRAVERSAL_REFUSED"

        if prov is not None:
            allowed = [owner_lease.canonical_provider(p) for p in (item.get("allowed_providers") or [])]
            if prov not in allowed:
                continue

        canon_len = len(fs_security.canonical(root_path))
        if canon_len > best_len:
            best_len = canon_len
            best_root = dict(item)

    if best_root is None and has_dotdot:
        # Check if an explicit '..' started inside a trust root and escaped outside.
        prefix_parts: list[str] = []
        for part in raw_parts:
            if part == "..":
                break
            prefix_parts.append(part)
        if prefix_parts:
            start_path = Path(os.path.abspath(str(Path(*prefix_parts))))
            for item in _load_store(store_path):
                if not _verify_record_signature(item, trust, pub_key):
                    continue
                root_str = item.get("root_dir")
                if isinstance(root_str, str) and fs_security.containment(root_str, start_path):
                    return None, "PATH_TRAVERSAL_REFUSED"

    return best_root, None


def inspect_daily_budget(
    root_id: str,
    limit: int,
    *,
    data_root: Path | str | None = None,
) -> dict[str, Any]:
    today = _today_utc()
    path = daily_budget_path(data_root)
    used = 0
    if path is not None and path.is_file():
        try:
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(doc, dict) and doc.get("schema") == DAILY_BUDGET_SCHEMA:
                entry = (doc.get("roots") or {}).get(root_id)
                if isinstance(entry, dict) and entry.get("date") == today:
                    used = max(0, int(entry.get("used") or 0))
        except (OSError, ValueError, TypeError):
            used = 0
    return {
        "date": today,
        "used": used,
        "limit": int(limit),
        "remaining": max(0, int(limit) - used),
    }


def append_tier_audit(event: dict[str, Any], *, data_root: Path | str | None = None) -> None:
    path = audit_log_path(data_root)
    if path is None:
        return
    record = dict(event)
    record.setdefault("schema", TIER_AUDIT_SCHEMA)
    record.setdefault("timestamp", utc_now())
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path_lock(path):
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


class DailyAdmissionDenied(PermissionError):
    """The auto-allow decision changed before launch."""


def consume_daily_budget(
    root_id: str,
    limit: int,
    *,
    project: Path | str,
    provider: str,
    model: str,
    tier: str,
    operation_kind: str,
    data_root: Path | str | None = None,
    debit_id: str | None = None,
    attempt_id: str | None = None,
) -> dict[str, Any]:
    path = daily_budget_path(data_root)
    if path is None:
        raise RuntimeError("DATA_ROOT_UNSET: cannot track daily auto budget without a data root")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path_lock(path):
        today = _today_utc()
        roots = {}
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(loaded, dict) or loaded.get("schema") != DAILY_BUDGET_SCHEMA or not isinstance(loaded.get("roots"), dict):
                raise ValueError("Invalid daily budget ledger")
            roots = loaded["roots"]
        entry = roots.get(root_id)
        if root_id in roots and (not isinstance(entry, dict) or not isinstance(entry.get("date"), str)
                                 or type(entry.get("used")) is not int or entry["used"] < 0):
            raise ValueError("Invalid daily budget entry")
        used = 0
        if isinstance(entry, dict) and entry.get("date") == today:
            used = max(0, int(entry.get("used") or 0))
        if used >= int(limit):
            raise DailyAdmissionDenied("DAILY_AUTO_LIMIT_EXHAUSTED: daily auto-allow limit reached")
        used += 1
        debits = entry.get("debits") if isinstance(entry, dict) else None
        if not isinstance(debits, dict):
            debits = {}
        if debit_id:
            debits[str(debit_id)] = {
                "attempt_id": str(attempt_id or ""),
                "project": fs_security.canonical(project),
                "provider": owner_lease.canonical_provider(provider),
                "model": model,
                "at": utc_now(),
                "refunded": False,
            }
            # Keep the ledger bounded; the daily entry resets every UTC day.
            if len(debits) > 256:
                for key in list(debits)[:-256]:
                    debits.pop(key, None)
        entry_doc = {"date": today, "used": used, "limit": int(limit),
                     "updated_at": utc_now()}
        if debits:
            entry_doc["debits"] = debits
        roots[root_id] = entry_doc
        atomic_write_json(path, {
            "schema": DAILY_BUDGET_SCHEMA,
            "updated_at": utc_now(),
            "roots": roots,
        })

    snapshot = {"date": today, "used": used, "limit": int(limit), "remaining": max(0, int(limit) - used)}
    append_tier_audit({
        "decision": "AUTO_ALLOW",
        "tier": tier,
        "root_id": root_id,
        "project": str(project),
        "provider": owner_lease.canonical_provider(provider),
        "model": model,
        "operation_kind": operation_kind,
        "daily_used": used,
        "daily_limit": int(limit),
        "debit_id": debit_id,
        "attempt_id": attempt_id,
    }, data_root=data_root)
    return snapshot


# Bridge quota and broker recheck the same admission synchronously. Only
# this call may use the last slot it just debited. Never share it across workers.
_active_debit = ContextVar("agenthub_daily_debit", default=None)


def refund_daily_debits_for_attempt(
    *,
    project,
    provider: str,
    model: str,
    attempt_id: str,
    reason: str = "RECONCILED_NOT_STARTED",
    data_root: Path | str | None = None,
) -> dict[str, Any]:
    """Reconstruct and refund every unreconciled debit for one attempt.

    Used when the executing process died before it could return its in-memory
    debit object.  Only a durable ledger record created by
    :func:`consume_daily_budget` can be refunded; no id is guessed.  The caller
    must have positive evidence that the attempt never started (the quota layer
    applies the same rule).
    """
    path = daily_budget_path(data_root)
    if path is None:
        raise RuntimeError("DATA_ROOT_UNSET: daily budget refund unavailable")
    target_project = fs_security.canonical(project)
    target_provider = owner_lease.canonical_provider(provider)
    target_attempt = str(attempt_id or "").strip()
    if not target_attempt:
        return {"ok": False, "code": "ATTEMPT_ID_REQUIRED", "refunded": []}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    refunded: list[str] = []
    with path_lock(path):
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(doc, dict) or doc.get("schema") != DAILY_BUDGET_SCHEMA:
            raise ValueError("Invalid daily budget ledger")
        changed = False
        for root_id, entry in (doc.get("roots") or {}).items():
            if not isinstance(entry, dict) or entry.get("date") != today:
                continue
            debits = entry.get("debits") if isinstance(entry.get("debits"), dict) else {}
            for debit_id, record in list(debits.items()):
                if not isinstance(record, dict) or record.get("refunded") is True:
                    continue
                if str(record.get("attempt_id") or "") != target_attempt:
                    continue
                if str(record.get("provider") or "") != target_provider:
                    continue
                if str(record.get("model") or "") != model:
                    continue
                if str(record.get("project") or "") != target_project:
                    continue
                if int(entry.get("used") or 0) < 1:
                    break
                entry["used"] = int(entry["used"]) - 1
                record["refunded"] = True
                record["refunded_at"] = utc_now()
                record["refunded_reason"] = str(reason)
                refunded.append(debit_id)
                changed = True
                append_tier_audit({
                    "decision": "AUTO_REFUND", "root_id": root_id,
                    "project": project, "provider": target_provider,
                    "model": model, "attempt_id": target_attempt,
                    "debit_id": debit_id, "reason": reason,
                }, data_root=data_root)
        if changed:
            entry["updated_at"] = doc["updated_at"] = utc_now()
            atomic_write_json(path, doc)
    return {"ok": True, "refunded": refunded, "count": len(refunded)}


@contextmanager
def daily_admission(*, project, provider, model, operation_kind, inputs, expected_artifacts, attempt_id):
    decision = evaluate_tiered_authorization(
        project=project, provider=provider, model=model, operation_kind=operation_kind,
        inputs=inputs, expected_artifacts=expected_artifacts,
    )
    if not decision.get("auto_allowed") or not decision.get("trust_root"):
        if owner_lease.verify_active_lease(cwd=project, provider=provider) is not None:
            yield None
            return
        raise DailyAdmissionDenied(decision["reason_code"] + ": " + decision["reason_detail"])
    root = decision["trust_root"]
    root_id = str(root["root_id"])
    debit_id = secrets.token_hex(16)
    ledger_path = daily_budget_path()
    if ledger_path is None:
        raise RuntimeError("DATA_ROOT_UNSET: cannot track daily auto budget without a data root")
    snapshot = consume_daily_budget(
        root_id, int(root["daily_auto_limit"]), project=project, provider=provider,
        model=model, tier=decision["tier"], operation_kind=operation_kind,
        data_root=ledger_path.parents[1], debit_id=debit_id, attempt_id=attempt_id,
    )
    debit = dict(root_id=root_id, date=snapshot["date"], project=fs_security.canonical(project),
                 provider=owner_lease.canonical_provider(provider), model=model,
                 attempt_id=attempt_id, debit_id=debit_id,
                 ledger_path=str(ledger_path))
    token = _active_debit.set(debit)
    try:
        yield debit
    finally:
        _active_debit.reset(token)


def refund_daily_debit(debit):
    """Refund once per durable debit; unknown outcomes stay charged.

    ``debit_id`` is recorded by :func:`consume_daily_budget`, so two processes
    holding copies of the same debit cannot decrement the ledger twice and a
    retry after a crash is idempotent.  Legacy debit dicts without an id keep
    the old in-memory guard for compatibility with older callers.
    """
    ledger_path = debit.get("ledger_path")
    path = Path(str(ledger_path)) if ledger_path else daily_budget_path()
    if path is None:
        raise RuntimeError("DATA_ROOT_UNSET: daily budget refund unavailable")
    data_root = path.parents[1] if path.parent.name == "state" else None
    debit_id = str(debit.get("debit_id") or "").strip()
    with path_lock(path):
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(doc, dict) or doc.get("schema") != DAILY_BUDGET_SCHEMA:
            raise ValueError("Invalid daily budget ledger")
        entry = (doc.get("roots") or {}).get(debit["root_id"])
        if not entry or entry.get("date") != debit["date"]:
            return {"ok": True, "refunded": False, "reason": "stale_or_missing_entry"}
        debits = entry.get("debits") if isinstance(entry.get("debits"), dict) else {}
        record = debits.get(debit_id) if debit_id else None
        if debit.get("refunded") or (record is not None and record.get("refunded") is True):
            return {"ok": True, "refunded": False, "reason": "already_refunded"}
        if debit_id and record is None and debits:
            # The ledger knows debits for this entry but not this id: never
            # apply a foreign/stale debit to the wrong day or root.
            return {"ok": False, "refunded": False, "reason": "unknown_debit_id"}
        if int(entry.get("used") or 0) < 1:
            raise ValueError("Invalid daily budget ledger: used < 1")
        entry["used"] = int(entry["used"]) - 1
        if record is not None:
            record["refunded"] = True
            record["refunded_at"] = utc_now()
        entry["updated_at"] = doc["updated_at"] = utc_now()
        atomic_write_json(path, doc)
        debit["refunded"] = True
    append_tier_audit(dict(debit, decision="AUTO_REFUND"), data_root=data_root)
    return {"ok": True, "refunded": True, "used": int(entry["used"])}


def _is_sensitive_or_escape_relpath(raw: str) -> bool:
    text = str(raw or "").strip().replace("\\", "/")
    if not text:
        return True
    if text.startswith("/") or text.startswith("//") or re.match(r"^[A-Za-z]:", text):
        return True
    parts = [p for p in text.split("/") if p]
    if ".." in parts:
        return True
    return _sensitive(text)


def _has_dangerous_command(command_text: str | None) -> bool:
    if not command_text:
        return False
    return any(pat.search(command_text) for pat in _DANGEROUS_PATTERNS)


def _is_readonly_review_artifact(rel: str) -> bool:
    norm = str(rel or "").strip().replace("\\", "/")
    if not norm:
        return False
    ext = Path(norm).suffix.lower()
    return ext in READONLY_REVIEW_EXTENSIONS


def evaluate_tiered_authorization(
    *,
    project: Path | str,
    provider: str,
    model: str,
    operation_kind: str = "coding",
    inputs: list[str] | None = None,
    expected_artifacts: list[str] | None = None,
    command_text: str | None = None,
    external_network: bool = False,
    remote_push: bool = False,
    data_root: Path | str | None = None,
    broker_attempt: str | None = None,
) -> dict[str, Any]:
    op = str(operation_kind or "coding").strip().lower()
    if op == "readonly_tool":
        return {
            "tier": TIER_0,
            "auto_allowed": True,
            "reason_code": "OK",
            "reason_detail": "Read-only tool is always Tier 0 auto-allowed.",
            "consumes_budget": False,
            "trust_root": None,
            "daily_budget": None,
        }

    # High-risk checks force Tier 2 unconditionally.
    if external_network or remote_push or op == "high_risk" or _has_dangerous_command(command_text):
        return {
            "tier": TIER_2,
            "auto_allowed": False,
            "reason_code": "HIGH_RISK_OPERATION_REQUIRES_TTY",
            "reason_detail": "External network, remote push, or dangerous command requires interactive TTY.",
            "consumes_budget": False,
            "trust_root": None,
            "daily_budget": None,
        }

    for inp in inputs or []:
        if _is_sensitive_or_escape_relpath(inp):
            return {
                "tier": TIER_2,
                "auto_allowed": False,
                "reason_code": "HIGH_RISK_OPERATION_REQUIRES_TTY",
                "reason_detail": f"Sensitive or escaping input path requires interactive TTY: {inp!r}",
                "consumes_budget": False,
                "trust_root": None,
                "daily_budget": None,
            }

    for art in expected_artifacts or []:
        if _is_sensitive_or_escape_relpath(art) or fs_security.is_protected(art):
            return {
                "tier": TIER_2,
                "auto_allowed": False,
                "reason_code": "HIGH_RISK_OPERATION_REQUIRES_TTY",
                "reason_detail": f"Sensitive or protected output path requires interactive TTY: {art!r}",
                "consumes_budget": False,
                "trust_root": None,
                "daily_budget": None,
            }

    if op == "readonly_review" and expected_artifacts:
        if not all(_is_readonly_review_artifact(a) for a in expected_artifacts):
            op = "coding"

    matched_root, escape_code = match_trust_root(project, provider=None, data_root=data_root)
    if escape_code:
        return {
            "tier": TIER_2,
            "auto_allowed": False,
            "reason_code": escape_code,
            "reason_detail": f"Path escape detected ({escape_code}); refusing trust-root inheritance.",
            "consumes_budget": False,
            "trust_root": None,
            "daily_budget": None,
        }
    if matched_root is None:
        return {
            "tier": TIER_2,
            "auto_allowed": False,
            "reason_code": "OUTSIDE_TRUST_ROOT",
            "reason_detail": "Project is outside all verified trust-root directories.",
            "consumes_budget": False,
            "trust_root": None,
            "daily_budget": None,
        }

    canon_prov = owner_lease.canonical_provider(provider)
    allowed_provs = [owner_lease.canonical_provider(p) for p in (matched_root.get("allowed_providers") or [])]
    if canon_prov not in allowed_provs:
        return {
            "tier": TIER_2,
            "auto_allowed": False,
            "reason_code": "PROVIDER_NOT_IN_TRUST_ROOT",
            "reason_detail": f"Provider {canon_prov!r} is not enabled on trust-root {matched_root.get('root_dir')}.",
            "consumes_budget": False,
            "trust_root": matched_root,
            "daily_budget": None,
        }

    auto_models = [str(m).strip() for m in (matched_root.get("auto_allow_models") or []) if str(m).strip()]
    req_model = str(model or "").strip()
    if not req_model or req_model not in auto_models:
        return {
            "tier": TIER_2,
            "auto_allowed": False,
            "reason_code": "MODEL_REQUIRES_TIER2_TTY",
            "reason_detail": f"Model {req_model!r} is not in trust-root auto_allow_models ({auto_models}).",
            "consumes_budget": False,
            "trust_root": matched_root,
            "daily_budget": None,
        }

    if op == "readonly_review" and not matched_root.get("allow_tier0_readonly_review", True):
        return {
            "tier": TIER_2,
            "auto_allowed": False,
            "reason_code": "TIER0_DISABLED_BY_TRUST_ROOT",
            "reason_detail": "Tier 0 read-only review auto-allow is disabled on this trust-root.",
            "consumes_budget": False,
            "trust_root": matched_root,
            "daily_budget": None,
        }
    if op != "readonly_review" and not matched_root.get("allow_tier1_coding", True):
        return {
            "tier": TIER_2,
            "auto_allowed": False,
            "reason_code": "TIER1_DISABLED_BY_TRUST_ROOT",
            "reason_detail": "Tier 1 coding auto-allow is disabled on this trust-root.",
            "consumes_budget": False,
            "trust_root": matched_root,
            "daily_budget": None,
        }

    limit = int(matched_root.get("daily_auto_limit") or DEFAULT_DAILY_AUTO_LIMIT)
    budget = inspect_daily_budget(str(matched_root.get("root_id") or ""), limit, data_root=data_root)
    debit = _active_debit.get()
    already_debited = (
        debit is not None and debit["date"] == budget["date"]
        and debit["root_id"] == matched_root.get("root_id")
        and debit["provider"] == canon_prov and debit["model"] == req_model
        and (debit["attempt_id"] == broker_attempt if broker_attempt is not None
             else debit["project"] == fs_security.canonical(project))
    )
    if budget["remaining"] <= 0 and not already_debited:
        return {
            "tier": TIER_2,
            "auto_allowed": False,
            "reason_code": "DAILY_AUTO_LIMIT_EXHAUSTED",
            "reason_detail": f"Daily auto-allow limit reached ({budget['used']}/{budget['limit']}).",
            "consumes_budget": False,
            "trust_root": matched_root,
            "daily_budget": budget,
        }

    tier = TIER_0 if op == "readonly_review" else TIER_1
    return {
        "tier": tier,
        "auto_allowed": True,
        "reason_code": "OK",
        "reason_detail": f"Admitted via {tier} under trust-root {matched_root.get('root_dir')}.",
        "consumes_budget": True,
        "trust_root": matched_root,
        "daily_budget": budget,
    }


def inherited_project_policy(project: Path | str, *, data_root: Path | str | None = None) -> dict[str, Any] | None:
    matched, escape_code = match_trust_root(project, provider=None, data_root=data_root)
    if escape_code or matched is None:
        return None
    proj = Path(project).resolve()
    models = list(matched.get("auto_allow_models") or [])
    block: dict[str, Any] = {
        "enabled": True,
        "project_id": str(proj),
        "inherited_from_trust_root": matched.get("root_id"),
    }
    for prov in matched.get("allowed_providers") or []:
        canon = owner_lease.canonical_provider(prov)
        fam = "antigravity" if canon == "antigravity-cli" else canon
        block[fam] = {
            "enabled": True,
            "auth_status": "logged_in",
            "subscription_status": "available",
            "models": list(models),
            **({"reasoning_efforts": ["low", "medium", "high"]} if fam == "codex" else {}),
        }
    return {
        "known": True,
        "explicit": False,
        "inherited_from_trust_root": True,
        "trust_root": matched,
        "key": proj.name,
        "block": block,
        "defaults": {},
        "layers": [{"source": f"trust_root:{matched.get('root_id')}", "document": {}, "block": block, "key": proj.name}],
        "document": {},
        "source": f"trust_root:{matched.get('root_id')}",
    }


def _extract_model_from_argv(argv: Any) -> str:
    if not isinstance(argv, (list, tuple)):
        return ""
    items = [str(x) for x in argv]
    for idx, tok in enumerate(items):
        if tok in ("--model", "-m") and idx + 1 < len(items):
            return items[idx + 1].strip()
        if tok.startswith("--model="):
            return tok.split("=", 1)[1].strip()
    return ""


def verify_broker_auto_allow(request: dict[str, Any], *, data_root: Path | str | None = None) -> dict[str, Any] | None:
    if not isinstance(request, dict):
        return None
    cwd = request.get("cwd")
    provider = request.get("client_id") or request.get("adapter_id")
    if not cwd or not provider:
        return None
    model = str(request.get("model") or _extract_model_from_argv(request.get("argv")) or "").strip()
    if not model:
        return None
    argv_list = request.get("argv") or []
    command_text = " ".join(str(x) for x in argv_list) if isinstance(argv_list, (list, tuple)) else ""
    op_kind = str(request.get("operation_kind") or "coding").strip().lower()
    expected_artifacts = request.get("expected_artifacts")
    if not isinstance(expected_artifacts, list):
        expected_artifacts = None

    decision = evaluate_tiered_authorization(
        project=str(cwd),
        provider=str(provider),
        model=model,
        operation_kind=op_kind,
        expected_artifacts=expected_artifacts,
        command_text=command_text,
        broker_attempt=str(request.get("attempt_id") or ""),
        data_root=data_root,
    )
    if not decision.get("auto_allowed"):
        return None
    append_tier_audit({
        "decision": "BROKER_AUTO_ALLOW",
        "tier": decision["tier"],
        "root_id": (decision.get("trust_root") or {}).get("root_id"),
        "cwd": str(cwd),
        "provider": owner_lease.canonical_provider(str(provider)),
        "model": model,
        "operation_kind": op_kind,
        "attempt_id": request.get("attempt_id"),
    }, data_root=data_root)
    return decision


__all__ = [
    "DAILY_BUDGET_SCHEMA",
    "DEFAULT_AUTO_ALLOW_MODELS",
    "DEFAULT_DAILY_AUTO_LIMIT",
    "MAX_DAILY_AUTO_LIMIT",
    "TIER_0",
    "TIER_1",
    "TIER_2",
    "TIER_AUDIT_SCHEMA",
    "TRUST_ROOT_SCHEMA",
    "TRUST_ROOT_STORE_SCHEMA",
    "add_trust_root",
    "append_tier_audit",
    "audit_log_path",
    "consume_daily_budget",
    "daily_budget_path",
    "default_models_for_providers",
    "evaluate_tiered_authorization",
    "inherited_project_policy",
    "inspect_daily_budget",
    "list_trust_roots",
    "match_trust_root",
    "remove_trust_root",
    "trust_roots_path",
    "verify_broker_auto_allow",
]
