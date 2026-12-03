"""A05 + G01 — one quota gate in front of every model entry point.

The problem this solves is not "how many tokens" but "who is allowed to send a
request at all".  AgentHub has several entry points (CLI, MCP, panel backend,
repair, workflow); if each one keeps its own check, one of them will eventually
skip it.  So the rule set lives in a single object and every entry point must
call :meth:`Gateway.handle`.

Hard rules encoded here (matching the backlog contract):

* ``offline`` forbids every online model, at every entry point;
* default Antigravity budget in development is **0**;
* a real special test needs an explicit, single-use approval for the lowest
  available tier, issued by the owner; it is not inferred from configuration;
* planning and review tiers have their own budgets, separated from execution;
* exhausted budget denies — it never escalates to a bigger model and never
  retries other models;
* an unknown model name or an unauthorised project is denied without a request;
* a denial is final: there is no "allowed but unlogged" path.

G01 revisions (2026-12-02)
--------------------------
1. ``local/deterministic`` is a real catalog entry, so zero-model local work is
   not rejected as ``MODEL_NOT_IN_CATALOG``.
2. ``-1`` on an ONLINE client is a policy error and denies; only ``local`` may
   be unlimited, and that path never claims a model call.
3. Approvals are confirmed against the *lowest catalog tier* at decision time.
   Approval prose (including "approve lowest") is never trusted; the catalog
   is the authority.  A non-lowest model in an approval cannot unlock.
4. An optional :class:`~engineering_ops.quota_state.QuotaState` makes
   reservations / approval consumption durable across processes and restarts.
   One approval can be consumed exactly once, verified by a conditional UPDATE
   inside ``BEGIN IMMEDIATE``.  Without a state object the legacy in-process
   behaviour is preserved, so A05's original tests still run unchanged.

Quota unit is **model calls**, never tokens, never subscription balance,
never session starts.  ``local_zero_model`` records are audit-only.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

SCHEMA = "agenthub.effops.budget/1"
G01_SCHEMA = "agenthub.g01.budget/2"

ONLINE_CLIENTS = {"antigravity", "antigravity-cli", "antigravity-cli-test", "codex",
                  "doubao", "workbuddy", "opencode"}
# Every place that can send a model request must name itself here; unknown
# names fail closed.  controller/worker cover the integrated Controller and
# external workers, antigravity covers the native CLI path.
ENTRYPOINTS = ("cli", "mcp", "panel", "repair", "workflow",
               "controller", "worker", "antigravity", "token_saver")
ROLES = ("execute", "plan", "review")

LOCAL_CLIENT = "local"
LOCAL_ZERO_MODEL = "local_zero_model"
MODEL_CALL = "model_call"

ALLOW = "ALLOW"
DENY = "DENY"


@dataclass
class Decision:
    allowed: bool
    code: str
    reason: str
    model: str | None = None
    remaining: dict = field(default_factory=dict)
    escalation_allowed: bool = False
    reservation_id: int | None = None
    operation_kind: str = MODEL_CALL

    def as_dict(self) -> dict:
        return {"schema": G01_SCHEMA + ".decision", "allowed": self.allowed, "code": self.code,
                "reason_code": self.code, "reason_detail": self.reason,
                "reason": self.reason, "model": self.model,
                "remaining": self.remaining, "escalation_allowed": self.escalation_allowed,
                "reservation_id": self.reservation_id,
                "operation_kind": self.operation_kind}


DEFAULT_POLICY = {
    "offline": True,
    "project_allowlist": ["AgentHub", "engineering_backlog"],
    "model_catalog": {
        "antigravity": ["gemini-4-hydrogen-low", "gemini-4-hydrogen-medium"],
        "codex": ["codex-local"],
        # G01 fix #1: the first entry is the lowest tier; approvals must name it.
        "local": ["local/deterministic"],
    },
    "budgets": {
        "antigravity": {"execute": 0, "plan": 0, "review": 0},
        "codex": {"execute": 1, "plan": 0, "review": 0},
        "local": {"execute": -1, "plan": -1, "review": -1},   # -1 = unlimited, never online
    },
    "approvals": [],
}


def load_config(path: str | Path | None) -> dict:
    if not path:
        return json.loads(json.dumps(DEFAULT_POLICY))
    body = json.loads(Path(path).read_text(encoding="utf-8-sig")) or {}
    merged = json.loads(json.dumps(DEFAULT_POLICY))
    for key, value in body.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            # M4: deep-merge catalog/budgets.  A partial config must not erase
            # the local catalog entry and reintroduce defect #1.
            for sub_key, sub_value in value.items():
                if (isinstance(sub_value, dict)
                        and isinstance(merged[key].get(sub_key), dict)):
                    merged[key][sub_key].update(sub_value)
                else:
                    merged[key][sub_key] = sub_value
        else:
            merged[key] = value
    return merged


def _request_key(request: dict) -> str:
    """Stable idempotency key from the fields that identify one model call."""
    payload = {k: request.get(k) for k in (
        "request_key", "entrypoint", "project", "client", "model", "role",
        "task_id", "step_id", "run_id", "attempt_id")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                     default=str).encode("utf-8")).hexdigest()[:24]


def _bucket_client(client: str) -> str:
    """N05: one physical worker owns exactly one quota bucket.

    L01 registers ``codex`` under the native client id ``codex-deep``.  Without
    this alias the same Codex process could reserve ``codex`` once and
    ``codex-deep`` once, and an offline policy would not recognise the second
    spelling as an online client.  The alias touches only the *bucket key*; the
    model catalog stays keyed by the caller's client so a legitimate
    ``gpt-6.1-terra`` model is still validated against the ``codex-deep`` catalog.
    """
    text = str(client or "").strip().lower()
    try:
        from agenthub_cost import buckets as cost_buckets
        return cost_buckets.bucket_for(text)
    except Exception:  # noqa: BLE001 - package absent: unchanged v0.2.0 behaviour
        return text


class Gateway:
    """Single gate.  All entry points funnel through :meth:`handle`.

    ``state`` is optional and duck-typed: any object exposing
    ``seed_budget`` / ``seed_approval`` / ``reserve`` / ``commit`` / ``release``
    with the :mod:`quota_state` signatures works.  Passing a SQLite-backed
    :class:`QuotaState` is what makes an approval single-use across a restart.
    """

    def __init__(self, config: dict | None = None, state=None):
        # M2: never mutate the caller's config; policy state is per-Gateway.
        self.config = json.loads(json.dumps(
            config if config is not None else DEFAULT_POLICY))
        self.state = state
        self.calls: dict[str, int] = {entry: 0 for entry in ENTRYPOINTS}
        self.spent: dict[tuple, int] = {}
        self.denials: list[dict] = []
        if state is not None:
            self._seed_state()

    # ---- state bootstrapping ----------------------------------------
    def _seed_state(self) -> None:
        # C-005: the policy version decides whether persisted limits are
        # rewritten.  Same version keeps explicit owner grants; a changed
        # version (e.g. 1 -> 0) forces the new limits onto old buckets.
        version = hashlib.sha256(json.dumps(
            self.config.get("budgets") or {}, sort_keys=True
        ).encode("utf-8")).hexdigest()
        setter = getattr(self.state, "set_policy_version", None)
        force = bool(setter(version)) if setter is not None else False
        for client, roles in (self.config.get("budgets") or {}).items():
            canonical = _bucket_client(client)
            if client != LOCAL_CLIENT and canonical != str(client).lower():
                # N05: an alias spelling must not get its own seeded bucket; the
                # canonical row is the only one that can ever be spent.
                continue
            for role, limit in (roles or {}).items():
                # H1: invalid online -1 is denied by decide(), not a constructor
                # error.  Do not seed a bucket the state layer rejects.
                if int(limit) == -1 and client != LOCAL_CLIENT:
                    continue
                self.state.seed_budget(client, role, int(limit), force=force)
        for approval in self.config.get("approvals") or []:
            client = approval.get("client") or "antigravity"
            tier = self._confirmed_tier(approval, client)
            self.state.seed_approval(
                str(approval.get("approval_id") or ""),
                client=client,
                model=tier or approval.get("model"),
                tier=tier or "",
                # M3: an owner approval is single-use by contract.  A config
                # claiming attempts_left>1 cannot buy extra calls.
                attempts=1,
                project=approval.get("project"),
                entrypoint=approval.get("entrypoint"),
                tier_confirmed=bool(tier),
                expires_at=approval.get("expires_at"),
            )

    def _lowest_tier(self, client: str) -> str | None:
        """The catalog is the only authority for the lowest available tier."""
        catalog = (self.config.get("model_catalog") or {}).get(client) or []
        return catalog[0] if catalog else None

    def _confirmed_tier(self, approval: dict, client: str) -> str | None:
        """Resolve an approval to the lowest catalog tier, or return None.

        Approval prose such as "use the cheapest model" is not evidence.
        The approval must either name the lowest catalog entry explicitly or
        declare a tier that matches it; an explicit ``tier_confirmed=False``
        always fails.
        """
        lowest = self._lowest_tier(client)
        if not lowest:
            return None
        if approval.get("tier_confirmed") is False:
            return None
        declared_tier = approval.get("tier")
        if declared_tier is not None and declared_tier != lowest:
            return None
        model = approval.get("model")
        if model in (None, "", "lowest", "LOWEST"):
            model = lowest
        return lowest if model == lowest else None

    # ---- policy body -------------------------------------------------
    def decide(self, request: dict) -> Decision:
        entry = request.get("entrypoint")
        if entry not in ENTRYPOINTS:
            return self._deny("UNKNOWN_ENTRYPOINT", "entrypoint %r is not gated" % entry)
        project = request.get("project")
        allowlist = self.config.get("project_allowlist") or []
        # "*" is the personal-edition wildcard: every local project is owned by
        # the same user, while the quota bucket stays per project.
        if "*" not in allowlist and project not in allowlist:
            return self._deny("PROJECT_NOT_AUTHORIZED", "project %r not allowed" % project)
        client = request.get("client") or "antigravity"
        bucket_client = _bucket_client(client)
        model = request.get("model")
        role = request.get("role") or "execute"
        if role not in ROLES:
            return self._deny("UNKNOWN_ROLE", "role %r" % role)
        catalog = (self.config.get("model_catalog") or {}).get(client) or []
        if not model or model not in catalog:
            return self._deny("MODEL_NOT_IN_CATALOG",
                              "model %r is not a reported %s model" % (model, client))
        if self.config.get("offline") and (
                client in ONLINE_CLIENTS or bucket_client in ONLINE_CLIENTS):
            return self._deny("OFFLINE_BLOCKS_ONLINE_MODEL",
                              "offline mode forbids %s/%s" % (client, model))

        key = _request_key(dict(request, client=bucket_client))
        approval = self._match_approval(request)
        if request.get("approval_id") and approval is None:
            return self._deny("APPROVAL_SCOPE_MISMATCH",
                              "approval id does not match this project, entrypoint, client, and model")
        if approval:
            tier = self._confirmed_tier(approval, client)
            if not tier:
                return self._deny("APPROVAL_TIER_NOT_CONFIRMED",
                                  "approval does not confirm the lowest catalog tier",
                                  remaining={bucket_client: {role: 0}})
            # G01: the approval is bound to the *confirmed lowest tier*, so a
            # request naming any other model cannot spend it — even when the
            # approval prose says "lowest" instead of naming a model.
            if model != tier:
                return self._deny("APPROVAL_MODEL_TIER_MISMATCH",
                                  "request model %r is not the approved lowest tier %r"
                                  % (model, tier),
                                  remaining={bucket_client: {role: 0}})
            expires_at = approval.get("expires_at")
            if expires_at is not None:
                try:
                    from datetime import datetime, timezone
                    expiry = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
                    if expiry.tzinfo is None:
                        expiry = expiry.replace(tzinfo=timezone.utc)
                    if datetime.now(timezone.utc) >= expiry:
                        return self._deny("APPROVAL_EXPIRED",
                                          "approval expired at %s" % expires_at,
                                          remaining={bucket_client: {role: 0}})
                except ValueError:
                    return self._deny("APPROVAL_EXPIRED",
                                      "invalid approval expiry %r" % expires_at,
                                      remaining={bucket_client: {role: 0}})
            if self.state is not None:
                reservation = self.state.reserve(
                    client=client, role=role, entrypoint=entry, project=project,
                    operation_kind=MODEL_CALL, request_key=key,
                    model=model, tier=tier,
                    approval_id=str(approval.get("approval_id")))
                if not reservation.get("ok"):
                    return self._deny(reservation.get("code", "APPROVAL_REJECTED"),
                                      "approval could not be consumed",
                                      remaining={bucket_client: {role: 0}})
                remaining = {"approval": approval.get("approval_id"), "attempts_left": 0}
                return Decision(True, "APPROVED_SINGLE_TEST",
                                "owner-approved single lowest-tier test", model, remaining,
                                reservation_id=reservation.get("reservation_id"),
                                operation_kind=MODEL_CALL)
            # legacy in-process path (A05 behaviour); approval is single-use
            remaining = {"approval": approval.get("approval_id"), "attempts_left": 0}
            approval["attempts_left"] = 0
            return Decision(True, "APPROVED_SINGLE_TEST",
                            "owner-approved single lowest-tier test", model, remaining,
                            operation_kind=MODEL_CALL)

        budget = ((self.config.get("budgets") or {}).get(bucket_client) or {}).get(role, 0)
        if self.state is not None:
            # The durable bucket is the authority once a state object exists.
            # Without this, an explicit owner grant made by another process is
            # invisible to a rebuilt Gateway (it reads the policy default of 0
            # and denies despite the persisted limit).
            persisted = self.state.budget(bucket_client, role)
            if persisted is not None:
                budget = persisted["limit"]
        if budget == -1:
            # G01 fix #2: unlimited is a local-only concept.  An online client
            # with -1 is a misconfiguration, never a free unlimited local run.
            if bucket_client != LOCAL_CLIENT:
                return self._deny("BUDGET_INVALID_UNLIMITED_ONLINE",
                                  "budget -1 is only valid for the local client",
                                  remaining={bucket_client: {role: -1}})
            if self.state is not None:
                audit = self.state.reserve(
                    client=bucket_client, role=role, entrypoint=entry, project=project,
                    operation_kind=LOCAL_ZERO_MODEL, request_key=key, model=model)
                if not audit.get("ok"):
                    return self._deny(audit.get("code", "LOCAL_AUDIT_REJECTED"),
                                      "local operation could not be recorded")
                return Decision(True, "ALLOW", "unlimited local execution (zero model calls)",
                                model, {bucket_client: -1},
                                reservation_id=audit.get("reservation_id"),
                                operation_kind=LOCAL_ZERO_MODEL)
            return Decision(True, "ALLOW", "unlimited local execution (zero model calls)",
                            model, {bucket_client: -1}, operation_kind=LOCAL_ZERO_MODEL)
        if budget == 0:
            code = ("BUDGET_EXHAUSTED" if self.spent.get((bucket_client, role))
                    else "BUDGET_ZERO")
            return self._deny(code, "%s/%s budget is 0" % (bucket_client, role),
                              remaining={bucket_client: {role: 0}})
        if budget < 0:
            return self._deny("BUDGET_EXHAUSTED", "no remaining budget",
                              remaining={bucket_client: {role: budget}})
        if self.state is not None:
            reservation = self.state.reserve(
                client=bucket_client, role=role, entrypoint=entry, project=project,
                operation_kind=MODEL_CALL, request_key=key, model=model)
            if not reservation.get("ok"):
                return self._deny(reservation.get("code", "BUDGET_EXHAUSTED"),
                                  "budget reservation failed",
                                  remaining={bucket_client: {
                                      role: reservation.get("remaining", 0)}})
            self._spend(bucket_client, role, 1)
            return Decision(True, "ALLOW", "budget available", model,
                            {"%s.%s" % (bucket_client, role):
                             reservation.get("remaining", budget - 1)},
                            reservation_id=reservation.get("reservation_id"),
                            operation_kind=MODEL_CALL)
        self._spend(bucket_client, role, 1)
        return Decision(True, "ALLOW", "budget available", model,
                        {"%s.%s" % (bucket_client, role): budget - 1},
                        operation_kind=MODEL_CALL)

    def _match_approval(self, request: dict):
        client = request.get("client") or "antigravity"
        for approval in self.config.get("approvals") or []:
            if request.get("approval_id") and approval.get("approval_id") != request.get("approval_id"):
                continue
            if self.state is None and int(approval.get("attempts_left", 0)) <= 0:
                continue
            if _bucket_client(approval.get("client")) != _bucket_client(client):
                continue
            # A durable approval is a scoped capability, never a project-wide
            # or entrypoint-wide wildcard.
            if not approval.get("project") or approval.get("project") != request.get("project"):
                continue
            if not approval.get("entrypoint") or approval.get("entrypoint") != request.get("entrypoint"):
                continue
            if approval.get("model") not in (None, "", "lowest", "LOWEST",
                                             request.get("model")):
                continue
            if approval.get("project") not in (None, request.get("project")):
                continue
            if approval.get("entrypoint") not in (None, request.get("entrypoint")):
                continue
            return approval
        return None

    def _spend(self, client, role, amount):
        budgets = self.config.setdefault("budgets", {}).setdefault(client, {})
        budgets[role] = budgets.get(role, 0) - amount
        key = (client, role)
        self.spent[key] = self.spent.get(key, 0) + amount

    def _deny(self, code, reason, *, remaining=None) -> Decision:
        return Decision(False, code, reason, remaining=remaining or {},
                        escalation_allowed=False)

    # ---- the only send path -----------------------------------------
    def handle(self, request: dict, client) -> dict:
        entry = request.get("entrypoint")
        if entry in self.calls:
            self.calls[entry] += 1
        decision = self.decide(request)
        if not decision.allowed:
            self.denials.append({"entrypoint": entry, "code": decision.code,
                                 "model": request.get("model")})
            return decision.as_dict()
        try:
            # H2: a local zero-model decision must never reach a model client,
            # not even a counting fake — otherwise an integration that swaps
            # in a real client would silently make a real call.
            if decision.operation_kind == LOCAL_ZERO_MODEL:
                sent = {"local_zero_model": True, "fake": True,
                        "model": request.get("model")}
            else:
                sent = client.send(request)
        except Exception:
            if self.state is not None and decision.reservation_id is not None:
                self.state.release(decision.reservation_id, "CLIENT_SEND_FAILED")
            # M1: the in-process mirror must roll back too, otherwise a failed
            # send consumes the caller's only budget for this process.
            if self.state is None and decision.operation_kind == MODEL_CALL:
                client_name = request.get("client") or "antigravity"
                role = request.get("role") or "execute"
                key2 = (client_name, role)
                if self.spent.get(key2, 0) > 0:
                    self.spent[key2] -= 1
                    budgets = self.config.setdefault("budgets", {}).setdefault(client_name, {})
                    budgets[role] = int(budgets.get(role, 0)) + 1
            raise
        result = decision.as_dict()
        result["client_response"] = sent
        if self.state is not None and decision.reservation_id is not None:
            usage = (sent or {}).get("usage") if isinstance(sent, dict) else None
            session = (sent or {}).get("session_id") if isinstance(sent, dict) else None
            seen_model = (sent or {}).get("model") if isinstance(sent, dict) else None
            commit = self.state.commit(decision.reservation_id, usage=usage,
                                       session_id=session, observed_model=seen_model)
            result["quota_commit"] = commit
        return result


class CountingClient:
    """Fake model client: counts every send, never talks to a real service."""

    def __init__(self):
        self.count = 0
        self.payloads: list[dict] = []

    def send(self, request: dict):
        self.count += 1
        self.payloads.append(request)
        return {"fake": True, "model": request.get("model")}


def audit_entrypoints(config: dict | None, requests: Iterable[dict]) -> dict:
    """Exercise every entry point against the same policy; prove zero sends on deny."""
    gateway = Gateway(config)
    fake = CountingClient()
    outcomes = {}
    for request in requests:
        outcome = gateway.handle(request, fake)
        outcomes.setdefault(request["entrypoint"], []).append({
            "code": outcome["code"], "allowed": outcome["allowed"], "model": outcome["model"]})
    return {"schema": SCHEMA + ".audit", "entrypoint_calls": gateway.calls,
            "denials": gateway.denials, "real_sends": fake.count,
            "outcomes": outcomes}

