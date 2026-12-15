"""Server-computed Authority Snapshot for R17 E04.

Why this module exists
======================

Before E04 the MCP host built ``authority`` from a caller-supplied boolean and
minted a random ``mcp-epoch-*`` value, then compared that value with a second
copy of itself.  Two equal random strings prove nothing about an owner
approval.  The snapshot below is computed from facts the host can verify:

* the sealed host-trust manifest / Ed25519 authority key (identity),
* the signed trust-root store or the signed owner-lease store (permission),
* the daily auto-allow ledger and the project quota ledger (quota),
* the exact project / provider / model / channel / attempt binding.

The snapshot is **not** a new authorization system.  It reuses the existing
``agenthub_workers.host_trust`` keys, the signed ``trust_roots.json`` /
``owner_leases.json`` stores and the existing daily budget ledger.  It never
creates a second grant store and never approves anything by itself: a snapshot
is only evidence that those existing gates admitted the exact binding.

The approval epoch is a *binding token*, not a capability.  It encodes the
grant id (lease id or trust-root id), the grant timestamps, host identity and
the full request binding, plus a digest.  ``verify_authority_snapshot``
re-resolves the live grant at execution time, so a copied epoch from another
project/model/channel/attempt, an expired lease or a revoked trust root is
rejected even when the string itself is well formed.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agenthub_workers import (fs_security, host_trust, owner_lease,
                              provider_verification, trust_policy)

from .contracts import ContractValidationError

SNAPSHOT_SCHEMA = "agenthub.authority-snapshot/1"
EPOCH_SCHEMA = "agenthub.approval-epoch/1"
EPOCH_PREFIX = "ahae1."

# A snapshot is meant to be consumed by the dispatch it was minted for.  A
# stale prepare (abandoned tab, paused host) must not stay executable forever.
MAX_SNAPSHOT_AGE_SECONDS = 15 * 60

AUTH_SOURCES = ("trust_root", "owner_lease", "test_only", "none")

# Stable, additive reason codes.  They are also listed in
# ``contracts.ORCHESTRATION_REASONS`` so results can carry them.
AUTHORITY_SNAPSHOT_REQUIRED = "AUTHORITY_SNAPSHOT_REQUIRED"
AUTHORITY_SNAPSHOT_INVALID = "AUTHORITY_SNAPSHOT_INVALID"
AUTHORITY_SNAPSHOT_MISMATCH = "AUTHORITY_SNAPSHOT_MISMATCH"
AUTHORITY_SNAPSHOT_STALE = "AUTHORITY_SNAPSHOT_STALE"
AUTHORITY_UNAVAILABLE = "AUTHORITY_UNAVAILABLE"
APPROVAL_EPOCH_REQUIRED = "APPROVAL_EPOCH_REQUIRED"

_EPOCH_RE = re.compile(r"^ahae1\.[A-Za-z0-9_-]+\.[0-9a-f]{32}$")


class AuthoritySnapshotError(ContractValidationError):
    """Authority snapshot verification failed with a stable reason code."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def canonical_project(project: Path | str) -> str:
    """Resolved project path used for every binding comparison."""
    return str(Path(project).resolve())


def _same_path(left: Any, right: Any) -> bool:
    try:
        return (os.path.normcase(str(Path(str(left)).resolve()))
                == os.path.normcase(str(Path(str(right)).resolve())))
    except (OSError, ValueError):
        return False


def _seal(snapshot: dict[str, Any]) -> dict[str, Any]:
    body = {k: v for k, v in snapshot.items() if k != "digest"}
    body["digest"] = _digest(body)
    return body


def snapshot_digest(snapshot: dict[str, Any]) -> str | None:
    value = snapshot.get("digest") if isinstance(snapshot, dict) else None
    return value if isinstance(value, str) else None


def _empty_quota_state() -> str:
    return "UNKNOWN"


