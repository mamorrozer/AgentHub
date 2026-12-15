"""The one production gate: policy -> quota reservation -> single send.

Every L01 send goes through :func:`reserve` before the adapter is allowed to
prepare/start.  A reservation is keyed by the attempt, not by the transport, so
switching from CLI to app-server reuses the same reservation and is refused a
second process launch.  The K01 local model-request ledger is never used here;
it is accepted only under `test_only` and only with an explicit guard.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

from . import bootstrap

_bootstrap = bootstrap.install()
from personal import authorization, quota  # noqa: E402
from agenthub_workers.storage import atomic_write_json, path_lock, read_json  # noqa: E402

SCHEMA = "agenthub.l01.gate-decision/1"
_LOCK = threading.RLock()


class GateError(RuntimeError):
    def __init__(self, code, detail):
        super().__init__("%s: %s" % (code, detail))
        self.code = code
        self.detail = detail


def _sha(value) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _gate_root(project: Path) -> Path:
    return Path(project).resolve() / ".agenthub_personal" / "l01" / "gates"


def attempt_key(request: dict) -> str:
    return "|".join(str(request.get(name) or "") for name in
                    ("task_id", "plan_id", "step_id", "run_id", "attempt_id"))


def attempt_path(request: dict) -> Path:
    project = Path(request["project"]).resolve()
    digest = hashlib.sha256(attempt_key(request).encode("utf-8")).hexdigest()
    return _gate_root(project) / (digest[:32] + ".json")


def request_fingerprint(request: dict) -> str:
    return _sha({
        "project": str(Path(str(request.get("project") or "")).resolve()),
        "client": str(request.get("client_id") or ""),
        "model": str(request.get("model") or ""),
        "reasoning_effort": str(request.get("reasoning_effort") or ""),
        "prompt_sha256": hashlib.sha256(
            str(request.get("prompt") or "").encode("utf-8")).hexdigest(),
        "expected_artifacts": list(request.get("expected_artifacts") or []),
    })


def _capabilities_for_role(role: str) -> tuple[str, ...]:
    value = str(role or "").strip().lower()
    if value in {"implement", "code", "repair", "complex_coding", "simple_implementation",
                 "test_authoring"}:
        return ("code",)
    if value in {"review", "independent_review", "architect"}:
        return ("review",)
    if value in {"test", "tests", "verify"}:
        return ("run",)
    return ("text",)


def runtime_fact(executable: str, *, test_only: bool, verified: bool,
                 models: list[str]) -> dict:
    path = Path(str(executable or ""))
    return {
        "installed": bool(str(executable or "")),
        "executable": str(executable or ""),
        "executable_exists": path.is_file() if str(executable or "") else False,
        "verified": {"execute": bool(verified)},
        "headless": True,
        "models": list(models or []),
        "test_only": bool(test_only),
        "source": "L01_RUNTIME_FACT",
    }


class AuthorityGate:
    """One reservation per attempt; one send per reservation."""

    def __init__(self, request: dict, *, client: str, role: str, model: str,
                 reasoning_effort: str | None, origin: str, runtime: dict, test_only: bool):
        self.request = dict(request)
        self.project = Path(str(request.get("project") or "")).resolve()
        self.client = str(client)
        self.role = str(role or "execute")
        self.policy_role = "execute"
        self.required_capabilities = _capabilities_for_role(self.role)
        self.model = str(model)
        self.reasoning_effort = reasoning_effort or None
        self.origin = str(origin)
        self.runtime = dict(runtime)
        self.test_only = bool(test_only)
        self.key = attempt_key(self.request)
        self.fingerprint = request_fingerprint(self.request)
        self.path = attempt_path(self.request)
        self.decision = None

    def _load(self) -> dict:
        return read_json(self.path) or {}

    def _save(self, document: dict) -> None:
        atomic_write_json(self.path, document)

    def reserve(self, *, transport: str = "default") -> dict:
        with _LOCK, path_lock(self.path):
            prior = self._load()
            if prior.get("attempt_key") == self.key:
                if prior.get("allowed") is not True:
                    return {
                        "schema": SCHEMA, "allowed": False,
                        "code": prior.get("code") or "AUTHORIZATION_DENIED",
                        "reason": prior.get("reason") or "previous denial for this attempt",
                        "idempotent": True, "send_permitted": False,
                        "reservation_id": prior.get("reservation_id"),
                    }
                if prior.get("client") != self.client or prior.get("fingerprint") != self.fingerprint:
                    return {
                        "schema": SCHEMA, "allowed": False,
                        "code": "DUPLICATE_ATTEMPT_DIFFERENT_CLIENT_OR_REQUEST",
                        "reason": "the same attempt is already reserved for another client/request",
                        "idempotent": True, "send_permitted": False,
                        "reservation_id": prior.get("reservation_id"),
                    }
                self.decision = prior.get("decision") or {}
                return {
                    "schema": SCHEMA, "allowed": True, "code": "IDEMPOTENT_RESERVATION",
                    "reason": "the attempt already holds one reservation",
                    "idempotent": True, "send_permitted": not prior.get("sent"),
                    "reservation_id": prior.get("reservation_id"),
                    "decision": self.decision,
                    "transport": transport,
                }
            decision = authorization.authorize(
                project=self.project, client=self.client, entrypoint=self.origin,
                role=self.policy_role, model=self.model,
                required_capabilities=self.required_capabilities,
                reasoning_effort=self.reasoning_effort,
                origin=self.origin, acquire=True,
                task_id=self.request.get("task_id"),
                step_id=self.request.get("step_id"),
                runtime=self.runtime, discovery={"clients": {}},
            )
            if not decision.get("allowed"):
                self._save({
                    "schema": SCHEMA, "allowed": False, "attempt_key": self.key,
                    "client": self.client, "fingerprint": self.fingerprint,
                    "code": decision.get("code"), "reason": decision.get("reason"),
                    "at": os.urandom(4).hex(),
                })
                return {
                    "schema": SCHEMA, "allowed": False,
                    "code": decision.get("code") or "AUTHORIZATION_DENIED",
                    "reason": decision.get("reason") or "policy denied",
                    "decision": decision, "send_permitted": False,
                    "reservation_id": decision.get("reservation_id"),
                }
            self.decision = decision
            document = {
                "schema": SCHEMA, "allowed": True, "attempt_key": self.key,
                "client": self.client, "fingerprint": self.fingerprint,
                "origin": self.origin, "model": self.model,
                "reasoning_effort": self.reasoning_effort,
                "decision": decision, "reservation_id": decision.get("reservation_id"),
                "transport": transport, "sent": False,
            }
            try:
                self._save(document)
            except Exception:
                # The quota row may already exist but the gate document never
                # became durable; no send can follow, so release on positive
                # local evidence instead of leaving a lost reservation.
                try:
                    from personal import quota as quota_layer
                    quota_layer.release_not_started(
                        decision, reason="GATE_SAVE_FAILED",
                        evidence="quota reserved but gate document write failed before send")
                except Exception:  # noqa: BLE001 - preserve the original failure
                    pass
                raise
            return {
                "schema": SCHEMA, "allowed": True, "code": "RESERVED",
                "reason": "one authorization + one quota reservation",
                "decision": decision, "reservation_id": decision.get("reservation_id"),
                "send_permitted": True, "idempotent": False, "transport": transport,
            }

    def mark_sent(self, *, transport: str) -> dict:
        with _LOCK, path_lock(self.path):
            document = self._load()
            if document.get("sent"):
                return {"ok": False, "code": "DUPLICATE_SEND_REFUSED",
                        "sent_transport": document.get("transport")}
            document["sent"] = True
            document["sent_transport"] = transport
            document["sent_at"] = os.urandom(4).hex()
            self._save(document)
            return {"ok": True, "transport": transport}

    @staticmethod
    def _quota_decision(decision: dict) -> dict:
        if isinstance(decision.get("quota"), dict) and decision["quota"].get("reservation_id") is not None:
            return decision["quota"]
        return decision

    def begin_launch(self) -> dict:
        decision = self.decision or (self._load().get("decision") or {})
        return quota.begin_launch(self._quota_decision(decision)) if decision.get("allowed") else {
            "ok": False, "code": "NO_RESERVATION"}

    def confirm_started(self) -> dict:
        decision = self.decision or (self._load().get("decision") or {})
        return quota.confirm_started(self._quota_decision(decision)) if decision.get("allowed") else {
            "ok": False, "code": "NO_RESERVATION"}

    @staticmethod
    def _usage_accounting(usage: dict | None) -> dict:
        """Token totals and reported cost are observations, never a billing proof."""
        total_tokens = 0
        reported_cost = 0.0
        cost_reported = False
        if isinstance(usage, dict):
            for key in ("input_tokens", "output_tokens", "total_tokens"):
                value = usage.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                    total_tokens += int(value)
            for key in ("total_cost_usd", "cost_usd", "cost", "amount_usd"):
                value = usage.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                    cost_reported = True
                    reported_cost = max(reported_cost, float(value))
            provider_cost = usage.get("provider_reported_cost")
            if isinstance(provider_cost, dict):
                value = provider_cost.get("amount")
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                    cost_reported = True
                    reported_cost = max(reported_cost, float(value))
        return {"total_tokens": total_tokens,
                "positive_tokens": total_tokens > 0,
                "cost_reported": cost_reported,
                "reported_cost": reported_cost,
                "positive_cost": cost_reported and reported_cost > 0}

    @staticmethod
    def _settlement(action: str, result: dict, *, status: str,
                    start_outcome: str, settled: bool, billable,
                    disposition: str, usage: dict) -> dict:
        return {
            "schema": "agenthub.l01.settlement/1",
            "action": action,
            "settled": bool(settled),
            "status": status,
            "start_outcome": start_outcome or "UNKNOWN",
            "billable": billable,
            "billing_disposition": disposition,
            "daily_refund_eligible": disposition in {
                "NOT_STARTED", "NON_BILLABLE_ZERO_TOKEN"},
            "usage": usage,
            "result": result,
        }

    def settle(self, *, status: str, launched: bool, usage: dict | None = None,
               session_id: str | None = None, observed_model: str | None = None,
               evidence: str = "", reason_code: str = "",
               start_outcome: str = "") -> dict:
        """Settle the attempt's single reservation exactly once.

        ``start_outcome`` is the execution layer's explicit statement about
        process creation: NOT_STARTED (positive refusal), STARTED,
        STARTED_UNVERIFIED (broker asserted a launch but the receipt did not
        verify), or UNKNOWN (receipt lost / transport failure).  Missing
        evidence is never upgraded to NOT_STARTED.
        """
        from tools.engineering_ops.quota_state import ZERO_TOKEN_NON_BILLABLE_REASONS

        document = self._load()
        prior_terminal = document.get("terminal")
        if isinstance(prior_terminal, dict) and isinstance(prior_terminal.get("settlement"), dict):
            return dict(prior_terminal["settlement"], idempotent=True)
        decision = self.decision or (document.get("decision") or {})
        if not decision.get("allowed"):
            return {"schema": "agenthub.l01.settlement/1", "settled": False,
                    "action": "noop", "billing_disposition": "NO_RESERVATION",
                    "billable": None, "daily_refund_eligible": False,
                    "reason": "no reservation"}
        qdec = self._quota_decision(decision)
        norm_reason = str(reason_code or "").strip().upper()
        norm_status = str(status or "").strip().upper()
        outcome = str(start_outcome or "").strip().upper()
        if outcome not in {"NOT_STARTED", "STARTED", "STARTED_UNVERIFIED", "UNKNOWN"}:
            outcome = "UNKNOWN"
        accounting = self._usage_accounting(usage)
        action = "uncertain"
        disposition = "UNKNOWN"
        billable = None
        settled = False
        try:
            if norm_status == "UNCERTAIN":
                result = quota.uncertain(qdec)
                action = "uncertain"
                disposition = "UNKNOWN"
                billable = None
            elif (norm_status in {"BLOCKED", "FAILED", "REJECTED"}
                  and norm_reason in ZERO_TOKEN_NON_BILLABLE_REASONS
                  and outcome != "UNKNOWN"
                  and not accounting["positive_tokens"]
                  and not accounting["positive_cost"]):
                if outcome == "NOT_STARTED":
                    result = quota.release_not_started(
                        qdec, reason=norm_reason,
                        evidence=evidence or ("start_outcome=NOT_STARTED:" + norm_reason))
                    action = "release_not_started"
                else:
                    result = quota.release_zero_token_failure(
                        qdec, reason=norm_reason,
                        evidence=evidence or norm_reason)
                    action = "release_zero_token"
                settled = bool(result.get("ok"))
                if settled:
                    disposition = "NOT_STARTED" if action == "release_not_started" else (
                        "NON_BILLABLE_ZERO_TOKEN")
                    billable = False
                elif result.get("code") == "ALREADY_COMMITTED":
                    disposition, billable = "BILLABLE_STARTED", True
                elif result.get("code") == "ALREADY_STARTED":
                    disposition, billable = "STARTED_UNRESOLVED", None
            elif outcome == "NOT_STARTED":
                result = quota.release_not_started(
                    qdec, reason=norm_reason or norm_status or "NOT_STARTED",
                    evidence=evidence or "start_outcome=NOT_STARTED")
                action = "release_not_started"
                settled = bool(result.get("ok"))
                if settled:
                    disposition, billable = "NOT_STARTED", False
                elif result.get("code") == "ALREADY_STARTED":
                    disposition, billable = "STARTED_UNRESOLVED", None
                elif result.get("code") == "ALREADY_COMMITTED":
                    disposition, billable = "BILLABLE_STARTED", True
            elif launched or outcome in {"STARTED", "STARTED_UNVERIFIED"}:
                result = quota.complete(qdec, usage=usage, session_id=session_id,
                                        observed_model=observed_model)
                action = "consume"
                settled = bool(result.get("ok"))
                if settled:
                    disposition, billable = "BILLABLE_STARTED", True
            elif norm_status in {"BLOCKED", "FAILED", "REJECTED", "MANUAL_REQUIRED"} and outcome == "UNKNOWN":
                # No positive start evidence and no deliberate launch: keep the
                # reservation for reconciliation instead of inventing a refund.
                result = quota.uncertain(qdec)
                action = "uncertain"
                disposition, billable = "UNKNOWN", None
            else:
                result = quota.uncertain(qdec)
                action = "uncertain"
                disposition, billable = "UNKNOWN", None
        except Exception as exc:  # noqa: BLE001 - settlement must report, never pretend
            result = {"ok": False, "code": "SETTLEMENT_EXCEPTION",
                      "detail": "%s: %s" % (type(exc).__name__, str(exc)[:240])}
            action = "error"
            disposition, billable, settled = "UNKNOWN", None, False
        if action == "uncertain":
            settled = False
        settlement = self._settlement(
            action, result, status=norm_status, start_outcome=outcome,
            settled=settled, billable=billable, disposition=disposition,
            usage=accounting)
        self._save_outcome(settlement)
        return settlement

    def _save_outcome(self, settlement: dict) -> None:
        document = self._load()
        record = {
            "status": settlement.get("status"),
            "result": settlement.get("result"),
            "settlement": settlement,
            "unverified_note": "client-reported usage is not an invoice",
        }
        if settlement.get("settled") and settlement.get("action") in {
                "consume", "release", "release_zero_token", "release_not_started"}:
            document["terminal"] = record
        document["last_settlement"] = settlement
        history = document.setdefault("settlement_history", [])
        history.append({
            "action": settlement.get("action"),
            "status": settlement.get("status"),
            "start_outcome": settlement.get("start_outcome"),
            "billing_disposition": settlement.get("billing_disposition"),
            "settled": settlement.get("settled"),
        })
        if len(history) > 32:
            del history[:-32]
        self._save(document)


class _DelegatedLease:
    """K01 adapter-facing no-op: L01's gate owns the only quota lifecycle."""

    engine = "personal.quota"

    def begin(self, **_kwargs):
        return {"ok": True, "delegated": True, "phase": "L01_GATE"}

    def confirm(self, **_kwargs):
        return {"ok": True, "delegated": True, "phase": "L01_GATE"}

    def consume(self, **_kwargs):
        return {"ok": True, "delegated": True, "phase": "L01_GATE"}

    def uncertain(self, **_kwargs):
        return {"ok": True, "delegated": True, "phase": "L01_GATE"}

    def resolve(self, *_args, **_kwargs):
        return {"ok": True, "delegated": True, "phase": "L01_GATE"}

    def release(self, **_kwargs):
        return {"ok": True, "delegated": True, "phase": "L01_GATE"}


