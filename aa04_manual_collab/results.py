# -*- coding: utf-8 -*-
"""Import a returned RESULT.json / adapted external result.

Three fact classes are kept apart on purpose:

``EXECUTOR_CLAIM``   what the executor says (status, tests, limitations)
``RAW_EVIDENCE``     what this machine can recompute (exists, sha256, bytes)
``INDEPENDENT_REVIEW`` a reviewer that is not the executor, bound to a digest

A receipt is an observation.  It is not approval, not merge, not a task state.

Mode decides what "verify" means:

``dispatch``  the executor claims it wrote files; every claim is checked
              against the owned region and the pre-work baseline.

``backfill``  nothing was written by us.  The existing delivery is observed at
              import time: the baseline is recomputed and any change since pack
              is ``BASELINE_DRIFT_AT_IMPORT``; with a frozen snapshot the check
              is against the archive instead, so a later live rewrite cannot
              invalidate a historical receipt.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import SCHEMA_RECEIPT, SCHEMA_RESULT, baseline as baseline_mod, \
    snapshot as snapshot_mod, util

VALID_STATUS = ("COMPLETED", "PARTIAL", "BLOCKED", "NOT_RUN", "DONE")
STATUS_CLASS = {"COMPLETED": "WORK_COMPLETE", "DONE": "WORK_COMPLETE",
                "PARTIAL": "PARTIAL", "BLOCKED": "BLOCKED", "NOT_RUN": "NOT_RUN"}
FORBIDDEN_TOKENS = (".env", "credentials", ".key", ".pem", "cookies", ".venv",
                    ".git")


class ImportErrorAA04(ValueError):
    pass


# ---------------------------------------------------------------- loading

def load(path) -> dict:
    path = Path(path)
    if path.suffix.lower() == ".json":
        payload = util.read_json(path)
        return {"payload": payload, "format": "json",
                "confidence": "HIGH" if isinstance(payload, dict) else "INVALID",
                "warnings": [] if isinstance(payload, dict) else ["not a JSON object"]}
    text = path.read_text(encoding="utf-8", errors="replace")
    return parse_markdown(text)


def parse_markdown(text: str) -> dict:
    warnings = []
    for block in reversed(re.findall(r"```json\s*\n(.*?)\n```", text, flags=re.S)):
        try:
            payload = json.loads(block)
        except ValueError:
            continue
        if isinstance(payload, dict) and (payload.get("schema") or payload.get("task_id")):
            return {"payload": payload, "format": "markdown", "confidence": "HIGH",
                    "warnings": ["JSON block extracted from Markdown"]}
    # fallback: loose key/value extraction, marked low confidence
    payload = {}
    for key in ("task_id", "status"):
        match = re.search(r"`?%s`?\s*[:：]\s*(?:`|\*\*)?([A-Za-z0-9._:-]+)" % key,
                          text, flags=re.I)
        if match:
            payload[key] = match.group(1)
    for value in re.findall(r"\b([0-9a-f]{64})\b", text):
        payload.setdefault("baseline", {})["digest"] = value
        break
    files = re.findall(r"^- `([^`]+)`\s+sha256=", text, flags=re.M)
    if files:
        payload["changed_files"] = [{"path": item} for item in files]
    warnings.append("unstructured Markdown: fields extracted by pattern")
    return {"payload": payload or None, "format": "markdown", "confidence": "LOW",
            "warnings": warnings}


# ---------------------------------------------------------------- helpers

def _get(payload: dict, *path, default=None):
    node = payload
    for key in path:
        if not isinstance(node, dict):
            return default
        node = node.get(key)
    return default if node is None else node


def _status(payload: dict) -> str:
    raw = str(payload.get("status") or payload.get("state") or "").upper()
    if raw == "DONE":
        return "COMPLETED"
    return raw


def _declared_baseline(payload: dict) -> str:
    for value in (_get(payload, "baseline", "digest"),
                  _get(payload, "baseline", "source_digest"),
                  payload.get("baseline_digest"),
                  _get(payload, "input", "baseline_digest")):
        if value:
            return str(value)
    return ""


def _declared_inputs(payload: dict) -> str:
    for value in (_get(payload, "inputs", "digest"), payload.get("input_digest"),
                  _get(payload, "inputs", "sha256")):
        if value:
            return str(value)
    return ""


def _artifact_rows(payload: dict) -> list[dict]:
    rows = []
    for key in ("artifacts", "changed_files", "modified_files"):
        for item in payload.get(key) or []:
            if isinstance(item, str):
                rows.append({"path": item, "sha256": ""})
            elif isinstance(item, dict) and item.get("path"):
                rows.append({"path": str(item["path"]),
                             "sha256": str(item.get("sha256") or ""),
                             "bytes": item.get("bytes")})
    dedup, seen = [], set()
    for row in rows:
        key = util.norm_rel(row["path"])
        if key in seen:
            continue
        seen.add(key)
        row["path"] = key
        dedup.append(row)
    return dedup


def _is_read_only_path(path: str, pack: dict) -> bool:
    rel = util.norm_rel(path)
    if rel.startswith("release:") or rel.startswith("release/"):
        return True
    for entry in pack["ownership"]["read_only"]:
        base = util.norm_rel(entry.split(":", 1)[-1])
        if rel == base or rel.startswith(base.rstrip("/") + "/"):
            return True
    return False


def _in_scope(path: str, pack: dict) -> bool:
    return util.fnmatch_any(pack["ownership"].get("observed_scope") or [], path)


def _forbidden(path: str) -> bool:
    rel = util.norm_rel(path).lower()
    return any(token in rel for token in FORBIDDEN_TOKENS)


def _hash_check(rows: list[dict], delivery_root: Path | None, *,
                project_root: Path | None = None,
                archive: dict | None = None) -> list[dict]:
    """Recompute every declared artifact; a snapshot archive wins over disk."""
    archive_rows = {}
    if archive:
        for row in archive.get("artifacts") or []:
            archive_rows[util.norm_rel(row["path"])] = row
        delivery_root = Path(archive["folder"]) / "files"
    out = []
    for row in rows:
        rel = util.norm_rel(row["path"])
        declared = str(row.get("sha256") or "").strip().lower()
        entry = {"path": rel, "declared": declared, "actual": "", "exists": False,
                 "bytes": None, "verified": False, "reason": "",
                 "basis": "disk", "declared_source": row.get("declared_source", ""),
                 "declared_trusted": True, "untrusted_detail": ""}
        if not rel:
            entry["reason"] = "empty path"
            out.append(entry)
            continue
        if declared and not util.is_sha256(declared):
            entry["declared_trusted"] = False
            entry["untrusted_detail"] = "declared hash is not 64 hex"
            entry["reason"] = "declared hash is not sha256; refused, not repaired"
            out.append(entry)
            continue
        if util.is_absolute(rel):
            entry["reason"] = "absolute / drive path refused (must be project-relative)"
            out.append(entry)
            continue
        if rel.startswith("release:"):
            entry["reason"] = "release tree path is read-only and never a delivery"
            out.append(entry)
            continue
        if util.has_escape(rel) or ":" in rel:
            entry["reason"] = "path escapes the project namespace"
            out.append(entry)
            continue
        if archive:
            entry["basis"] = "snapshot-archive"
            record = archive_rows.get(rel)
            if not record:
                entry["reason"] = "path is not in the frozen snapshot"
                out.append(entry)
                continue
            entry["exists"] = True
            entry["actual"] = str(record.get("sha256") or "")
            entry["bytes"] = record.get("bytes")
            entry["verified"] = bool(declared) and declared == entry["actual"]
            if not entry["verified"]:
                entry["reason"] = ("declared hash does not match the frozen snapshot"
                                   if declared else "no declared hash; snapshot digest only")
            if record.get("copied"):
                copied = Path(archive["folder"]) / record["archive_path"]
                if not copied.is_file():
                    entry["verified"] = False
                    entry["reason"] = "copied evidence bytes are missing"
                else:
                    recomputed = util.sha256_file(copied)
                    entry["bytes"] = copied.stat().st_size
                    if recomputed != entry["actual"]:
                        entry["verified"] = False
                        entry["reason"] = "copied bytes disagree with the snapshot digest list"
            out.append(entry)
            continue
        if delivery_root is None:
            entry["reason"] = "no delivery root"
            out.append(entry)
            continue
        candidate = (Path(delivery_root) / rel)
        if candidate.is_file():
            entry["exists"] = True
            entry["actual"] = util.sha256_file(candidate)
            entry["bytes"] = candidate.stat().st_size
            entry["verified"] = bool(declared) and declared == entry["actual"]
            if declared and declared != entry["actual"]:
                entry["reason"] = "declared hash does not match the file on disk"
            elif not declared:
                entry["reason"] = "no declared hash; recomputed only"
        else:
            entry["reason"] = "file not found under delivery root"
        out.append(entry)
    return out


def _review(payload: dict) -> dict:
    review = payload.get("review") if isinstance(payload.get("review"), dict) else {}
    executor = payload.get("executor") if isinstance(payload.get("executor"), dict) else {}
    reviewer = str(review.get("reviewer") or review.get("reviewed_by") or "")
    independent = review.get("independent")
    if independent is None:
        independent = bool(reviewer) and reviewer != str(executor.get("name") or "")
    return {
        "present": bool(review),
        "reviewer": reviewer,
        "independent": bool(independent),
        "verdict": str(review.get("verdict") or review.get("conclusion") or
                       review.get("status") or ""),
        "target_digest": str(review.get("target_digest") or
                             review.get("delivery_digest") or ""),
        "findings": review.get("findings") or [],
        "same_as_executor": bool(reviewer) and reviewer == str(executor.get("name") or ""),
    }


def _source_facts(payload: dict) -> dict:
    adaptation = payload.get("adaptation") if isinstance(payload.get("adaptation"), dict) \
        else {}
    source = (adaptation or {}).get("source") or {}
    return {
        "schema": str(source.get("schema") or payload.get("schema") or ""),
        "status": str(source.get("status") or ""),
        "digest": str(source.get("sha256") or ""),
        "run_id": str(source.get("run_id") or ""),
        "path": str(source.get("path") or ""),
        "adaptation": adaptation,
    }


def _status_class(source_status: str, mapped: str) -> str:
    if source_status:
        upper = source_status.upper()
        if upper in ("TOOL_VALIDATED", "TOOL_VALIDATED_ONLY"):
            return "TOOL_VALIDATED"
        if any(marker in upper for marker in ("WITH_FINDINGS", "DEVIATION")):
            return "WORK_COMPLETE_WITH_FINDINGS"
        if upper in ("PARTIAL",):
            return "PARTIAL"
        if "COMPLETE" in upper:
            return "WORK_COMPLETE"
    return STATUS_CLASS.get(mapped, "UNCLASSIFIED")


def import_result(path, pack: dict, batch: dict, *, delivery_root=None,
                  known_baselines=None, snapshot_record=None) -> dict:
    loaded = load(path)
    payload = loaded["payload"]
    source = Path(path).resolve()
    checks = []
    mode = pack.get("mode") or "dispatch"

    def check(code, ok, detail="", severity="fatal"):
        checks.append({"code": code, "ok": bool(ok), "detail": str(detail),
                       "severity": severity})

    if not isinstance(payload, dict):
        check("RESULT_NOT_OBJECT", False, "result is not a JSON object")
        payload = {}
    elif loaded["confidence"] == "LOW":
        check("LOW_CONFIDENCE_MARKDOWN_REFUSED", False,
              "unstructured Markdown extraction is not an acceptance input")
        payload = {}
    else:
        schema = str(payload.get("schema") or "")
        check("RESULT_SCHEMA", schema in (SCHEMA_RESULT, "n04.result/1", ""),
              "schema=%s" % (schema or "absent"),
              severity="fatal" if schema not in ("", SCHEMA_RESULT, "n04.result/1") else "warn")

    facts = _source_facts(payload)
    task_id = str(payload.get("task_id") or "")
    check("TASK_ID_MATCH", task_id == pack["task_id"],
          "declared=%r expected=%r" % (task_id, pack["task_id"]))

    pack_digest = str(payload.get("pack_digest") or "")
    check("PACK_DIGEST_MATCH", bool(pack_digest) and pack_digest == pack["pack_digest"],
          "declared=%s expected=%s" % (pack_digest[:16], pack["pack_digest"][:16]),
          severity="fatal" if pack_digest else "warn")
    if mode == "backfill" and not pack_digest:
        checks[-1]["detail"] = ("source predates this pack; the binding is the "
                                "recomputed baseline, not the pack digest")
        checks[-1]["severity"] = "info"

    declared_baseline = _declared_baseline(payload)
    live = None
    try:
        live = baseline_mod.compute_paths(batch, pack["baseline"].get("root_kind")
                                          or pack["baseline"]["root"],
                                          pack["baseline"]["paths"])
    except Exception as exc:  # noqa: BLE001 - baseline may vanish
        live = {"digest": "", "error": "%s: %s" % (type(exc).__name__, exc)}

    if mode == "dispatch":
        other = [tid for tid, digest in (known_baselines or {}).items()
                 if tid != pack["task_id"] and digest == declared_baseline]
        detail = "declared=%s expected=%s" % (declared_baseline[:16],
                                             pack["baseline"]["digest"][:16])
        check("BASELINE_ABSENT", bool(declared_baseline), "no baseline digest in result")
        if declared_baseline and declared_baseline != pack["baseline"]["digest"]:
            detail += ("; 该摘要属于 %s 的基线（用错基线）" % ", ".join(sorted(other))
                       if other else "; 该摘要不属于本批次任何基线")
        check("BASELINE_MISMATCH", declared_baseline == pack["baseline"]["digest"],
              detail, severity="fatal" if declared_baseline else "warn")
        if other:
            check("BASELINE_OF_OTHER_TASK", False, "matches %s" % ", ".join(sorted(other)),
                  severity="warn")
        if declared_baseline:
            check("BASELINE_EQUALS_EXPORT", declared_baseline == pack["baseline"]["digest"],
                  "declared digest equals the exported baseline")
    else:
        if snapshot_record:
            folder_check = snapshot_mod.verify_folder(snapshot_record["folder"])
            check("SNAPSHOT_INTEGRITY", folder_check["ok"],
                  "archive SHA256SUMS: %d entries, %d mismatch"
                  % (folder_check["entries"], len(folder_check["mismatches"])))
            declared_snapshot = (pack.get("snapshot") or {}).get("declared") or {}
            if declared_snapshot.get("result_sha256"):
                check("SNAPSHOT_RESULT_MISMATCH",
                      declared_snapshot["result_sha256"] == snapshot_record["source"]["sha256"],
                      "pack declared %s archive %s"
                      % (declared_snapshot["result_sha256"][:16],
                         snapshot_record["source"]["sha256"][:16]))
            check("SNAPSHOT_BASELINE_MISMATCH",
                  snapshot_record["baseline_digest"] == pack["baseline"]["digest"],
                  "archive %s pack %s" % (snapshot_record["baseline_digest"][:16],
                                          pack["baseline"]["digest"][:16]))
            if live.get("digest"):
                check("LIVE_TREE_DRIFTED", live["digest"] == snapshot_record["baseline_digest"],
                      "live %s archive %s — receipt remains bound to the archive"
                      % (live["digest"][:16], snapshot_record["baseline_digest"][:16]),
                      severity="warn")
        else:
            check("BASELINE_DRIFT_AT_IMPORT",
                  bool(live.get("digest")) and live["digest"] == pack["baseline"]["digest"],
                  "pack %s current-at-import %s%s"
                  % (pack["baseline"]["digest"][:16], str(live.get("digest"))[:16],
                     "" if not live.get("missing_paths")
                     else "; missing=%s" % live["missing_paths"]))
            if live.get("digest") and live["digest"] != pack["baseline"]["digest"]:
                pack_rows = {r["path"]: r["sha256"] for r in
                             (pack["baseline"].get("files") or [])}
                live_rows = {r["path"]: r["sha256"] for r in live.get("files") or []}
                changed = sorted(p for p in set(pack_rows) & set(live_rows)
                                 if pack_rows[p] != live_rows[p])
                if changed:
                    check("BASELINE_DRIFT_DETAIL", False,
                          "changed since pack: %s" % ", ".join(changed[:6]),
                          severity="info")
            check("BASELINE_BINDING_KIND", True,
                  "live binding: the receipt is valid only for the import instant")

    declared_inputs = _declared_inputs(payload)
    if declared_inputs:
        check("INPUT_DIGEST_MISMATCH", declared_inputs == pack["input_digest"],
              "declared=%s expected=%s" % (declared_inputs[:16], pack["input_digest"][:16]))

    status = _status(payload)
    if mode == "backfill" and not status:
        status = "COMPLETED"
    check("STATUS_INVALID", status in VALID_STATUS, "status=%r" % status)
    if status == "PARTIAL":
        check("STATUS_PARTIAL", True, "executor declares PARTIAL", severity="warn")

    root = delivery_root or _get(payload, "delivery", "root") or \
        _get(payload, "delivery", "path") or batch["project_root"]
    rows = _artifact_rows(payload)
    hashed = _hash_check(rows, Path(root) if root else None,
                         project_root=Path(batch["project_root"]),
                         archive=snapshot_record)
    for row in rows:
        rel = row["path"]
        if mode == "dispatch":
            owned = util.fnmatch_any(pack["ownership"]["owned"], rel)
            check("OWNERSHIP_VIOLATION:%s" % rel, owned,
                  "path is outside owned_files")
            # The read-only invariant is never weakened by an owned glob:
            # an executor must not write its own input or baseline file.
            if _is_read_only_path(rel, pack):
                check("READ_ONLY_WRITE:%s" % rel, False,
                      "path is in the read-only baseline / input set / release tree "
                      "(an owned glob cannot override it)")
        else:
            check("SCOPE_VIOLATION:%s" % rel, _in_scope(rel, pack),
                  "path is outside the observed scope")
            check("BACKFILL_NO_WRITE_AUTHORITY:%s" % rel, True,
                  "historical artifact registered as existing; no write granted")
        if _forbidden(rel):
            check("FORBIDDEN_PATH:%s" % rel, False,
                  "credential / vcs / env path is never a delivery")

    for entry in hashed:
        if not entry["declared_trusted"]:
            check("HASH_DECLARATION_UNTRUSTED:%s" % entry["path"], False,
                  entry["untrusted_detail"])
            continue
        if not entry["exists"]:
            check("ARTIFACT_MISSING:%s" % entry["path"], False, entry["reason"],
                  severity="warn" if entry["path"].startswith("release:") else "fatal")
        elif entry["declared"] and not entry["verified"]:
            check("ARTIFACT_HASH_MISMATCH:%s" % entry["path"], False, entry["reason"])

    verified = [entry for entry in hashed if entry["verified"]]
    check("EVIDENCE_MISSING", bool(verified),
          "%d verified artifact(s) of %d" % (len(verified), len(hashed)))

    delivery_digest = ""
    if hashed:
        delivery_digest = util.digest_manifest(
            [{"path": e["path"], "sha256": e["actual"] or e["declared"]}
             for e in hashed])

    tests = payload.get("tests") if isinstance(payload.get("tests"), dict) else {}
    if tests:
        exit_code = tests.get("exit_code")
        check("TEST_FAILED", exit_code is not None and str(exit_code) == "0",
              "exit_code=%r" % exit_code)
        log = str(tests.get("log") or tests.get("log_path") or "")
        if log:
            log_path = Path(root) / log
            check("TEST_LOG_MISSING", log_path.is_file(), "log=%s" % log,
                  severity="warn")
            if log_path.is_file():
                tests["log_sha256_actual"] = util.sha256_file(log_path)
    else:
        check("TESTS_ABSENT", False, "no tests block; cannot verify a local run",
              severity="warn" if pack["verification"]["level"] == "L0" else "fatal")

    review = _review(payload)
    review_required = bool(pack["verification"].get("independent_review_required"))
    if not review["present"]:
        check("REVIEW_REQUIRED_MISSING", not review_required,
              "L%s requires an independent review" % pack["verification"]["level"],
              severity="fatal" if review_required else "warn")
    else:
        check("REVIEW_NOT_INDEPENDENT", review["independent"],
              "reviewer=%r same_as_executor=%s"
              % (review["reviewer"], review["same_as_executor"]))
        check("REVIEW_BINDING_MISMATCH",
              bool(review["target_digest"]) and review["target_digest"] == delivery_digest,
              "target=%s delivery=%s" % (review["target_digest"][:16],
                                         delivery_digest[:16]))

    if _get(payload, "delivery", "digest"):
        check("DELIVERY_DIGEST_MISMATCH",
              str(_get(payload, "delivery", "digest")) == delivery_digest,
              "declared delivery digest differs from recomputed")

    status_class = _status_class(facts["status"], status)
    check("PRODUCT_ACCEPTANCE_NOT_ASSERTED", True,
          "a receipt never asserts product acceptance; integrator + independent "
          "reviewer still decide", severity="info")
    if status_class == "TOOL_VALIDATED":
        check("TOOL_VALIDATED_NOT_PRODUCT_PASS", True,
              "TOOL_VALIDATED means the tool was validated, never that the product "
              "passed", severity="info")
    if status_class in ("WORK_COMPLETE_WITH_FINDINGS", "CONDITIONAL"):
        check("CONDITIONAL_COMPLETION", True,
              "source status is conditional; findings travel with the delivery",
              severity="info")

    fatal = [c for c in checks if not c["ok"] and c["severity"] == "fatal"]
    if fatal:
        state = "REJECTED_BY_CHECK"
    elif status == "BLOCKED":
        state = "BLOCKED_BY_EXECUTOR"
    elif status == "PARTIAL":
        state = "PARTIAL"
    elif status in ("COMPLETED", "DONE"):
        state = "READY_FOR_INTEGRATION_REVIEW"
    else:
        state = "NOT_RUN"

    claims, evidence, reviews = [], [], []
    claims.append({"class": "EXECUTOR_CLAIM", "subject": "status",
                   "value": facts["status"] or status, "source": "result#status"})
    if tests:
        claims.append({"class": "EXECUTOR_CLAIM", "subject": "tests",
                       "value": "exit=%s ran=%s passed=%s failed=%s"
                                % (tests.get("exit_code"), tests.get("ran"),
                                   tests.get("passed"), tests.get("failed")),
                       "source": "result#tests"})
    elif _get(payload, "claims", "test_claims"):
        claims.append({"class": "EXECUTOR_CLAIM", "subject": "test_claims",
                       "value": _get(payload, "claims", "test_claims"),
                       "source": "result#claims.test_claims"})
    if rows:
        claims.append({"class": "EXECUTOR_CLAIM", "subject": "changed_files",
                       "value": len(rows), "source": "result#artifacts"})
    for item in (_get(payload, "claims", "known_limitations") or [])[:8]:
        claims.append({"class": "EXECUTOR_CLAIM", "subject": "limitation",
                       "value": str(item), "source": "result#claims"})
    for entry in hashed:
        evidence.append({"class": "RAW_EVIDENCE", "subject": "artifact:%s" % entry["path"],
                         "value": {"declared": entry["declared"][:16],
                                   "actual": entry["actual"][:16],
                                   "bytes": entry["bytes"],
                                   "exists": entry["exists"],
                                   "basis": entry["basis"]},
                         "verified": entry["verified"],
                         "source": "recomputed %s" % entry["basis"]})
    if review["present"]:
        reviews.append({"class": "INDEPENDENT_REVIEW", "subject": "review",
                        "value": {"reviewer": review["reviewer"],
                                  "verdict": review["verdict"],
                                  "independent": review["independent"],
                                  "bound_to": review["target_digest"][:16]},
                        "verified": review["target_digest"] == delivery_digest and
                                    review["independent"],
                        "source": "result#review"})

    receipt = {
        "schema": SCHEMA_RECEIPT,
        "receipt_id": util.digest_of({"task": pack["task_id"],
                                      "file": util.sha256_file(source)})[:20],
        "task_id": pack["task_id"],
        "batch_id": batch["batch_id"],
        "mode": mode,
        "historical_backfill": mode == "backfill",
        "write_authority": "NONE" if mode == "backfill" else "OWNED_PATTERNS",
        "observed_scope": list(pack["ownership"].get("observed_scope") or []),
        "imported_at": util.now_iso(),
        "source": {"path": str(source), "sha256": util.sha256_file(source),
                   "format": loaded["format"], "confidence": loaded["confidence"],
                   "warnings": loaded["warnings"]},
        "source_schema": facts["schema"],
        "source_status": facts["status"],
        "source_digest": facts["digest"] or util.sha256_file(source),
        "run_id": facts["run_id"],
        "returned_path": facts["path"] or str(source),
        "executor": payload.get("executor") or {"name": "unknown"},
        "status_declared": status,
        "status_class": status_class,
        "product_acceptance": "NOT_ASSERTED",
        "state": state,
        "success": state == "READY_FOR_INTEGRATION_REVIEW",
        "baseline": {
            "declared": declared_baseline,
            "declared_absent": not declared_baseline,
            "expected": pack["baseline"]["digest"],
            "match": (
                (snapshot_record["baseline_digest"] == pack["baseline"]["digest"])
                if snapshot_record else
                (declared_baseline == pack["baseline"]["digest"]) if declared_baseline
                else (bool(live.get("digest")) and
                      live["digest"] == pack["baseline"]["digest"])
                if mode == "backfill" else False),
            "current_at_import": live.get("digest"),
            "binding": ("FROZEN_SNAPSHOT" if snapshot_record else
                        ("LIVE_OBSERVATION" if mode == "backfill" else "DISPATCH_EXPORT")),
            "snapshot": {
                "run_id": (snapshot_record or {}).get("run_id"),
                "baseline_digest": (snapshot_record or {}).get("baseline_digest"),
                "folder": (snapshot_record or {}).get("folder"),
            } if snapshot_record else None,
        },
        "delivery_digest": delivery_digest,
        "artifacts": hashed,
        "tests": tests,
        "review": review,
        "adaptation": facts["adaptation"] or None,
        "open_items": payload.get("open_items") or [],
        "facts": {"counts": {"EXECUTOR_CLAIM": len(claims),
                             "RAW_EVIDENCE": len(evidence),
                             "INDEPENDENT_REVIEW": len(reviews),
                             "VERIFIED_EVIDENCE": len(verified)},
                  "claims": claims, "evidence": evidence, "reviews": reviews},
        "checks": checks,
        "fatal": [c["code"] for c in fatal],
        "warnings": [c["code"] for c in checks
                     if not c["ok"] and c["severity"] == "warn"],
        "authority": "projection-only",
        "not_approval_ledger": True,
        "limits": ["receipt 只是回传观测；不批准、不合并、不执行。",
                   "哈希在导入时从磁盘或冻结快照重算，声明值只作对照。",
                   "低置信度 Markdown 解析不作为验收输入。",
                   "回填成功 / 哈希一致 / 报告通过 都不等于产品验收。"],
    }
    return receipt
