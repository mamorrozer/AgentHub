# -*- coding: utf-8 -*-
"""Adapt an *external* RESULT schema into the AA04 result shape.

Real deliveries do not speak ``aa04.result/1``.  They use their own schema,
absolute paths, a status vocabulary of their own, and sometimes only a prose
delivery list.  The adapter is the only place allowed to translate that, and it
is deliberately strict:

* every hash is recomputed from disk; a declared value is only a claim to
  compare against, and an invalid declaration is refused, not repaired;
* absolute paths are normalised only when they resolve inside the project root,
  otherwise the row is refused (never guessed, never escaped);
* an entry that is prose ("evidence/ (68 files ...)") is refused instead of
  being turned into a fake path;
* an unmapped status is refused instead of being guessed into COMPLETED;
* the original schema, status, digest, run_id and return location are kept
  verbatim in the adaptation trace and in the import receipt.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import SCHEMA_ADAPT, SCHEMA_RESULT, util

STATUS_CLASS = {
    "COMPLETE": "WORK_COMPLETE",
    "COMPLETED": "WORK_COMPLETE",
    "DONE": "WORK_COMPLETE",
    "TOOL_VALIDATED": "TOOL_VALIDATED",
    "REGRESSION_COMPLETE": "WORK_COMPLETE",
    "REGRESSION_COMPLETE_WITH_FINDINGS": "WORK_COMPLETE_WITH_FINDINGS",
    "PASS_WITH_KNOWN_DEVIATIONS": "CONDITIONAL",
    "PARTIAL": "PARTIAL",
    "BLOCKED": "BLOCKED",
}
CONDITIONAL_MARKERS = ("WITH_FINDINGS", "WITH_DEVIATION", "DEVIATION",
                       "PARTIAL", "CONDITIONAL")
ANNOTATION = re.compile(r"[(（]")
SUMS_LINE = re.compile(r"^([0-9a-fA-F]{64})\s+[*\s]*(.+)$")


class AdaptError(ValueError):
    pass


def _rel(value, project_root: str, spec: dict, trace: dict) -> str | None:
    """Normalise an observed path.

    Absolute paths must resolve inside the project root.  Relative paths are
    resolved against the declared ``path_root`` (workspace by default), never
    guessed from the string shape.
    """
    raw = str(value or "").strip().rstrip("/")
    workspace = util.norm_rel(spec.get("workspace") or "")
    root = str(spec.get("path_root") or "workspace")
    if util.is_absolute(raw):
        norm = util.to_project_rel(raw, project_root)
        if not norm["ok"]:
            trace["rejections"].append({"code": norm["code"], "value": raw,
                                        "detail": "absolute path refused: %s"
                                                  % norm["code"]})
            return None
        return norm["rel"]
    if util.has_escape(raw):
        trace["rejections"].append({"code": "PATH_ESCAPE", "value": raw,
                                    "detail": "relative path walks out of its "
                                              "namespace"})
        return None
    rel = util.norm_rel(raw)
    if root == "workspace" and workspace and not rel.startswith(workspace + "/"):
        rel = "%s/%s" % (workspace, rel)
    try:
        return util.assert_safe_rel(rel, where="adapter artifact")
    except util.UnsafePath as exc:
        trace["rejections"].append({"code": "PATH_UNSAFE", "value": raw,
                                    "detail": str(exc)})
        return None


def _expand_dir(rel: str, project_root: str, limit: int = 400) -> list[str]:
    base = Path(project_root) / rel
    if not base.is_dir():
        return []
    rows = []
    for path in sorted(base.rglob("*")):
        if path.is_file() and not (set(path.parts) & {"__pycache__", ".git"}):
            rows.append(path.relative_to(Path(project_root)).as_posix())
            if len(rows) >= limit:
                break
    return rows


def _sums_map(project_root: str, workspace: str) -> dict:
    """Declared hashes from the task's own SHA256SUMS, if it has one."""
    if not workspace:
        return {}
    path = Path(project_root) / workspace / "SHA256SUMS"
    if not path.is_file():
        return {}
    rows = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    for line in text.splitlines():
        match = SUMS_LINE.match(line.strip())
        if not match:
            continue
        digest, name = match.group(1).lower(), match.group(2).strip()
        name = name.lstrip("./")
        rel = "%s/%s" % (util.norm_rel(workspace), name)
        rows[rel] = digest
    return rows