class AdapterAuthority:
    """Injected into the K01 adapter so its prepare() cannot use the local ledger."""

    engine = "personal.quota"

    def __init__(self, gate: AuthorityGate):
        self.gate = gate

    def acquire(self, task, *, attempt_key):
        decision = self.gate.reserve(transport="adapter-prepare")
        policy = decision.get("decision") or {}
        if not decision.get("allowed"):
            return {"allowed": False, "code": decision.get("code"),
                    "reason": decision.get("reason"), "policy": policy}
        from k01.policy import HostQuotaLease
        return {"allowed": True, "code": "ALLOW", "policy": policy,
                "lease": _DelegatedLease(), "quota": decision,
                "engine": "personal.quota"}

    def snapshot(self):
        try:
            return quota.snapshot(self.gate.project)
        except Exception as exc:  # noqa: BLE001 - snapshot is diagnostics only
            return {"error": type(exc).__name__, "detail": str(exc)}

    def reopen_lease(self, attempt_key):
        return None


def assert_local_ledger_test_only(adapter) -> None:
    """Refuse a production send backed by K01's independent bridge ledger."""
    engine = getattr(getattr(adapter, "_authority", None), "engine", None)
    mode = str(getattr(adapter, "mode", "real"))
    if engine == "k01.model-budget" and mode != "test":
        raise GateError("K01_LOCAL_LEDGER_REFUSED_IN_PRODUCTION",
                        "K01's independent ledger is test-only; production uses personal.quota")
