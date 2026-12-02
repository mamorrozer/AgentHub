"""Independent reads of the authoritative PlanStore, Ledger and artifacts.

The reviewer service must not accept caller-supplied ``expected_bindings``.
This module derives every binding from the authoritative stores and from the
actual bytes on disk (one open file descriptor per artifact), and returns both
the digest and the exact bytes so the verifier can publish an immutable copy
instead of trusting a path that may change during hash-to-commit (A16/A17).
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3

from sqlite_init import connect as sqlite_connect

HEX64 = 64


class AuthorityError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _read_file_once(path, *, root, what):
    """Open once, hash the same bytes that are returned (no path re-read)."""
    absolute = os.path.abspath(path)
    real = os.path.realpath(absolute)
    if os.path.islink(absolute):
        raise AuthorityError("UNSAFE_PATH", "%s must not be a symlink" % what)
    if os.path.dirname(real):
        root_real = os.path.realpath(root)
        if os.path.commonpath([root_real, real]) != root_real:
            raise AuthorityError("UNSAFE_PATH", "%s escapes the plan artifact root" % what)
    try:
        with open(real, "rb") as stream:
            data = stream.read()
            stat_result = os.fstat(stream.fileno())
    except OSError as exc:
        raise AuthorityError("UNAVAILABLE", "%s cannot be read: %s" % (what, exc)) from exc
    if stat_result.st_size != len(data):
        raise AuthorityError("SHORT_READ", "%s changed while reading" % what)
    return {"path": real, "bytes": data, "sha256": sha256_bytes(data),
            "size": len(data), "mtime_ns": stat_result.st_mtime_ns}


def _connect_ro(path, what):
    if not os.path.isfile(path):
        raise AuthorityError("UNAVAILABLE", "%s database is missing" % what)
    try:
        return sqlite_connect(path, read_only=True)
    except sqlite3.Error as exc:
        raise AuthorityError("UNAVAILABLE", "%s database cannot be opened: %s" % (what, exc)) from exc


class PlanAuthorityReader:
    """Read-only snapshot builder for one plan step."""

    def __init__(self, plan_db, ledger_db, artifact_root, evidence_root=None):
        self.plan_db = os.path.abspath(plan_db)
        self.ledger_db = os.path.abspath(ledger_db)
        self.artifact_root = os.path.realpath(artifact_root)
        self.evidence_root = os.path.realpath(evidence_root or artifact_root)

    def read(self, plan_id, step_id, *, review_evidence_path=None,
             allow_synthetic=False, synthetic_run_id=None):
        plan_conn = _connect_ro(self.plan_db, "PlanStore")
        try:
            plan = plan_conn.execute("SELECT * FROM plans WHERE plan_id=?",
                                     (plan_id,)).fetchone()
            step = plan_conn.execute(
                "SELECT * FROM plan_steps WHERE plan_id=? AND step_id=?",
                (plan_id, step_id)).fetchone()
        finally:
            plan_conn.close()
        if plan is None or step is None:
            raise AuthorityError("PLAN_NOT_FOUND", "PlanStore has no such plan/step")
        plan, step = dict(plan), dict(step)
        if plan.get("plan_sha256") is None or not step.get("attempt_id"):
            raise AuthorityError("STEP_NOT_BOUND", "plan/step has no authoritative identity")
        if not step.get("artifact_path") or not step.get("artifact_sha256"):
            raise AuthorityError("ARTIFACT_NOT_BOUND", "step has no artifact path/hash")
        if step.get("status") != "COMPLETED_REVIEW_REQUIRED":
            raise AuthorityError("STEP_NOT_REVIEWABLE",
                                 "step status is %r, not COMPLETED_REVIEW_REQUIRED"
                                 % step.get("status"))
        if int(step.get("launches_reserved") or 0) != 0:
            raise AuthorityError("LAUNCH_UNRESOLVED", "step still has reserved launches")

        artifact_path = os.path.join(self.artifact_root, step["artifact_path"])
        artifact = _read_file_once(artifact_path, root=self.artifact_root, what="artifact")
        if artifact["sha256"] != str(step["artifact_sha256"]).lower():
            raise AuthorityError("ARTIFACT_CHANGED",
                                 "artifact bytes no longer match the PlanStore hash")
        checks = json.loads(step.get("checks_json") or "[]")
        if not isinstance(checks, list):
            raise AuthorityError("CHECKS_INVALID", "checks_json is not a list")

        run = None
        run_id = step.get("run_id") or step.get("launch_run_id")
        synthetic = False
        if run_id is None:
            if not allow_synthetic:
                raise AuthorityError("RUN_NOT_BOUND",
                                     "step has no Ledger run; production review is impossible")
            synthetic = True
            prompt_sha256 = sha256_bytes(json.dumps({
                "plan_id": plan_id, "step_id": step_id,
                "attempt_id": step["attempt_id"],
                "run_id": synthetic_run_id,
                "plan_sha256": plan["plan_sha256"],
                "kind": "TEST_ONLY_LOCAL_HANDLER",
            }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
            producer_subject = "producer:TEST_ONLY_LOCAL_HANDLER"
            ledger_state = "TEST_ONLY_NO_LEDGER"
        else:
            ledger_conn = _connect_ro(self.ledger_db, "Ledger")
            try:
                run = ledger_conn.execute("SELECT * FROM runs WHERE run_id=?",
                                          (run_id,)).fetchone()
            finally:
                ledger_conn.close()
            if run is None:
                raise AuthorityError("RUN_NOT_FOUND", "Ledger has no run for this step")
            run = dict(run)
            if run.get("state") != "COMPLETED":
                raise AuthorityError("RUN_NOT_COMPLETED",
                                     "Ledger run state is %r; acceptance requires COMPLETED"
                                     % run.get("state"))
            prompt_sha256 = run.get("prompt_sha256")
            if not prompt_sha256 or not run.get("adapter_id"):
                raise AuthorityError("PROMPT_NOT_BOUND",
                                     "Ledger run has no prompt hash / adapter identity")
            if run.get("plan_sha256") and run["plan_sha256"] != plan["plan_sha256"]:
                raise AuthorityError("PLAN_HASH_MISMATCH",
                                     "Ledger run belongs to another plan revision")
            producer_subject = "producer:" + str(run["adapter_id"])
            ledger_state = run["state"]

        evidence = None
        findings = []
        finding_records = []
        evidence_sha = None
        if review_evidence_path:
            evidence = _read_file_once(review_evidence_path, root=self.evidence_root,
                                       what="review evidence")
            evidence_sha = evidence["sha256"]
            try:
                document = json.loads(evidence["bytes"].decode("utf-8"))
            except (UnicodeError, ValueError) as exc:
                raise AuthorityError("EVIDENCE_NOT_JSON",
                                     "review evidence is not UTF-8 JSON") from exc
            if not isinstance(document, dict):
                raise AuthorityError("EVIDENCE_NOT_OBJECT", "review evidence must be an object")
            from review_policy import normalize_findings
            finding_records, finding_errors = normalize_findings(
                document.get("findings"))
            findings = sorted({item["finding_id"] for item in finding_records})
        else:
            from review_policy import normalize_findings
            finding_records, _errors = normalize_findings([])
            finding_errors = []

        remediation = plan.get("contract_json")
        if isinstance(remediation, str):
            try:
                contract = json.loads(remediation or "{}")
            except ValueError as exc:
                raise AuthorityError("CONTRACT_INVALID", "plan contract JSON is invalid") from exc
        else:
            contract = remediation if isinstance(remediation, dict) else {}
        remediation_link = contract.get("remediation") if isinstance(contract, dict) else None
        from review_policy import requirements_from_contract
        review_requirements = requirements_from_contract(contract)
        remediation_sha = None
        revalidation_sha = None
        revalidation_run = None
        if remediation_link is not None:
            if not isinstance(remediation_link, dict):
                raise AuthorityError("REMEDIATION_INVALID", "remediation link must be an object")
            remediation_sha = sha256_bytes(json.dumps(
                remediation_link, ensure_ascii=False, sort_keys=True,
                separators=(",", ":")).encode("utf-8"))
            revalidation_run_id = remediation_link.get("revalidation_run_id")
            if remediation_link.get("requires_run_and_fresh_review") and not revalidation_run_id:
                raise AuthorityError("REVALIDATION_MISSING",
                                     "remediation requires a fresh revalidation run")
            if revalidation_run_id:
                ledger_conn = _connect_ro(self.ledger_db, "Ledger")
                try:
                    revalidation_run = ledger_conn.execute(
                        "SELECT * FROM runs WHERE run_id=?", (revalidation_run_id,)).fetchone()
                finally:
                    ledger_conn.close()
                if revalidation_run is None or revalidation_run["state"] != "COMPLETED":
                    raise AuthorityError("REVALIDATION_NOT_COMPLETED",
                                         "fresh revalidation run is missing or incomplete")
                revalidation_run = dict(revalidation_run)
                if not revalidation_run.get("prompt_sha256"):
                    raise AuthorityError("REVALIDATION_NOT_BOUND",
                                         "revalidation run has no prompt identity")
                revalidation_sha = sha256_bytes(json.dumps({
                    "run_id": revalidation_run_id,
                    "prompt_sha256": revalidation_run["prompt_sha256"],
                    "adapter_id": revalidation_run.get("adapter_id"),
                    "state": revalidation_run["state"],
                }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))

        return {
            "plan_id": plan_id, "step_id": step_id,
            "attempt_id": str(step["attempt_id"]), "run_id": str(run_id) if run_id else None,
            "plan_sha256": plan["plan_sha256"], "plan_version": plan.get("plan_version"),
            "state_version": int(step.get("fence_epoch") or 0),
            "prompt_sha256": prompt_sha256, "producer_subject": producer_subject,
            "artifact_path": artifact["path"], "artifact_bytes": artifact["bytes"],
            "artifact_sha256": artifact["sha256"], "artifact_size": artifact["size"],
            "artifact_mtime_ns": artifact["mtime_ns"],
            "checks": checks, "all_checks_ok": bool(checks) and all(
                isinstance(c, dict) and c.get("ok") is True for c in checks),
            "review_evidence_path": evidence["path"] if evidence else None,
            "review_evidence_bytes": evidence["bytes"] if evidence else None,
            "review_evidence_sha256": evidence_sha,
            "findings": findings,
            "finding_records": finding_records,
            "finding_errors": finding_errors,
            "review_requirements": review_requirements,
            "finding_set_sha256": sha256_bytes(json.dumps(
                findings, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")),
            "remediation_sha256": remediation_sha,
            "revalidation_evidence_sha256": revalidation_sha,
            "revalidation_run": revalidation_run,
            "ledger_run_state": ledger_state,
            "synthetic_run": synthetic,
            "artifact_root": self.artifact_root,
        }

    def read_envelope_authority(self, envelope):
        """Read the exact authority snapshot named by a signed envelope."""
        return self.read(
            envelope["plan_id"], envelope["step_id"],
            review_evidence_path=envelope.get("review_evidence_path"),
            allow_synthetic=bool(envelope.get("synthetic_run")),
            synthetic_run_id=envelope.get("run_id"),
        )