def _entries_from(value, project_root: str, spec: dict,
                  trace: dict) -> list[dict]:
    rows = []
    expand = bool(spec.get("expand_dirs", True))

    def add(item):
        if isinstance(item, str):
            text = item.strip()
            if not text:
                return
            if ANNOTATION.search(text):
                trace["rejections"].append({
                    "code": "UNVERIFIABLE_ENTRY", "value": text,
                    "detail": "prose delivery entry; not a path with hash"})
                return
            rel = _rel(text, project_root, spec, trace)
            if rel is None:
                return
            if text.endswith("/") or (Path(project_root) / rel).is_dir():
                if not expand:
                    trace["rejections"].append({
                        "code": "DIRECTORY_NOT_EXPANDED", "value": text,
                        "detail": "expand_dirs is off"})
                    return
                for child in _expand_dir(rel, project_root):
                    rows.append({"path": child, "sha256": "",
                                  "declared_source": "none",
                                  "expanded_from": rel})
                trace["field_map"].setdefault("directories_expanded", []).append(rel)
                return
            rows.append({"path": rel, "sha256": "", "declared_source": "none"})
            return
        if isinstance(item, dict):
            path = item.get("path") or item.get("file") or item.get("name")
            if not path:
                trace["rejections"].append({
                    "code": "ENTRY_WITHOUT_PATH", "value": str(item)[:120],
                    "detail": "artifact entry has no path field"})
                return
            rel = _rel(path, project_root, spec, trace)
            if rel is None:
                return
            declared = str(item.get("sha256") or item.get("hash") or "").strip().lower()
            if declared and not util.is_sha256(declared):
                trace["rejections"].append({
                    "code": "HASH_DECLARATION_UNTRUSTED", "value": declared,
                    "detail": "declared hash is not 64 hex; refused, not repaired"})
                declared = ""
            rows.append({"path": rel, "sha256": declared,
                         "declared_source": "entry" if declared else "none"})
            return
        trace["rejections"].append({"code": "ENTRY_TYPE_UNSUPPORTED",
                                    "value": str(item)[:80],
                                    "detail": "artifact entry type not supported"})

    if isinstance(value, dict):
        for key, val in value.items():
            if isinstance(val, dict):
                merged = dict(val)
                merged.setdefault("path", key)
                add(merged)
            else:
                add(key)
    elif isinstance(value, list):
        for item in value:
            add(item)
    elif isinstance(value, str):
        add(value)
    return rows


def adapt(path, spec: dict, project_root: str, task_id: str) -> dict:
    """Return ``{"payload": ..., "trace": ...}`` for one source document."""
    source = Path(path).resolve()
    raw = util.read_json(source)
    trace = {
        "schema": SCHEMA_ADAPT,
        "adapter": "aa04-practical built-in adapter (no model, no network)",
        "source": {
            "path": str(source),
            "sha256": util.sha256_file(source),
            "bytes": source.stat().st_size,
            "schema": str((raw or {}).get("schema") or "") if isinstance(raw, dict) else "",
            "status": "",
            "run_id": "",
        },
        "field_map": {},
        "rejections": [],
        "not_invented": [
            "没有补写不存在的哈希",
            "没有把 TOOL_VALIDATED 当成产品验收通过",
            "没有伪造测试命令、日志或独立审查",
            "没有把不可信/非法哈希修好再用",
        ],
    }
    if not isinstance(raw, dict):
        raise AdaptError("source is not a JSON object: %s" % source)

    # ---- schema
    source_schema = str(raw.get("schema") or "")
    expected = str(spec.get("source_schema") or "")
    if expected and source_schema != expected:
        trace["rejections"].append({"code": "SOURCE_SCHEMA_MISMATCH",
                                    "value": source_schema,
                                    "detail": "expected %s" % expected})

    # ---- status (verbatim + mapped)
    status_field = spec.get("status_field") or "status"
    source_status = raw.get(status_field)
    if source_status in (None, ""):
        verdict = raw.get("verdict")
        if isinstance(verdict, dict):
            source_status = verdict.get("overall")
        elif isinstance(verdict, str):
            source_status = verdict
        if source_status:
            trace["field_map"]["status"] = "%s absent; read from verdict" % status_field
    source_status = str(source_status or "").strip()
    trace["source"]["status"] = source_status
    if not source_status:
        trace["rejections"].append({"code": "STATUS_ABSENT",
                                    "value": "",
                                    "detail": "no status/verdict field"})
        mapped = ""
    else:
        mapped = spec.get("status_map", {}).get(source_status.upper(), "")
        if not mapped:
            trace["rejections"].append({
                "code": "STATUS_UNMAPPED", "value": source_status,
                "detail": "status has no explicit mapping; refused, not guessed"})
    if mapped:
        trace["field_map"]["status"] = "%s -> %s (explicit manifest map)" % (
            source_status, mapped)

    # ---- run_id
    run_field = spec.get("run_id_field") or "run_id"
    run_id = str(raw.get(run_field) or "")
    trace["source"]["run_id"] = run_id
    if run_id:
        trace["field_map"]["run_id"] = "verbatim from %s" % run_field

    # ---- artifacts
    sums = _sums_map(project_root, _workspace_of(spec))
    chosen_field, rows = "", []
    for field in spec.get("artifact_paths") or []:
        candidate = _entries_from([field], project_root, spec, trace)
        rows.extend(candidate)
    if rows:
        chosen_field = "artifact_paths"
    else:
        for field in spec.get("artifact_fields") or []:
            if field == "@sha256sums":
                if not sums:
                    continue
                rows = [{"path": "%s/%s" % (_workspace_of(spec), name),
                         "sha256": digest, "declared_source": "sha256sums"}
                        for name, digest in sorted(sums.items())]
                chosen_field = "@sha256sums"
                break
            value = raw.get(field)
            if not value:
                continue
            candidate = _entries_from(value, project_root, spec, trace)
            if candidate:
                chosen_field, rows = field, candidate
                break
    if chosen_field:
        trace["field_map"]["artifacts"] = "from %s (%d entries)" % (
            chosen_field, len(rows))
    else:
        trace["rejections"].append({"code": "ARTIFACT_FIELD_ABSENT", "value": "",
                                    "detail": "no declared delivery list"})

    for row in rows:
        if not row["sha256"] and row["path"] in sums:
            row["sha256"] = sums[row["path"]]
            row["declared_source"] = "sha256sums"
    if sums:
        trace["hash_source"] = ("declared hashes read from %s/SHA256SUMS; "
                                "every value is still recomputed from disk"
                                % _workspace_of(spec))

    # ---- limitations / open items / test claims
    limitations = []
    limit_field = spec.get("limitations_field") or "limitations"
    for item in raw.get(limit_field) or []:
        limitations.append(str(item.get("detail") if isinstance(item, dict)
                               else item))
    if not limitations:
        for item in ((raw.get("evidence") or {}).get("limitations") or []):
            limitations.append(str(item))
    open_items = _open_items(raw, spec)
    test_claims = _test_claims(raw, spec)

    payload = {
        "schema": SCHEMA_RESULT,
        "task_id": task_id,
        "status": mapped,
        "executor": {"name": "%s delivery (external schema)" % task_id,
                     "session": run_id or "-",
                     "role": "historical delivery, imported not re-run"},
        "artifacts": [{"path": r["path"], "sha256": r["sha256"]}
                      for r in rows],
        "changed_files": [{"path": r["path"], "sha256": r["sha256"]}
                          for r in rows],
        "claims": {
            "summary": "%s 原样回填：只登记已存在交付及其证据快照。" % task_id,
            "known_limitations": limitations,
            "original_status": source_status,
            "original_schema": source_schema,
            "test_claims": test_claims,
            "open_items_count": len(open_items),
        },
        "delivery": {"root": project_root,
                     "notes": "已完成任务回传：未重新执行，只导入原始产物"},
        "adaptation": trace,
        "open_items": open_items,
    }
    return {"payload": payload, "trace": trace}


