"""Synthetic providers, brokers, registries and fault injection for A12.

Everything here is deterministic, offline and test-only. No real provider,
CLI, network, user data root or credential is ever touched.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class BrokerCrash(RuntimeError):
    """Simulated process death between reserve and confirmed start."""


class SessionDisconnect(RuntimeError):
    """Simulated transport/session loss after a start may have happened."""


CRASH = "CRASH"
TIMEOUT = "TIMEOUT"
CANCEL = "CANCEL"
DISCONNECT = "DISCONNECT"
NO_FAULT = "NO_FAULT"


def make_task(
    *,
    layer: str = "LIGHTWEIGHT_INVOKE",
    operation: str = "prepare",
    client_id: str = "codex",
    model_id: str | None = "gpt-6.1-sol",
    permission_state: str = "VERIFIED",
    identity_state: str = "VERIFIED",
    quota_state: str = "VERIFIED",
    approval_epoch: str | None = "__auto__",
    task_id: str = "TASK-001",
    run_id: str = "RUN-001",
    attempt_id: str = "ATT-001",
    max_launches: int = 1,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a valid Agent Task Contract; all authority fields are caller input."""
    if layer == "FULL_GOVERNANCE" and approval_epoch == "__auto__":
        approval_epoch = "epoch-a12-parity"
    if approval_epoch == "__auto__":
        approval_epoch = None
    return {
        "schema": "agenthub.agent-task/1",
        "version": "1.0.0",
        "layer": layer,
        "operation": operation,
        "identity": {
            "leader_task_id": task_id,
            "plan_id": "PLAN-001",
            "step_id": "STEP-001",
            "run_id": run_id,
            "attempt_id": attempt_id,
            "task_id": task_id,
            "client_id": client_id,
        },
        "caller": {
            "role": "LEADER",
            "caller_id": "leader-a12",
            "planning_depth": 0,
            "allow_sub_planning": True,
            "creates_leader_task": False,
        },
        "authority": {
            "permission_state": permission_state,
            "identity_state": identity_state,
            "quota_state": quota_state,
            "execution_tier": "TEST_ONLY",
            "approval_epoch": approval_epoch,
        },
        "target": {
            "client_id": client_id,
            "service_id": None,
            "model_id": model_id,
            "selection_mode": "AUTO",
            "explicit_human_selection": False,
            "is_fallback": False,
            "is_escalation": False,
        },
        "payload": payload or {
            "prompt": "A12 synthetic acceptance check",
            "inputs": [],
            "expected_artifacts": ["result.json"],
        },
        "budget": {"max_launches": max_launches},
        "timeout_seconds": 30,
    }


def as_worker_task(task: dict[str, Any]) -> dict[str, Any]:
    """Project an Agent Task Contract into the flat worker identity shape."""
    ident = task.get("identity") or {}
    payload = task.get("payload") or {}
    return {
        "task_id": ident.get("task_id"),
        "leader_task_id": ident.get("leader_task_id"),
        "plan_id": ident.get("plan_id"),
        "step_id": ident.get("step_id"),
        "run_id": ident.get("run_id"),
        "attempt_id": ident.get("attempt_id"),
        "client_id": ident.get("client_id"),
        "prompt": payload.get("prompt", "A12 synthetic"),
        "inputs": list(payload.get("inputs") or []),
        "expected_artifacts": list(payload.get("expected_artifacts") or []),
        "budget": dict(task.get("budget") or {}),
    }


def agent_record(client_id: str, *, availability: str = "AVAILABLE", blockers=None) -> dict[str, Any]:
    return {"client_id": client_id, "availability": availability,
            "blockers": list(blockers or []), "auth": {"status": "VERIFIED"}}


def catalog_record(client_id: str, model_id: str, *, auth_state: str = "VERIFIED",
                   execution_verified: bool = False, availability: str = "AVAILABLE") -> dict[str, Any]:
    return {
        "service_id": f"svc-{client_id}",
        "channel_id": client_id,
        "client_id": client_id,
        "model_id": model_id,
        "auth": {"state": auth_state},
        "execution": {"verified": execution_verified},
        "availability": availability,
    }


class FakeAgentRegistry:
    def __init__(self, records: list[dict[str, Any]] | None = None):
        self.records = list(records or [])

    def list_agents(self):
        return list(self.records)

    def get_agent(self, client_id: str):
        needle = str(client_id or "").lower()
        for item in self.records:
            if str(item.get("client_id") or "").lower() == needle:
                return item
        return None


class FakeModelCatalog:
    def __init__(self, records: list[dict[str, Any]] | None = None):
        self.records = list(records or [])

    def list_services(self):
        return list(self.records)

    def find_service(self, service_or_model: str):
        key = str(service_or_model or "").strip()
        for item in self.records:
            if key in (item.get("service_id"), item.get("model_id")):
                return item
        return None


class FakeTaskCenter:
    def __init__(self, tasks: list[dict[str, Any]] | None = None):
        self.tasks = list(tasks or [])

    def list_tasks(self):
        return list(self.tasks)

    def get_task(self, task_id: str, *, source_id: str | None = None):
        for item in self.tasks:
            if item.get("task_id") == task_id and (source_id is None or item.get("source") == source_id):
                return item
        return None


