# -*- coding: utf-8 -*-
"""Verified independent review -- identity and artifact binding, not labels.

A second client *name* is not independence.  Three things must be true before
the review gate may record an independent conclusion:

1. **identity comes from the execution record, not from the evidence text**:
   the reviewer id in the evidence must equal the client the review step
   actually ran on, and the evidence ``run_id`` must equal the review step's
   live ``run_id``.  A replayed evidence file from an earlier run fails.
2. **adapter family separation**: the reviewer's vendor/family must differ from
   every implementer that produced a reviewed artifact.  ``doubao-a`` reviewing
   ``doubao-b`` is rejected even though the names differ.
3. **artifact binding**: every target hash in the evidence must match the file
   on disk *and* be recorded under a non-reviewer step, so a reviewer cannot
   self-certify content it produced itself.

Only after these pass is a normalised document written with
``reviewer.kind = "independent_verified_cross_vendor"`` and handed to
``personal.core.apply_review`` (which still requires a reviewer id/kind and a
bound hash).  Any failure is fail-closed: the review step becomes FAILED and
the gate is never auto-accepted.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from l04_collab import paths, state

SCHEMA = "l04.review.verified/1"


class ReviewIdentityError(RuntimeError):
    def __init__(self, code, detail):
        self.code = code
        self.detail = detail
        super().__init__("%s: %s" % (code, detail))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _vendor(client: str, plan: dict) -> str:
    table = (plan or {}).get("vendors") or {}
    if client in table:
        return str(table[client]).lower()
    name = str(client or "").lower()
    for sep in ("-", "_"):
        if sep in name:
            return name.split(sep, 1)[0]
    return name


def _producers(project: Path, review_step_id: str) -> dict:
    """Map artifact path -> {clients set, shas, steps} for non-review steps."""
    doc = state.read_state(project)
    out = {}
    for step in doc.get("steps") or []:
        if step.get("step_id") == review_step_id:
            continue
        if step.get("status") not in ("COMPLETED", "REJECTED"):
            continue
        for artifact in step.get("artifacts") or []:
            rel = str(artifact.get("path") or "")
            if not rel:
                continue
            entry = out.setdefault(rel, {"clients": set(), "shas": set(), "steps": []})
            entry["clients"].add(str(step.get("agent") or "").lower())
            if artifact.get("sha256"):
                entry["shas"].add(str(artifact["sha256"]))
            if step.get("step_id") not in entry["steps"]:
                entry["steps"].append(step.get("step_id"))
    return out


def verify(project, review_step_id: str, evidence_path, plan: dict = None) -> dict:
    project = Path(project).resolve()
    plan = plan or {}
    doc = state.read_state(project)
    step = state.find_step(doc, review_step_id)
    if step is None:
        raise ReviewIdentityError("REVIEW_STEP_MISSING", review_step_id)
    evidence_file = Path(evidence_path)
    if not evidence_file.is_file():
        raise ReviewIdentityError("REVIEW_EVIDENCE_MISSING", str(evidence_path))
    try:
        evidence = json.loads(evidence_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ReviewIdentityError("REVIEW_EVIDENCE_UNREADABLE", str(exc))

    reviewer = evidence.get("reviewer") or {}
    review = evidence.get("review") or {}
    evidence_client = str(reviewer.get("id") or "").strip().lower()
    execution_client = str(step.get("agent") or "").strip().lower()
    if not evidence_client:
        raise ReviewIdentityError("REVIEW_IDENTITY_MISMATCH",
                                  "evidence does not identify a reviewer")
    if evidence_client != execution_client:
        raise ReviewIdentityError(
            "REVIEW_IDENTITY_MISMATCH",
            "evidence reviewer %r != execution record %r"
            % (evidence_client, execution_client))

    evidence_run = str(evidence.get("run_id") or "").strip()
    execution_run = str(step.get("run_id") or "").strip()
    if not evidence_run or evidence_run != execution_run:
        raise ReviewIdentityError(
            "REVIEW_RUN_MISMATCH",
            "evidence run %r is not the live review run %r"
            % (evidence_run, execution_run))

    conclusion = str(review.get("conclusion") or evidence.get("conclusion") or "").upper()
    if conclusion not in ("ACCEPTED", "REJECTED"):
        raise ReviewIdentityError("REVIEW_CONCLUSION_INVALID", conclusion)

    targets = evidence.get("targets") or []
    if not targets:
        raise ReviewIdentityError("REVIEW_TARGETS_MISSING",
                                  "review evidence lists no artifact")
    producers = _producers(project, review_step_id)
    reviewer_vendor = _vendor(execution_client, plan)
    implementers = set()
    bindings = []
    for target in targets:
        rel = str(target.get("path") or "")
        recorded = producers.get(rel)
        if not recorded:
            raise ReviewIdentityError("REVIEW_ARTIFACT_UNBOUND",
                                      "%s is not recorded under a completed non-review step" % rel)
        if execution_client in recorded["clients"]:
            raise ReviewIdentityError(
                "REVIEWER_IS_IMPLEMENTER",
                "reviewer %r produced %s in step %s"
                % (execution_client, rel, ",".join(recorded["steps"])))
        for client in recorded["clients"]:
            if _vendor(client, plan) == reviewer_vendor:
                raise ReviewIdentityError(
                    "REVIEW_NOT_INDEPENDENT",
                    "reviewer vendor %r equals implementer %r vendor"
                    % (reviewer_vendor, client))
            implementers.add(client)
        path = (project / rel).resolve()
        if not paths.is_inside(project, path) or not path.is_file():
            raise ReviewIdentityError("REVIEW_ARTIFACT_MISMATCH",
                                      "%s is missing" % rel)
        actual = _sha256_file(path)
        claimed = str(target.get("sha256") or "")
        if claimed and claimed != actual:
            raise ReviewIdentityError("REVIEW_ARTIFACT_MISMATCH",
                                      "%s sha256 %s != %s" % (rel, claimed, actual))
        if actual not in recorded["shas"]:
            raise ReviewIdentityError(
                "REVIEW_ARTIFACT_UNBOUND",
                "%s current hash is not a recorded step artifact" % rel)
        bindings.append({"path": rel, "sha256": actual,
                         "producers": sorted(recorded["clients"]),
                         "steps": list(recorded["steps"])})

    primary = bindings[0]["sha256"]
    normalized = {
        "schema": SCHEMA,
        "review": {"conclusion": conclusion},
        "conclusion": conclusion,
        "reviewer": {
            "id": execution_client,
            "kind": "independent_verified_cross_vendor",
            "vendor": reviewer_vendor,
            "model": str(reviewer.get("model") or step.get("model") or "UNKNOWN"),
        },
        "run_id": execution_run,
        "artifact_sha256": primary,
        "targets": bindings,
        "identity": {
            "source": "execution_record",
            "client": execution_client,
            "vendor": reviewer_vendor,
            "implementers": sorted(implementers),
            "implementer_vendors": sorted({_vendor(c, plan) for c in implementers}),
            "checks": {
                "identity_matches_execution": True,
                "run_matches_live_run": True,
                "vendor_separation": True,
                "artifact_hash_matches_disk": True,
                "artifact_recorded_by_implementer": True,
            },
        },
        "note": ("identity and artifact binding verified by l04_collab.review_identity; "
                 "this is not a self-declared reviewer label"),
        "verified_at": state.now(),
    }
    return normalized


def verify_and_apply(project, review_step_id: str, evidence_path, plan=None) -> dict:
    from personal import core  # noqa: WPS433
    project = Path(project).resolve()
    normalized = verify(project, review_step_id, evidence_path, plan)
    verified_path = project / "results" / "review_verified.json"
    state.write_json_atomic(verified_path, normalized)
    decision = normalized["conclusion"]
    applied = core.apply_review(project, decision, verified_path)
    state.append_event(project, {
        "kind": "REVIEW_IDENTITY_VERIFIED", "step_id": review_step_id,
        "reviewer": normalized["reviewer"]["id"],
        "vendor": normalized["reviewer"]["vendor"],
        "implementers": normalized["identity"]["implementers"],
        "decision": decision, "evidence": str(verified_path)})
    return {"ok": True, "decision": decision, "applied": applied,
            "identity": normalized["identity"],
            "artifact_sha256": normalized["artifact_sha256"],
            "verified_evidence": str(verified_path)}
