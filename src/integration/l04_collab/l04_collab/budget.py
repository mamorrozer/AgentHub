# -*- coding: utf-8 -*-
"""Two ledgers with two jobs -- never one ledger doing both.

``ControllerBudget`` (K08's ``state.budget``)
    Counts **orchestration launches** inside one project state.  It is admission
    control for the local/virtual execution shape: how many worker starts this
    DAG plan may perform.  It is a planning counter, not money and not an
    account balance.

``QuotaGate`` (production SQLite ``quota`` / H01 authority)
    The only fact source for **online allowance**.  One reservation is acquired
    through ``personal.authority.authorize(acquire=True)``; the same decision
    object is later settled exactly once.  Nothing else may reserve, commit or
    refund an online call.

The split is enforced, not documented only:

* a billable client is refused by ``ControllerBudget.try_reserve`` with
  ``BILLABLE_MUST_USE_QUOTA``;
* ``QuotaGate`` never reads or writes ``state.budget``;
* every step carries ``l04_ledger`` (``controller`` / ``quota`` / ``none``) so a
  settle or reconcile is routed back to the ledger that created the row.
"""
from __future__ import annotations

from pathlib import Path

from l04_collab import state

CONTROLLER = "controller"
QUOTA = "quota"
NONE = "none"


class LedgerConflict(RuntimeError):
    """Two ledgers tried to own the same launch."""


def _project(project) -> Path:
    return Path(project).resolve()


def billing_class(client_spec: dict) -> str:
    """``billable`` online, ``virtual`` lab fake, ``fixture`` local fake, or ``none``."""
    billing = str((client_spec or {}).get("billing") or "").strip().lower()
    if billing in ("online", "billable", "paid", "subscription"):
        return "billable"
    if billing in ("virtual", "fake", "simulated"):
        return "virtual"
    if billing in ("fixture", "l01_fixture"):
        return "fixture"
    return "none"


# ---------------------------------------------------------------------------
# orchestration launch budget (state.budget)
# ---------------------------------------------------------------------------
class ControllerBudget:
    ledger = CONTROLLER
    scope = "ORCHESTRATION_LAUNCHES_NON_BILLABLE"
    unit = "worker_start"

    def __init__(self, project):
        self.project = _project(project)

    def view(self) -> dict:
        with state.state_lock(self.project):
            doc = state.read_state(self.project)
            budget = dict(doc.get("budget") or {})
            return {
                "schema": "l04.orchestration-budget/1",
                "ledger": self.ledger,
                "scope": self.scope,
                "unit": self.unit,
                "reserved": int(budget.get("reserved") or 0),
                "used": int(budget.get("used") or 0),
                "max": budget.get("max"),
                "remaining": (None if budget.get("max") is None else
                              max(0, int(budget["max"]) - int(budget.get("used") or 0)
                                  - int(budget.get("reserved") or 0))),
                "authority": "state.budget",
                "note": ("planning counter for non-billable launches; not an online "
                         "quota and not a monetary balance"),
            }

    def try_reserve(self, step_id, *, client_spec, counts_as_launch=True,
                    reason="") -> dict:
        cls = billing_class(client_spec)
        if cls == "billable":
            return {"ok": False, "ledger": QUOTA, "code": "BILLABLE_MUST_USE_QUOTA",
                    "detail": "billable client %r must reserve through QuotaGate"
                              % (client_spec or {}).get("client")}
        if not counts_as_launch:
            return {"ok": True, "ledger": NONE, "code": "ZERO_RESERVATION",
                    "detail": "local deterministic step consumes no launch"}
        doc = state.read_state(self.project)
        if not doc:
            return {"ok": False, "ledger": CONTROLLER, "code": "UNKNOWN_PROJECT"}
        holder = {}

        def mutate(doc):
            step = state.find_step(doc, step_id)
            if step is None:
                holder.update(code="UNKNOWN_STEP")
                return
            if step.get("l04_ledger") == QUOTA or step.get("l04_budget_reserved"):
                holder.update(code="DOUBLE_RESERVATION_BLOCKED",
                              detail="step already carries a %r reservation"
                                     % step.get("l04_ledger"))
                return
            book = doc.setdefault("budget", {"reserved": 0, "used": 0, "max": 8})
            used = int(book.get("used") or 0)
            reserved = int(book.get("reserved") or 0)
            limit = book.get("max")
            if limit is not None and used + reserved >= int(limit):
                holder.update(code="ORCH_BUDGET_EXHAUSTED",
                              detail="used=%d reserved=%d max=%s"
                                     % (used, reserved, limit))
                return
            book["reserved"] = reserved + 1
            step["l04_ledger"] = CONTROLLER
            step["l04_budget_reserved"] = True
            step["l04_budget_reason"] = str(reason or "")
            holder.update(reserved=book["reserved"], used=used, limit=limit,
                          remaining=(None if limit is None
                                     else int(limit) - used - book["reserved"]))

        state.mutate_state(self.project, mutate)
        if holder.get("code"):
            out = {"ok": False, "ledger": CONTROLLER, "code": holder["code"]}
            if holder.get("detail"):
                out["detail"] = holder["detail"]
            return out
        state.append_event(self.project, {
            "kind": "L04_ORCH_BUDGET_RESERVED", "step_id": step_id,
            "reserved": holder["reserved"], "used": holder["used"],
            "max": holder["limit"]})
        return {"ok": True, "ledger": CONTROLLER, "code": "RESERVED",
                "remaining": holder["remaining"]}

    def settle(self, step_id, *, launched, final_status, reason_code="") -> dict:
        """Settle the orchestration counter.  No money, no quota, no refund."""
        holder = {}

        def mutate(doc):
            step = state.find_step(doc, step_id)
            if step is None:
                holder.update(code="UNKNOWN_STEP")
                return
            if not step.get("l04_budget_reserved"):
                holder.update(code="NO_RESERVATION", outcome="none")
                return
            book = doc.setdefault("budget", {"reserved": 0, "used": 0, "max": 8})
            book["reserved"] = max(0, int(book.get("reserved") or 0) - 1)
            outcome = "released"
            if final_status == "UNCERTAIN":
                # A possible in-flight launch keeps its slot until reconciliation.
                book["reserved"] = int(book.get("reserved") or 0) + 1
                step["l04_budget_uncertain"] = True
                outcome = "held_for_reconcile"
            elif launched:
                book["used"] = int(book.get("used") or 0) + 1
                outcome = "consumed"
            step["l04_budget_reserved"] = False
            holder.update(code="SETTLED", outcome=outcome,
                          used=book.get("used"), reserved=book.get("reserved"))

        state.mutate_state(self.project, mutate)
        out = {"ok": holder.get("code") != "UNKNOWN_STEP",
               "code": holder.get("code") or "NO_STATE",
               "outcome": holder.get("outcome") or "none"}
        if holder.get("code") == "SETTLED":
            out.update(used=holder.get("used"), reserved=holder.get("reserved"))
        state.append_event(self.project, {
            "kind": "L04_ORCH_BUDGET_SETTLED", "step_id": step_id,
            "outcome": out["outcome"], "launched": bool(launched),
            "final_status": final_status, "reason_code": reason_code})
        return out