def _workspace_of(spec: dict) -> str:
    return util.norm_rel(spec.get("workspace") or "")


def _open_items(raw: dict, spec: dict) -> list[dict]:
    field = spec.get("open_items_field") or "open_items"
    rows = []
    for item in raw.get(field) or []:
        if isinstance(item, str):
            rows.append({"id": util.slug(item, 40), "action": item,
                         "owner": "", "status": ""})
            continue
        if not isinstance(item, dict):
            continue
        ident = str(item.get("id") or item.get("item") or item.get("action") or "")
        rows.append({
            "id": util.slug(ident, 48),
            "action": str(item.get("action") or item.get("item") or ident),
            "owner": str(item.get("owner") or ""),
            "status": str(item.get("status") or ""),
            "depends_on": [str(x) for x in (item.get("depends_on") or [])],
            "source_field": field,
        })
    return rows


def _test_claims(raw: dict, spec: dict) -> dict:
    """Only an explicit command + exit code counts as a test run."""
    block = raw.get(spec.get("tests_field") or "tests")
    if isinstance(block, dict) and "exit_code" in block:
        return {"mapped": True, "block": {k: block.get(k) for k in
                                          ("command", "exit_code", "ran", "passed",
                                           "failed", "log")}}
    if isinstance(block, dict):
        return {"mapped": False,
                "claim": {k: block.get(k) for k in ("total", "passed", "failed",
                                                    "all_passed", "ran")},
                "note": "counts only; no command and no exit code, so no tests block"}
    acceptance = raw.get("acceptance")
    if isinstance(acceptance, dict) and ("passed" in acceptance or "total" in acceptance):
        return {"mapped": False,
                "claim": {k: acceptance.get(k) for k in ("total", "passed", "failed")},
                "note": "acceptance counts are a claim, not a test run"}
    totals = raw.get("totals")
    if isinstance(totals, dict) and ("checks_passed" in totals or "passed" in totals):
        return {"mapped": False,
                "claim": {k: totals.get(k) for k in
                          ("suites", "checks_total", "checks_passed", "failed")},
                "note": "aggregate counts only; no command and no exit code "
                        "(independently recomputable evidence stays the files)"}
    return {"mapped": False, "claim": {}, "note": "no test evidence in source"}
