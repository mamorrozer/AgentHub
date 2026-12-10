"""Authority lifecycle: task/attempt persistence, Grant issuance, artifact check
and hand-off to the reviewer workflow.

The Authority never treats an envelope's self-reported SHA-256 as authority:
it recomputes every signed digest from the signed bytes and re-verifies both
signature projections before changing an attempt or a budget.
"""
from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass

from .binding import Binding
from .canonical import canonical_json_bytes, iso_sec, parse_json_strict, sha256_hex
from .crypto import PublicKey, SigningKey, verify_hex
from .errors import (ARTIFACT_BINDING_MISMATCH, ARTIFACT_HASH_MISMATCH,
                     ARTIFACT_MISSING, ARTIFACT_SCHEMA_INVALID,
                     ARTIFACT_STATUS_NOT_OK, ARTIFACT_NOT_TEST_ONLY,
                     BrokerError, DUAL_PROJECTION_MISMATCH, FACT_BINDING_MISMATCH,
                     LAUNCH_FACT_SIGNATURE_INVALID, UNKNOWN_OUTCOME)
from .facts import ProcessObservation
from .protocol import (GrantEnvelope, PROTOCOL_VERSION, bind_fact_to_grant,
                       bind_outcome_to_launch, build_grant, is_not_started,
                       sign_grant, verify_dual_launch, verify_dual_outcome)
from .reviewer import ReviewWorkflow, SyntheticReviewer
from .store import BrokerStore
from .workenv import work_paths


@dataclass
class ArtifactCheck:
    ok: bool
    code: str
    sha256: str | None
    path: str
    detail: dict

    def as_dict(self) -> dict:
        return {"ok": self.ok, "code": self.code, "sha256": self.sha256,
                "path": self.path, "detail": self.detail}


