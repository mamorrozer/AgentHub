"""Unified authorization + launch-budget integration for the DeepSeek worker.

Two layers are combined, matching H01/H02 semantics:

* ``personal.authorization.evaluate`` is the single policy authority.  K01
  supplies an explicit project overlay for the ``deepseek`` client instead of
  editing the shared policy tables; a missing project declaration still denies.
* A durable launch ledger implements the H02 lifecycle
  ``RESERVED -> LAUNCHING -> STARTED -> CONSUMED`` with ``RELEASED`` only when
  it is provable that no process was created, and ``UNCERTAIN`` otherwise.

``authorization.mode = "mainline"`` delegates the budget half to
``personal.quota`` when the shared patch is installed.  The default
``"bridge"`` mode deliberately refuses to pretend that patch exists.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from . import bootstrap

bootstrap.install()

from agenthub_workers.storage import atomic_write_json, path_lock, read_json, utc_now  # noqa: E402
from personal import authorization  # noqa: E402

LEDGER_SCHEMA = "agenthub.k01.model-budget/1"
DECISION_SCHEMA = "agenthub.k01.authorization-decision/1"
CAPABILITIES = ("text", "code", "file_write", "run")
TERMINAL_STATES = {"CONSUMED", "RELEASED"}


class BudgetDenied(RuntimeError):
    def __init__(self, code, detail, snapshot=None):
        super().__init__("%s: %s" % (code, detail))
        self.code = code
        self.detail = detail
        self.snapshot = snapshot or {}


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class ModelBudgetLedger:
    """Durable, crash-safe model-request ledger (H02 lifecycle shape)."""

    def __init__(self, path, *, max_requests, max_per_day):
        self.path = Path(path)
        self.max_requests = int(max_requests)
        self.max_per_day = int(max_per_day)

    def _load(self):
        document = read_json(self.path)
        if document is None:
            document = {
                "schema": LEDGER_SCHEMA,
                "unit": "model_requests",
                "limits": {"max_model_requests": self.max_requests,
                           "max_model_requests_per_day": self.max_per_day},
                "records": {},
                "created_at": utc_now(),
                "updated_at": utc_now(),
                "test_only": True,
            }
        limits = document.setdefault("limits", {})
        if limits.get("max_model_requests") != self.max_requests:
            raise BudgetDenied("BUDGET_LIMIT_CHANGED",
                               "max_model_requests cannot change for an existing ledger")
        if limits.get("max_model_requests_per_day") != self.max_per_day:
            raise BudgetDenied("BUDGET_LIMIT_CHANGED",
                               "max_model_requests_per_day cannot change for an existing ledger")
        document.setdefault("records", {})
        return document

    def _save(self, document):
        document["updated_at"] = utc_now()
        atomic_write_json(self.path, document)

    @staticmethod
    def _usage_count(document, day=None):
        used = 0
        for record in document["records"].values():
            if record.get("state") == "RELEASED":
                continue
            if day is not None and record.get("day") != day:
                continue
            used += 1
        return used

    def snapshot(self):
        with path_lock(self.path):
            document = self._load()
            return {
                "schema": document["schema"],
                "max_model_requests": self.max_requests,
                "max_model_requests_per_day": self.max_per_day,
                "used_total": self._usage_count(document),
                "used_today": self._usage_count(document, _today()),
                "records": document["records"],
            }

    def reserve(self, key, meta):
        with path_lock(self.path):
            document = self._load()
            if key in document["records"]:
                return {"state": "IDEMPOTENT", "record": document["records"][key],
                        "snapshot": self.snapshot_locked(document)}
            if self.max_requests <= 0:
                raise BudgetDenied("BUDGET_EXHAUSTED",
                                   "max_model_requests is 0; adapter is disabled",
                                   self.snapshot_locked(document))
            if self._usage_count(document) >= self.max_requests:
                raise BudgetDenied("BUDGET_EXHAUSTED", "total model-request budget exhausted",
                                   self.snapshot_locked(document))
            if (self.max_per_day > 0
                    and self._usage_count(document, _today()) >= self.max_per_day):
                raise BudgetDenied("BUDGET_DAILY_EXHAUSTED",
                                   "daily model-request budget exhausted",
                                   self.snapshot_locked(document))
            record = {
                "attempt_key": key,
                "state": "RESERVED",
                "day": _today(),
                "reserved_at": utc_now(),
                "launching_at": None,
                "started_at": None,
                "terminal_at": None,
                "reason": None,
                "evidence": None,
                "usage": None,
                "session_id": None,
                "model": None,
                "observed_model": None,
                "project": meta.get("project"),
                "client": meta.get("client"),
                "role": meta.get("role"),
                "task_id": meta.get("task_id"),
                "step_id": meta.get("step_id"),
            }
            document["records"][key] = record
            self._save(document)
            return {"state": "RESERVED", "record": record,
                    "snapshot": self.snapshot_locked(document)}

    def begin_launch(self, key, *, evidence):
        with path_lock(self.path):
            document = self._load()
            record = self._require(document, key)
            if record["state"] != "RESERVED":
                return {"ok": record["state"] == "LAUNCHING",
                        "state": record["state"], "code": "BUDGET_STATE_INVALID"}
            record["state"] = "LAUNCHING"
            record["launching_at"] = utc_now()
            record["evidence"] = evidence
            self._save(document)
            return {"ok": True, "state": "LAUNCHING", "record": record}

    def confirm_started(self, key, *, evidence):
        with path_lock(self.path):
            document = self._load()
            record = self._require(document, key)
            if record["state"] != "LAUNCHING":
                return {"ok": False, "state": record["state"], "code": "BUDGET_STATE_INVALID"}
            record["state"] = "STARTED"
            record["started_at"] = utc_now()
            record["evidence"] = evidence
            self._save(document)
            return {"ok": True, "state": "STARTED", "record": record}

    def uncertain(self, key, *, evidence):
        with path_lock(self.path):
            document = self._load()
            record = self._require(document, key)
            if record["state"] in TERMINAL_STATES:
                return {"ok": True, "state": record["state"]}
            record["state"] = "UNCERTAIN"
            record["evidence"] = evidence
            record["reason"] = "UNKNOWN_REQUIRES_RECONCILE"
            self._save(document)
            return {"ok": True, "state": "UNCERTAIN", "record": record}

    def resolve(self, key, outcome, *, evidence, usage=None, session_id=None,
                observed_model=None):
        if outcome not in {"consumed", "not_started"}:
            raise ValueError("outcome must be consumed or not_started")
        with path_lock(self.path):
            document = self._load()
            record = self._require(document, key)
            if record["state"] == "CONSUMED":
                return {"ok": True, "state": "CONSUMED", "record": record}
            if outcome == "not_started":
                if record["state"] in {"STARTED", "UNCERTAIN"} or record.get("started_at"):
                    return {"ok": False, "state": record["state"],
                            "code": "BUDGET_NOT_STARTED_UNPROVEN"}
                record["state"] = "RELEASED"
                record["terminal_at"] = utc_now()
                record["reason"] = "PROVEN_NOT_STARTED"
                record["evidence"] = evidence
                self._save(document)
                return {"ok": True, "state": "RELEASED", "record": record}
            record["state"] = "CONSUMED"
            record["terminal_at"] = utc_now()
            record["reason"] = "MODEL_REQUEST_SENT"
            record["evidence"] = evidence
            record["usage"] = usage
            record["session_id"] = session_id
            record["observed_model"] = observed_model
            self._save(document)
            return {"ok": True, "state": "CONSUMED", "record": record}

    def consume(self, key, *, evidence, usage=None, session_id=None, observed_model=None):
        return self.resolve(key, "consumed", evidence=evidence, usage=usage,
                            session_id=session_id, observed_model=observed_model)

    def release(self, key, *, reason, evidence):
        with path_lock(self.path):
            document = self._load()
            record = self._require(document, key)
            if record.get("started_at") or record["state"] in {"STARTED", "UNCERTAIN"}:
                return {"ok": False, "state": record["state"],
                        "code": "BUDGET_NOT_STARTED_UNPROVEN"}
            if record["state"] in TERMINAL_STATES:
                return {"ok": True, "state": record["state"]}
            record["state"] = "RELEASED"
            record["terminal_at"] = utc_now()
            record["reason"] = reason
            record["evidence"] = evidence
            self._save(document)
            return {"ok": True, "state": "RELEASED", "record": record}

    @staticmethod
    def _require(document, key):
        record = document["records"].get(key)
        if record is None:
            raise BudgetDenied("BUDGET_NOT_RESERVED", "attempt has no budget reservation")
        return record

    def snapshot_locked(self, document):
        return {
            "schema": document["schema"],
            "max_model_requests": self.max_requests,
            "max_model_requests_per_day": self.max_per_day,
            "used_total": self._usage_count(document),
            "used_today": self._usage_count(document, _today()),
            "records": document["records"],
        }


class HostQuotaLease:
    """Lease backed by the shared ``personal.quota`` primitives (patched mainline)."""

    engine = "personal.quota"

    def __init__(self, decision):
        self.decision = decision
        from personal import quota
        self._quota = quota

    def begin(self, *, evidence):
        return self._quota.begin_launch(self.decision)

    def confirm(self, *, evidence):
        return self._quota.confirm_started(self.decision)

    def uncertain(self, *, evidence):
        return self._quota.uncertain(self.decision)

    def consume(self, *, evidence, usage=None, session_id=None, observed_model=None):
        return self._quota.complete(self.decision, usage=usage, session_id=session_id,
                                    observed_model=observed_model)

    def resolve(self, outcome, *, evidence):
        plain = "consumed" if outcome == "consumed" else "not_started"
        return self._quota.resolve(self.decision, plain, evidence=evidence)

    def release(self, *, reason, evidence):
        return self._quota.abort(self.decision, reason)


class LocalLease:
    engine = "k01.model-budget"

    def __init__(self, ledger, key, reservation):
        self.ledger = ledger
        self.key = key
        self.reservation = reservation

    def begin(self, *, evidence):
        return self.ledger.begin_launch(self.key, evidence=evidence)

    def confirm(self, *, evidence):
        return self.ledger.confirm_started(self.key, evidence=evidence)

    def uncertain(self, *, evidence):
        return self.ledger.uncertain(self.key, evidence=evidence)

    def consume(self, *, evidence, usage=None, session_id=None, observed_model=None):
        return self.ledger.consume(self.key, evidence=evidence, usage=usage,
                                   session_id=session_id, observed_model=observed_model)

    def resolve(self, outcome, *, evidence):
        return self.ledger.resolve(self.key, outcome, evidence=evidence)

    def release(self, *, reason, evidence):
        return self.ledger.release(self.key, reason=reason, evidence=evidence)


class AuthorityBridge:
    """Evaluate H01 policy, then reserve one model-request lease."""

    def __init__(self, config, *, project, state_root, core_root, discovery):
        self.config = config
        self.project = Path(project).resolve()
        self.state_root = Path(state_root).resolve()
        self.core_root = Path(core_root).resolve()
        self.discovery = discovery or {}
        mode = str((config.get("authorization") or {}).get("mode") or "bridge").lower()
        self.mode = mode
        budget = config.get("budget") or {}
        ledger_path = budget.get("ledger_path")
        if ledger_path:
            candidate = Path(str(ledger_path))
            if not candidate.is_absolute():
                candidate = self.state_root / candidate
        else:
            candidate = self.state_root / "budget" / "model-budget.json"
        self.ledger = ModelBudgetLedger(
            candidate, max_requests=int(budget.get("max_model_requests", 0)),
            max_per_day=int(budget.get("max_model_requests_per_day", 0)))

    # ------------------------------------------------------------------ policy
    def _runtime(self):
        executable = str(self.config.get("executable") or "")
        return {
            "installed": bool(self.discovery.get("ok") and executable),
            "executable": executable,
            "executable_exists": Path(executable).is_file() if executable else False,
            "verified": {"execute": bool(self.discovery.get("ok"))},
            "headless": True,
            "models": [str(self.config.get("model") or "")],
        }

    def _deepseek_block(self):
        auth = self.config.get("authorization") or {}
        billing = self.config.get("billing") or {}
        verified = auth.get("verified") is True
        source = str(billing.get("source") or "unknown").lower()
        confirmed = billing.get("confirmed") is True
        return {
            "enabled": True,
            "auth_status": "ready" if verified else "unknown",
            "subscription_status": "available" if (verified and confirmed and source != "unknown") else "unknown",
            "billing_source": source if confirmed else "unknown",
            "models": [str(self.config.get("model") or "")],
            "default_model": str(self.config.get("model") or ""),
            "verified": {"execute": bool(self.discovery.get("ok"))},
            "capabilities": list(CAPABILITIES),
        }

    def evaluate(self, task):
        glob = authorization.load_global_policy(self.core_root)
        real = authorization.load_project_policy(self.project, self.core_root)
        allow_undeclared = (self.config.get("authorization") or {}).get(
            "allow_project_without_declaration") is True
        if not real.get("known") and not allow_undeclared:
            return {
                "schema": DECISION_SCHEMA, "allowed": False,
                "code": str(real.get("code") or "PROJECT_NOT_AUTHORIZED"),
                "reason": str(real.get("reason") or "project is not declared"),
                "engine": "personal.authorization.evaluate", "checks": {},
            }
        block = {"deepseek": self._deepseek_block()}
        layers = [{"source": "k01-config:%s" % self.config.get("_config_path"),
                   "block": block, "defaults": {}}] + list(real.get("layers") or [])
        overlay = {
            "known": True, "explicit": True,
            "key": real.get("key") or self.project.name,
            "block": block,
            "defaults": real.get("defaults") or {},
            "layers": layers,
            "document": real.get("document") or {},
            "source": "k01-overlay",
        }
        decision = authorization.evaluate(
            project=self.project, client="deepseek", entrypoint="worker",
            role=str(task.get("role") or "execute"), model=str(self.config.get("model") or ""),
            capabilities=CAPABILITIES, project_policy=overlay, global_policy=glob,
            runtime=self._runtime(), discovery={"clients": {}},
            required_capabilities=CAPABILITIES[:1] + ("code", "file_write"),
        )
        decision["schema"] = DECISION_SCHEMA
        decision["engine"] = "personal.authorization.evaluate"
        return decision

    # --------------------------------------------------------------- acquire
    def acquire(self, task, *, attempt_key):
        """Policy evaluate + one durable model-request reservation."""
        policy = self.evaluate(task)
        if not policy.get("allowed"):
            return {"allowed": False, "code": policy.get("code"),
                    "reason": policy.get("reason"), "policy": policy}
        if self.mode == "off":
            return {"allowed": False, "code": "AUTHORIZATION_MODE_OFF",
                    "reason": "authorization mode off is only valid in test mode",
                    "policy": policy}
        if self.mode == "mainline":
            from personal import quota
            decision = quota.acquire(
                entrypoint="worker", project=self.project, client="deepseek",
                model=str(self.config.get("model") or ""),
                role=str(task.get("role") or "execute"),
                task_id=task.get("task_id"), step_id=task.get("step_id"))
            if not decision.get("allowed"):
                code = str(decision.get("code") or "BUDGET_EXHAUSTED")
                if code in {"BUDGET_EXHAUSTED", "BUDGET_DAILY_EXHAUSTED"}:
                    return {"allowed": False, "code": code,
                            "reason": decision.get("reason"), "policy": policy,
                            "quota": decision}
                return {"allowed": False, "code": "MAINLINE_AUTHORITY_PATCH_REQUIRED",
                        "reason": "shared H01/H02 tables do not yet declare deepseek: %s"
                                  % decision.get("reason"), "policy": policy,
                        "quota": decision}
            return {"allowed": True, "code": "ALLOW", "policy": policy,
                    "lease": HostQuotaLease(decision), "quota": decision,
                    "engine": "personal.quota"}
        meta = {"project": str(self.project), "client": "deepseek",
                "role": str(task.get("role") or "execute"),
                "task_id": task.get("task_id"), "step_id": task.get("step_id")}
        try:
            reservation = self.ledger.reserve(attempt_key, meta)
        except BudgetDenied as exc:
            return {"allowed": False, "code": exc.code, "reason": exc.detail,
                    "policy": policy, "budget": exc.snapshot}
        return {"allowed": True, "code": "ALLOW", "policy": policy,
                "lease": LocalLease(self.ledger, attempt_key, reservation),
                "budget": reservation.get("snapshot"),
                "engine": "k01.model-budget"}

    def snapshot(self):
        try:
            return self.ledger.snapshot()
        except BudgetDenied as exc:
            return {"error": exc.code, "detail": exc.detail}

    def reopen_lease(self, attempt_key):
        """Reattach to an existing reservation after a process restart."""
        record = read_json(self.ledger.path) or {}
        entry = (record.get("records") or {}).get(attempt_key)
        if entry is None or self.mode != "bridge":
            return None
        return LocalLease(self.ledger, attempt_key, {"state": entry.get("state"),
                                                     "record": entry})


def save_decision(path, decision):
    safe = {key: value for key, value in (decision or {}).items() if key != "lease"}
    atomic_write_json(path, safe)
    return path
