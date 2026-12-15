# -*- coding: utf-8 -*-
"""Stable reason codes shared by routing, ledger, budget and orchestrator.

Only codes are exported; the human-readable text stays in the calling module
so an evidence document never depends on translated prose.
"""
from __future__ import annotations

CODES = {
    # route / plan
    "ROUTE_LOCAL": "deterministic operation stays on the zero-model Local path",
    "ROUTE_SINGLE_WORKER": "one worker, one model call, no leader step",
    "ROUTE_PARALLEL_DAG": "parallel modules plus Local verification and review",
    "ROUTE_REUSE_PLAN": "matching plan fingerprint reused, zero planning calls",
    "ROUTE_BLOCKED": "no executable route",
    # authorization / capability
    "CLIENT_UNAUTHORIZED": "client failed the authorization preflight",
    "CAPABILITY_MISSING": "client cannot satisfy the role capabilities",
    "CLIENT_UNHEALTHY": "client health is not usable",
    # budget / quota
    "ORCH_BUDGET_EXHAUSTED": "orchestration launch budget exhausted",
    "BILLABLE_MUST_USE_QUOTA": "billable client must reserve through the quota gate",
    "QUOTA_DENIED": "durable quota gate denied the reservation",
    "DOUBLE_RESERVATION_BLOCKED": "a second ledger tried to reserve the same launch",
    # dispatch ledger
    "DISPATCH_IN_FLIGHT": "an identical dispatch is already in flight",
    "DISPATCH_REPLAY_RESULT": "terminal record already exists; no relaunch",
    "DISPATCH_UNCERTAIN_NO_REPLAY": "UNCERTAIN record is never replayed",
    "PROCESS_DIED_IN_FLIGHT": "owner process disappeared while the dispatch was in flight",
    # review
    "REVIEW_NOT_INDEPENDENT": "reviewer shares an adapter family with an implementer",
    "REVIEWER_IS_IMPLEMENTER": "the reviewer produced the artifact under review",
    "REVIEW_IDENTITY_MISMATCH": "evidence reviewer identity differs from the execution record",
    "REVIEW_RUN_MISMATCH": "evidence is not bound to the current review run",
    "REVIEW_ARTIFACT_MISMATCH": "evidence hash does not match the reviewed artifact",
    "REVIEW_ARTIFACT_UNBOUND": "artifact is not recorded under a non-reviewer step",
    # execution
    "ADAPTER_NOT_INSTALLED": "declared adapter module is not installed",
    "REAL_MODEL_BLOCKED": "real model launch is not enabled for this lab run",
    "LOCAL_COMMAND_FAILED": "local deterministic command failed",
    "WORKER_FAILED": "worker reported failure",
}


def describe(code: str) -> str:
    return CODES.get(code, code)