class AuthorityLifecycle:
    def __init__(self, store: BrokerStore, *, authority_key: SigningKey,
                 host_public: PublicKey, executor_identity: str,
                 executor_sid: str, work_root: str,
                 issuer: str = "AH-AUTHORITY", audience: str = "AH-HOST",
                 grant_backend=None, ledger=None, reviewer=None,
                 host_instance_id: str | None = None):
        self.store = store
        self.authority_key = authority_key
        self.authority_public = authority_key.public_key
        self.host_public = host_public
        self.executor_identity = executor_identity
        self.executor_sid = executor_sid
        self.work_root = work_root
        self.issuer = issuer
        self.audience = audience
        self.grant_backend = grant_backend
        self.ledger = ledger
        self.reviewer = reviewer or SyntheticReviewer(store)
        self.host_instance_id = host_instance_id

    # ---------------------------------------------------------------- task
    def create_task(self, *, task_id: str, plan_id: str, step_id: str,
                    run_id: str, attempt_id: str, task_spec: dict,
                    expected_answer: int) -> dict:
        return self.store.create_task(
            task_id=task_id, plan_id=plan_id, step_id=step_id, run_id=run_id,
            attempt_id=attempt_id, task_spec=task_spec,
            executor_identity=self.executor_identity,
            executor_sid=self.executor_sid, expected_answer=expected_answer)

    # --------------------------------------------------------------- grant
    def prepare_launch(self, attempt_id: str, *, binding: Binding,
                       execution_mode: str = "TEST_ONLY_SAME_USER",
                       request_sha256: str | None = None) -> dict:
        attempt = self.store.reserve_budget(attempt_id)
        try:
            if self.ledger is not None:
                self.ledger.acquire(attempt["run_id"])
            if request_sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", request_sha256):
                raise BrokerError("LAUNCH_REQUEST_HASH_INVALID",
                                  "request_sha256 must be a lowercase SHA-256 digest")
            body = build_grant(
                plan_id=attempt["plan_id"], step_id=attempt["step_id"],
                run_id=attempt["run_id"], attempt_id=attempt["attempt_id"],
                binding=binding, authority_key=self.authority_public,
                issuer=self.issuer, audience=self.audience,
                execution_mode=execution_mode,
                # The signed grant id commits to the adapter's canonical
                # request digest without changing the frozen wire schema.
                grant_id=("GRANT-" + request_sha256) if request_sha256 else None)
            envelope = sign_grant(body, self.authority_key)
            self.store.record_grant(body=body, signed=envelope.signed,
                                    body_sha256=envelope.body_sha256,
                                    signed_sha256=envelope.signed_sha256)
            if self.grant_backend is not None:
                self.grant_backend.issue(envelope.signed)
            self.store.set_attempt_grant(attempt_id, body["grant_id"])
            self.store.mark_attempt(attempt_id, "GRANT_ISSUED")
            return {
                "payload": envelope.as_dict(),
                "request": {
                    "protocol_version": PROTOCOL_VERSION,
                    "plan_id": body["plan_id"], "step_id": body["step_id"],
                    "run_id": body["run_id"], "attempt_id": body["attempt_id"],
                    "argv": list(body["argv"]), "env": list(body["env"]),
                    "cwd": body["cwd"],
                    "executor_identity": body["executor_identity"],
                    "executor_sid": body["executor_sid"],
                    "executable_path": body["executable_path"],
                    "executable_sha256": body["executable_sha256"],
                    "timeout_seconds": body["timeout_seconds"],
                },
            }
        except Exception:
            try:
                self.store.release_budget(attempt_id, reason="GRANT_ISSUANCE_FAILED")
                self.store.mark_attempt(attempt_id, "BLOCKED",
                                        error="GRANT_ISSUANCE_FAILED")
            except BrokerError:
                pass
            raise

    # -------------------------------------------------------------- accept
    def accept(self, attempt_id: str, envelope: dict, launch_result: dict,
               outcome_result: dict | None = None) -> dict:
        attempt = self.store.get_attempt_with_task(attempt_id)
        task = attempt["task"]
        expected_answer = int(task["expected_answer"])
        grant = envelope["payload"]["body"]
        grant_sha = envelope["payload"]["body_sha256"]

        status = launch_result.get("status")
        if status == "REFUSED":
            if self._grant_unconsumed(grant["grant_id"]):
                self.store.release_budget(attempt_id, reason=launch_result.get("code", "REFUSED"))
                self.store.mark_attempt(attempt_id, "BLOCKED",
                                        error=launch_result.get("code", "REFUSED"))
                return {"status": "REFUSED", "code": launch_result.get("code"),
                        "attempt_state": "BLOCKED", "budget": self._budget(attempt_id),
                        "test_only": True}
            self.store.mark_attempt(attempt_id, "UNKNOWN", error=launch_result.get("code"))
            return {"status": "UNKNOWN", "code": launch_result.get("code"),
                    "attempt_state": "UNKNOWN", "budget": self._budget(attempt_id),
                    "test_only": True}

        if status == "REPLAYED":
            self.store.mark_attempt(attempt_id, "UNKNOWN",
                                    error="LAUNCH_GRANT_REPLAYED")
            return {"status": "REPLAYED", "code": "LAUNCH_GRANT_REPLAYED",
                    "attempt_state": "UNKNOWN", "budget": self._budget(attempt_id),
                    "test_only": True}

        if status == "NOT_STARTED":
            projections = self._verify_launch(grant, launch_result)
            if not is_not_started(projections.body):
                raise BrokerError(FACT_BINDING_MISMATCH,
                                  "NOT_STARTED result carries a started fact")
            self.store.release_budget(attempt_id, reason=launch_result.get("code", "NOT_STARTED"))
            self.store.mark_attempt(attempt_id, "NOT_STARTED",
                                    error=launch_result.get("code"),
                                    launch_id=launch_result.get("launch_id"))
            if self.ledger is not None:
                self.ledger.uncertain(attempt["run_id"], launch_result.get("code"))
            return {"status": "NOT_STARTED", "code": launch_result.get("code"),
                    "attempt_state": "NOT_STARTED", "budget": self._budget(attempt_id),
                    "launch_fact_sha256": projections.hex_sha256,
                    "launch_id": launch_result.get("launch_id"),
                    "test_only": True}

        if status == "UNKNOWN":
            launch_fact_sha = launch_result.get("fact_sha256")
            if launch_result.get("fact") is not None:
                projections = self._verify_launch(grant, launch_result)
                if projections.body.get("started") is True:
                    self.store.consume_budget(attempt_id, reason="RECOVERED_STARTED_FACT")
                    launch_fact_sha = projections.hex_sha256
            self.store.mark_attempt(attempt_id, "UNKNOWN",
                                    error=launch_result.get("code"), launch_id=launch_result.get("launch_id"))
            if self.ledger is not None:
                self.ledger.uncertain(attempt["run_id"], launch_result.get("code"))
            return {"status": "UNKNOWN", "code": launch_result.get("code"),
                    "attempt_state": "UNKNOWN", "budget": self._budget(attempt_id),
                    "launch_fact_sha256": launch_fact_sha,
                    "launch_id": launch_result.get("launch_id"),
                    "test_only": True}

        if status != "STARTED":
            raise BrokerError(FACT_BINDING_MISMATCH, f"unexpected launch status {status!r}")

        launch = self._verify_launch(grant, launch_result)
        if launch.body.get("started") is not True:
            raise BrokerError(FACT_BINDING_MISMATCH, "STARTED result has started=false")
        self.store.consume_budget(attempt_id, reason="VERIFIED_LAUNCH_FACT")
        self.store.mark_attempt(attempt_id, "LAUNCHED",
                                launch_id=launch_result.get("launch_id"))
        if self.ledger is not None:
            self.ledger.running(attempt["run_id"])

        if outcome_result is None or outcome_result.get("status") != "OUTCOME":
            self.store.mark_attempt(attempt_id, "UNKNOWN",
                                    error=(outcome_result or {}).get("code", UNKNOWN_OUTCOME))
            if self.ledger is not None:
                self.ledger.uncertain(attempt["run_id"], "OUTCOME_UNKNOWN")
            return {"status": "UNKNOWN", "code": (outcome_result or {}).get("code", UNKNOWN_OUTCOME),
                    "attempt_state": "UNKNOWN", "budget": self._budget(attempt_id),
                    "launch_fact_sha256": launch.hex_sha256,
                    "launch_id": launch_result.get("launch_id"), "test_only": True}

        outcome = self._verify_outcome(launch, outcome_result)
        if not outcome.body.get("tree_empty"):
            self.store.mark_attempt(attempt_id, "UNKNOWN",
                                    error="CHILD_PROCESS_TREE_NOT_EMPTY")
            if self.ledger is not None:
                self.ledger.uncertain(attempt["run_id"], "TREE_NOT_EMPTY")
            return {"status": "UNKNOWN", "code": "CHILD_PROCESS_TREE_NOT_EMPTY",
                    "attempt_state": "UNKNOWN", "budget": self._budget(attempt_id),
                    "launch_fact_sha256": launch.hex_sha256,
                    "outcome_fact_sha256": outcome.hex_sha256, "test_only": True}

        if outcome.body.get("outcome") == "FAILED":
            self.store.mark_attempt(attempt_id, "FAILED",
                                    error="EXIT_NONZERO" if not outcome.body.get("timed_out") else "TIMEOUT")
            if self.ledger is not None:
                self.ledger.fail(attempt["run_id"], "TIMEOUT" if outcome.body.get("timed_out") else "EXIT_NONZERO",
                                 int(outcome.body.get("exit_code", 1)))
            return {"status": "FAILED", "code": "TIMEOUT" if outcome.body.get("timed_out") else "EXIT_NONZERO",
                    "attempt_state": "FAILED", "budget": self._budget(attempt_id),
                    "launch_fact_sha256": launch.hex_sha256,
                    "outcome_fact_sha256": outcome.hex_sha256,
                    "exit_code": outcome.body.get("exit_code"), "test_only": True}

        artifact = self.check_artifact(
            attempt_id, expected_answer=expected_answer,
            expected_sha256=outcome.body.get("artifact_sha256"),
            hint_path=(launch_result.get("detail") or {}).get("artifact_path"))
        if not artifact.ok:
            self.store.mark_attempt(attempt_id, "FAILED", error=artifact.code)
            if self.ledger is not None:
                self.ledger.fail(attempt["run_id"], artifact.code, 0)
            return {"status": "FAILED", "code": artifact.code,
                    "attempt_state": "FAILED", "budget": self._budget(attempt_id),
                    "artifact": artifact.as_dict(),
                    "launch_fact_sha256": launch.hex_sha256,
                    "outcome_fact_sha256": outcome.hex_sha256, "test_only": True}

        review = self.reviewer_workflow.request(
            attempt_id=attempt_id, launch_id=launch_result["launch_id"],
            grant_id=grant["grant_id"], artifact_path=artifact.path,
            artifact_sha256=artifact.sha256 or "",
            launch_fact_sha256=launch.hex_sha256,
            outcome_fact_sha256=outcome.hex_sha256,
            detail={"schema": "ah-review-request/1", "test_only": True,
                    "attempt_state": "REVIEW_PENDING",
                    "artifact_schema": "ah.synthetic-artifact/1"})
        self.store.mark_attempt(attempt_id, "REVIEW_PENDING",
                                launch_id=launch_result["launch_id"])
        reviews = self.reviewer.run_pending()
        decision = "REVIEW_PENDING"
        for item in reviews:
            if item["review_id"] == review["review_id"]:
                decision = item["decision"]
        final_state = "REVIEW_ACCEPTED" if decision == "REVIEW_ACCEPTED_TEST_ONLY" else "REVIEW_REJECTED"
        if decision != "REVIEW_PENDING":
            self.store.mark_attempt(attempt_id, final_state)
        if decision == "REVIEW_ACCEPTED_TEST_ONLY" and self.ledger is not None:
            self.ledger.complete(attempt["run_id"], artifact.sha256 or "")
        elif decision == "REVIEW_REJECTED" and self.ledger is not None:
            self.ledger.fail(attempt["run_id"], "REVIEW_REJECTED", 0)
        return {"status": "REVIEW_ACCEPTED_TEST_ONLY" if decision == "REVIEW_ACCEPTED_TEST_ONLY" else "REVIEW_PENDING",
                "code": decision,
                "attempt_state": self.store.get_attempt(attempt_id)["state"],
                "budget": self._budget(attempt_id),
                "review_id": review["review_id"],
                "artifact": artifact.as_dict(),
                "launch_fact_sha256": launch.hex_sha256,
                "outcome_fact_sha256": outcome.hex_sha256,
                "test_only": True}

    @property
    def reviewer_workflow(self) -> ReviewWorkflow:
        if not hasattr(self, "_review_workflow"):
            self._review_workflow = ReviewWorkflow(self.store)
        return self._review_workflow

    # ----------------------------------------------------------- verification
    def _verify_launch(self, grant: dict, launch_result: dict):
        if launch_result.get("fact") is None or launch_result.get("a6_fact") is None:
            raise BrokerError(FACT_BINDING_MISMATCH, "launch fact projections missing")
        projections = verify_dual_launch(
            launch_result["fact"], launch_result["a6_fact"], self.host_public)
        recomputed = sha256_hex(canonical_json_bytes(projections.signed_hex))
        if launch_result.get("fact_sha256") != recomputed:
            raise BrokerError(DUAL_PROJECTION_MISMATCH,
                              "caller-reported launch hash is not the signed bytes")
        bind_fact_to_grant(projections.body, grant)
        if projections.body.get("launch_id") != launch_result.get("launch_id"):
            raise BrokerError(FACT_BINDING_MISMATCH, "launch id mismatch")
        if projections.body.get("executor_sid") != self.executor_sid:
            raise BrokerError(FACT_BINDING_MISMATCH, "executor SID differs from Authority binding")
        if projections.body.get("execution_mode") != grant.get("execution_mode"):
            raise BrokerError(FACT_BINDING_MISMATCH, "execution mode differs from Grant")
        if self.host_instance_id and projections.body.get("host_instance_id") != self.host_instance_id:
            raise BrokerError(FACT_BINDING_MISMATCH, "unexpected Host instance")
        if projections.body.get("isolation_claim") == "SECURITY_SANDBOX_VERIFIED":
            raise BrokerError("TEST_ONLY_ESCALATION", "TEST_ONLY run claims a verified sandbox")
        return projections

    def _verify_outcome(self, launch, outcome_result: dict):
        if outcome_result.get("fact") is None or outcome_result.get("a6_fact") is None:
            raise BrokerError(FACT_BINDING_MISMATCH, "outcome fact projections missing")
        projections = verify_dual_outcome(
            outcome_result["fact"], outcome_result["a6_fact"], self.host_public)
        recomputed = sha256_hex(canonical_json_bytes(projections.signed_hex))
        if outcome_result.get("fact_sha256") != recomputed:
            raise BrokerError(DUAL_PROJECTION_MISMATCH,
                              "caller-reported outcome hash is not the signed bytes")
        bind_outcome_to_launch(projections.body, launch.body)
        if projections.body.get("launch_fact_sha256") != launch.hex_sha256:
            raise BrokerError(FACT_BINDING_MISMATCH,
                              "outcome does not bind the verified launch fact")
        if projections.body.get("outcome") not in ("SUCCEEDED", "FAILED"):
            raise BrokerError(FACT_BINDING_MISMATCH, "non-terminal outcome")
        return projections

    def _grant_unconsumed(self, grant_id: str) -> bool:
        try:
            if self.grant_backend is not None and hasattr(self.grant_backend, "is_consumed"):
                return not self.grant_backend.is_consumed(grant_id)
            row = self.store.get_grant(grant_id)
            return not bool(row["consumed"])
        except BrokerError:
            return False

    def _budget(self, attempt_id: str) -> dict:
        attempt = self.store.get_attempt(attempt_id)
        return {"total": attempt["budget_total"],
                "reserved": attempt["budget_reserved"],
                "used": attempt["budget_used"], "state": attempt["state"]}

    # -------------------------------------------------------------- artifact
    def check_artifact(self, attempt_id: str, *, expected_answer: int,
                       expected_sha256: str | None,
                       hint_path: str | None = None) -> ArtifactCheck:
        task = self.store.get_attempt_with_task(attempt_id)
        default_path = work_paths(self.work_root, attempt_id)["artifact_path"]
        path = hint_path or default_path
        if not os.path.isabs(path):
            return ArtifactCheck(False, ARTIFACT_SCHEMA_INVALID, None, path, {})
        if not _is_within(path, self.work_root):
            return ArtifactCheck(False, ARTIFACT_SCHEMA_INVALID, None, path,
                                 {"reason": "artifact path escapes work_root"})
        if not os.path.isfile(path):
            return ArtifactCheck(False, ARTIFACT_MISSING, None, path, {})
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
        except OSError as exc:
            return ArtifactCheck(False, ARTIFACT_MISSING, None, path, {"error": str(exc)})
        digest = sha256_hex(raw)
        if expected_sha256 is not None and digest != expected_sha256:
            return ArtifactCheck(False, ARTIFACT_HASH_MISMATCH, digest, path,
                                 {"expected": expected_sha256, "actual": digest})
        try:
            doc = parse_json_strict(raw)
        except BrokerError as exc:
            return ArtifactCheck(False, ARTIFACT_SCHEMA_INVALID, digest, path,
                                 {"error": str(exc)})
        if not isinstance(doc, dict):
            return ArtifactCheck(False, ARTIFACT_SCHEMA_INVALID, digest, path, {})
        task_row = task["task"]
        expected_ids = (task_row["task_id"], task_row["run_id"], task_row["attempt_id"])
        if (doc.get("task_id"), doc.get("run_id"), doc.get("attempt_id")) != expected_ids:
            return ArtifactCheck(False, ARTIFACT_BINDING_MISMATCH, digest, path,
                                 {"expected": expected_ids})
        if doc.get("schema") != "ah.synthetic-artifact/1":
            return ArtifactCheck(False, ARTIFACT_SCHEMA_INVALID, digest, path,
                                 {"schema": doc.get("schema")})
        if doc.get("test_only") is not True:
            return ArtifactCheck(False, ARTIFACT_NOT_TEST_ONLY, digest, path, {})
        if doc.get("status") != "OK":
            return ArtifactCheck(False, ARTIFACT_STATUS_NOT_OK, digest, path,
                                 {"status": doc.get("status")})
        result = doc.get("result")
        if not isinstance(result, dict) or isinstance(result.get("answer"), bool) \
                or result.get("answer") != expected_answer:
            return ArtifactCheck(False, ARTIFACT_BINDING_MISMATCH, digest, path,
                                 {"expected_answer": expected_answer,
                                  "actual": (result or {}).get("answer")})
        return ArtifactCheck(True, "ARTIFACT_OK", digest, path,
                             {"answer": result.get("answer"),
                              "worker_pid": result.get("worker_pid")})


def _is_within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == os.path.abspath(root)
    except ValueError:
        return False
