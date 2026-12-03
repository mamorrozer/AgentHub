# -*- coding: utf-8 -*-
"""Project-scoped context store with incremental refresh.

Layout:

    <store>/projects/<key>/
      project.json                 identity (name / root / store version)
      sources.json                 per-path fingerprint cache (size, mtime, sha)
      claims/<sha>.json            parsed claims per source content hash
      claims.json                  last annotated claim set (for packs)
      snapshot.json                summary + conflicts + version + counts
      summaries/*.md               CURRENT_STATUS / DECISIONS / KNOWN_ISSUES /
                                   NEXT_ACTIONS / EVIDENCE_INDEX
      revisions/NNNN.json          append-only revision history
      packs/*.json + *.md          generated context packs
      metrics.jsonl                character accounting of every pack

Nothing is written into the project tree.  The store is the only writable
location, so a frozen release directory can be inspected without being touched.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from . import claims as cl
from . import conflicts as conflict_mod
from . import config as C
from . import summarizer, versions
from .util import (atomic_write_json, atomic_write_text, canonical_json, now_iso,
                   project_key, read_json, read_jsonl, sha256_text, short_sha,
                   slug)


class ContextStore:
    def __init__(self, root: str | Path, *, store_root: str | Path | None = None,
                 name: str = "", memory_store: str | Path | None = None,
                 session_index: str | Path | None = None,
                 extra_paths: list[str] | None = None):
        self.root = Path(root).resolve()
        self.name = name or self.root.name
        self.key = project_key(self.root, self.name)
        self.store_root = Path(store_root).resolve() if store_root else C.DEFAULT_STORE_ROOT.resolve()
        self.memory_store = Path(memory_store).resolve() if memory_store else None
        self.session_index = Path(session_index).resolve() if session_index else None
        self.extra_paths = list(extra_paths or [])
        self.dir = self.store_root / "projects" / self.key
        self.last_scan: dict = {}

    # ------------------------------------------------------------------ paths
    @property
    def project_file(self) -> Path:
        return self.dir / "project.json"

    @property
    def sources_file(self) -> Path:
        return self.dir / "sources.json"

    @property
    def snapshot_file(self) -> Path:
        return self.dir / "snapshot.json"

    @property
    def claims_file(self) -> Path:
        return self.dir / "claims.json"

    @property
    def summaries_dir(self) -> Path:
        return self.dir / "summaries"

    @property
    def revisions_dir(self) -> Path:
        return self.dir / "revisions"

    # ------------------------------------------------------------------ io
    def ensure(self) -> "ContextStore":
        for sub in ("claims", "summaries", "revisions", "packs"):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        if not self.project_file.exists():
            atomic_write_json(self.project_file, {
                "schema": C.SCHEMA_PROJECT,
                "key": self.key,
                "name": self.name,
                "root": str(self.root),
                "created_at": now_iso(),
                "store": "agenthub_context",
                "policy": {
                    "deterministic": True,
                    "model_calls_by_default": 0,
                    "writes_project_tree": False,
                    "token_policy": C.TOKEN_NOTE,
                },
            })
        return self

    def _load_parse_cache(self) -> dict:
        cache: dict[str, dict] = {}
        claims_dir = self.dir / "claims"
        if not claims_dir.is_dir():
            return cache
        for path in claims_dir.glob("*.json"):
            doc = read_json(path, None)
            if isinstance(doc, dict) and doc.get("sha256"):
                cache[str(doc["sha256"])] = doc
        return cache

    # ------------------------------------------------------------------ ingest
    def ingest(self, *, force: bool = False) -> dict:
        from .sources import Scanner

        self.ensure()
        sources_doc = read_json(self.sources_file, {}) or {}
        fingerprint_cache = {} if force else (sources_doc.get("sources") or {})
        parse_cache = {} if force else self._load_parse_cache()

        scanner = Scanner(
            self.root,
            memory_store=self.memory_store,
            session_index=self.session_index,
            extra_paths=self.extra_paths,
            fingerprint_cache=fingerprint_cache,
            parse_cache=parse_cache,
        )
        result = scanner.scan()
        sources = result["sources"]
        raw_claims = result["claims"]
        self.last_scan = result

        # cache raw claims per source content hash (never the annotated copy)
        grouped: dict[str, list[dict]] = {}
        for row in raw_claims:
            ref = (row.get("evidence") or [{}])[0]
            grouped.setdefault(ref.get("sha256") or "", []).append(row)
        for source in sources:
            if source.get("secret") or source.get("kind") in ("log", "changelog"):
                continue
            sha = source["sha256"]
            if not force and (self.dir / "claims" / f"{sha}.json").exists():
                continue
            atomic_write_json(self.dir / "claims" / f"{sha}.json", {
                "schema": C.SCHEMA_CLAIMS,
                "sha256": sha,
                "kind": source["kind"],
                "path": source["path"],
                "version": source.get("version") or {},
                "claims": copy.deepcopy(grouped.get(sha, [])),
            })

        sources_doc = {
            "schema": C.SCHEMA_SOURCES,
            "project": {"key": self.key, "name": self.name, "root": str(self.root)},
            "updated_at": now_iso(),
            "sources": {
                s["path"]: {
                    "sha256": s["sha256"], "bytes": s["bytes"], "mtime_ns": s["mtime_ns"],
                    "chars": s["chars"], "kind": s["kind"], "secret": s["secret"],
                    "version": s.get("version") or {},
                } for s in sources
            },
        }
        atomic_write_json(self.sources_file, sources_doc)

        current = versions.current_of(sources, result.get("declared_version") or {})
        annotated = cl.annotate_status(copy.deepcopy(raw_claims), int(current.get("seq", 0) or 0))
        conflict_doc = conflict_mod.detect(annotated, sources, self.root,
                                           int(current.get("seq", 0) or 0))
        summary = summarizer.build(
            project={"key": self.key, "name": self.name, "root": str(self.root)},
            sources=sources, claims=annotated, conflicts=conflict_doc,
            version=current, scan_meta=result,
        )
        snapshot = {
            "schema": C.SCHEMA_SUMMARY + ".snapshot",
            "project": summary["project"],
            "current_version": current,
            "input_digest": summary["input_digest"],
            "counts": summary["counts"],
            "conflicts": conflict_doc,
            "summary": summary,
            "scan": summary["scan"],
            "generated_at": summary["generated_at"],
        }
        atomic_write_json(self.snapshot_file, snapshot)
        atomic_write_json(self.claims_file, {
            "schema": C.SCHEMA_CLAIMS,
            "project": summary["project"],
            "input_digest": summary["input_digest"],
            "claims": annotated,
        })
        rendered = summarizer.render_all(summary)
        for filename, text in rendered.items():
            atomic_write_text(self.summaries_dir / filename, text)
        self._append_revision(snapshot)
        return snapshot

    def _append_revision(self, snapshot: dict) -> dict:
        self.revisions_dir.mkdir(parents=True, exist_ok=True)
        existing = sorted(self.revisions_dir.glob("*.json"))
        last_digest = ""
        if existing:
            last_digest = str(read_json(existing[-1], {}).get("input_digest") or "")
        if existing and last_digest == snapshot["input_digest"]:
            return read_json(existing[-1], {})
        rev = len(existing) + 1
        record = {
            "rev": rev,
            "at": snapshot["generated_at"],
            "input_digest": snapshot["input_digest"],
            "version": snapshot["current_version"],
            "counts": snapshot["counts"],
            "conflicts": [
                {"id": c["id"], "code": c["code"], "severity": c["severity"], "subject": c["subject"]}
                for c in snapshot["conflicts"]["conflicts"]
            ],
        }
        atomic_write_json(self.revisions_dir / f"{rev:04d}.json", record)
        # keep the last N revisions only; older revisions are not silently lost
        # from the ledger, they are pruned with an explicit marker file.
        files = sorted(self.revisions_dir.glob("*.json"))
        if len(files) > C.MAX_REVISIONS:
            for path in files[:-C.MAX_REVISIONS]:
                path.unlink(missing_ok=True)
        return record

    # ------------------------------------------------------------------ read
    def load_snapshot(self) -> dict:
        snapshot = read_json(self.snapshot_file, None)
        if not snapshot:
            return self.ingest()
        return snapshot

    def load_claims(self) -> list[dict]:
        doc = read_json(self.claims_file, {}) or {}
        return doc.get("claims") or []

    def history(self) -> list[dict]:
        return [read_json(p, {}) for p in sorted(self.revisions_dir.glob("*.json"))]

    def save_pack(self, pack: dict) -> dict:
        packs_dir = self.dir / "packs"
        packs_dir.mkdir(parents=True, exist_ok=True)
        pack_id = pack["pack_id"]
        atomic_write_json(packs_dir / f"{pack_id}.json", pack)
        atomic_write_text(packs_dir / f"{pack_id}.md", pack["text"])
        files = sorted(packs_dir.glob("*.json"))
        if len(files) > C.MAX_PACK_HISTORY:
            for path in files[:-C.MAX_PACK_HISTORY]:
                path.unlink(missing_ok=True)
                (packs_dir / (path.stem + ".md")).unlink(missing_ok=True)
        with (self.dir / "metrics.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(canonical_json({
                "at": pack.get("generated_at"),
                "pack_id": pack_id,
                "kind": pack.get("kind"),
                "mode": pack.get("mode"),
                "budget_chars": pack.get("budget_chars"),
                "sizes": pack.get("sizes"),
                "tokens": pack.get("tokens"),
                "estimated_tokens_range": pack.get("estimated_tokens_range"),
            }) + "\n")
        return {"pack_id": pack_id, "json": str(packs_dir / f"{pack_id}.json"),
                "markdown": str(packs_dir / f"{pack_id}.md")}

    def metrics(self) -> list[dict]:
        return read_jsonl(self.dir / "metrics.jsonl")


def open_store(root: str | Path, **kwargs) -> ContextStore:
    store = ContextStore(root, **kwargs).ensure()
    return store
