# -*- coding: utf-8 -*-
"""Verification-level policy.

The policy is deliberately boring and explicit:

``L0`` read-only / deterministic
    No file write, no escalations.  No independent reviewer.

``L1`` ordinary file writes (code, tests, reports) at low/medium risk
    Local tests are mandatory.  An independent reviewer is *not forced*; a
    template may still carry an integrator (B) because integration is a
    deliverable, not a compliance gate.

``L2`` permissions, budget, release, privacy, or high/critical risk
    Independent cross-vendor review is mandatory and must be bound to a real
    artifact hash.  This is the only level that may raise the DAG to a
    review gate.

The level is computed from the requirement, never from a client label.
"""
from __future__ import annotations

LEVELS = ("L0", "L1", "L2")

HIGH_RISK = {"high", "critical"}
SENSITIVE_KEYS = {"permissions", "permission", "budget", "privacy", "release",
                  "credentials", "acl"}
WRITE_KEYS = {"file_write", "writes", "patch", "package", "publish"}


def evaluate(requirement: dict) -> dict:
    reasons = []
    level = "L0"

    def raise_to(target):
        nonlocal level
        order = {name: index for index, name in enumerate(LEVELS)}
        if order[target] > order[level]:
            level = target

    if requirement.get("file_write") or requirement.get("writes") \
            or requirement.get("kind") in ("fix", "build", "write", "package"):
        raise_to("L1")
        reasons.append("writes files or produces a build artifact")

    risk = str(requirement.get("risk") or "low").lower()
    if risk in HIGH_RISK:
        raise_to("L2")
        reasons.append("risk=%s" % risk)

    flags = {str(item).lower() for item in (requirement.get("flags") or [])}
    flags |= {key for key in SENSITIVE_KEYS if requirement.get(key)}
    hits = sorted(flags & SENSITIVE_KEYS)
    if hits:
        raise_to("L2")
        reasons.append("sensitive scope: %s" % ", ".join(hits))

    if not requirement.get("file_write") and requirement.get("read_only"):
        reasons.append("read-only requirement")

    return {
        "schema": "n04.verification-policy/1",
        "level": level,
        "independent_review_required": level == "L2",
        "local_test_required": level in ("L1", "L2"),
        "reasons": reasons or ["no write and no sensitive scope"],
    }


def enforce(level_doc: dict, workflow: dict, template: str) -> dict:
    """Fail closed when a workflow disagrees with its level."""
    level = level_doc["level"]
    review = workflow.get("review") or {}
    required = bool(review.get("required"))
    if level == "L2" and not required:
        raise ValueError("%s is L2 but the workflow has no independent review gate" % template)
    if level == "L0":
        if required:
            raise ValueError("%s is read-only L0 but declares a review gate" % template)
        for track in workflow.get("tracks") or []:
            if track.get("artifacts"):
                raise ValueError("%s is L0 but writes artifacts" % template)
    return {"schema": "n04.verification-check/1", "template": template,
            "level": level, "review_required": required, "ok": True}