@dataclass
class SyntheticProvider:
    """A provider that records every call instead of contacting a real model."""

    responses: dict[str, Any] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)
    fault: str | None = None

    def send(self, request: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(copy.deepcopy(request))
        if self.fault:
            raise RuntimeError(f"SYNTHETIC_PROVIDER_FAULT:{self.fault}")
        return copy.deepcopy(self.responses.get(request.get("kind"), {"state": "DONE"}))

    def zero_calls(self) -> bool:
        return not self.calls


class ScriptedBroker:
    """Host launch broker with deterministic fault injection and an audit trail."""

    is_host_broker = True
    test_only = True

    def __init__(self, *, doctor_status: str = "SUPPORTED_TEST_ONLY",
                 start_fault: str | None = None,
                 poll_states: list[str] | None = None):
        self.doctor_status = doctor_status
        self.start_fault = start_fault
        self.poll_states = list(poll_states or ["RUNNING"])
        self.events: list[dict[str, Any]] = []
        self.handle: dict[str, Any] = {}

    def _event(self, op: str, **payload):
        self.events.append({"op": op, **payload})

    def doctor(self):
        self._event("doctor")
        return {"status": self.doctor_status, "test_only": True, "detail": "synthetic broker"}

    def prepare(self, request):
        self._event("prepare", request=request)
        return {"state": "PREPARED", "prepared_id": "prep-a12", "host_authorized": True}

    def start(self, prepared):
        self._event("start", prepared=prepared)
        if self.start_fault == CRASH:
            raise BrokerCrash("synthetic process death before confirmed start")
        if self.start_fault == TIMEOUT:
            raise TimeoutError("synthetic start timeout")
        if self.start_fault == DISCONNECT:
            raise SessionDisconnect("synthetic session disconnect")
        self.handle = {"launch_id": "launch-a12"}
        return {"state": "STARTED", "started": True, "launch_id": "launch-a12"}

    def poll(self, handle):
        state = self.poll_states[min(len(self.events), len(self.poll_states) - 1)]
        self._event("poll", state=state)
        return {"state": state}

    def cancel(self, handle):
        self._event("cancel")
        return {"state": "CANCELLED"}

    def reconcile(self, handle):
        self._event("reconcile")
        return {"state": "UNKNOWN", "reconcile_required": True}

    def cleanup(self, handle):
        self._event("cleanup")
        return {"state": "CLEANED"}

    def ops(self) -> list[str]:
        return [event["op"] for event in self.events]


@dataclass
class LifecycleObservation:
    decision: dict[str, Any]
    broker_events: list[str]
    terminal_state: str
    budget_snapshot: dict[str, Any] | None = None
    provider_calls: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "decision_status": self.decision.get("status"),
            "reason_code": self.decision.get("reason_code"),
            "model_request": (self.decision.get("data") or {}).get("model_request"),
            "broker_events": self.broker_events,
            "terminal_state": self.terminal_state,
            "budget": self.budget_snapshot,
            "provider_calls": self.provider_calls,
        }


class SyntheticLifecycleRunner:
    """Drive an admitted task through a scripted broker without real execution.

    This is a test harness, not a product implementation. It exists so the same
    scenario can be replayed against a future B03 runner by replacing the
    broker adapter only.
    """

    def __init__(self, router, broker: ScriptedBroker, *, provider: SyntheticProvider | None = None,
                 budget_ledger=None):
        self.router = router
        self.broker = broker
        self.provider = provider or SyntheticProvider()
        self.budget_ledger = budget_ledger

    def run(self, task: dict[str, Any]) -> LifecycleObservation:
        decision = self.router.evaluate(copy.deepcopy(task))
        if decision.get("status") not in ("NEW", "PREPARED"):
            return LifecycleObservation(decision, self.broker.ops(), decision.get("status", "NOT_ADMITTED"),
                                        self._budget_snapshot(), len(self.provider.calls))
        try:
            self.broker.prepare(decision)
            flat_task = as_worker_task(task)
            if self.budget_ledger is not None:
                self.budget_ledger.reserve(flat_task)
            self.broker.start({"prepared_id": "prep-a12"})
            if self.budget_ledger is not None:
                self.budget_ledger.consume(flat_task)
            polled = self.broker.poll(self.broker.handle)
            state = str(polled.get("state") or "UNKNOWN").upper()
            if state == "TIMEOUT":
                self.broker.cancel(self.broker.handle)
                state = "TIMEOUT_CANCELLED"
            elif state == "DISCONNECTED":
                self.broker.reconcile(self.broker.handle)
                state = "UNCERTAIN"
            elif state == "CANCELLED":
                state = "CANCELLED"
        except (BrokerCrash, TimeoutError, SessionDisconnect) as exc:
            state = type(exc).__name__.upper()
            if isinstance(exc, SessionDisconnect):
                self.broker.reconcile(self.broker.handle)
                state = "UNCERTAIN"
        return LifecycleObservation(decision, self.broker.ops(), state,
                                    self._budget_snapshot(), len(self.provider.calls))

    def _budget_snapshot(self):
        return self.budget_ledger.snapshot() if self.budget_ledger is not None else None


def write_file(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path