def _root_grant(root: dict[str, Any], daily_budget: dict[str, Any] | None,
                tier: str | None) -> dict[str, Any]:
    return {
        "source": "trust_root",
        "grant_id": str(root.get("root_id") or ""),
        "grant_created": root.get("created_at"),
        "grant_expires": None,
        "daily_auto_limit": int(root.get("daily_auto_limit") or trust_policy.DEFAULT_DAILY_AUTO_LIMIT),
        "daily_budget": daily_budget,
        "auth_tier": tier,
        "root_dir": root.get("root_dir"),
        "allowed_providers": list(root.get("allowed_providers") or []),
        "auto_allow_models": list(root.get("auto_allow_models") or []),
    }


def _trust_root_permission(
    *, project: Path, provider: str, model_id: str, operation_kind: str,
    inputs: list[str], expected_artifacts: list[str],
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Permission-only re-check (no daily debit state) used at verification."""
    root, escape = trust_policy.match_trust_root(project, provider=None)
    if escape:
        return None, {"code": escape, "detail": "path escape detected"}
    if root is None:
        return None, {"code": "OUTSIDE_TRUST_ROOT", "detail": "project outside all verified trust roots"}
    if not root.get("root_id"):
        return None, {"code": "TRUST_ROOT_INVALID", "detail": "trust root without root_id"}
    allowed = [owner_lease.canonical_provider(p) for p in (root.get("allowed_providers") or [])]
    if owner_lease.canonical_provider(provider) not in allowed:
        return None, {"code": "PROVIDER_NOT_IN_TRUST_ROOT", "detail": provider}
    models = [str(m).strip() for m in (root.get("auto_allow_models") or []) if str(m).strip()]
    if not model_id or model_id not in models:
        return None, {"code": "MODEL_REQUIRES_TIER2_TTY", "detail": model_id}
    op = str(operation_kind or "coding").strip().lower()
    if op == "readonly_review":
        if not root.get("allow_tier0_readonly_review", True):
            return None, {"code": "TIER0_DISABLED_BY_TRUST_ROOT", "detail": ""}
        tier = trust_policy.TIER_0
    else:
        if not root.get("allow_tier1_coding", True):
            return None, {"code": "TIER1_DISABLED_BY_TRUST_ROOT", "detail": ""}
        tier = trust_policy.TIER_1
    for name in list(inputs or []) + list(expected_artifacts or []):
        if trust_policy._is_sensitive_or_escape_relpath(name):
            return None, {"code": "HIGH_RISK_OPERATION_REQUIRES_TTY", "detail": name}
    for name in expected_artifacts or []:
        if fs_security.is_protected(name):
            return None, {"code": "HIGH_RISK_OPERATION_REQUIRES_TTY", "detail": name}
    limit = int(root.get("daily_auto_limit") or trust_policy.DEFAULT_DAILY_AUTO_LIMIT)
    budget = trust_policy.inspect_daily_budget(str(root["root_id"]), limit)
    return _root_grant(root, budget, tier), {"code": "OK", "detail": ""}


def _grant_from_trust_root(
    *, project: Path, provider: str, model_id: str, operation_kind: str,
    inputs: list[str], expected_artifacts: list[str], require_budget: bool = True,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    if not require_budget:
        return _trust_root_permission(
            project=project, provider=provider, model_id=model_id,
            operation_kind=operation_kind, inputs=inputs,
            expected_artifacts=expected_artifacts)
    evaluation = trust_policy.evaluate_tiered_authorization(
        project=project, provider=provider, model=model_id,
        operation_kind=operation_kind, inputs=inputs,
        expected_artifacts=expected_artifacts,
    )
    if not evaluation.get("auto_allowed") or not evaluation.get("trust_root"):
        return None, {"code": str(evaluation.get("reason_code") or "OUTSIDE_TRUST_ROOT"),
                      "detail": str(evaluation.get("reason_detail") or "")}
    root = evaluation["trust_root"]
    if not root.get("root_id"):
        return None, {"code": "TRUST_ROOT_INVALID", "detail": "trust root without root_id"}
    return _root_grant(root, evaluation.get("daily_budget"),
                       str(evaluation.get("tier") or "")), {"code": "OK", "detail": ""}


def _grant_from_owner_lease(*, project: Path, provider: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    lease = owner_lease.verify_active_lease(cwd=project, provider=provider)
    if not lease:
        return None, {"code": "OWNER_LEASE_REQUIRED",
                      "detail": "no active signed owner lease covers this project/provider"}
    lease_id = str(lease.get("lease_id") or "")
    if not lease_id:
        return None, {"code": "OWNER_LEASE_INVALID", "detail": "lease without lease_id"}
    return {
        "source": "owner_lease",
        "grant_id": lease_id,
        "grant_created": lease.get("issued_at"),
        "grant_expires": lease.get("expires_at"),
        "daily_auto_limit": None,
        "daily_budget": None,
        "auth_tier": "EXPLICIT_LEASE",
        "root_dir": lease.get("project_root"),
        "allowed_providers": list(lease.get("allowed_providers") or []),
        "auto_allow_models": [],
    }, {"code": "OK", "detail": ""}


def _quota_facts(
    *, project: Path, provider: str, grant: dict[str, Any] | None,
) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    """Return (quota_state, launch_budget, blocker)."""
    launch = provider_verification.budget(project, provider)
    remaining = launch.get("remaining")
    known_positive = type(remaining) is int and remaining >= 1
    if grant is None:
        return "UNKNOWN", launch, {"code": "QUOTA_UNKNOWN", "detail": "no authoritative grant"}
    if grant["source"] == "trust_root":
        daily = grant.get("daily_budget") or {}
        daily_remaining = daily.get("remaining")
        if type(daily_remaining) is not int:
            return "UNKNOWN", launch, {"code": "QUOTA_UNKNOWN", "detail": "daily budget unreadable"}
        if daily_remaining <= 0:
            return "DENIED", launch, {"code": "DAILY_AUTO_LIMIT_EXHAUSTED",
                                      "detail": "daily auto-allow budget exhausted"}
        # The trust-root grant is the daily budget; the local launch bucket is
        # seeded on demand by the existing L01 gate.  It must not be *unknown*
        # for a claim of known quota, but a zero bucket is refillable under a
        # verified trust root and is therefore not a denial by itself.
        if remaining is not None and type(remaining) is not int:
            return "UNKNOWN", launch, {"code": "QUOTA_UNKNOWN", "detail": "launch budget unreadable"}
        return "VERIFIED", launch, None
    # Owner lease: the local launch budget is the authority; unknown means
    # unknown, never "assume one".
    if known_positive:
        return "VERIFIED", launch, None
    if remaining is None:
        return "UNKNOWN", launch, {"code": "QUOTA_UNKNOWN", "detail": "launch budget unknown"}
    return "DENIED", launch, {"code": "LAUNCH_BUDGET_EXHAUSTED",
                              "detail": "launch budget has no remaining launches"}


def _host_facts(trust: dict[str, Any]) -> dict[str, Any]:
    return {
        "trust_profile": trust.get("trust_profile"),
        "execution_mode": trust.get("execution_mode"),
        "host_instance_id": trust.get("host_instance_id"),
        "authority_key_id": trust.get("authority_key_id"),
        "backend_id": trust.get("backend_id"),
        "key_provider_kind": trust.get("key_provider_kind"),
        "host_sid": trust.get("host_sid"),
    }


def _epoch_payload(
    *,
    source: str,
    grant: dict[str, Any],
    project_root: str,
    provider: str,
    model_id: str,
    service_id: str | None,
    operation_kind: str,
    attempt_id: str,
    host: dict[str, Any],
    issued_at: str,
) -> dict[str, Any]:
    return {
        "schema": EPOCH_SCHEMA,
        "source": source,
        "grant_id": grant["grant_id"],
        "grant_created": grant.get("grant_created"),
        "grant_expires": grant.get("grant_expires"),
        "project": project_root,
        "provider": provider,
        "model": model_id,
        "service": service_id,
        "operation": operation_kind,
        "attempt": attempt_id,
        "host_instance_id": host.get("host_instance_id"),
        "authority_key_id": host.get("authority_key_id"),
        "issued_at": issued_at,
    }


# Lightweight attempts are host-process scoped. A restarted host must rebuild
# the snapshot from its live grant. Durable N02 jobs keep their own N02 epoch.
_EPOCH_KEY = secrets.token_bytes(32)


def _epoch_mac(body):
    return hmac.new(_EPOCH_KEY, _canonical(body), hashlib.sha256).hexdigest()[:32]


def mint_approval_epoch(payload: dict[str, Any]) -> str:
    """Encode a grant-bound epoch.  Deterministic for identical bindings."""
    body = {k: v for k, v in payload.items() if k != "digest"}
    digest = _epoch_mac(body)
    body["digest"] = digest
    return EPOCH_PREFIX + _b64url(_canonical(body)) + "." + digest


def parse_approval_epoch(epoch: Any) -> dict[str, Any]:
    if not isinstance(epoch, str) or not _EPOCH_RE.fullmatch(epoch):
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_INVALID,
                                     "approval epoch is not a host-minted authority token")
    prefix, encoded, digest = epoch.split(".", 2)
    del prefix
    try:
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_INVALID, "approval epoch payload invalid")
    if not isinstance(payload, dict):
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_INVALID, "approval epoch payload must be an object")
    body = {k: v for k, v in payload.items() if k != "digest"}
    if payload.get("digest") != digest or not hmac.compare_digest(_epoch_mac(body), digest):
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_INVALID, "approval epoch digest mismatch")
    if body.get("schema") != EPOCH_SCHEMA:
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_INVALID, "approval epoch schema unsupported")
    return body


def _snapshot_body(
    *,
    project_root: str,
    provider: str,
    model_id: str,
    service_id: str | None,
    operation_kind: str,
    attempt_id: str,
    execution_tier: str,
    permission_state: str,
    identity_state: str,
    quota_state: str,
    auth_source: str,
    trusted: bool,
    approval_epoch: str | None,
    grant: dict[str, Any] | None,
    host: dict[str, Any],
    launch_budget: dict[str, Any] | None,
    daily_budget: dict[str, Any] | None,
    blocker: dict[str, Any] | None,
    issued_at: str,
) -> dict[str, Any]:
    return _seal({
        "schema": SNAPSHOT_SCHEMA,
        "project_root": project_root,
        "provider": provider,
        "model_id": model_id,
        "service_id": service_id,
        "operation_kind": operation_kind,
        "attempt_id": attempt_id,
        "execution_tier": execution_tier,
        "permission_state": permission_state,
        "identity_state": identity_state,
        "quota_state": quota_state,
        "auth_source": auth_source,
        "trusted": bool(trusted),
        "approval_epoch": approval_epoch,
        "grant": grant,
        "host": host,
        "launch_budget": launch_budget,
        "daily_budget": daily_budget,
        "blocker": blocker,
        "issued_at": issued_at,
    })


def build_authority_snapshot(
    project: Path | str,
    *,
    provider: str,
    model_id: str,
    decision: dict[str, Any] | None = None,
    service_id: str | None = None,
    operation_kind: str = "coding",
    attempt_id: str,
    execution_tier: str = "LOCAL_TRUSTED_OWNER",
    inputs: list[str] | None = None,
    expected_artifacts: list[str] | None = None,
    test_only: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute the authoritative snapshot for one exact attempt binding.

    ``decision`` is the existing unified gate output
    (``provider_cli.inspect_project_authorization``).  It is *not* trusted on
    its own: for every non-test snapshot the signed grant behind
    ``auth_source`` is re-resolved here.  A fabricated ``authorized=True``
    document without a live trust root or signed lease yields DENIED.
    """
    clock = now or _utc_now()
    issued_at = _iso(clock)
    project_root = canonical_project(project)
    canon_provider = owner_lease.canonical_provider(provider)
    decision = decision if isinstance(decision, dict) else {}
    requested_tier = str(execution_tier or "LOCAL_TRUSTED_OWNER").upper()
    effective_test = bool(test_only or requested_tier == "TEST_ONLY")

    if effective_test:
        authorized = decision.get("authorized") is True
        return _snapshot_body(
            project_root=project_root, provider=canon_provider, model_id=model_id,
            service_id=service_id, operation_kind=operation_kind, attempt_id=attempt_id,
            execution_tier="TEST_ONLY",
            permission_state="VERIFIED" if authorized else "DENIED",
            identity_state="VERIFIED" if authorized else "UNKNOWN",
            quota_state="VERIFIED" if authorized else "UNKNOWN",
            auth_source="test_only", trusted=False,
            approval_epoch=None, grant=None, host={},
            launch_budget=decision.get("budget") if isinstance(decision.get("budget"), dict) else None,
            daily_budget=decision.get("daily_budget") if isinstance(decision.get("daily_budget"), dict) else None,
            blocker=None if authorized else {"code": str(decision.get("reason_code") or "PERMISSION_DENIED"),
                                             "detail": "test-only gate denied"},
            issued_at=issued_at,
        )

    trust = host_trust.verify_host_trust(None, provider=provider)
    host = _host_facts(trust) if trust.get("ok") else {}
    if not trust.get("ok"):
        return _snapshot_body(
            project_root=project_root, provider=canon_provider, model_id=model_id,
            service_id=service_id, operation_kind=operation_kind, attempt_id=attempt_id,
            execution_tier=requested_tier,
            permission_state="DENIED", identity_state="DENIED", quota_state=_empty_quota_state(),
            auth_source="none", trusted=False, approval_epoch=None, grant=None, host={},
            launch_budget=None, daily_budget=None,
            blocker={"code": str(trust.get("code") or "HOST_TRUST_NOT_PROVISIONED"),
                     "detail": str(trust.get("detail") or "")},
            issued_at=issued_at,
        )

    if decision.get("authorized") is not True:
        blocker = {"code": str(decision.get("reason_code") or "PERMISSION_DENIED"),
                   "detail": "unified authorization gate denied"}
        return _snapshot_body(
            project_root=project_root, provider=canon_provider, model_id=model_id,
            service_id=service_id, operation_kind=operation_kind, attempt_id=attempt_id,
            execution_tier=requested_tier,
            permission_state="DENIED", identity_state="VERIFIED", quota_state=_empty_quota_state(),
            auth_source="none", trusted=False, approval_epoch=None, grant=None, host=host,
            launch_budget=None, daily_budget=None, blocker=blocker, issued_at=issued_at,
        )

    source_hint = str(decision.get("auth_source") or "").strip()
    order = ("owner_lease", "trust_root") if source_hint == "owner_lease" else ("trust_root", "owner_lease")
    grant: dict[str, Any] | None = None
    grant_error: dict[str, Any] | None = None
    for source in order:
        if source == "trust_root":
            candidate, error = _grant_from_trust_root(
                project=Path(project_root), provider=canon_provider, model_id=model_id,
                operation_kind=operation_kind, inputs=list(inputs or []),
                expected_artifacts=list(expected_artifacts or []))
        else:
            candidate, error = _grant_from_owner_lease(project=Path(project_root),
                                                       provider=canon_provider)
        if candidate is not None:
            grant, grant_error = candidate, None
            break
        grant_error = grant_error or error

    if grant is None:
        blocker = grant_error or {"code": "AUTHORITY_UNAVAILABLE", "detail": "no live grant"}
        return _snapshot_body(
            project_root=project_root, provider=canon_provider, model_id=model_id,
            service_id=service_id, operation_kind=operation_kind, attempt_id=attempt_id,
            execution_tier=requested_tier,
            permission_state="DENIED", identity_state="VERIFIED", quota_state=_empty_quota_state(),
            auth_source="none", trusted=False, approval_epoch=None, grant=None, host=host,
            launch_budget=None, daily_budget=None, blocker=blocker, issued_at=issued_at,
        )

    # Owner-lease permission also depends on the unified gate's policy/worker
    # facts; trust-root permission was re-derived above from the signed store.
    if grant["source"] == "owner_lease":
        for key, code in (("policy_ok", "PROJECT_POLICY_NOT_AUTHORIZED"),
                          ("worker_ok", "WORKER_PROFILE_NOT_AUTHORIZED"),
                          ("prereq_ok", "QUICKSTART_REQUIRED"),
                          ("prerequisites_ok", "QUICKSTART_REQUIRED")):
            value = decision.get(key)
            if value is False:
                return _snapshot_body(
                    project_root=project_root, provider=canon_provider, model_id=model_id,
                    service_id=service_id, operation_kind=operation_kind, attempt_id=attempt_id,
                    execution_tier=requested_tier,
                    permission_state="DENIED", identity_state="VERIFIED",
                    quota_state=_empty_quota_state(), auth_source="none", trusted=False,
                    approval_epoch=None, grant=None, host=host, launch_budget=None,
                    daily_budget=None, blocker={"code": code, "detail": "unified gate refused"},
                    issued_at=issued_at,
                )

    try:
        quota_state, launch_budget, quota_blocker = _quota_facts(
            project=Path(project_root), provider=canon_provider, grant=grant)
    except Exception as exc:  # noqa: BLE001 - unknown quota must fail closed
        quota_state, launch_budget = "UNKNOWN", None
        quota_blocker = {"code": "QUOTA_UNKNOWN",
                         "detail": f"quota ledger unreadable: {type(exc).__name__}"}
    if quota_blocker is not None or quota_state != "VERIFIED":
        return _snapshot_body(
            project_root=project_root, provider=canon_provider, model_id=model_id,
            service_id=service_id, operation_kind=operation_kind, attempt_id=attempt_id,
            execution_tier=requested_tier,
            permission_state="DENIED" if quota_state == "DENIED" else "UNKNOWN",
            identity_state="VERIFIED", quota_state=quota_state,
            auth_source=grant["source"], trusted=False, approval_epoch=None,
            grant=grant, host=host, launch_budget=launch_budget,
            daily_budget=grant.get("daily_budget"),
            blocker=quota_blocker, issued_at=issued_at,
        )

    payload = _epoch_payload(
        source=grant["source"], grant=grant, project_root=project_root,
        provider=canon_provider, model_id=model_id, service_id=service_id,
        operation_kind=operation_kind, attempt_id=attempt_id, host=host,
        issued_at=issued_at,
    )
    return _snapshot_body(
        project_root=project_root, provider=canon_provider, model_id=model_id,
        service_id=service_id, operation_kind=operation_kind, attempt_id=attempt_id,
        execution_tier=requested_tier,
        permission_state="VERIFIED", identity_state="VERIFIED", quota_state="VERIFIED",
        auth_source=grant["source"], trusted=True,
        approval_epoch=mint_approval_epoch(payload), grant=grant, host=host,
        launch_budget=launch_budget, daily_budget=grant.get("daily_budget"),
        blocker=None, issued_at=issued_at,
    )


def contract_authority(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Project the snapshot into the five-field task ``authority`` block."""
    return {
        "permission_state": snapshot.get("permission_state") or "UNKNOWN",
        "identity_state": snapshot.get("identity_state") or "UNKNOWN",
        "quota_state": snapshot.get("quota_state") or "UNKNOWN",
        "execution_tier": snapshot.get("execution_tier") or "TEST_ONLY",
        "approval_epoch": snapshot.get("approval_epoch"),
    }


def authority_block(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Non-secret provenance block safe to embed in MCP output/results."""
    grant = snapshot.get("grant") or {}
    return {
        "schema": snapshot.get("schema"),
        "digest": snapshot.get("digest"),
        "auth_source": snapshot.get("auth_source"),
        "auth_tier": grant.get("auth_tier"),
        "grant_id": grant.get("grant_id"),
        "grant_expires": grant.get("grant_expires"),
        "permission_state": snapshot.get("permission_state"),
        "identity_state": snapshot.get("identity_state"),
        "quota_state": snapshot.get("quota_state"),
        "execution_tier": snapshot.get("execution_tier"),
        "approval_epoch": snapshot.get("approval_epoch"),
        "blocker": snapshot.get("blocker"),
        "issued_at": snapshot.get("issued_at"),
        "model_id": snapshot.get("model_id"),
        "service_id": snapshot.get("service_id"),
    }


def verify_authority_snapshot(
    snapshot: Any,
    *,
    project: Path | str,
    provider: str,
    model_id: str,
    service_id: str | None,
    operation_kind: str,
    attempt_id: str,
    execution_tier: str = "LOCAL_TRUSTED_OWNER",
    inputs: list[str] | None = None,
    expected_artifacts: list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Re-verify a snapshot against live host facts for the exact binding.

    Raises :class:`AuthoritySnapshotError` on any mismatch.  This is the only
    place a snapshot becomes an execution capability.
    """
    if not isinstance(snapshot, dict):
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_REQUIRED, "authority snapshot missing")
    if snapshot.get("schema") != SNAPSHOT_SCHEMA:
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_INVALID, "unsupported authority snapshot schema")
    body = {k: v for k, v in snapshot.items() if k != "digest"}
    if snapshot.get("digest") != _digest(body):
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_INVALID, "authority snapshot digest mismatch")

    expected = {
        "project_root": canonical_project(project),
        "provider": owner_lease.canonical_provider(provider),
        "model_id": model_id,
        "service_id": service_id,
        "operation_kind": operation_kind,
        "attempt_id": attempt_id,
        "execution_tier": str(execution_tier).upper(),
    }
    for key, value in expected.items():
        actual = snapshot.get(key)
        if key == "project_root":
            if not _same_path(actual, value):
                raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_MISMATCH,
                                             "snapshot belongs to another project")
        elif actual != value:
            raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_MISMATCH,
                                         f"snapshot {key} mismatch")

    if snapshot.get("permission_state") != "VERIFIED":
        blocker = snapshot.get("blocker") or {}
        raise AuthoritySnapshotError(str(blocker.get("code") or "PERMISSION_DENIED"),
                                     str(blocker.get("detail") or "authority snapshot denied"))
    if (snapshot.get("execution_tier") != "TEST_ONLY"
            and snapshot.get("trusted") is not True):
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_INVALID,
                                     "verified snapshot must be trusted")

    if snapshot.get("execution_tier") == "TEST_ONLY":
        if snapshot.get("trusted") is not False:
            raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_INVALID,
                                         "test-only snapshot must stay untrusted")
        return dict(snapshot)

    epoch = snapshot.get("approval_epoch")
    if not isinstance(epoch, str) or not epoch.strip():
        raise AuthoritySnapshotError(APPROVAL_EPOCH_REQUIRED, "verified snapshot requires an approval epoch")
    epoch_body = parse_approval_epoch(epoch)
    for key, value in (("project", expected["project_root"]),
                       ("provider", expected["provider"]),
                       ("model", model_id),
                       ("service", service_id),
                       ("operation", operation_kind),
                       ("attempt", attempt_id)):
        if epoch_body.get(key) != value:
            raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_MISMATCH,
                                         f"approval epoch {key} mismatch")

    trust = host_trust.verify_host_trust(None, provider=provider)
    if not trust.get("ok"):
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_STALE,
                                     f"host trust no longer valid: {trust.get('code')}")
    host = _host_facts(trust)
    if (epoch_body.get("host_instance_id") != host.get("host_instance_id")
            or epoch_body.get("authority_key_id") != host.get("authority_key_id")):
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_STALE,
                                     "host identity or authority key changed since snapshot")

    grant = snapshot.get("grant") or {}
    source = snapshot.get("auth_source")
    if (epoch_body.get("source") != source or grant.get("source") != source
            or epoch_body.get("issued_at") != snapshot.get("issued_at")
            or any(epoch_body.get(k) != grant.get(k)
                   for k in ("grant_id", "grant_created", "grant_expires"))):
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_MISMATCH, "grant binding changed")
    live_grant: dict[str, Any] | None = None
    if source == "trust_root":
        live_grant, error = _grant_from_trust_root(
            project=Path(expected["project_root"]), provider=expected["provider"],
            model_id=model_id, operation_kind=operation_kind,
            inputs=list(inputs or []), expected_artifacts=list(expected_artifacts or []),
            require_budget=False)
        if live_grant is None or live_grant.get("grant_id") != grant.get("grant_id"):
            raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_STALE,
                                         f"trust-root grant no longer valid: {error.get('code') if error else ''}")
    elif source == "owner_lease":
        live_lease = owner_lease.verify_active_lease(cwd=project, provider=provider)
        if not live_lease or live_lease.get("lease_id") != grant.get("grant_id"):
            raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_STALE,
                                         "owner lease expired, revoked or replaced")
    else:
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_INVALID, f"unknown auth_source {source!r}")

    # Quota is a live fact too: a snapshot minted while a budget was available
    # must not keep claiming VERIFIED after the ledger was exhausted.
    try:
        quota_state, _, quota_blocker = _quota_facts(
            project=Path(expected["project_root"]), provider=expected["provider"],
            grant=live_grant if source == "trust_root" else {"source": "owner_lease"})
    except Exception as exc:  # noqa: BLE001 - unreadable quota is not a pass
        raise AuthoritySnapshotError(
            AUTHORITY_SNAPSHOT_STALE,
            f"quota ledger unreadable: {type(exc).__name__}") from exc
    if quota_state != "VERIFIED":
        raise AuthoritySnapshotError(
            AUTHORITY_SNAPSHOT_STALE,
            "quota no longer verified: %s" % ((quota_blocker or {}).get("code") or quota_state))

    issued = parse_timestamp(snapshot.get("issued_at"))
    if issued is None:
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_INVALID, "snapshot issued_at invalid")
    age = ((now or _utc_now()) - issued).total_seconds()
    if age < 0 or age > MAX_SNAPSHOT_AGE_SECONDS:
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_STALE,
                                     f"snapshot outside validity window: {age:.0f}s")
    expires = parse_timestamp(grant.get("grant_expires"))
    if expires is not None and (now or _utc_now()) >= expires:
        raise AuthoritySnapshotError(AUTHORITY_SNAPSHOT_STALE, "approval grant expired")
    return dict(snapshot)


__all__ = [
    "APPROVAL_EPOCH_REQUIRED",
    "AUTH_SOURCES",
    "AUTHORITY_SNAPSHOT_INVALID",
    "AUTHORITY_SNAPSHOT_MISMATCH",
    "AUTHORITY_SNAPSHOT_REQUIRED",
    "AUTHORITY_SNAPSHOT_STALE",
    "AUTHORITY_UNAVAILABLE",
    "AuthoritySnapshotError",
    "EPOCH_SCHEMA",
    "MAX_SNAPSHOT_AGE_SECONDS",
    "SNAPSHOT_SCHEMA",
    "authority_block",
    "build_authority_snapshot",
    "canonical_project",
    "contract_authority",
    "mint_approval_epoch",
    "parse_approval_epoch",
    "parse_timestamp",
    "snapshot_digest",
    "verify_authority_snapshot",
]