# ---------------------------------------------------------------------------
# online quota gate (SQLite quota)
# ---------------------------------------------------------------------------
class QuotaGate:
    ledger = QUOTA
    scope = "ONLINE_MODEL_CALLS"
    unit = "model_call"

    def __init__(self, project):
        self.project = _project(project)

    def snapshot(self) -> dict:
        from personal import quota  # noqa: WPS433
        view = quota.snapshot(self.project)
        return {"schema": "l04.quota-view/1", "ledger": self.ledger,
                "scope": self.scope, "authority": "sqlite quota",
                "snapshot": view}

    def preflight(self, *, client, role, model=None, capabilities=None) -> dict:
        """Policy + capability check with ``acquire=False``; reserves nothing."""
        from personal import authority  # noqa: WPS433
        decision = authority.evaluate(
            project=self.project, client=client, entrypoint="controller",
            role=role, model=model, required_capabilities=capabilities,
            explicit_local=str(client).lower() == "local")
        return decision

    def reserve(self, *, step_id, client, role, model=None, capabilities=None) -> dict:
        """The only reservation path for an online client (exactly one acquire)."""
        from personal import authority  # noqa: WPS433
        decision = authority.authorize(
            project=self.project, client=client, entrypoint="controller",
            role=role, model=model, required_capabilities=capabilities,
            acquire=True, task_id=step_id, step_id=step_id)
        if not decision.get("allowed"):
            return {"ok": False, "ledger": QUOTA,
                    "code": decision.get("code") or "QUOTA_DENIED",
                    "detail": decision.get("reason") or "",
                    "decision": decision}
        operation_kind = decision.get("operation_kind")
        if operation_kind == "local_zero_model" or decision.get("reservation_id") is None:
            doc = state.read_state(self.project)
            step = state.find_step(doc, step_id)
            if step is not None:
                step["l04_ledger"] = NONE
                step["l04_quota_reservation_id"] = None
                state.save_state(self.project, doc)
            return {"ok": True, "ledger": QUOTA, "code": "ZERO_MODEL",
                    "decision": decision}
        doc = state.read_state(self.project)
        step = state.find_step(doc, step_id)
        if step is None:
            return {"ok": False, "ledger": QUOTA, "code": "UNKNOWN_STEP"}
        if step.get("l04_budget_reserved") or step.get("l04_ledger") == CONTROLLER:
            raise LedgerConflict(
                "step %s already owns a controller reservation; refusing a second ledger"
                % step_id)
        step["l04_ledger"] = QUOTA
        step["l04_quota_reservation_id"] = decision.get("reservation_id")
        step["quota_reservation_id"] = decision.get("reservation_id")
        step["l04_quota_decision"] = {
            "allowed": True,
            "reservation_id": decision.get("reservation_id"),
            "operation_kind": operation_kind,
            "model": decision.get("model"),
            "client": decision.get("client"),
            "role": decision.get("role"),
            "entrypoint": decision.get("entrypoint"),
            "quota": decision.get("quota"),
        }
        state.save_state(self.project, doc)
        state.append_event(self.project, {
            "kind": "L04_QUOTA_RESERVED", "step_id": step_id,
            "client": decision.get("client"),
            "reservation_id": decision.get("reservation_id")})
        return {"ok": True, "ledger": QUOTA, "code": "RESERVED",
                "decision": decision,
                "reservation_id": decision.get("reservation_id")}

    def settle(self, step_id, *, result_status, reason_code="", launched=False,
               evidence="", usage=None) -> dict:
        """Settle exactly once, using H02's classification vocabulary."""
        from personal import quota  # noqa: WPS433
        from l04_collab import h02
        doc = state.read_state(self.project)
        step = state.find_step(doc, step_id)
        if step is None:
            return {"ok": False, "code": "UNKNOWN_STEP"}
        decision = self._decision_for(step)
        if not decision or decision.get("reservation_id") is None:
            return {"ok": True, "code": "NO_RESERVATION", "outcome": "none"}
        if step.get("l04_quota_settled"):
            return {"ok": True, "code": "IDEMPOTENT_SETTLED",
                    "outcome": step.get("l04_quota_outcome")}
        classified = h02.classify_result(result_status, reason_code,
                                         launched=launched, evidence=evidence)
        outcome = classified["outcome"]
        settled = None
        if outcome == "consumed":
            settled = quota.complete(decision, usage=usage)
        elif outcome == "not_started":
            settled = quota.abort(decision, reason=reason_code or "PRELAUNCH_FAILURE")
        else:
            settled = quota.uncertain(decision)
        step["l04_quota_settled"] = True
        step["l04_quota_outcome"] = outcome
        step["l04_quota_settle_result"] = settled
        state.save_state(self.project, doc)
        state.append_event(self.project, {
            "kind": "L04_QUOTA_SETTLED", "step_id": step_id,
            "outcome": outcome, "result_status": result_status,
            "launched": bool(launched), "settled": settled})
        return {"ok": True, "code": "SETTLED", "outcome": outcome,
                "h02": classified, "settled": settled}

    def abort_prelaunch(self, step_id, reason) -> dict:
        """Release a reservation only when no send can have happened."""
        from personal import quota  # noqa: WPS433
        doc = state.read_state(self.project)
        step = state.find_step(doc, step_id)
        if step is None:
            return {"ok": False, "code": "UNKNOWN_STEP"}
        decision = self._decision_for(step)
        if not decision or decision.get("reservation_id") is None:
            return {"ok": True, "code": "NO_RESERVATION", "outcome": "none"}
        if step.get("l04_quota_settled"):
            return {"ok": True, "code": "IDEMPOTENT_SETTLED",
                    "outcome": step.get("l04_quota_outcome")}
        settled = quota.abort(decision, reason=str(reason or "PRELAUNCH_FAILURE"))
        step["l04_quota_settled"] = True
        step["l04_quota_outcome"] = "not_started"
        step["l04_quota_settle_result"] = settled
        state.save_state(self.project, doc)
        return {"ok": True, "code": "SETTLED", "outcome": "not_started",
                "settled": settled}

    def _decision_for(self, step) -> dict:
        decision = step.get("l04_quota_decision")
        if isinstance(decision, dict):
            return decision
        rid = step.get("l04_quota_reservation_id") or step.get("quota_reservation_id")
        if rid is None:
            return {}
        return {"allowed": True, "reservation_id": rid,
                "operation_kind": "model_call",
                "model": step.get("model")}


