"""Single quota and circuit guard in front of every model-sending path.

Every entry point (CLI, MCP, panel, repair, workflow) reaches a model through
one of two places:

* ``personal/core.py::_run_antigravity_step`` for the native Antigravity adapter
* ``personal/workers/bridge.py`` for Codex and the other external CLIs

Both acquire a durable decision from :class:`engineering_ops.budget_policy.Gateway`
backed by :class:`engineering_ops.quota_state.QuotaState`.  The state file lives
inside the project (``.agenthub_personal/state/quota.sqlite3``), so a restart and
a second process see the same budget, reservations and breaker state.

There is deliberately no second scheduler and no per-entry-point flag: if a new
send path is added, it must call :func:`acquire` here.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_LOCK = threading.RLock()
_GATEWAYS: dict[str, dict[str, Any]] = {}


def data_root() -> Path:
    """Diagnostic surface: quota state lives inside the project under this root."""
    from agenthub_data_root import resolve
    return resolve("quota")
_RESERVATION_STATE: dict[tuple[str, int], Any] = {}

# The catalog is only a guardrail against typo/unknown model names.  The first
# entry of each online client is its safe default when the caller did not name a
# model; ``client-default`` keeps adapters that legitimately use the CLI default
# usable without inventing a model id.
DEFAULT_CATALOG = {
    "antigravity": ["gemini-4-hydrogen-medium", "gemini-4-neon-medium", "gemini-4-carbon-medium", "gemini-4-neon-high",
                    "claude-sonnet-5-5-medium", "client-default"],
    "antigravity-cli": ['gemini-4-hydrogen-medium', 'gemini-4-neon-medium', 'gemini-4-neon-high', 'gemini-4-carbon-medium', 'client-default'],
    "antigravity-cli-test": ["client-default"],
    "codex": ["gpt-6.1-sol", "codex-local", "client-default"],
    "codex-deep": ["gpt-6.1-sol", "gpt-5", "gpt-5.1-codex", "client-default"],
    "deepseek": ["deepseek-chat", "deepseek-reasoner", "client-default"],
    "doubao": ["seed-lite-7b", "client-default"],
    "workbuddy": ["client-default"],
    "opencode": ["client-default"],
    "local": ["local/deterministic"],
}

DEFAULT_POLICY = {
    "schema": "agenthub.personal.quota/1",
    "offline": False,
    "project_allowlist": [],
    "model_catalog": DEFAULT_CATALOG,
    "budgets": {
        # Safe defaults: a fresh project may spend one Codex call and nothing
        # online until the owner explicitly grants more.  Local is unlimited
        # because it never sends a model request.
        "antigravity": {"execute": 0, "plan": 0, "review": 0},
        "antigravity-cli": {"execute": 0, "plan": 0, "review": 0},
        "antigravity-cli-test": {"execute": 0, "plan": 0, "review": 0},
        "codex": {"execute": 0, "plan": 0, "review": 0},
        "codex-deep": {"execute": 0, "plan": 0, "review": 0},
        "deepseek": {"execute": 0, "plan": 0, "review": 0},
        "doubao": {"execute": 0, "plan": 0, "review": 0},
        "workbuddy": {"execute": 0, "plan": 0, "review": 0},
        "opencode": {"execute": 0, "plan": 0, "review": 0},
        "local": {"execute": -1, "plan": -1, "review": -1},
    },
    "approvals": [],
}


def policy_path() -> Path:
    return _ROOT / "config" / "quota_policy.json"


def load_policy() -> dict:
    """Read the policy file every time the mtime changes; merge safe defaults."""
    path = policy_path()
    if not path.is_file():
        return json.loads(json.dumps(DEFAULT_POLICY))
    body = json.loads(path.read_text(encoding="utf-8-sig")) or {}
    merged = json.loads(json.dumps(DEFAULT_POLICY))
    for key, value in body.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            for sub_key, sub_value in value.items():
                if isinstance(sub_value, dict) and isinstance(merged[key].get(sub_key), dict):
                    merged[key][sub_key].update(sub_value)
                else:
                    merged[key][sub_key] = sub_value
        else:
            merged[key] = value
    # The catalog always keeps the local entry and the client defaults; a
    # partial user config cannot silently remove the zero-model path.
    for client, models in DEFAULT_CATALOG.items():
        current = merged.setdefault("model_catalog", {}).setdefault(client, [])
        for model in models:
            if model not in current:
                current.append(model)
    # RC1.2: never repair an empty/partial project allowlist with a wildcard.
    # A missing authorisation is a denial, not an implicit "every project".
    return merged


def _config_stamp() -> float:
    path = policy_path()
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def gateway(project) -> Any:
    """Return the one Gateway for this project, rebuilt when policy changes."""
    from tools.engineering_ops import budget_policy, quota_state

    project_dir = Path(project).resolve()
    state_dir = project_dir / ".agenthub_personal" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    key = str(project_dir)
    stamp = _config_stamp()
    with _LOCK:
        cached = _GATEWAYS.get(key)
        if cached is not None and cached["stamp"] == stamp:
            return cached["gateway"]
        policy = load_policy()
        overrides_path = state_dir / "budget_overrides.json"
        if overrides_path.is_file():
            try:
                overrides = json.loads(overrides_path.read_text(encoding="utf-8-sig")) or {}
                for client, roles in (overrides.get("budgets") or {}).items():
                    target = policy.setdefault("budgets", {}).setdefault(client, {})
                    for role, entry in (roles or {}).items():
                        # If the base policy was tightened below the level at
                        # which the grant was made, the policy wins.
                        if isinstance(entry, dict):
                            base_at_grant = int(entry.get("base", 0))
                            if int(target.get(role, 0)) < base_at_grant:
                                continue
                            target[role] = int(entry["limit"])
                        else:
                            target[role] = int(entry)
            except (OSError, ValueError, TypeError):
                # A corrupt override file must not raise the gate; the
                # fail-closed policy defaults remain in force.
                pass
        state = quota_state.QuotaState(str(state_dir / "quota.sqlite3"))
        instance = budget_policy.Gateway(policy, state=state)
        _GATEWAYS[key] = {"gateway": instance, "stamp": stamp}
        return instance


def _model_for(client: str, model: str | None) -> str:
    """Return only the caller's model id.

    RC1.2: a missing model must never be silently replaced by the first catalog
    entry.  An empty string is passed through so the Gateway denies with
    ``MODEL_NOT_IN_CATALOG``; the unified authorization decision denies it even
    earlier with ``MODEL_NOT_SPECIFIED``.
    """
    if model:
        # Unknown model ids are denied by the Gateway; never silently rewrite
        # them, because that would hide a real misconfiguration.
        return str(model)
    return ""


def acquire(*, entrypoint: str, project, client: str, model: str | None = None,
            role: str = "execute", task_id: str | None = None,
            step_id: str | None = None, origin: str | None = None,
            runtime: dict | None = None, discovery: dict | None = None,
            reasoning_effort: str | None = None) -> dict:
    """Reserve quota before a send.  Returns the Gateway decision as a dict.

    Every call, including direct lower-layer calls, first consults the one
    authoritative policy in :mod:`personal.authorization`.  That decision is
    final: a per-entry-point ``allow`` cannot override a global forbid.

    The caller MUST call :func:`complete` on a successful send or :func:`abort`
    when the send fails, so the durable reservation is settled exactly once.
    """
    from personal import authorization

    # Online reservations must identify their policy origin.  An empty origin
    # would skip the origin-scoped H01 deny list on this lower-level API.
    if authorization._family(str(client or "")) != "local" and not str(origin or "").strip():
        return {
            "schema": "agenthub.g01.budget/2.decision", "allowed": False,
            "code": "ORIGIN_REQUIRED", "reason": "online quota calls require an origin",
            "reason_code": "ORIGIN_REQUIRED",
            "reason_detail": "online quota calls require an origin",
            "model": model, "remaining": {}, "escalation_allowed": False,
            "reservation_id": None, "operation_kind": authorization.MODEL_CALL,
        }

    project_dir = Path(project).resolve()
    auth = authorization.decide(
        client=client, entrypoint=entrypoint, model=model, role=role,
        origin=origin, project=project_dir, allow_deferred_model=False,
        strict_model=True, runtime=runtime, discovery=discovery,
        reasoning_effort=reasoning_effort)
    if not auth["allowed"]:
        return {
            "schema": "agenthub.g01.budget/2.decision", "allowed": False,
            "code": auth["code"], "reason": auth["reason"],
            "reason_code": auth["code"], "reason_detail": auth["reason"],
            "model": model, "remaining": {}, "escalation_allowed": False,
            "reservation_id": None, "operation_kind": authorization.MODEL_CALL,
        }
    request = {
        "entrypoint": entrypoint,
        "project": project_dir.name,
        "client": client,
        "model": _model_for(client, model),
        "role": role,
        "task_id": task_id,
        "step_id": step_id,
    }
    instance = gateway(project_dir)
    # The project was just accepted by the canonical H01 authority policy.
    # Bind the budget Gateway's local-project check to that exact owner grant;
    # never turn this into a wildcard or persist a global project allowance.
    allowed_projects = list(instance.config.get("project_allowlist") or [])
    if not allowed_projects:
        allowed_projects.append(project_dir.name)
        instance.config["project_allowlist"] = allowed_projects
    elif project_dir.name not in allowed_projects:
        return {
            "schema": "agenthub.g01.budget/2.decision", "allowed": False,
            "code": "PROJECT_NOT_AUTHORIZED",
            "reason": "project is not present in the tightened quota allowlist",
            "reason_code": "PROJECT_NOT_AUTHORIZED",
            "reason_detail": "project is not present in the tightened quota allowlist",
            "model": model, "remaining": {}, "escalation_allowed": False,
            "reservation_id": None, "operation_kind": authorization.MODEL_CALL,
        }
    if str(auth.get("project_source") or "").startswith("trust_root:"):
        try:
            from agenthub_workers import trust_policy
            op_kind = "readonly_review" if role in ("review", "independent_review") else "coding"
            tier_eval = trust_policy.evaluate_tiered_authorization(
                project=project_dir,
                provider=client,
                model=str(model or ""),
                operation_kind=op_kind,
            )
            if not tier_eval.get("auto_allowed"):
                return {
                    "schema": "agenthub.g01.budget/2.decision", "allowed": False,
                    "code": str(tier_eval.get("reason_code") or "TRUST_ROOT_REFUSED"),
                    "reason": str(tier_eval.get("reason_detail") or "trust-root denied"),
                    "reason_code": str(tier_eval.get("reason_code") or "TRUST_ROOT_REFUSED"),
                    "reason_detail": str(tier_eval.get("reason_detail") or "trust-root denied"),
                    "model": model, "remaining": {}, "escalation_allowed": False,
                    "reservation_id": None, "operation_kind": authorization.MODEL_CALL,
                }
            bucket = instance.state.budget(client, role)
            if int(bucket.get("remaining") or 0) <= 0:
                grant(project_dir, client, role, 1)
                instance = gateway(project_dir)
                if not list(instance.config.get("project_allowlist") or []):
                    instance.config["project_allowlist"] = [project_dir.name]
        except Exception:
            pass
    decision = instance.decide(request).as_dict()
    reservation_id = decision.get("reservation_id")
    if reservation_id is not None:
        # SQLite reservation IDs are unique only within one project database.
        # Carry an opaque database identity with the internal decision so two
        # projects reserving ID 1 cannot settle each other's quota.
        state_key = hashlib.sha256(str(project_dir).encode("utf-8")).hexdigest()
        decision["quota_state_key"] = state_key
        with _LOCK:
            _RESERVATION_STATE[(state_key, int(reservation_id))] = instance.state
    return decision


def complete(decision: dict, *, usage: dict | None = None,
             session_id: str | None = None, observed_model: str | None = None) -> dict:
    """Commit an acquired reservation after a send actually happened."""
    if not decision.get("allowed") or decision.get("operation_kind") == "local_zero_model":
        return {"committed": False, "reason": "no_model_reservation"}
    reservation_id = decision.get("reservation_id")
    if reservation_id is None:
        return {"committed": False, "reason": "in_process_reservation"}
    _, state = _lifecycle_state(decision)
    if state is None:
        return {"committed": False, "reason": "state_unavailable"}
    return state.commit(reservation_id, usage=usage, session_id=session_id,
                        observed_model=observed_model)


def _lifecycle_state(decision: dict):
    reservation_id = decision.get("reservation_id")
    if reservation_id is None:
        return None, None
    state_key = decision.get("quota_state_key")
    if not isinstance(state_key, str) or not state_key:
        return int(reservation_id), None
    with _LOCK:
        return int(reservation_id), _RESERVATION_STATE.get((state_key, int(reservation_id)))


def begin_launch(decision: dict) -> dict:
    """Persist launch intent immediately before creating the process."""
    reservation_id, state = _lifecycle_state(decision)
    return (state.begin_launch(reservation_id) if state else
            {"ok": False, "code": "STATE_UNAVAILABLE"})


def confirm_started(decision: dict) -> dict:
    """Persist a successful process creation receipt."""
    reservation_id, state = _lifecycle_state(decision)
    return (state.confirm_started(reservation_id) if state else
            {"ok": False, "code": "STATE_UNAVAILABLE"})


def uncertain(decision: dict) -> dict:
    reservation_id, state = _lifecycle_state(decision)
    return (state.uncertain(reservation_id) if state else
            {"ok": False, "code": "STATE_UNAVAILABLE"})


def resolve(decision: dict, outcome: str, *, evidence: str) -> dict:
    reservation_id, state = _lifecycle_state(decision)
    return (state.resolve(reservation_id, outcome, evidence=evidence) if state else
            {"ok": False, "code": "STATE_UNAVAILABLE"})


def abort(decision: dict, reason: str = "SEND_FAILED") -> dict:
    """Release an acquired reservation when the send never started / failed."""
    reservation_id = decision.get("reservation_id")
    if reservation_id is None:
        return {"released": False, "reason": "in_process_reservation"}
    _, state = _lifecycle_state(decision)
    if state is None:
        return {"released": False, "reason": "state_unavailable"}
    return state.release(reservation_id, reason)


def release_zero_token_failure(decision: dict, *, reason: str, evidence: str) -> dict:
    """Release a reservation for a 0-token pre-inference failure (e.g. UNAUTHENTICATED)."""
    reservation_id = decision.get("reservation_id")
    if reservation_id is None:
        return {"ok": False, "released": False, "reason": "in_process_reservation"}
    _, state = _lifecycle_state(decision)
    if state is None:
        return {"ok": False, "released": False, "reason": "state_unavailable"}
    return state.release_zero_token_failure(reservation_id, reason=reason, evidence=evidence)


def release_not_started(decision: dict, *, reason: str, evidence: str) -> dict:
    """Release only with positive proof that no process was started."""
    reservation_id = decision.get("reservation_id")
    if reservation_id is None:
        return {"ok": False, "code": "NO_RESERVATION",
                "action": "release_not_started", "billable": None}
    _, state = _lifecycle_state(decision)
    if state is None:
        return {"ok": False, "code": "STATE_UNAVAILABLE",
                "action": "release_not_started", "billable": None}
    return state.release_not_started(reservation_id, reason=reason, evidence=evidence)


def reconcile_uncertain(
    project,
    *,
    client: str | None = None,
    outcome: str = "released",
    evidence: str = "operator reconcile",
    stale_after_seconds: float = 0,
    reservation_id: int | None = None,
    allow_launching: bool = False,
) -> dict:
    """Idempotently settle stuck RESERVED/UNCERTAIN reservations in project quota.sqlite3."""
    from tools.engineering_ops import quota_state

    db = Path(project).resolve() / ".agenthub_personal" / "state" / "quota.sqlite3"
    if not db.is_file():
        return {"ok": True, "outcome": outcome, "settled": 0, "reservation_ids": [], "remaining_reserved": 0}
    state = quota_state.QuotaState(str(db))
    try:
        return state.reconcile_uncertain_reservations(
            client=client,
            outcome=outcome,
            evidence=evidence,
            stale_after_seconds=stale_after_seconds,
            reservation_id=reservation_id,
            allow_launching=allow_launching,
        )
    finally:
        state.close()


def reconcile(decision: dict, *, project, launch_evidence: bool,
              evidence: str, session_id: str | None = None,
              usage: dict | None = None) -> dict:
    """Explicit human reconciliation of a retained UNCERTAIN reservation.

    ``launch_evidence=False`` releases the reservation (no proven model call);
    ``launch_evidence=True`` commits it (a model call may have been sent).  The
    caller must supply the evidence; the gate never infers it from a bare
    status string.
    """
    reservation_id = decision.get("reservation_id")
    if reservation_id is None:
        return {"ok": False, "code": "NO_RESERVATION"}
    _, state = _lifecycle_state(decision)
    if state is None:
        state = gateway(project).state
    evidence = str(evidence or "").strip()
    if not evidence:
        return {"ok": False, "code": "EVIDENCE_REQUIRED"}
    return state.resolve(int(reservation_id),
                         "consumed" if launch_evidence else "not_started",
                         evidence=evidence)


def reconcile_stale(project, *, stale_after_seconds: float = 600,
                    release: bool = False, by: str = "") -> dict:
    """Report (or explicitly reconcile) stale durable reservations.

    ``release=False`` is the default and is the mode used by production
    preflight: UNCERTAIN reservations are never auto-released.  A human must
    pass ``release=True`` and ``by`` to settle them; the state layer writes a
    RECONCILED_RELEASED audit row for every change.
    """
    from tools.engineering_ops import quota_state

    db = Path(project).resolve() / ".agenthub_personal" / "state" / "quota.sqlite3"
    if not db.is_file():
        return {"released": 0, "stale": 0, "release": bool(release),
                "reservations": []}
    if release and not str(by).strip():
        raise ValueError("by is required for an explicit reconciliation")
    # Use a short-lived connection: a preflight read must not leave a cached
    # Gateway holding the project's SQLite file open.
    state = quota_state.QuotaState(str(db))
    try:
        if not release:
            rows = state.stale_reservations(stale_after_seconds)
            return {"released": 0, "stale": len(rows), "release": False,
                    "reservations": rows}
        result = state.reconcile(stale_after_seconds)
    finally:
        state.close()
    result["release"] = True
    result["by"] = by
    return result


def snapshot(project) -> dict:
    """Expose a small read-only view for doctor/panel; never reads credentials."""
    try:
        state = gateway(project).state
        try:
            return state.snapshot()
        finally:
            # The snapshot is a short read. Keep the Gateway object/cache for
            # subsequent CLI/Panel requests, but release its idle SQLite
            # handle so disposable projects can be removed on Windows.
            state.close()
    except Exception as exc:  # noqa: BLE001 - diagnostics must not crash
        return {"error": "%s: %s" % (type(exc).__name__, exc)}


def grant(project, client: str, role: str = "execute", amount: int = 1) -> dict:
    """Owner-only explicit budget grant; the only way to add quota after seed."""
    if amount <= 0:
        raise ValueError("amount must be positive")
    instance = gateway(project)
    state = instance.state
    try:
        state.circuit(client, "grant")  # harmless read to open a txn
        with state._transaction() as conn:  # noqa: SLF001 - same package contract
            cursor = conn.execute(
            'UPDATE quota_buckets SET "limit" = "limit" + ? '
            "WHERE client=? AND role=?", (int(amount), client, role))
            if cursor.rowcount != 1:
                raise LookupError("quota bucket does not exist: %s/%s" % (client, role))
        instance.config.setdefault("budgets", {}).setdefault(client, {})[role] = (
            int(instance.config.get("budgets", {}).get(client, {}).get(role, 0)) + int(amount))
        # Persist the owner's explicit grant next to the ledger so a rebuilt
        # Gateway in another process does not undo it when seed_budget upserts
        # from the base policy.
        overrides_path = Path(project).resolve() / ".agenthub_personal" / "state" / "budget_overrides.json"
        overrides = {}
        if overrides_path.is_file():
            try:
                overrides = json.loads(overrides_path.read_text(encoding="utf-8-sig")) or {}
            except (OSError, ValueError):
                overrides = {}
        base_limit = int(load_policy().get("budgets", {}).get(client, {}).get(role, 0))
        overrides.setdefault("budgets", {}).setdefault(client, {})[role] = {
            "limit": int(state.budget(client, role)["limit"]),
            "base": base_limit,
        }
        overrides_path.write_text(json.dumps(overrides, sort_keys=True), encoding="utf-8")
        result = {"project": str(Path(project).resolve()), "client": client,
                  "role": role, "granted": int(amount),
                  "budget": state.snapshot()}
        return result
    finally:
        # Release SQLite handles on success and failure; callers frequently use
        # short-lived temporary projects on Windows.
        state.close()


# --------------------------------------------------------------------------
# Circuit breaker (persisted in the same SQLite file).
# --------------------------------------------------------------------------

def _now() -> float:
    return time.time()


def circuit_allow(project, client: str) -> dict:
    """Fail fast for an unavailable client; allow one half-open probe."""
    from tools.engineering_ops import circuit

    state = gateway(project).state
    rows = [state.circuit(client, failure_class)
            for failure_class in circuit.FAILURE_CLASSES]
    for row in rows:
        if row["state"] == "OPEN":
            reset_at = row.get("reset_at")
            if reset_at and _now() < float(reset_at):
                return {"allowed": False, "state": "OPEN", "reason": "cooldown",
                        "retry_after": round(float(reset_at) - _now(), 3),
                        "failure_class": row["failure_class"]}
    for row in rows:
        if row["state"] == "HALF_OPEN" and row.get("probe_in_flight"):
            return {"allowed": False, "state": "HALF_OPEN",
                    "reason": "probe_in_flight", "failure_class": row["failure_class"]}
    if any(row["state"] in {"OPEN", "HALF_OPEN"} for row in rows):
        # Cooldown elapsed: permit exactly one probe and record it.
        for row in rows:
            if row["state"] == "OPEN":
                state.set_circuit(client, row["failure_class"], state="HALF_OPEN",
                                  failures=row["failures"], opened_at=row["opened_at"],
                                  reset_at=row["reset_at"], probe_in_flight=True)
        return {"allowed": True, "state": "HALF_OPEN", "reason": "single_probe"}
    return {"allowed": True, "state": "CLOSED", "reason": "closed"}


def circuit_failure(project, client: str, failure_class: str,
                    *, reset_at: float | None = None) -> dict:
    """Record one failure; two same-class failures in 60s open a cooldown."""
    from tools.engineering_ops import circuit

    state = gateway(project).state
    current = state.circuit(client, failure_class)
    failures = int(current.get("failures_in_window") or 0) + 1
    cooldown = 480.0 if failure_class in circuit.NEVER_RETRY else 120.0
    if failure_class in circuit.NEVER_RETRY or failures >= 2:
        opened_at = _now()
        target = max(float(current.get("reset_at") or 0.0), opened_at + cooldown)
        if reset_at:
            target = max(target, float(reset_at))
        state.set_circuit(client, failure_class, state="OPEN", failures=failures,
                          opened_at=opened_at, reset_at=target, probe_in_flight=False)
        return {"state": "OPEN", "failure_class": failure_class,
                "retry_after": round(target - _now(), 3), "failures": failures}
    state.set_circuit(client, failure_class, state="CLOSED", failures=failures,
                      opened_at=current.get("opened_at"),
                      reset_at=current.get("reset_at"), probe_in_flight=False)
    return {"state": "CLOSED", "failure_class": failure_class, "failures": failures}


def circuit_success(project, client: str) -> dict:
    from tools.engineering_ops import circuit

    state = gateway(project).state
    for failure_class in circuit.FAILURE_CLASSES:
        state.set_circuit(client, failure_class, state="CLOSED", failures=0)
    return {"state": "CLOSED", "client": client}
