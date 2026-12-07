# -*- coding: utf-8 -*-
"""AG02 — one read-only query surface for Controller / N02 / N04 task records.

Why this module exists
----------------------
v0.4.1 answers "what did this task produce" from three unconnected places:

* ``personal/controller/controller.py:artifacts()`` enumerates only
  ``<project>/.agenthub_personal/state.json``;
* the task centre report reads the N02 ``artifacts`` table through
  ``agenthub_task_center/model.py:build_ledger_task``;
* the N04 evidence sits in ``outbox/results/<task>/``.

A task that ran through N02 therefore answers ``count=0`` on the Controller
tool (AE05 F-note: "Controller 产物账本为空"), while the report shows two
artifacts.  Three surfaces, three numbers, one dataset.

This module is the single projection all of them call.  It does **not** add a
ledger, an identity authority or an approval path: it reads the existing
authoritative records and reuses ``artifact_state.inspect`` for the
registered / present / verified split.

Counting contract (see ARTIFACT_PROJECTION_CONTRACT.json)
--------------------------------------------------------
* logical artifact = one ``rel_path`` inside one task (W13 ``artifact_uid``);
* attempts of the same path collapse to the newest attempt, and the collapsed
  attempts are listed in ``superseded_attempts`` instead of being counted again;
* duplicate records inside one source (same name/step) count once;
* ``registered`` counts records, ``present`` counts files found on disk,
  ``verified`` counts files whose SHA-256 still matches the record;
* a source that cannot be read is reported as ``UNAVAILABLE`` with
  ``registered = null``.  It is never rendered as zero artifacts.

AG02-R2 (v0.4.2) identity closure
---------------------------------
The merged product installs this module in ``agenthub_task_center`` and the
Controller imports it as ``agenthub_task_center.unified_query``.  Two real
regressions were found in the merged tree and are fixed here:

1. **a Controller record without ``task_id``.**  ``personal.core.project_init``
   never writes a task id, so every plain Controller project answered
   ``TASK_ID_UNRECORDED`` and lost the artifacts v0.4.1 reported.  Such a record
   still has a *trusted* association: the ``state.json`` it was read from, and -
   when the project was executed by N02 - the single ledger row bound to that
   ``project_id``.  The projection therefore falls back to a project-scoped
   identity (``scope="project"``, ``identity_basis="project_state"``) and says
   so in the answer.  It never invents a task id: ``source_task_id`` stays
   empty and the synthetic uid lives in the ``project:`` namespace, which can
   never collide with a real N02/Controller task id.
2. **project-root artifacts were "registered but missing".**  The candidate
   search only looked under ``<task>/`` folders, so a Controller artifact at
   ``<project>/results/x.json`` was never found.  The project directory is now
   passed as the workspace candidate, which is the location v0.4.1 resolved.

Nothing here writes: no mkdir, no database creation, no implicit init, no
telemetry unless an authorised root is declared (see read_only_guard).
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from . import artifact_state, n02_ledger

SCHEMA = "agenthub.unified-query/1"
ENTRIES = ("controller", "n02", "n04")

# Lower number wins when two sources describe the same (name, step_id).
ORIGIN_PRIORITY = {"n02_ledger": 0, "controller": 1, "n02_result": 2, "n04_result": 3}

# Project-scoped identity namespace.  A real task id never starts with
# ``project:`` (N02 ids are ``N02-…``, Controller ids ``CTL-…``/``P-…``), so a
# synthetic uid built over this prefix cannot be mistaken for a recorded one.
PROJECT_SCOPE_PREFIX = "project:"

ADVISORY = "advisory"
BLOCKING = "blocking"


class QueryError(RuntimeError):
    """Structured, non-silent failure.  ``code`` is stable for callers."""

    def __init__(self, code: str, message: str, **detail):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message
        self.detail = detail

    def as_dict(self) -> dict:
        return {"ok": False, "code": self.code, "message": self.message,
                "detail": self.detail}


# ---------------------------------------------------------------- identity
def _digest(text: str, n: int) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


def task_uid(project_id: str, entry: str, source_task_id: str) -> str:
    """W13: same raw record rebuilt -> same uid."""
    return "tid_" + _digest("%s|%s|%s" % (project_id, entry, source_task_id), 16)


def run_uid(uid: str, kind: str, ref: str) -> str:
    return "rid_" + _digest("%s|%s|%s" % (uid, kind, ref), 16)


def attempt_uid(uid: str, step_id: str, attempt) -> str:
    return "aid_" + _digest("%s|%s|%s" % (uid, step_id, attempt), 16)


def artifact_uid(uid: str, rel_path: str) -> str:
    return "fid_" + _digest("%s|%s" % (uid, str(rel_path).replace("\\", "/")), 16)


def project_scope(project_id: str) -> str:
    """The synthetic task id of a project-scoped Controller record."""
    return PROJECT_SCOPE_PREFIX + str(project_id or "")


# ---------------------------------------------------------------- layout
def _root(data_root) -> Path:
    root = Path(data_root)
    if not root.is_absolute():
        raise QueryError("DATA_ROOT_RELATIVE", "data_root 必须是绝对路径", data_root=str(root))
    return root


def controller_state_path(root: Path, project_id: str) -> Path:
    return root / "projects" / project_id / ".agenthub_personal" / "state.json"


def ledger_path(root: Path) -> Path:
    return root / "var" / "n02.db"


def outbox_dir(root: Path) -> Path:
    return root / "outbox" / "results"


def engineering_root(root: Path) -> Path:
    return root / "var" / "engineering"


def _state_file(root: Path, project_id: str, project_dir="") -> Path:
    """Where the Controller record of this project really lives.

    ``legacy_artifacts`` receives the project directory itself, which is not
    always ``<root>/projects/<project_id>`` (a standalone project passed by path
    resolves its data root to its parent).  When the caller knows the project
    directory it wins; the layout under ``projects/`` is only a fallback.
    """
    if project_dir:
        return Path(project_dir) / ".agenthub_personal" / "state.json"
    return controller_state_path(root, project_id)


def _sources(root: Path, project_id: str, *, project_dir="", task_scoped: bool = True):
    """The candidate search order artifact_state expects, rooted at ``root``.

    ``workspace`` is the project directory: v0.4.1 resolved an artifact as
    ``<project>/<rel_path>``, so a project-root artifact must stay findable.
    When the record has no task id there is no ``<task>/`` folder to search;
    the task-scoped candidates are then withheld instead of being built from an
    empty id (which would resolve relative to the process cwd).
    """
    project = Path(project_dir) if project_dir else (
        root / "projects" / project_id if project_id else None)
    return SimpleNamespace(
        outbox=outbox_dir(root) if task_scoped else None,
        projects={project_id: project} if (project_id and project) else {},
        workspace=project,
        engineering_root=engineering_root(root) if task_scoped else None,
        inbox=(root / "inbox") if task_scoped else None,
    )


def _read_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise QueryError("JSON_UNREADABLE", "记录不可读：%s" % exc, path=str(path))


def _load_document(path: Path) -> tuple:
    """(doc|None, code).  A damaged document is data, not a crash.

    A tool that raises on a corrupted ``state.json`` takes the whole MCP server
    down; the honest answer is ``registered = null`` plus ``JSON_UNREADABLE``.
    """
    try:
        return _read_json(path), ""
    except QueryError as exc:
        return None, exc.code


# ---------------------------------------------------------------- discovery
def _ledger_rows(root: Path, task_id: str = ""):
    db = ledger_path(root)
    if not db.is_file():
        return None
    src = SimpleNamespace(ledger=db)
    if task_id:
        return n02_ledger.task_detail(src, task_id)
    return n02_ledger.list_tasks(src)


def _ledger_task_for_project(root: Path, project_id: str) -> tuple:
    """Ledger rows bound to one project.  Trusted only when the binding is unique.

    ``tasks.project_id`` is written by N02 itself, so a single matching row is
    an existing association, not a guess.  Two or more rows cannot be
    attributed to "the" task of the project and are reported instead.
    """
    db = ledger_path(root)
    if not db.is_file():
        return [], "NO_LEDGER"
    try:
        rows = n02_ledger.list_tasks(SimpleNamespace(ledger=db))
    except n02_ledger.LedgerError as exc:
        return [], (getattr(exc, "code", "") or "LEDGER_UNAVAILABLE")
    except Exception:  # noqa: BLE001 - an unreadable ledger must not crash a query
        return [], "LEDGER_UNAVAILABLE"
    ids = sorted({str(row.get("task_id")) for row in rows.get("tasks") or []
                  if str(row.get("project_id") or "") == project_id})
    if not ids:
        return [], "NO_BINDING"
    if len(ids) > 1:
        return ids, "AMBIGUOUS"
    return ids, "OK"


def discover_tasks(root, *, project_id: str = "") -> dict:
    """Every task identity the data root can prove, with its entry."""
    root = _root(root)
    found, unknown = [], []

    try:
        rows = _ledger_rows(root)
        ledger_error = ""
    except n02_ledger.LedgerError as exc:
        rows, ledger_error = None, (getattr(exc, "code", "") or "LEDGER_UNAVAILABLE")
    except Exception:  # noqa: BLE001
        rows, ledger_error = None, "LEDGER_UNAVAILABLE"

    if ledger_error:
        unknown.append({"entry": "n02", "code": ledger_error, "severity": BLOCKING,
                        "detail": "账本存在但无法只读打开"})
    elif rows is None:
        unknown.append({"entry": "n02", "code": "NO_LEDGER", "severity": BLOCKING,
                        "detail": "数据根没有 var/n02.db"})
    else:
        for row in rows.get("tasks") or []:
            pid = str(row.get("project_id") or "")
            if project_id and pid != project_id:
                continue
            found.append({"entry": "n02", "project_id": pid,
                          "source_task_id": str(row.get("task_id")),
                          "scope": "task", "identity_basis": "ledger_row",
                          "state": row.get("state"),
                          "task_uid": task_uid(pid, "n02", str(row.get("task_id")))})

    projects = root / "projects"
    if projects.is_dir():
        for proj in sorted(p for p in projects.iterdir() if p.is_dir()):
            if proj.name == "_n02_views":
                continue
            if project_id and proj.name != project_id:
                continue
            state = controller_state_path(root, proj.name)
            if not state.is_file():
                continue
            doc, state_error = _load_document(state)
            if doc is None:
                unknown.append({"entry": "controller", "project_id": proj.name,
                                "code": state_error or "JSON_UNREADABLE", "severity": BLOCKING,
                                "detail": "state.json 存在但无法解析", "path": str(state)})
                continue
            sid = str(doc.get("task_id") or doc.get("source_task_id") or "")
            if not sid:
                # The record is reachable, it just never recorded a task id.
                unknown.append({"entry": "controller", "project_id": proj.name,
                                "code": "TASK_ID_UNRECORDED", "severity": ADVISORY,
                                "detail": "state.json 没有 task_id/source_task_id；按项目作用域归属"})
                found.append({"entry": "controller", "project_id": proj.name,
                              "source_task_id": "", "scope": "project",
                              "identity_basis": "project_state",
                              "state": doc.get("status") or "CONTROLLER",
                              "task_uid": task_uid(proj.name, "controller",
                                                   project_scope(proj.name))})
                continue
            found.append({"entry": "controller", "project_id": proj.name,
                          "source_task_id": sid, "scope": "task",
                          "identity_basis": "state_task_id",
                          "state": doc.get("status") or "CONTROLLER",
                          "task_uid": task_uid(proj.name, "controller", sid)})
    elif rows is None and not ledger_error:
        unknown.append({"entry": "controller", "code": "NO_PROJECTS_ROOT",
                        "severity": BLOCKING, "detail": "数据根没有 projects/"})

    return {"schema": SCHEMA, "tasks": found, "unknown": unknown,
            "conflicts": check_conflicts(found)}


def check_conflicts(tasks: list) -> list:
    """The same task id attributed to more than one project/entry.

    Merging is W13's behaviour and it needs an audit record plus an explicit
    link.  Here the rule is narrower: a task id that appears under two
    different project ids (or under two entries of different projects) cannot be
    attributed without proof, so it is reported instead of merged.  A
    project-scoped record has no id and cannot conflict on one.
    """
    by_id = {}
    for item in tasks:
        task_id = str(item.get("source_task_id") or "")
        if not task_id:
            continue
        by_id.setdefault(task_id, []).append(item)
    conflicts = []
    for task_id, group in by_id.items():
        pairs = sorted({(g.get("entry"), g.get("project_id")) for g in group})
        projects = {p for _e, p in pairs}
        if len(pairs) < 2 or len(projects) < 2:
            # one project with several entries is a linkable pair, not a conflict
            continue
        conflicts.append({
            "code": "E_IDENTITY_CONFLICT",
            "source_task_id": task_id,
            "claims": [{"entry": e, "project_id": p,
                        "task_uid": task_uid(p, e, task_id)} for e, p in pairs],
            "task_uids": [g["task_uid"] for g in group],
            "rule": "同一 task id 被不同项目/入口声明且无显式链接；不合并、不重复计数，交由调用方裁决",
        })
    return conflicts


# ---------------------------------------------------------------- records
def _controller_records(state_file: Path) -> tuple:
    """(state_doc, records, error).  Mirrors controller.py:artifacts() but keeps attempt."""
    state_file = Path(state_file)
    if not state_file.is_file():
        return None, [], ""
    doc, error = _load_document(state_file)
    if doc is None:
        return None, [], error or "JSON_UNREADABLE"
    if not isinstance(doc, dict):
        return None, [], "JSON_UNREADABLE"
    steps = doc.get("steps") or []
    records = []
    for step in steps:
        step_id = str(step.get("step_id") or "")
        for art in step.get("artifacts") or []:
            rel = str(art.get("path") or "").replace("\\", "/")
            if not rel:
                continue
            records.append({
                "rel_path": rel,
                "name": str(art.get("name") or rel.rsplit("/", 1)[-1]),
                "step_id": step_id,
                "sha256": str(art.get("sha256") or ""),
                "bytes": art.get("bytes"),
                "attempt": int(art.get("attempt") or step.get("attempt") or 1),
                "origin": "controller",
            })
    return doc, records, ""


def _n02_records(root: Path, task_id: str, project_id: str, errors: list | None = None) -> tuple:
    db = ledger_path(root)
    if not db.is_file():
        return None, "NO_LEDGER", []
    try:
        detail = n02_ledger.task_detail(SimpleNamespace(ledger=db), task_id)
    except n02_ledger.LedgerError as exc:
        if exc.code == "NOT_FOUND":
            return None, "TASK_NOT_IN_LEDGER", _result_document_records(root, task_id, errors)
        return None, (getattr(exc, "code", "") or "LEDGER_UNAVAILABLE"), []
    except Exception:  # noqa: BLE001 - an unreadable ledger must not crash a query
        return None, "LEDGER_UNAVAILABLE", []
    records = []
    for row in detail.get("artifacts") or []:
        records.append({
            "rel_path": str(row.get("rel_path") or "").replace("\\", "/"),
            "name": str(row.get("name") or ""),
            "step_id": str(row.get("step_id") or ""),
            "sha256": str(row.get("sha256") or ""),
            "bytes": row.get("size"),
            "attempt": int(row.get("attempt") or 1),
            "origin": "n02_ledger",
        })
    for item in _result_document_records(root, task_id, errors):
        records.append(item)
    return detail, "", records


def _result_document_records(root: Path, task_id: str, errors: list | None = None) -> list:
    """Artifacts declared by the result documents (outbox then N04 evidence)."""
    out = []
    candidates = [
        ("n02_result", outbox_dir(root) / task_id),
        ("n04_result", engineering_root(root) / "tasks" / task_id),
    ]
    for origin, base in candidates:
        doc = None
        if origin == "n02_result":
            doc, error = _load_document(base / "N02_RESULT.json")
        else:
            error = ""
        if doc is None:
            doc, error = _load_document(base / "RESULT.json")
        if error and errors is not None:
            errors.append({"code": error, "severity": ADVISORY,
                           "detail": "结果文档不可读，未计入登记数", "path": str(base)})
        if not isinstance(doc, dict):
            continue
        for item in doc.get("artifacts") or []:
            if not isinstance(item, dict):
                continue
            rel = str(item.get("path") or item.get("rel_path") or "").replace("\\", "/")
            if not rel:
                continue
            out.append({
                "rel_path": rel,
                "name": str(item.get("name") or rel.rsplit("/", 1)[-1]),
                "step_id": str(item.get("step_id") or ""),
                "sha256": str(item.get("sha256") or ""),
                "bytes": item.get("bytes"),
                "attempt": int(item.get("attempt") or 1),
                "origin": origin,
            })
    return out


def _same_artifact(a: dict, b: dict) -> bool:
    """Two records name one artifact.

    * the normalised ``rel_path`` is equal, or
    * both records declare the same file name in the same step and one path is
      a suffix of the other (``RESULT.md`` vs ``artifacts/STEP-02/RESULT.md``).

    Different directories with the same base name are **not** merged: they are
    two files, and collapsing them would silently drop a registered artifact.
    """
    ra, rb = a["rel_path"], b["rel_path"]
    if ra == rb:
        return True
    if ra.rsplit("/", 1)[-1] != rb.rsplit("/", 1)[-1]:
        return False
    if str(a.get("step_id") or "") != str(b.get("step_id") or ""):
        return False
    return ra.endswith("/" + rb) or rb.endswith("/" + ra)


def collapse(records: list) -> tuple:
    """Collapse records to one logical artifact per rel_path.

    Rules (W13 artifact_uid = task_uid|rel_path):

    * a later attempt supersedes an earlier one; the earlier attempt is listed in
      ``superseded_attempts`` and is not counted again;
    * two records for the same (rel_path, step_id, attempt) are one artifact that
      was written down twice -- recorded in ``duplicates``, counted once;
    * a bare file name and a rooted path for the same step are one artifact
      (``_same_artifact``), counted once;
    * the winning source follows ``ORIGIN_PRIORITY`` (ledger before documents).
    """
    groups, order = {}, []
    for rec in records:
        rel = rec["rel_path"]
        if not rel:
            continue
        target = None
        for key in order:
            if _same_artifact(groups[key][0], rec):
                target = key
                break
        if target is None:
            groups[rel] = [rec]
            order.append(rel)
        else:
            groups[target].append(rec)

    kept, duplicates = [], []
    for rel in order:
        group = groups[rel]
        exact, by_key = [], {}
        for rec in group:
            key = (rec["step_id"], int(rec["attempt"]))
            if key in by_key:
                duplicates.append({"rel_path": rec["rel_path"], "step_id": rec["step_id"],
                                   "attempt": int(rec["attempt"]),
                                   "origin": rec["origin"],
                                   "kept_origin": by_key[key]["origin"],
                                   "kept_rel_path": by_key[key]["rel_path"],
                                   "reason": "same artifact recorded twice"})
                continue
            by_key[key] = rec
            exact.append(rec)
        winner = min(exact, key=lambda r: (-int(r["attempt"]),
                                           ORIGIN_PRIORITY.get(r["origin"], 9)))
        superseded = sorted({int(r["attempt"]) for r in exact} - {int(winner["attempt"])})
        steps = sorted({r["step_id"] for r in exact if r["step_id"]})
        kept.append(dict(winner, superseded_attempts=superseded, declared_by_steps=steps))
    return kept, duplicates


# ---------------------------------------------------------------- projection
def _project(root: Path, ref: dict, *, verify_hashes: bool) -> dict:
    """The one function every tool calls.  Read-only: no mkdir, no write."""
    entry = str(ref.get("entry") or "")
    project_id = str(ref.get("project_id") or "")
    source_task_id = str(ref.get("source_task_id") or "")
    project_dir = str(ref.get("project_dir") or "")

    if entry and entry not in ENTRIES:
        raise QueryError("ENTRY_UNKNOWN", "entry 必须是 %s 之一" % (ENTRIES,), entry=entry)

    unknown: list = []
    notes: list = []
    state_doc = None
    task_state = None
    records: list = []
    sources_used: list = []
    identity_basis = "state_task_id"
    linked_task_id = ""
    scope = "task"

    # ---- identity.  A missing task id is not a missing record: it is a
    # ---- record whose identity is the project it was read from.
    if not source_task_id:
        if entry and entry != "controller":
            raise QueryError("TASK_ID_REQUIRED", "entry=%s 查询必须给出 source_task_id" % entry,
                             entry=entry)
        if not project_id:
            raise QueryError("TASK_ID_REQUIRED", "必须给出 source_task_id 或 project_id")
        entry = "controller"
        state_file = _state_file(root, project_id, project_dir)
        state_doc = None
        if state_file.is_file():
            state_doc, state_error = _load_document(state_file)
            if state_doc is None:
                unknown.append({"code": state_error or "JSON_UNREADABLE", "severity": BLOCKING,
                                "detail": "state.json 存在但无法解析，任务身份与产物均不可知",
                                "path": str(state_file)})
        else:
            unknown.append({"code": "CONTROLLER_STATE_ABSENT", "severity": BLOCKING,
                            "detail": "项目目录没有 .agenthub_personal/state.json",
                            "path": str(state_file)})
        recorded = str((state_doc or {}).get("task_id") or "")
        identity_basis = "state_task_id" if recorded else "project_state"
        if not recorded:
            recorded = str((state_doc or {}).get("source_task_id") or "")
            identity_basis = "state_source_task_id" if recorded else "project_state"
        source_task_id = recorded
        scope = "task" if source_task_id else "project"
        if scope == "project" and state_doc is not None:
            unknown.append({"code": "TASK_ID_UNRECORDED", "severity": ADVISORY,
                            "detail": "state.json 没有 task_id；按项目作用域归属，任务身份未被记录",
                            "path": str(state_file)})
    elif not entry:
        candidates = []
        if ledger_path(root).is_file():
            try:
                detail = _ledger_rows(root, source_task_id)
            except Exception:  # noqa: BLE001 - probing must not crash the query
                detail = None
            if detail:
                candidates.append("n02")
        if controller_state_path(root, project_id).is_file() or project_id:
            candidates.append("controller")
        if len(candidates) > 1:
            raise QueryError("E_AMBIGUOUS_IDENTITY",
                             "同一 task 在多个 entry 都存在，必须显式指定 entry",
                             source_task_id=source_task_id, candidates=candidates)
        entry = candidates[0] if candidates else "n02"

    uid = task_uid(project_id, entry or "controller",
                   source_task_id or project_scope(project_id))

    # ---- records
    doc_errors: list = []
    if entry == "controller":
        state_file = _state_file(root, project_id, project_dir)
        doc, ctl_records, state_error = _controller_records(state_file)
        if doc is None:
            if state_error:
                if not any(item["code"] == state_error for item in unknown):
                    unknown.append({"code": state_error, "severity": BLOCKING,
                                    "detail": "state.json 存在但无法解析",
                                    "path": str(state_file)})
            elif not any(item["code"] == "CONTROLLER_STATE_ABSENT" for item in unknown):
                unknown.append({"code": "CONTROLLER_STATE_ABSENT", "severity": BLOCKING,
                                "detail": "项目目录没有 .agenthub_personal/state.json",
                                "path": str(state_file)})
        else:
            state_doc = doc
            records = records + ctl_records
            if ctl_records:
                sources_used.append({"source": "controller.state", "records": len(ctl_records),
                                     "path": str(state_file)})
            task_state = str(doc.get("status") or "UNKNOWN")
        # a recorded task id may also be the N02 task that produced the result
        # (same id = trusted link, not a guess)
        if source_task_id:
            n02_rec = []
            if ledger_path(root).is_file():
                detail, code, n02_rec = _n02_records(root, source_task_id, project_id,
                                                     doc_errors)
                if code == "":
                    records = records + n02_rec
                    if n02_rec:
                        sources_used.append({"source": "n02.artifacts", "records": len(n02_rec),
                                             "path": str(ledger_path(root))})
                    if not task_state:
                        task_state = str((detail or {}).get("state") or "")
                elif code == "TASK_NOT_IN_LEDGER":
                    notes.append("账本可读但没有该 task 行，仅使用 Controller 记录与结果文档")
                    records = records + n02_rec
                elif code in ("LEDGER_UNAVAILABLE", "LEDGER_CORRUPT"):
                    unknown.append({"code": code, "severity": BLOCKING,
                                    "detail": "账本存在但无法只读打开，未合并 N02 记录"})
                else:
                    records = records + n02_rec
            else:
                notes.append("数据根没有 var/n02.db，仅使用 Controller 记录")
        elif scope == "project":
            # the project was executed by N02: a single ledger row bound to this
            # project_id is an existing association.  Two rows are not.
            linked, link_code = _ledger_task_for_project(root, project_id)
            if link_code == "OK" and not ctl_records:
                linked_task_id = linked[0]
                identity_basis = "project_state+ledger_binding"
                detail, code, n02_rec = _n02_records(root, linked_task_id, project_id,
                                                     doc_errors)
                if code == "":
                    records = records + n02_rec
                    sources_used.append({"source": "n02.artifacts", "records": len(n02_rec),
                                         "path": str(ledger_path(root))})
                    if not task_state:
                        task_state = str((detail or {}).get("state") or "")
                elif code == "TASK_NOT_IN_LEDGER":
                    notes.append("账本绑定行在读取时已消失，仅使用结果文档记录")
                    records = records + n02_rec
                else:
                    unknown.append({"code": code, "severity": BLOCKING,
                                    "detail": "项目绑定的账本行无法读取"})
            elif link_code == "AMBIGUOUS":
                unknown.append({"code": "LINK_AMBIGUOUS", "severity": ADVISORY,
                                "detail": "同一 project_id 在账本中有多行，无法确定唯一任务；不合并、不猜测",
                                "candidates": linked})
            elif link_code == "NO_LEDGER":
                notes.append("数据根没有 var/n02.db，未合并 N02 记录")
            elif link_code in ("LEDGER_UNAVAILABLE", "LEDGER_CORRUPT"):
                unknown.append({"code": link_code, "severity": BLOCKING,
                                "detail": "账本存在但无法只读打开"})

    if entry in ("n02", "n04"):
        detail, code, n02_rec = _n02_records(root, source_task_id, project_id, doc_errors)
        if code == "NO_LEDGER":
            unknown.append({"code": "NO_LEDGER", "severity": BLOCKING,
                            "detail": "数据根没有 var/n02.db，N02 账本不可访问"})
        elif code == "TASK_NOT_IN_LEDGER":
            unknown.append({"code": "TASK_NOT_IN_LEDGER", "severity": BLOCKING,
                            "detail": "账本中不存在任务 %s" % source_task_id})
            if n02_rec:
                notes.append("账本缺行，仅使用结果文档记录")
        elif code in ("LEDGER_UNAVAILABLE", "LEDGER_CORRUPT"):
            unknown.append({"code": code, "severity": BLOCKING,
                            "detail": "账本存在但无法以只读方式打开"})
        else:
            task_state = str(detail.get("state") or "")
            sources_used.append({"source": "n02.artifacts", "records": len(n02_rec),
                                 "path": str(ledger_path(root))})
        records = records + n02_rec

    if entry == "n04":
        # N04 is evidence only; the ledger row above supplies lifecycle state.
        extra = [r for r in _result_document_records(root, source_task_id, doc_errors)
                 if r["origin"] == "n04_result"]
        if extra:
            sources_used.append({"source": "n04.result", "records": len(extra),
                                 "path": str(engineering_root(root) / "tasks" / source_task_id)})
        records = records + extra

    for item in doc_errors:
        if not any(existing["code"] == item["code"] and existing.get("path") == item.get("path")
                   for existing in unknown):
            unknown.append(item)

    # ---- ledger authority (v0.4.2 integration).
    # C3 makes the N02 ledger the registration of record: a result document may
    # *declare* an extra file, but that file is supplementary, not registered
    # (agenthub_task_center.artifact_contract.select).  The unified projection
    # follows the same rule, otherwise the task-centre report and the query
    # answer disagree on the same task (report 3 / query 4).
    supplementary: list = []
    if entry in ("n02", "n04"):
        ledger_recs = [r for r in records if r.get("origin") == "n02_ledger"]
        if ledger_recs:
            doc_recs = [r for r in records if r.get("origin") != "n02_ledger"]
            matched, extras = [], []
            for rec in doc_recs:
                if any(_same_artifact(l, rec) for l in ledger_recs):
                    matched.append(rec)
                else:
                    extras.append(rec)
            records = ledger_recs + matched
            supplementary = extras

    kept, duplicates = collapse(records)

    blocking = [item for item in unknown if item.get("severity") != ADVISORY]
    # Candidate search key.  A project-scoped record has no <task>/ folder; when
    # the identity came from a unique ledger binding, that task id *is* the
    # folder the files live in.  The key only steers path lookup, never identity.
    scope_key = linked_task_id or source_task_id or project_scope(project_id)
    task_scoped = bool(linked_task_id or source_task_id)
    inspected = {"registered": None, "present": None, "verified": None,
                 "missing": None, "mismatch": None, "unverified": None,
                 "counts": {}, "items": [], "verified_computed": bool(verify_hashes)}
    if kept and not (blocking and not records):
        result = artifact_state.inspect(
            _sources(root, project_id, project_dir=project_dir, task_scoped=task_scoped),
            scope_key, kept, project_id=project_id,
            verify_hashes=verify_hashes)
        inspected.update(result)
        inspected["verified_computed"] = bool(verify_hashes)
        if not verify_hashes:
            inspected["verified"] = None
        inspected["items"] = [dict(item, attempt=rec.get("attempt"),
                                   superseded_attempts=rec.get("superseded_attempts", []),
                                   artifact_uid=artifact_uid(uid, item["rel_path"]))
                              for item, rec in zip(result["items"], kept)]
    elif kept:
        inspected["items"] = [{"name": r["name"], "step_id": r["step_id"],
                               "rel_path": r["rel_path"], "sha256": r["sha256"],
                               "status": "not-inspected", "path": "", "exists": False,
                               "attempt": r.get("attempt"),
                               "artifact_uid": artifact_uid(uid, r["rel_path"])} for r in kept]
        inspected["registered"] = len(kept)

    known_zero = bool(records) and not blocking
    registered = inspected["registered"] if (records or unknown) else 0
    if blocking and not records:
        registered = None
    if not records and not blocking:
        # The record was reachable and genuinely declares no artifact.
        for key in ("present", "verified", "missing", "mismatch", "unverified"):
            inspected[key] = 0

    out = {
        "ok": True,
        "schema": SCHEMA,
        "task": {"task_uid": uid, "project_id": project_id, "entry": entry,
                 "source_task_id": source_task_id, "scope": scope,
                 "identity_basis": identity_basis, "linked_task_id": linked_task_id,
                 "state": task_state,
                 "attempts": sorted({int(i.get("attempt") or 1) for i in inspected["items"]})},
        "artifacts": {
            "registered": registered,
            "present": inspected["present"],
            "verified": inspected["verified"],
            "missing": inspected["missing"],
            "mismatch": inspected["mismatch"],
            "unverified": inspected["unverified"],
            "verified_computed": inspected["verified_computed"],
            "counts": inspected["counts"],
            "duplicates": duplicates,
            "duplicate_records": len(duplicates),
            "supplementary_count": len(supplementary),
            "supplementary": [{"name": r["name"], "rel_path": r["rel_path"],
                               "step_id": r["step_id"], "origin": r["origin"],
                               "reason": "NOT_IN_N02_LEDGER"} for r in supplementary],
            "items": inspected["items"],
        },
        # legacy field kept for AE04/AE05 clients: count == registered
        "count": registered,
        "artifacts_list": inspected["items"],
        "sources": sources_used,
        "unknown": unknown,
        "notes": notes,
        "known_zero": known_zero,
        "rule": ("登记数来自账本/结果文档且按 rel_path 去重；存在数来自磁盘；"
                 "校验通过只统计重新计算 SHA-256 与记录一致的产物；"
                 "账本存在时以账本为登记权威，结果文档额外声明的文件计入 supplementary 而不计入登记数；"
                 "不可访问的来源给出 unknown 并把登记数置为 null，不伪装为 0；"
                 "未记录 task_id 时按项目作用域归属并显式声明 identity_basis"),
    }
    return out


# ---------------------------------------------------------------- tools
def get_status(ref: dict, *, verify_hashes: bool = False) -> dict:
    """Same projection as get_artifacts; hashes are not computed by default."""
    return _project(_root(ref.get("data_root")), ref, verify_hashes=verify_hashes)


def get_artifacts(ref: dict, *, verify_hashes: bool = True) -> dict:
    return _project(_root(ref.get("data_root")), ref, verify_hashes=verify_hashes)


def summarize(ref: dict) -> dict:
    doc = _project(_root(ref.get("data_root")), ref, verify_hashes=True)
    doc["summary"] = {
        "schema": "agenthub.unified-query.summary/1",
        "state": doc["task"]["state"],
        "registered": doc["artifacts"]["registered"],
        "present": doc["artifacts"]["present"],
        "verified": doc["artifacts"]["verified"],
        "missing": doc["artifacts"]["missing"],
        "mismatch": doc["artifacts"]["mismatch"],
        "duplicate_records": doc["artifacts"]["duplicate_records"],
        "attempts": doc["task"]["attempts"],
        "scope": doc["task"]["scope"],
        "identity_basis": doc["task"]["identity_basis"],
        "unknown": [item["code"] for item in doc["unknown"]],
    }
    doc["consistency"] = consistency(doc)
    return doc


# ------------------------------------------------- controller adapter
def data_root_for_project(project_dir) -> Path:
    """<root>/projects/<project_id> -> <root>; otherwise AGENTHUB_DATA_DIR."""
    project = Path(project_dir).resolve()
    if project.parent.name == "projects":
        return project.parent.parent
    env = str(os.environ.get("AGENTHUB_DATA_DIR") or "").strip()
    if env:
        return Path(env)
    return project.parent


def project_ref(project_dir, *, entry: str = "", data_root=None) -> dict:
    project = Path(project_dir).resolve()
    state_file = project / ".agenthub_personal" / "state.json"
    doc = {}
    if state_file.is_file():
        loaded, _error = _load_document(state_file)
        doc = loaded if isinstance(loaded, dict) else {}
    task_id = str(doc.get("task_id") or doc.get("source_task_id") or "")
    return {"data_root": str(Path(data_root).resolve() if data_root else data_root_for_project(project)),
            "project_id": project.name, "source_task_id": task_id, "entry": entry,
            "project_dir": str(project)}


def legacy_artifacts(project_dir, step_id: str = "", *, include_content: bool = False,
                     max_chars: int = 60000, entry: str = "", data_root=None) -> dict:
    """Drop-in replacement for ``controller.artifacts()``.

    Returns the v0.4.1 keys (``count`` + ``artifacts[]`` with step_id / path /
    bytes / sha256 / exists / verified) so an existing client keeps working,
    and adds the registered / present / verified split underneath.

    A project whose ``state.json`` never recorded a task id is **not** an error:
    the record is attributed to the project (``scope="project"``), the answer
    says ``TASK_ID_UNRECORDED`` in ``unknown[]``, and the artifacts v0.4.1
    reported are still counted.  Only a missing record answers ``count=null``.
    """
    project = Path(project_dir).resolve()
    ref = project_ref(project, entry=entry or "controller", data_root=data_root)
    root = _root(ref["data_root"])
    doc = _project(root, ref, verify_hashes=True)
    arts = []
    for item in doc["artifacts"]["items"]:
        if step_id and item.get("step_id") != step_id:
            continue
        arts.append({"step_id": item.get("step_id"), "path": item.get("rel_path"),
                     "bytes": item.get("bytes"), "sha256": item.get("sha256"),
                     "exists": item.get("exists"),
                     "verified": item.get("status") == "verified",
                     "status": item.get("status"),
                     "artifact_uid": item.get("artifact_uid"),
                     "attempt": item.get("attempt")})
        if include_content and item.get("exists"):
            path = Path(item.get("path") or "")
            if path.is_file() and path.suffix.lower() in {
                    ".py", ".md", ".txt", ".json", ".log", ".yml", ".toml"}:
                arts[-1]["content"] = path.read_text(encoding="utf-8",
                                                     errors="replace")[:max_chars]
    registered = doc["artifacts"]["registered"]
    count = len(arts) if registered is not None else None
    return {"ok": doc["ok"], "count": count, "artifacts": arts,
            "registered": registered,
            "present": doc["artifacts"]["present"],
            "verified": doc["artifacts"]["verified"],
            "missing": doc["artifacts"]["missing"],
            "mismatch": doc["artifacts"]["mismatch"],
            "duplicate_records": doc["artifacts"]["duplicate_records"],
            "task_uid": doc["task"]["task_uid"], "entry": doc["task"]["entry"],
            "scope": doc["task"]["scope"], "identity_basis": doc["task"]["identity_basis"],
            "linked_task_id": doc["task"]["linked_task_id"],
            "unknown": doc["unknown"], "notes": doc["notes"],
            "known_zero": doc["known_zero"], "schema": SCHEMA}


def consistency(doc: dict) -> dict:
    """Guard used by tests: the three surfaces must not disagree."""
    a = doc["artifacts"]
    s = doc.get("summary") or {}
    same = (s.get("registered") == a.get("registered")
            and s.get("present") == a.get("present")
            and s.get("verified") == a.get("verified")
            and doc.get("count") == a.get("registered"))
    return {"satisfied": bool(same),
            "registered": a.get("registered"), "count": doc.get("count"),
            "present": a.get("present"), "verified": a.get("verified")}


__all__ = ["SCHEMA", "ENTRIES", "QueryError", "task_uid", "run_uid", "attempt_uid",
           "artifact_uid", "project_scope", "discover_tasks", "check_conflicts",
           "collapse", "get_status", "get_artifacts", "summarize", "consistency",
           "data_root_for_project", "project_ref", "legacy_artifacts"]