# ---------------------------------------------------------------------------
# routing helper: which ledger does this step use?
# ---------------------------------------------------------------------------
def adapter_owned(client_spec: dict) -> bool:
    """True when the adapter (L01 AuthorityGate) owns the quota reservation."""
    spec = client_spec or {}
    owner = str(spec.get("quota_owner") or spec.get("reservation_owner") or "").lower()
    return owner in ("adapter", "l01", "worker")


def ledger_for(client_spec: dict, *, mode: str, counts_as_launch=True) -> str:
    cls = billing_class(client_spec)
    if cls == "billable":
        return NONE if adapter_owned(client_spec) else QUOTA
    if not counts_as_launch:
        return NONE
    return CONTROLLER


def assert_single_ledger(client_spec, ledger_name) -> None:
    expected = ledger_for(client_spec, mode="", counts_as_launch=True)
    cls = billing_class(client_spec)
    if cls == "billable" and not adapter_owned(client_spec) and ledger_name != QUOTA:
        raise LedgerConflict("billable client %r cannot use ledger %r"
                             % ((client_spec or {}).get("client"), ledger_name))
    if cls == "billable" and adapter_owned(client_spec) and ledger_name != NONE:
        raise LedgerConflict("adapter-owned client %r must not reserve in L04"
                             % ((client_spec or {}).get("client"),))
    if cls != "billable" and ledger_name == QUOTA:
        raise LedgerConflict("non-billable client %r cannot reserve quota"
                             % (client_spec or {}).get("client"))
