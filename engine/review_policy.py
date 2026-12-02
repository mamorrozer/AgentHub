"""RC2 review policy and signed review-conclusion protocol.

The reviewer service evaluates the *actual* artifact bytes, the objective
checks persisted by the executor, the finding set produced by the review and
the declared requirements.  The conclusion is derived here, never supplied by
a caller:

    ACCEPT           - every mandatory requirement is satisfied
    REJECT           - objective/check/artifact failure or an open blocking finding
    REVIEW_REQUIRED  - the review inputs are incomplete or a major finding is open

The document deliberately carries ``business_accept_decided: false``: signing a
review conclusion is not a PlanStore commit.  Only Authority/Gate may decide the
business submission after verifying this signed conclusion against its own
authoritative read.
"""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone

from os_identity.protocol import canonical_json_bytes

POLICY_ID = "AH-REVIEW-POLICY/1"
POLICY_VERSION = 1
CONCLUSION_SCHEMA = "ah-review-conclusion/1"
SEVERITIES = ("blocking", "major", "minor", "info")
STATUSES = ("open", "resolved")

POLICY_DOCUMENT = {
    "schema": "ah-review-policy/1",
    "id": POLICY_ID,
    "version": POLICY_VERSION,
    "rules": [
        {"id": "R-ARTIFACT", "text": "artifact bytes must exist and match PlanStore"},
        {"id": "R-CHECKS", "text": "objective checks must be present and all pass"},
        {"id": "R-FINDINGS", "text": "findings must be well formed and resolved by severity"},
        {"id": "R-BLOCKING", "text": "an open blocking finding rejects the artifact"},
        {"id": "R-MAJOR", "text": "an open major finding requires another review"},
        {"id": "R-REVALIDATION", "text": "declared remediation requires a fresh revalidation run"},
        {"id": "R-REQUIREMENTS", "text": "every mandatory requirement must be satisfied"},
        {"id": "R-SEPARATION", "text": "reviewer and producer identities must differ"},
    ],
    "conclusion_precedence": ["REJECT", "REVIEW_REQUIRED", "ACCEPT"],
    "severity_effect": {
        "blocking": "open finding => REJECT",
        "major": "open finding => REVIEW_REQUIRED",
        "minor": "open finding is reported but does not block acceptance",
        "info": "open finding is reported but does not block acceptance",
    },
}
POLICY_SHA256 = hashlib.sha256(canonical_json_bytes(POLICY_DOCUMENT)).hexdigest()


class ReviewPolicyError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _now_iso(now=None):
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def normalize_findings(records):
    """Normalise either legacy string findings or structured finding objects.

    Returns ``(normalised, errors)``.  A legacy string finding is conservatively
    treated as an open blocking finding: it was recorded precisely because the
    reviewer considered the artifact unacceptable.
    """
    normalized, errors = [], []
    if records is None:
        return [], ["FINDING_SET_MISSING"]
    if not isinstance(records, list):
        return [], ["FINDING_SET_NOT_LIST"]
    seen = set()
    for index, item in enumerate(records):
        if isinstance(item, str):
            if not item.strip():
                errors.append("FINDING_EMPTY")
                continue
            finding_id, severity, status = item.strip(), "blocking", "open"
            summary = item.strip()
        elif isinstance(item, dict):
            finding_id = item.get("finding_id") or item.get("id")
            severity = item.get("severity")
            status = item.get("status", "open")
            summary = item.get("summary") or item.get("issue") or ""
            if not isinstance(finding_id, str) or not finding_id.strip():
                errors.append("FINDING_ID_MISSING")
                continue
            if severity not in SEVERITIES:
                errors.append("FINDING_SEVERITY_INVALID:%s" % finding_id)
                continue
            if status not in STATUSES:
                errors.append("FINDING_STATUS_INVALID:%s" % finding_id)
                continue
            finding_id = finding_id.strip()
        else:
            errors.append("FINDING_TYPE_INVALID")
            continue
        if finding_id in seen:
            errors.append("FINDING_ID_DUPLICATE:%s" % finding_id)
            continue
        seen.add(finding_id)
        normalized.append({
            "finding_id": finding_id,
            "severity": severity,
            "status": status,
            "summary": str(summary),
        })
    normalized.sort(key=lambda item: item["finding_id"])
    return normalized, errors


def _normalize_checks(snapshot):
    raw = snapshot.get("checks")
    checks, errors = [], []
    if not isinstance(raw, list) or not raw:
        return [], ["OBJECTIVE_CHECKS_MISSING"]
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append("CHECK_NOT_OBJECT")
            continue
        check_id = item.get("check_id") or item.get("id") or "CHK-%02d" % (index + 1)
        ok = item.get("ok") is True
        checks.append({"check_id": str(check_id), "ok": ok,
                       "detail": str(item.get("detail", ""))})
        if not ok:
            errors.append("OBJECTIVE_CHECK_FAILED:%s" % check_id)
    if not checks:
        errors.append("OBJECTIVE_CHECKS_MISSING")
    return checks, errors


