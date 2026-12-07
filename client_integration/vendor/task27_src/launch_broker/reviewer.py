"""Durable review inbox + offline synthetic reviewer.

The real independent Reviewer Service (A6.2) is not started here: it requires
sealed config, a pinned key, and OS peer credentials that only an approved
deployment can supply.  This module therefore *enters* the reviewer workflow by
persisting a bound review request, and a clearly-labelled TEST_ONLY reviewer
consumes it.  No business acceptance is claimed.
"""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass

from .canonical import canonical_json_bytes, parse_json_strict, sha256_hex
from .errors import BrokerError, REVIEW_BINDING_MISMATCH, REVIEW_ONLY_TEST_ONLY
from .protocol import verify_dual_launch, verify_dual_outcome
from .store import BrokerStore


@dataclass
class ReviewOutcome:
    review_id: str
    decision: str
    detail: dict

    def as_dict(self) -> dict:
        return {"review_id": self.review_id, "decision": self.decision,
                "detail": self.detail}


class ReviewWorkflow:
    def __init__(self, store: BrokerStore):
        self.store = store

    def request(self, *, attempt_id: str, launch_id: str, grant_id: str,
                artifact_path: str, artifact_sha256: str,
                launch_fact_sha256: str, outcome_fact_sha256: str,
                detail: dict) -> dict:
        if not artifact_sha256 or len(artifact_sha256) != 64:
            raise BrokerError(REVIEW_BINDING_MISMATCH, "artifact hash missing")
        if not launch_fact_sha256 or not outcome_fact_sha256:
            raise BrokerError(REVIEW_BINDING_MISMATCH, "fact hashes missing")
        return self.store.create_review(
            review_id="REVIEW-" + uuid.uuid4().hex,
            attempt_id=attempt_id, launch_id=launch_id, grant_id=grant_id,
            artifact_path=artifact_path, artifact_sha256=artifact_sha256,
            launch_fact_sha256=launch_fact_sha256,
            outcome_fact_sha256=outcome_fact_sha256, detail=detail)


class SyntheticReviewer:
    """TEST_ONLY reviewer that re-computes every stored digest itself."""

    def __init__(self, store: BrokerStore):
        self.store = store

    def run_pending(self) -> list[dict]:
        results = []
        for review in self.store.pending_reviews():
            results.append(self.review(review))
        return results

    def review(self, review: dict) -> dict:
        checks = {}
        try:
            launch = self.store.get_launch(review["launch_id"])
            outcome = self.store.get_outcome(review["launch_id"])
            if outcome is None:
                raise BrokerError(REVIEW_BINDING_MISMATCH, "outcome missing")
            launch_sha = sha256_hex(canonical_json_bytes(launch["fact_hex"]))
            outcome_sha = sha256_hex(canonical_json_bytes(outcome["fact_hex"]))
            checks["launch_fact_sha256"] = launch_sha == review["launch_fact_sha256"]
            checks["outcome_fact_sha256"] = outcome_sha == review["outcome_fact_sha256"]
            checks["stored_launch_sha256"] = launch_sha == launch["fact_sha256"]
            checks["stored_outcome_sha256"] = outcome_sha == outcome["fact_sha256"]
            checks["test_only_launch"] = launch["fact_hex"].get("test_only") is True
            checks["test_only_outcome"] = outcome["fact_hex"].get("test_only") is True
            checks["test_only_mode"] = (launch["fact_hex"].get("mode") == "TEST_ONLY"
                                        and outcome["fact_hex"].get("mode") == "TEST_ONLY")
            checks["artifact_file"] = os.path.isfile(review["artifact_path"])
            if checks["artifact_file"]:
                with open(review["artifact_path"], "rb") as handle:
                    raw = handle.read()
                checks["artifact_sha256"] = sha256_hex(raw) == review["artifact_sha256"]
                doc = parse_json_strict(raw)
                checks["artifact_test_only"] = doc.get("test_only") is True
                checks["artifact_schema"] = doc.get("schema") == "ah.synthetic-artifact/1"
                checks["artifact_status"] = doc.get("status") == "OK"
            if all(checks.values()):
                decision = "REVIEW_ACCEPTED_TEST_ONLY"
                detail = {"reviewer": "SYNTHETIC_TEST_ONLY", "checks": checks,
                          "business_accept_decided": False,
                          "real_pass_claimed": False}
            else:
                decision = "REVIEW_REJECTED"
                detail = {"reviewer": "SYNTHETIC_TEST_ONLY", "checks": checks,
                          "reason": "binding or artifact check failed"}
        except Exception as exc:
            decision = "REVIEW_REJECTED"
            detail = {"reviewer": "SYNTHETIC_TEST_ONLY", "checks": checks,
                      "reason": f"{type(exc).__name__}: {exc}"}
        row = self.store.decide_review(review["review_id"], decision=decision,
                                       detail=detail)
        self.store.mark_attempt(review["review_id"] and self._attempt_for(review),
                                "REVIEW_ACCEPTED" if decision == "REVIEW_ACCEPTED_TEST_ONLY"
                                else "REVIEW_REJECTED", error=None)
        return {"review_id": review["review_id"], "decision": decision,
                "checks": checks, "detail": detail}

    @staticmethod
    def _attempt_for(review: dict) -> str:
        return review["attempt_id"]
