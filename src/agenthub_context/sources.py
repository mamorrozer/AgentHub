# -*- coding: utf-8 -*-
"""Bounded ingestion of structured engineering evidence.

What is read (and what is not):

* RESULT*.json, MANIFEST.json, SHA256SUMS, VERSION.json, PROJECT_REPORT.json,
  `.agenthub_personal/state.json`, `client_sessions.json`;
* an explicitly supplied memory store (`memory.json` + `tasks/tasks.jsonl`);
* large logs under `logs/` or `evidence/` **only as retrieval sources**, never
  as claim text.

Never read: credential-looking files (recorded as path+size+hash only), files
outside the project root or the explicitly supplied store, a home directory
walk, another client's chat history, or `fixtures/` (test data doubles as
history but must be ingested explicitly by path).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable

from . import claims as cl
from . import config as C
from . import versions
from .util import (file_ref, is_within, iso_from_ns, locate_key_span, norm_rel, now_iso,
                   read_json, read_jsonl, read_text, rel_to, sha256_bytes,
                   sha256_file, slug, truncate)


def _kind_of(name: str) -> str:
    low = name.lower()
    if low.endswith(".json") and "result" in low:
        return "result"
    if low == "manifest.json":
        return "manifest"
    if low == "sha256sums":
        return "checksums"
    if low == "version.json":
        return "version"
    if low == "changelog.md":
        return "changelog"
    if low == "project_report.json":
        return "project_report"
    if low == "state.json":
        return "state"
    if low == "client_sessions.json":
        return "session_index"
    if low == "memory.json":
        return "memory"
    if low == "tasks.jsonl":
        return "task_log"
    if low == "project.json":
        return "project_meta"
    if low in ("readme.md", "readme.txt", "pyproject.toml", "package.json",
               "goal.md", "contract.md", "requirement.md", "notes.md") or low.endswith(".md"):
        return "doc"
    if low.endswith(".log"):
        return "log"
    return "other"


def _is_secret(path: Path) -> bool:
    name = path.name.lower()
    return (name in C.SECRET_NAME_PATTERNS
            or name.startswith(".env")
            or path.suffix.lower() in C.SECRET_SUFFIXES
            or "credential" in name or "secret" in name)


class Scanner:
    """Discover, fingerprint and parse one project's structured evidence."""

    def __init__(self, root: str | Path, *, memory_store: str | Path | None = None,
                 session_index: str | Path | None = None, max_depth: int = 3,
                 extra_paths: Iterable[str | Path] | None = None,
                 fingerprint_cache: dict | None = None,
                 parse_cache: dict | None = None):
        self.root = Path(root).resolve()
        self.memory_store = Path(memory_store).resolve() if memory_store else None
        self.session_index = Path(session_index).resolve() if session_index else None
        self.max_depth = max_depth
        self.extra_paths = [Path(p).resolve() for p in (extra_paths or [])]
        self.fingerprint_cache = fingerprint_cache or {}
        self.parse_cache = parse_cache or {}
        self.reused = 0
        self.parsed = 0
        self.sources: list[dict] = []
        self.claims: list[dict] = []
        self.notes: list[str] = []
        self.secret_paths: list[str] = []
        self.declared_version: dict = {"label": "", "seq": 0, "digest": ""}

    # ------------------------------------------------------------------ discovery
    def _candidates(self) -> list[Path]:
        found: list[Path] = []
        seen: set[str] = set()

        def add(path: Path) -> None:
            key = os.path.normcase(str(path.resolve()))
            if key in seen or not path.is_file():
                return
            seen.add(key)
            found.append(path)

        for name in C.SOURCE_FILE_NAMES + ("project.json", "README.md", "README.txt",
                                           "pyproject.toml", "package.json"):
            add(self.root / name)
        for sub_rel in ("inputs/goal.md", "inputs/contract.md",
                        "files/requirement.md", "files/notes.md"):
            add(self.root / sub_rel)
        docs_dir = self.root / "docs"
        if docs_dir.is_dir():
            for path in sorted(docs_dir.glob("*.md"))[:10]:
                add(path)
        for pattern in ("RESULT*.json", "REPORT*.json", "VERSION*.json"):
            for path in sorted(self.root.glob(pattern)):
                add(path)
        # Credential-looking files are recorded as path + size + hash only.  They
        # are never opened for content.
        for name in C.SECRET_NAME_PATTERNS:
            add(self.root / name)
        for path in sorted(self.root.glob(".env*")):
            add(path)

        personal = self.root / ".agenthub_personal"
        add(personal / "state.json")
        add(personal / "sessions" / "client_sessions.json")

        for dirname in C.SOURCE_DIR_NAMES + ("logs",):
            base = self.root / dirname
            if not base.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(base):
                rel_depth = len(Path(dirpath).relative_to(base).parts)
                if rel_depth >= self.max_depth:
                    dirnames[:] = []
                dirnames[:] = [d for d in sorted(dirnames) if d not in C.EXCLUDED_DIRS]
                for name in sorted(filenames):
                    low = name.lower()
                    if low in C.SOURCE_FILE_NAMES or low.endswith(".log") \
                            or (low.endswith(".json") and "result" in low):
                        add(Path(dirpath) / name)

        if self.memory_store:
            add(self.memory_store / "memory.json")
            add(self.memory_store / "tasks" / "tasks.jsonl")
        if self.session_index:
            add(self.session_index)

        for extra in self.extra_paths:
            if extra.is_dir():
                for path in sorted(extra.rglob("*")):
                    if path.is_file() and path.suffix.lower() in (".json", ".jsonl", ".log", ".md"):
                        add(path)
            else:
                add(extra)
        return found

    # ------------------------------------------------------------------ fingerprint
    def _fingerprint(self, path: Path) -> dict | None:
        allowed_root = is_within(self.root, path)
        allowed_extra = any(is_within(p if p.is_dir() else p.parent, path) for p in self.extra_paths)
        allowed_store = (self.memory_store is not None and is_within(self.memory_store, path)) \
            or (self.session_index is not None and is_within(self.session_index.parent, path))
        if not (allowed_root or allowed_extra or allowed_store):
            self.notes.append("skipped outside-root: %s" % path)
            return None
        if any(part in C.EXCLUDED_DIRS for part in path.parts):
            return None
        stat = path.stat()
        secret = _is_secret(path)
        size = int(stat.st_size)
        mtime = int(stat.st_mtime_ns)
        rel = norm_rel(rel_to(self.root, path)) if is_within(self.root, path) else str(path)

        cached = self.fingerprint_cache.get(rel)
        if (not secret and cached and int(cached.get("bytes", -1)) == size
                and int(cached.get("mtime_ns", -1)) == mtime and cached.get("sha256")):
            digest = str(cached["sha256"])
        else:
            digest = sha256_file(path, limit=C.MAX_SOURCE_BYTES if secret or size > C.MAX_LOG_PARSE_BYTES else 0)

        source = {
            "id": "SRC-" + digest[:10],
            "kind": _kind_of(path.name),
            "path": rel,
            "abs_path": str(path),
            "sha256": digest,
            "bytes": size,
            "chars": cached.get("chars") if (cached and cached.get("sha256") == digest
                                             and cached.get("chars") is not None)
            else (size if (secret or size > C.MAX_SOURCE_BYTES) else len(read_text(path, ""))),
            "mtime_ns": mtime,
            "secret": secret,
            "version": {"label": "", "seq": 0, "digest": ""},
        }
        if secret:
            self.secret_paths.append(rel)
            return source
        return source

    def _assign_version(self, source: dict, doc: Any) -> None:
        declared = versions.from_doc(doc) if isinstance(doc, dict) else {"label": "", "seq": 0, "digest": ""}
        if declared.get("seq", 0) > 0 or declared.get("label"):
            source["version"] = declared
            return
        by_name = versions.from_filename(Path(source["path"]).name)
        if by_name["seq"] > 0:
            source["version"] = by_name

    # ------------------------------------------------------------------ parse
    def scan(self) -> dict:
        for path in self._candidates():
            source = self._fingerprint(path)
            if not source:
                continue
            self.sources.append(source)
            if source["secret"] or source["kind"] == "log":
                continue
            cached = self.parse_cache.get(source["sha256"]) if not source["secret"] else None
            if cached and cached.get("kind") == source["kind"]:
                source["version"] = cached.get("version") or source["version"]
                for row in cached.get("claims") or []:
                    row["version"] = dict(source["version"])
                    self.claims.append(row)
                declared = cached.get("declared_version")
                if declared and declared.get("seq", 0) >= self.declared_version.get("seq", 0):
                    self.declared_version = declared
                self.reused += 1
                continue
            text = read_text(path, "")
            self.parsed += 1
            if source["kind"] == "checksums":
                self._parse_checksums(source, text)
                continue
            if source["kind"] == "changelog":
                self._parse_text_source(source, text)
                continue
            if source["kind"] == "doc":
                self._parse_doc_source(source, text)
                continue
            if source["kind"] == "task_log":
                self._parse_task_log(source, path)
                continue
            doc = read_json(path, None)
            if doc is None:
                self.notes.append("unreadable json: %s" % source["path"])
                continue
            self._assign_version(source, doc)
            if source["kind"] == "result":
                self._parse_result(source, doc, text)
            elif source["kind"] == "manifest":
                self._parse_manifest(source, doc, text)
            elif source["kind"] == "state":
                self._parse_state(source, doc, text)
            elif source["kind"] == "session_index":
                self._parse_sessions(source, doc, text)
            elif source["kind"] == "memory":
                self._parse_memory(source, doc, text)
            elif source["kind"] == "project_report":
                self._parse_project_report(source, doc, text)
            elif source["kind"] == "project_meta":
                self._parse_project_meta(source, doc, text)
            elif source["kind"] == "version":
                self.declared_version = self._parse_version_source(source, doc, text)
            elif source["kind"] == "checksums":
                self._parse_checksums(source, text)
            elif source["kind"] == "task_log":
                self._parse_task_log(source, path)

        self.declared_version = self.declared_version or versions.from_doc({})
        return {
            "sources": self.sources,
            "claims": cl.dedupe(self.claims),
            "notes": self.notes,
            "secret_paths": self.secret_paths,
            "declared_version": self.declared_version,
            "reused_sources": self.reused,
            "parsed_sources": self.parsed,
        }

    # ------------------------------------------------------------------ helpers
    def _span(self, text: str, needle: str) -> tuple[int | None, int | None]:
        if not needle:
            return None, None
        idx = text.find(needle)
        if idx < 0:
            return None, None
        start = text.count("\n", 0, idx) + 1
        end = start + needle.count("\n")
        return start, end

    def _add(self, source: dict, **kwargs) -> None:
        row = cl.make_claim(path=source["path"], sha256=source["sha256"],
                            version=dict(source["version"]), **kwargs)
        row["created_at"] = iso_from_ns(source.get("mtime_ns"))
        self.claims.append(row)

    def _scalar_claims(self, source: dict, doc: dict, text: str, prefix: str,
                        keys: Iterable[str], klass: str = C.EXECUTOR_REPORT) -> None:
        for key in keys:
            if key not in doc:
                continue
            value = doc[key]
            if isinstance(value, (str, int, float, bool)):
                start, end = self._span(text, '"%s"' % key)
                self._add(source, subject=f"{prefix}.{key}", predicate="value",
                          value=value, text=f"{key}={value}", klass=klass,
                          line_start=start, line_end=end,
                          task_id=str(doc.get("task_id") or ""))

    # ------------------------------------------------------------------ results
    METRICS = ("ran", "passed", "failed", "errors", "failures", "skipped")

    def _parse_result(self, source: dict, doc: dict, text: str) -> None:
        task_id = str(doc.get("task_id") or doc.get("task") or Path(source["path"]).stem)
        self._add(source, subject=f"task.{task_id}.status", predicate="status",
                  value=str(doc.get("status") or "UNKNOWN"),
                  text="task %s status=%s" % (task_id, doc.get("status")),
                  klass=C.EXECUTOR_REPORT, task_id=task_id,
                  line_start=self._span(text, '"status"')[0])
        self._scalar_claims(source, doc, text, f"task.{task_id}", ("title", "verification_level"))
        if "completed_at" in doc:
            self._add(source, subject=f"task.{task_id}.completed_at", predicate="at",
                      value=str(doc["completed_at"]), text="completed_at",
                      klass=C.EXECUTOR_REPORT, task_id=task_id)
        baseline = doc.get("baseline")
        if isinstance(baseline, dict):
            for key in ("label", "tree_sha256", "file_count", "source"):
                if str(key) in baseline and isinstance(baseline[key], (str, int)):
                    self._add(source, subject=f"baseline.{task_id}.{key}", predicate="value",
                              value=baseline[key], text=f"baseline {key}",
                              klass=C.EXECUTOR_REPORT, task_id=task_id,
                              line_start=self._span(text, '"baseline"')[0])

        for group in ("tests", "acceptance", "benchmark"):
            block = doc.get(group)
            if not isinstance(block, dict):
                continue
            for suite, row in block.items():
                if isinstance(row, dict):
                    for metric in self.METRICS:
                        if metric in row and isinstance(row[metric], (int, float)):
                            self._add(source, subject=f"{group}.{task_id}.{suite}.{metric}",
                                      predicate="count", value=int(row[metric]),
                                      text=f"{suite} {metric}={row[metric]}",
                                      klass=C.EXECUTOR_REPORT, task_id=task_id,
                                      line_start=self._span(text, '"%s"' % suite)[0])
                    if row.get("log"):
                        self._path_claim(source, str(row["log"]), task_id, "test log")
                elif isinstance(row, (str, int, float, bool)) and group == "tests":
                    self._add(source, subject=f"{group}.{task_id}.{suite}", predicate="value",
                              value=row, text=f"{suite}={row}", klass=C.EXECUTOR_REPORT,
                              task_id=task_id)

        for entry in doc.get("artifacts") or []:
            if isinstance(entry, dict) and entry.get("path"):
                self._artifact_claim(source, str(entry["path"]), str(entry.get("sha256") or ""), task_id)
            elif isinstance(entry, str):
                self._path_claim(source, entry, task_id, "artifact")
        for name, entry in (doc.get("deliverables") or {}).items():
            if isinstance(entry, str):
                self._path_claim(source, entry, task_id, "deliverable %s" % name)
            elif isinstance(entry, list):
                for item in entry:
                    if isinstance(item, str):
                        self._path_claim(source, item, task_id, "deliverable %s" % name)
        for path_entry in (doc.get("delivery_paths") or {}).values():
            if isinstance(path_entry, str) and (self.root.as_posix() not in path_entry):
                self._path_claim(source, path_entry, task_id, "delivery path")

        for item in (doc.get("known_limits") or doc.get("known_limitations") or []):
            self._issue_claim(source, str(item), task_id, severity="medium")
        for item in doc.get("constraints_honored") or []:
            self._add(source, subject="constraint.%s" % slug(item, 48), predicate="claimed",
                      value=True, text=truncate(str(item), 240), klass=C.EXECUTOR_REPORT,
                      task_id=task_id, detail=str(item))
        for item in doc.get("decisions") or []:
            if isinstance(item, dict) and item.get("title"):
                self._add(source, subject="decision.%s" % slug(item["title"], 48),
                          predicate="status", value=str(item.get("status") or "ACTIVE"),
                          text=str(item["title"]), klass=C.EXECUTOR_REPORT, task_id=task_id,
                          detail=str(item.get("rationale") or ""))

    def _artifact_claim(self, source: dict, rel: str, declared: str, task_id: str) -> None:
        path = (self.root / rel).resolve()
        exists = path.is_file() and is_within(self.root, path)
        actual = sha256_file(path) if exists else ""
        start, _ = self._span(read_text(Path(source["abs_path"]), ""), rel)
        klass = C.VERIFIED if exists else C.PENDING
        self._add(source, subject="artifact.%s" % slug(rel.replace("/", "::"), 80),
                  predicate="sha256",
                  value={"path": rel, "declared": declared.lower(), "actual": actual, "exists": exists},
                  text="artifact %s" % rel, klass=klass, task_id=task_id,
                  line_start=start, detail="" if exists else "file not found at ingest time")

    def _path_claim(self, source: dict, rel: str, task_id: str, why: str) -> None:
        rel_norm = norm_rel(rel)
        path = (self.root / rel_norm)
        exists = path.exists() and is_within(self.root, path)
        start, _ = self._span(read_text(Path(source["abs_path"]), ""), rel)
        self._add(source, subject="path.%s" % slug(rel_norm.replace("/", "::"), 80),
                  predicate="exists", value=exists,
                  text="path %s (%s)" % (rel_norm, why),
                  klass=C.VERIFIED, task_id=task_id, line_start=start,
                  detail="%s: %s" % (why, "present" if exists else "missing"))

    def _issue_claim(self, source: dict, text: str, task_id: str, severity: str = "medium") -> None:
        self._add(source, subject="issue.%s" % slug(text, 56), predicate="open",
                  value=True, text=truncate(text, 300), klass=C.EXECUTOR_REPORT,
                  task_id=task_id, severity=severity, detail=text)

    # ------------------------------------------------------------------ manifest
    def _parse_manifest(self, source: dict, doc: Any, text: str) -> None:
        entries: list[dict] = []
        if isinstance(doc, dict):
            for key in ("files", "entries", "artifacts"):
                block = doc.get(key)
                if isinstance(block, list):
                    entries.extend([e for e in block if isinstance(e, dict)])
                elif isinstance(block, dict):
                    for name, value in block.items():
                        if isinstance(value, dict):
                            entries.append({"path": name, **value})
                        elif isinstance(value, str):
                            entries.append({"path": name, "sha256": value})
        for entry in entries[:400]:
            rel = str(entry.get("path") or entry.get("name") or "")
            if not rel:
                continue
            declared = str(entry.get("sha256") or entry.get("hash") or "")
            self._artifact_claim(source, rel, declared, str(doc.get("task_id") or "") if isinstance(doc, dict) else "")

    def _parse_checksums(self, source: dict, text: str) -> None:
        for line in text.splitlines()[:500]:
            parts = line.strip().split()
            if len(parts) < 2 or len(parts[0]) != 64:
                continue
            digest, rel = parts[0], parts[-1].lstrip("*")
            self._artifact_claim(source, rel, digest, "")

    # ------------------------------------------------------------------ task events
    def _parse_state(self, source: dict, doc: dict, text: str) -> None:
        for step in doc.get("steps") or []:
            if not isinstance(step, dict):
                continue
            step_id = str(step.get("step_id") or "")
            if not step_id:
                continue
            attempt = int(step.get("attempt", 1) or 1)
            self._add(source, subject=f"step.{step_id}.status",
                      predicate="status@attempt%d" % attempt,
                      value=str(step.get("status") or "UNKNOWN"),
                      text="step %s attempt %d status=%s" % (step_id, attempt, step.get("status")),
                      klass=C.EXECUTOR_REPORT, task_id=str(step.get("task_id") or ""),
                      producer=str(step.get("agent") or ""),
                      line_start=self._span(text, '"%s"' % step_id)[0])
            for artifact in step.get("artifacts") or []:
                if isinstance(artifact, dict) and artifact.get("path"):
                    self._artifact_claim(source, str(artifact["path"]),
                                         str(artifact.get("sha256") or ""),
                                         str(step.get("task_id") or step_id))
            if step.get("reason_code"):
                self._issue_claim(source, "step %s: %s" % (step_id, step["reason_code"]),
                                  str(step.get("task_id") or step_id), severity="medium")
        for task in doc.get("tasks") or []:
            if isinstance(task, dict) and task.get("task_id"):
                self._add(source, subject=f"task.{task['task_id']}.status", predicate="status",
                          value=str(task.get("status") or "UNKNOWN"),
                          text="task %s %s" % (task["task_id"], task.get("status")),
                          klass=C.EXECUTOR_REPORT, task_id=str(task["task_id"]))

    def _parse_task_log(self, source: dict, path: Path) -> None:
        rows = read_jsonl(path)
        for row in rows[:200]:
            task_id = str(row.get("task_id") or row.get("id") or "")
            if not task_id:
                continue
            self._add(source, subject=f"task.{task_id}.status", predicate="status",
                      value=str(row.get("status") or "UNKNOWN"),
                      text="task %s %s" % (task_id, row.get("status")),
                      klass=C.EXECUTOR_REPORT, task_id=task_id,
                      producer=str(row.get("model") or ""))
            for item in row.get("decisions") or []:
                title = item.get("title") if isinstance(item, dict) else str(item)
                if title:
                    self._add(source, subject="decision.%s" % slug(title, 48),
                              predicate="status", value="ACTIVE", text=str(title),
                              klass=C.EXECUTOR_REPORT, task_id=task_id,
                              detail=str(item.get("rationale", "") if isinstance(item, dict) else ""))
            for item in row.get("issues_opened") or []:
                if isinstance(item, dict) and item.get("title"):
                    self._issue_claim(source, str(item["title"]), task_id,
                                      severity=str(item.get("severity") or "medium"))
            for item in row.get("next_steps") or []:
                if isinstance(item, dict) and item.get("text"):
                    self._add(source, subject="next.%s" % slug(item["text"], 56),
                              predicate="priority", value=str(item.get("priority") or "P1"),
                              text=str(item["text"]), klass=C.INFERRED, task_id=task_id,
                              detail=str(item.get("done_when") or ""))

    # ------------------------------------------------------------------ memory
    def _parse_memory(self, source: dict, doc: dict, text: str) -> None:
        goal = doc.get("goal") or {}
        if goal.get("text"):
            self._add(source, subject="goal.current", predicate="text",
                      value=str(goal["text"]), text="goal v%s" % goal.get("version", 1),
                      klass=C.EXECUTOR_REPORT, detail=str(goal["text"]))
        for decision in doc.get("decisions") or []:
            if decision.get("title"):
                self._add(source, subject="decision.%s" % slug(decision["title"], 48),
                          predicate="status", value=str(decision.get("status") or "ACTIVE"),
                          text=str(decision["title"]), klass=C.EXECUTOR_REPORT,
                          detail=str(decision.get("rationale") or ""))
        for issue in doc.get("issues_open") or []:
            if issue.get("title"):
                self._issue_claim(source, str(issue["title"]), str(issue.get("task_id") or ""),
                                  severity=str(issue.get("severity") or "medium"))
        for step in doc.get("next_steps") or []:
            if step.get("text"):
                self._add(source, subject="next.%s" % slug(step["text"], 56),
                          predicate="priority", value=str(step.get("priority") or "P1"),
                          text=str(step["text"]), klass=C.INFERRED,
                          detail=str(step.get("done_when") or ""))
        for task in doc.get("tasks_recent") or []:
            if task.get("task_id"):
                self._add(source, subject=f"task.{task['task_id']}.status", predicate="status",
                          value=str(task.get("status") or "UNKNOWN"),
                          text="task %s (memory)" % task["task_id"],
                          klass=C.EXECUTOR_REPORT, task_id=str(task["task_id"]),
                          producer=str(task.get("model") or ""))

    # ------------------------------------------------------------------ sessions
    def _parse_sessions(self, source: dict, doc: dict, text: str) -> None:
        for entry in doc.get("entries") or []:
            client = str(entry.get("client_id") or "")
            sid = str(entry.get("session_id") or "")
            if not client or not sid:
                continue
            self._add(source, subject=f"session.{client}.{sid}.resumable",
                      predicate="resumable", value=bool(entry.get("resumable")),
                      text="session %s/%s status=%s" % (client, sid, entry.get("status")),
                      klass=C.EXECUTOR_REPORT, task_id=str(entry.get("task_id") or ""),
                      producer=client,
                      detail=str(entry.get("resume_hint") or ""),
                      line_start=self._span(text, sid)[0])

    def _parse_project_report(self, source: dict, doc: Any, text: str) -> None:
        if not isinstance(doc, dict):
            return
        task_id = str(doc.get("task_id") or doc.get("project") or "project")
        for key in ("status", "verification_level"):
            if key in doc:
                self._add(source, subject=f"project.{task_id}.{key}", predicate="value",
                          value=doc[key], text=f"{key}={doc[key]}",
                          klass=C.EXECUTOR_REPORT, task_id=task_id,
                          line_start=self._span(text, '"%s"' % key)[0])

    def _parse_version_source(self, source: dict, doc: dict, text: str) -> dict:
        declared = versions.from_doc(doc)
        if not declared.get("label"):
            for key in ("version", "release", "label"):
                if isinstance(doc.get(key), str):
                    declared = versions.make(doc[key], versions.seq_from_label(doc[key]))
                    break
        source["version"] = dict(declared)
        return declared

    def _parse_text_source(self, source: dict, text: str) -> None:
        # Changelogs and checksum listings carry no claims of their own beyond
        # the checksum parser; they stay available for retrieval.
        return

    def _parse_project_meta(self, source: dict, doc: Any, text: str) -> None:
        if not isinstance(doc, dict):
            return
        for key in ("project_id", "name", "goal"):
            if doc.get(key):
                self._add(source, subject=f"project.{key}", predicate="value",
                          value=str(doc[key]), text=f"{key}={doc[key]}",
                          klass=C.VERIFIED,
                          line_start=self._span(text, '"%s"' % key)[0])

    def _parse_doc_source(self, source: dict, text: str) -> None:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines:
            return
        summary = lines[0].lstrip("# ").strip()[:200]
        if summary:
            self._add(source, subject="doc.%s" % slug(source["path"], 48),
                      predicate="summary", value=summary, text=summary,
                      klass=C.INFERRED, line_start=1, line_end=1)


def scan(root: str | Path, *, memory_store: str | Path | None = None,
         session_index: str | Path | None = None,
         extra_paths: Iterable[str | Path] | None = None) -> dict:
    return Scanner(root, memory_store=memory_store, session_index=session_index,
                   extra_paths=extra_paths).scan()