def _derived_checks(snapshot):
    artifact_ok = bool(snapshot.get("artifact_bytes")) and (
        snapshot.get("artifact_sha256") == hashlib.sha256(
            bytes(snapshot["artifact_bytes"])).hexdigest())
    return [
        {"check_id": "ARTIFACT-DIGEST", "ok": artifact_ok,
         "detail": "artifact bytes hash to the PlanStore digest"},
        {"check_id": "RUN-BINDING", "ok": bool(snapshot.get("run_id"))
         or bool(snapshot.get("synthetic_run")),
         "detail": "a Ledger run or an explicit TEST_ONLY synthetic run is bound"},
        {"check_id": "IDENTITY-SEPARATION",
         "ok": snapshot.get("reviewer_subject") != snapshot.get("producer_subject"),
         "detail": "reviewer and producer identities differ"},
    ]


def _requirements(requirements):
    if requirements is None:
        items = [
            {"requirement_id": "REQ-ARTIFACT", "text": "artifact matches PlanStore",
             "mandatory": True},
            {"requirement_id": "REQ-CHECKS", "text": "objective checks all pass",
             "mandatory": True},
            {"requirement_id": "REQ-FINDINGS", "text": "no open blocking finding",
             "mandatory": True},
            {"requirement_id": "REQ-SEPARATION", "text": "producer/reviewer separated",
             "mandatory": True},
        ]
    elif isinstance(requirements, list):
        items = []
        for index, item in enumerate(requirements):
            if isinstance(item, str):
                items.append({"requirement_id": item, "text": item, "mandatory": True})
            elif isinstance(item, dict) and isinstance(item.get("requirement_id"), str):
                items.append({
                    "requirement_id": item["requirement_id"],
                    "text": str(item.get("text", item["requirement_id"])),
                    "mandatory": item.get("mandatory", True) is not False,
                })
            else:
                items.append({"requirement_id": "REQ-INVALID-%02d" % index,
                              "text": "malformed requirement", "mandatory": True})
    else:
        items = [{"requirement_id": "REQ-INVALID", "text": "requirements not a list",
                  "mandatory": True}]

    known = {
        "REQ-ARTIFACT": "ARTIFACT-DIGEST", "REQ-CHECKS": "CHECKS-ALL-PASS",
        "REQ-FINDINGS": "FINDINGS-RESOLVED", "REQ-SEPARATION": "IDENTITY-SEPARATION",
        "REQ-REVALIDATION": "REVALIDATION-BOUND", "REQ-RUN": "RUN-BINDING",
    }
    return [{**item, "check_id": known.get(item["requirement_id"])} for item in items]


