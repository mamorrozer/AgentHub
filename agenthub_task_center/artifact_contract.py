# -*- coding: utf-8 -*-
"""One artifact identity contract shared by N02 envelopes and the task report.

The envelope's ``artifact_count`` is the number of rows in the N02 ledger
``artifacts`` table for a task: the producer's registered outputs.  The report
used to merge the N04 engineering ``RESULT.json`` on top of that, so internal
step logs (``results/logs/L04-CHK.out/.err``) inflated "registered" from 11 to
13 without being delivery artifacts at all.

Contract
--------
An artifact record is identified by::

    (task_id, attempt, source, artifact_type, normalized_rel_path)

* ``attempt`` - the execution attempt the record belongs to.  N02 stores one
  row per ``(task_id, step_id, name)`` and replaces it on retry; a record that
  has no attempt field inherits the attempt of its source document.
* ``source`` - ``ledger`` (N02 artifacts table), ``outbox`` (L0 result), or
  ``n04`` (workflow engineering result).
* ``artifact_type`` - ``delivery`` / ``evidence`` / ``source`` / ``log`` /
  ``artifact``, derived from the path, never from the reporter.
* ``normalized_rel_path`` - POSIX, no leading ``./``, case-folded (Windows).

Deduplication is first-authority-wins.  The ledger is the registration of
record whenever it carries records for the task; outbox records are used only
when the ledger has none, and N04 only when both are empty.  Records from a
lower-authority source that are absent from the ledger are reported as
``supplementary`` and are not counted as registered.  In particular, step
logs (``*.out``, ``*.err``, ``*.log``) are diagnostics and never count as
registered delivery artifacts.

This makes the report number and the envelope number the same measurement;
it does not change either of them to "look equal".
"""
from __future__ import annotations

import posixpath
from typing import Iterable

SCHEMA = "agenthub.taskcenter.artifact-contract/1"
LOG_SUFFIXES = (".out", ".err", ".log")
DELIVERY_NAMES = {"result.md", "result.json", "n02_result.json",
                  "final_delivery.md", "project_report.md", "manifest.json"}


def normalize_rel(value: str) -> str:
    text = str(value or "").replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    text = posixpath.normpath(text) if text else ""
    if text in (".", "/"):
        return ""
    return text.strip("/").casefold()


def artifact_type(rel_path: str, name: str = "") -> str:
    rel = normalize_rel(rel_path)
    base = (name or posixpath.basename(rel or "")).casefold()
    if base.endswith(LOG_SUFFIXES) or "/logs/" in ("/" + rel):
        return "log"
    if rel.startswith("evidence/"):
        return "evidence"
    if rel.startswith(("files/", "src/", "tests/")):
        return "source"
    if base in DELIVERY_NAMES:
        return "delivery"
    return "artifact"


def identity(task_id: str, attempt: str, source: str, rel_path: str,
             name: str = "") -> tuple:
    rel = normalize_rel(rel_path) or (name or "").strip().casefold()
    return (str(task_id or ""), str(attempt or ""), str(source or ""),
            artifact_type(rel_path, name), rel)


def dedupe(records: Iterable[dict]) -> list[dict]:
    """First occurrence of each (task, attempt, source, type, path) wins."""
    seen = set()
    out = []
    for record in records or []:
        key = identity(record.get("task_id"), record.get("attempt"),
                       record.get("source"), record.get("rel_path") or "",
                       record.get("name") or "")
        if key in seen:
            continue
        seen.add(key)
        out.append(record)
    return out


def select(row_artifacts: list, outbox_artifacts: list, n04_artifacts: list,
           *, task_id: str, attempt: str) -> dict:
    """Return the registered set plus the supplementary records it excludes.

    ``row_artifacts`` is the ledger table; the caller passes the already-loaded
    documents for the other two sources.  No file is read here.
    """
    ledger = [dict(item, task_id=task_id, attempt=attempt, source="ledger")
              for item in (row_artifacts or [])]
    outbox = [dict(item, task_id=task_id, attempt=attempt, source="outbox")
              for item in (outbox_artifacts or [])]
    n04 = [dict(item, task_id=task_id, attempt=attempt, source="n04")
           for item in (n04_artifacts or [])]
    if ledger:
        registered, basis = ledger, "ledger"
    elif outbox:
        registered, basis = outbox, "outbox"
    elif n04:
        registered, basis = n04, "n04"
    else:
        registered, basis = [], "none"
    registered = dedupe(registered)
    keys = {identity(r.get("task_id"), r.get("attempt"), "ignored",
                     r.get("rel_path") or "", r.get("name") or "")[3:]
            for r in registered}
    # The source is deliberately not part of the *cross-source* duplicate key:
    # the same file recorded by outbox and N04 is one artifact, not two.
    supplementary = []
    for record in dedupe(outbox + n04):
        key = identity(record.get("task_id"), record.get("attempt"), "ignored",
                       record.get("rel_path") or "", record.get("name") or "")[3:]
        if key in keys:
            continue
        if basis == "ledger":
            supplementary.append({**record, "reason": "NOT_IN_N02_LEDGER"})
    return {"schema": SCHEMA, "basis": basis,
            "registered": registered, "supplementary": supplementary,
            "registered_count": len(registered),
            "supplementary_count": len(supplementary),
            "identity": "(task_id, attempt, source, artifact_type, normalized_rel_path)",
            "dedupe": "first authority wins: ledger > outbox > n04",
            "log_rule": "*.out/*.err/*.log 只作为诊断记录，不计入登记产物"}
