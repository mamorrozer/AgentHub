"""Deterministic L0 handlers for the plan executor (v0.2.4).

Two handlers are implemented and they never call a model:

  requirement_intake   STEP-01: verify input hashes and extract REQ ids +
                       explicitly marked ambiguities from a fictional spec.
  case_validation      STEP-03: validate the STEP-02 artifact against the
                       requirement digest (ids, fields, categories,
                       traceability, ambiguity declaration) and write a
                       coverage/gap report.

Handlers only read the plan's declared input files and only write inside the
plan's own artifact directory.  No absolute path from a model is ever used.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone

REQUIREMENT_RE = re.compile(r"^\s*\|?\s*(REQ-\d{2})\b[\s:：|]+(.+?)\s*\|?\s*$")
AMBIGUITY_RE = re.compile(r"^\s*\[AMBIGUITY\]\s*(REQ-\d{2})\s*[:：]\s*(.+?)\s*$")
CASE_ID_RE = re.compile(r"^TC-(\d{3})$")


class HandlerFailure(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path, payload):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True, default=str)
    return path


def _verify_inputs(plan, step):
    records = []
    ok = True
    for item in step["input_files"]:
        path = plan.input_path(step, item["path"])
        if not os.path.isfile(path):
            records.append({"path": item["path"], "ok": False, "detail": "missing"})
            ok = False
            continue
        actual = sha256_file(path)
        matched = actual == item["sha256"]
        records.append({
            "path": item["path"], "sha256": actual, "declared_sha256": item["sha256"],
            "size": os.path.getsize(path), "ok": matched,
        })
        ok = ok and matched
    return ok, records


def _primary_text_input(plan, step):
    for item in step["input_files"]:
        if item["path"].lower().endswith((".md", ".txt")):
            path = plan.input_path(step, item["path"])
            with open(path, "r", encoding="utf-8") as fh:
                return item["path"], path, fh.read()
    raise HandlerFailure("NO_TEXT_INPUT", "step declares no .md/.txt input")


# ------------------------------------------------------------------ STEP-01

def requirement_intake(plan, step, artifact_dir):
    ok_hashes, hash_records = _verify_inputs(plan, step)
    rel, path, text = _primary_text_input(plan, step)

    requirements, ambiguities = [], []
    for line in text.splitlines():
        match = REQUIREMENT_RE.match(line)
        if match:
            requirements.append({
                "requirement_id": match.group(1),
                "text": match.group(2).strip(),
                "source": rel,
            })
            continue
        ambiguity = AMBIGUITY_RE.match(line)
        if ambiguity:
            ambiguities.append({
                "requirement_id": ambiguity.group(1),
                "note": ambiguity.group(2).strip(),
            })

    ids = [item["requirement_id"] for item in requirements]
    checks = []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    add("input_hashes_match", ok_hashes,
        "%d declared input file(s) verified" % len(hash_records))
    add("requirements_present", len(requirements) >= 3,
        "%d requirements parsed" % len(requirements))

    numbers = []
    for rid in ids:
        match = re.fullmatch(r"REQ-(\d{2})", rid)
        numbers.append(int(match.group(1)) if match else -1)
    sequential = bool(numbers) and sorted(numbers) == list(range(1, len(numbers) + 1))
    add("requirement_ids_sequential", sequential,
        "ids=%s" % ids)

    add("requirements_have_text", all(len(item["text"]) >= 8 for item in requirements),
        "shortest requirement text=%d chars"
        % (min([len(item["text"]) for item in requirements] or [0])))
    add("ambiguities_parsed", len(ambiguities) >= 1,
        "%d explicitly marked ambiguities" % len(ambiguities))
    add("ambiguity_ids_valid", all(item["requirement_id"] in ids for item in ambiguities),
        "ambiguity requirement ids=%s" % [item["requirement_id"] for item in ambiguities])

    all_ok = all(item["ok"] for item in checks)
    payload = {
        "schema": "ah-plan-step-artifact/1",
        "plan_id": plan.plan_id,
        "step_id": step["step_id"],
        "task_id": step["task_id"],
        "artifact_kind": "requirement_digest",
        "generated_at": _now(),
        "source": {"path": rel, "sha256": hash_records[0]["sha256"] if hash_records else None,
                   "size": hash_records[0]["size"] if hash_records else None},
        "input_hashes": hash_records,
        "requirement_count": len(requirements),
        "requirement_ids": ids,
        "requirements": requirements,
        "ambiguity_count": len(ambiguities),
        "ambiguities": ambiguities,
        "checks": checks,
        "all_checks_passed": all_ok,
        "launches_used": 0,
    }
    artifact_path = write_json(
        os.path.join(artifact_dir, "requirements.json"), payload
    )
    payload["artifact_path"] = artifact_path
    payload["artifact_sha256"] = sha256_file(artifact_path)
    if not all_ok:
        payload["failed_checks"] = [item["name"] for item in checks if not item["ok"]]
    return payload


# ------------------------------------------------------------------ STEP-03

_REQUIRED_CASE_FIELDS = ("case_id", "title", "category", "requirement_ids",
                         "preconditions", "steps", "expected")


def case_validation(plan, step, artifact_dir, *, model_artifact, requirements):
    """Validate the model's test cases against the STEP-01 digest."""
    requirement_ids = list(requirements.get("requirement_ids") or [])
    expected_ambiguities = [item["requirement_id"] for item in requirements.get("ambiguities") or []]
    result = (model_artifact or {}).get("result") or {}
    cases = result.get("cases") if isinstance(result.get("cases"), list) else []
    declared_ambiguities = result.get("ambiguities") if isinstance(result.get("ambiguities"), list) else []

    checks = []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    add("case_count_range", 6 <= len(cases) <= 10,
        "%d cases (required 6..10)" % len(cases))

    ids = [str(c.get("case_id") or "") for c in cases]
    numbers, bad_ids = [], []
    for cid in ids:
        match = CASE_ID_RE.match(cid)
        if match:
            numbers.append(int(match.group(1)))
        else:
            bad_ids.append(cid)
    duplicate_ids = sorted({cid for cid in ids if ids.count(cid) > 1})
    sequential = (not bad_ids and not duplicate_ids
                  and sorted(numbers) == list(range(1, len(numbers) + 1)))
    add("case_ids_sequential", sequential,
        "ids=%s%s%s" % (ids,
                        (" bad=%s" % bad_ids) if bad_ids else "",
                        (" duplicates=%s" % duplicate_ids) if duplicate_ids else ""))

    missing = []
    for index, case in enumerate(cases):
        for field in _REQUIRED_CASE_FIELDS:
            value = case.get(field)
            if value in (None, "", []) or (isinstance(value, str) and not value.strip()):
                missing.append("%s.%s" % (case.get("case_id") or index, field))
        if not isinstance(case.get("requirement_ids"), list) or not case.get("requirement_ids"):
            missing.append("%s.requirement_ids" % (case.get("case_id") or index))
    add("case_fields_complete", not missing,
        "missing/empty: %s" % missing[:8] if missing else "all required fields present")

    invalid_steps = []
    for case in cases:
        steps = case.get("steps")
        if (not isinstance(steps, list) or len(steps) < 2
                or any(not isinstance(step, str) or len(step.strip()) < 2 for step in steps)):
            invalid_steps.append(str(case.get("case_id") or "?"))
    add("case_steps_nonempty", not invalid_steps,
        "cases with fewer than 2 valid non-empty steps: %s" % invalid_steps)

    categories = {}
    for case in cases:
        key = str(case.get("category"))
        categories[key] = categories.get(key, 0) + 1
    category_missing = [name for name in ("normal", "boundary", "invalid")
                        if categories.get(name, 0) < 2]
    add("categories_present", not category_missing,
        "categories=%s; below-minimum=%s" % (categories, category_missing))

    coverage = {rid: [] for rid in requirement_ids}
    unknown = set()
    for case in cases:
        for rid in case.get("requirement_ids") or []:
            if rid in coverage:
                coverage[rid].append(str(case.get("case_id")))
            else:
                unknown.add(str(rid))
    gaps = sorted([rid for rid, linked in coverage.items() if not linked])
    add("requirements_traceable", not gaps,
        "covered=%d/%d gaps=%s" % (len(coverage) - len(gaps), len(coverage), gaps))
    add("no_unknown_requirements", not unknown,
        "unknown=%s" % sorted(unknown))

    ambiguity_ids = []
    malformed_ambiguities = []
    for item in declared_ambiguities:
        if not isinstance(item, dict) or not item.get("requirement_id"):
            malformed_ambiguities.append(repr(item))
            continue
        ambiguity_ids.append(str(item.get("requirement_id")))
    duplicate_ambiguities = sorted({rid for rid in ambiguity_ids if ambiguity_ids.count(rid) > 1})
    missing_ambiguities = [rid for rid in expected_ambiguities if rid not in ambiguity_ids]
    extra_ambiguities = sorted(set(ambiguity_ids) - set(expected_ambiguities))
    exact = not (malformed_ambiguities or duplicate_ambiguities
                 or missing_ambiguities or extra_ambiguities)
    add("ambiguities_declared", exact,
        "declared=%s expected=%s missing=%s extra=%s duplicates=%s malformed=%s"
        % (ambiguity_ids, expected_ambiguities, missing_ambiguities,
           extra_ambiguities, duplicate_ambiguities, malformed_ambiguities[:4]))
    covered_ambiguities = [rid for rid in expected_ambiguities if rid in ambiguity_ids]
    add("ambiguity_coverage", exact and len(covered_ambiguities) == len(expected_ambiguities),
        "covered=%s expected=%s" % (covered_ambiguities, expected_ambiguities))

    all_ok = all(item["ok"] for item in checks)
    report = {
        "schema": "ah-plan-step-artifact/1",
        "plan_id": plan.plan_id,
        "step_id": step["step_id"],
        "task_id": step["task_id"],
        "artifact_kind": "case_validation_report",
        "generated_at": _now(),
        "source_artifact_sha256": (model_artifact or {}).get("_payload_sha256"),
        "requirement_source_sha256": requirements.get("artifact_sha256"),
        "case_count": len(cases),
        "case_ids": ids,
        "categories": categories,
        "coverage": coverage,
        "gaps": gaps,
        "unknown_requirement_ids": sorted(unknown),
        "declared_ambiguities": ambiguity_ids,
        "expected_ambiguities": expected_ambiguities,
        "ambiguity_coverage": covered_ambiguities,
        "checks": checks,
        "all_checks_passed": all_ok,
        "content_review_status": "REVIEW_REQUIRED",
        "launches_used": 0,
    }
    artifact_path = write_json(
        os.path.join(artifact_dir, "validation_report.json"), report
    )
    report["artifact_path"] = artifact_path
    report["artifact_sha256"] = sha256_file(artifact_path)
    if not all_ok:
        report["failed_checks"] = [item["name"] for item in checks if not item["ok"]]
    return report


def synthetic_fixture_check(plan, step, artifact_dir):
    """Check pinned inputs and fixed arithmetic, without executing project code."""
    hashes_ok, records = _verify_inputs(plan, step)
    checks = [
        {"name": "input_hashes_match", "ok": hashes_ok, "detail": records},
        {"name": "fixed_arithmetic", "ok": 125 * 3 == 375, "detail": "125 * 3 == 375"},
    ]
    payload = {"schema": "ah-plan-step-artifact/1", "plan_id": plan.plan_id,
               "step_id": step["step_id"], "task_id": step["task_id"],
               "artifact_kind": "synthetic_fixture_check", "checks": checks,
               "all_checks_passed": all(c["ok"] for c in checks),
               "content_review_status": "REVIEW_REQUIRED", "project_code_executed": False,
               "scope": "pinned input hashes and fixed arithmetic only; no project behavior verified"}
    path = write_json(os.path.join(artifact_dir, "synthetic_check.json"), payload)
    payload["artifact_path"] = path
    payload["artifact_sha256"] = sha256_file(path)
    return payload


LOCAL_HANDLER_FUNCTIONS = {
    "requirement_intake": requirement_intake,
    "case_validation": case_validation,
    "synthetic_fixture_check": synthetic_fixture_check,
}