def evaluate(snapshot, *, requirements=None, policy_id=POLICY_ID,
             policy_sha256=POLICY_SHA256, now=None):
    """Evaluate the authoritative snapshot and return a conclusion body."""
    if policy_id != POLICY_ID or policy_sha256 != POLICY_SHA256:
        raise ReviewPolicyError("REVIEW_POLICY_MISMATCH",
                                "policy id/digest is not the pinned RC2 review policy")

    checks, check_errors = _normalize_checks(snapshot)
    derived = _derived_checks(snapshot)
    all_checks = checks + derived
    findings, finding_errors = normalize_findings(snapshot.get("finding_records"))
    finding_errors = list(snapshot.get("finding_errors") or []) + finding_errors
    blocking_open = [f["finding_id"] for f in findings
                     if f["severity"] == "blocking" and f["status"] == "open"]
    major_open = [f["finding_id"] for f in findings
                  if f["severity"] == "major" and f["status"] == "open"]
    reqs = _requirements(requirements if requirements is not None
                         else snapshot.get("review_requirements"))

    check_ok = {item["check_id"]: item["ok"] for item in all_checks}
    check_ok["CHECKS-ALL-PASS"] = bool(checks) and all(item["ok"] for item in checks)
    check_ok["FINDINGS-RESOLVED"] = not blocking_open
    check_ok["REVALIDATION-BOUND"] = not bool(snapshot.get("remediation_sha256")) or bool(
        snapshot.get("revalidation_evidence_sha256"))
    satisfied = []
    for item in reqs:
        ok = check_ok.get(item["check_id"])
        if ok is None:
            ok = False
            finding_errors.append("REQUIREMENT_UNKNOWN:%s" % item["requirement_id"])
        satisfied.append({**item, "satisfied": bool(ok)})
    unsatisfied_mandatory = [item["requirement_id"] for item in satisfied
                             if item["mandatory"] and not item["satisfied"]]

    reasons = []
    if blocking_open:
        reasons.append("BLOCKING_FINDING_OPEN")
    if any(code.startswith("OBJECTIVE_CHECK_FAILED") for code in check_errors):
        reasons.append("OBJECTIVE_CHECK_FAILED")
    if not check_ok["ARTIFACT-DIGEST"]:
        reasons.append("ARTIFACT_NOT_BOUND")
    if snapshot.get("remediation_sha256") and not snapshot.get("revalidation_evidence_sha256"):
        reasons.append("REVALIDATION_MISSING")
    if snapshot.get("reviewer_subject") == snapshot.get("producer_subject"):
        reasons.append("SELF_REVIEW")

    incomplete = list(dict.fromkeys(
        finding_errors + check_errors + [c for c in check_errors
                                         if c.startswith("OBJECTIVE_CHECK_FAILED")])
    )
    incomplete = [code for code in incomplete if not code.startswith("OBJECTIVE_CHECK_FAILED")]

    def has(prefix):
        return any(code.startswith(prefix) for code in reasons)

    if has("BLOCKING_FINDING_OPEN") or has("OBJECTIVE_CHECK_FAILED") \
            or has("ARTIFACT_NOT_BOUND") or has("REVALIDATION_MISSING") or has("SELF_REVIEW"):
        conclusion = "REJECT"
    elif incomplete or unsatisfied_mandatory or major_open:
        conclusion = "REVIEW_REQUIRED"
    else:
        conclusion = "ACCEPT"
    if major_open:
        reasons.append("MAJOR_FINDING_OPEN")
    reasons = list(dict.fromkeys(reasons + (incomplete or []) + [
        "REQUIREMENT_UNSATISFIED:%s" % item for item in unsatisfied_mandatory]))
    if conclusion == "ACCEPT" and not reasons:
        reasons = ["ALL_REQUIREMENTS_SATISFIED"]

    finding_ids = [item["finding_id"] for item in findings]
    return {
        "schema": CONCLUSION_SCHEMA,
        "conclusion": conclusion,
        "reason_codes": reasons,
        "complete": not bool(incomplete or unsatisfied_mandatory),
        "policy_id": POLICY_ID,
        "policy_version": POLICY_VERSION,
        "policy_sha256": POLICY_SHA256,
        "evaluated_at": _now_iso(now),
        "business_accept_decided": False,
        "requirements": satisfied,
        "checks": all_checks,
        "findings": findings,
        "finding_ids": finding_ids,
        "blocking_finding_ids": blocking_open,
        "major_finding_ids": major_open,
        "finding_set_sha256": hashlib.sha256(
            canonical_json_bytes(sorted(finding_ids))).hexdigest(),
        "artifact_sha256": snapshot.get("artifact_sha256"),
        "review_evidence_sha256": snapshot.get("review_evidence_sha256"),
        "remediation_sha256": snapshot.get("remediation_sha256"),
        "revalidation_evidence_sha256": snapshot.get("revalidation_evidence_sha256"),
        "plan_id": snapshot.get("plan_id"),
        "step_id": snapshot.get("step_id"),
        "attempt_id": snapshot.get("attempt_id"),
        "run_id": snapshot.get("run_id"),
        "plan_sha256": snapshot.get("plan_sha256"),
        "prompt_sha256": snapshot.get("prompt_sha256"),
        "producer_subject": snapshot.get("producer_subject"),
        "reviewer_subject": snapshot.get("reviewer_subject"),
    }


def bind_conclusion(body, *, reviewer_subject, service_key_id, issuer, audience):
    document = dict(body)
    document.update({
        "reviewer_subject": reviewer_subject,
        "service_key_id": service_key_id,
        "issuer": issuer,
        "audience": audience,
        "business_accept_decided": False,
    })
    return document


def sign_conclusion(document, signer):
    unsigned = {key: value for key, value in document.items() if key != "signature"}
    raw = canonical_json_bytes(unsigned)
    signature = signer.sign(raw)
    signed = {**unsigned,
              "signature": base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")}
    return canonical_json_bytes(signed), signed


def conclusion_sha256(raw_or_doc):
    if isinstance(raw_or_doc, (bytes, bytearray)):
        return hashlib.sha256(bytes(raw_or_doc)).hexdigest()
    return hashlib.sha256(canonical_json_bytes(raw_or_doc)).hexdigest()


def verify_conclusion_signature(document, public_key_bytes):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    signature = document.get("signature")
    if not isinstance(signature, str):
        raise ReviewPolicyError("REVIEW_CONCLUSION_SIGNATURE_MISSING",
                                "signed review conclusion has no signature")
    try:
        raw_sig = base64.urlsafe_b64decode(signature + "==")
        Ed25519PublicKey.from_public_bytes(public_key_bytes).verify(
            raw_sig, canonical_json_bytes(
                {k: v for k, v in document.items() if k != "signature"}))
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise ReviewPolicyError("REVIEW_CONCLUSION_SIGNATURE_INVALID",
                                "review conclusion signature does not verify") from exc


def requirements_from_contract(contract):
    """Read optional ``review_requirements`` from the PlanStore contract."""
    if isinstance(contract, str):
        try:
            contract = json.loads(contract or "{}")
        except ValueError:
            contract = {}
    if not isinstance(contract, dict):
        return None
    value = contract.get("review_requirements")
    return value if isinstance(value, list) else None
