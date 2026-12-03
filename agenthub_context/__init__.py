# -*- coding: utf-8 -*-
"""AgentHub engineering context service (S06).

Public surface:

    from agenthub_context import ContextService

    svc = ContextService.open(r"D:\\proj", name="proj",
                              memory_store=r"...\\.memory_store\\projects\\proj-xxxx")
    snapshot = svc.refresh()                  # deterministic, incremental
    pack = svc.pack(kind="fix", mode="compact", task_text="修复导出崩溃")
    book = svc.taskbook()
    panel = svc.panel()

Reuse, not duplication:

* structured RESULT.json / task events / artifact manifests are the fact source;
* the existing memory store and Session Index are read as inputs, never
  re-implemented or overwritten;
* this service only writes its own derived store (summaries, packs, history).
"""
from __future__ import annotations

from pathlib import Path

from . import (ai_summary, claims, config, conflicts, packer, panel,
               retrieval, summarizer, taskbook, versions)
from .store import ContextStore


class ContextService:
    def __init__(self, store: ContextStore):
        self.store = store

    # ------------------------------------------------------------------ open
    @classmethod
    def open(cls, root: str | Path, *, name: str = "", store_root: str | Path | None = None,
             memory_store: str | Path | None = None,
             session_index: str | Path | None = None,
             extra_paths: list[str] | None = None) -> "ContextService":
        store = ContextStore(root, store_root=store_root, name=name,
                             memory_store=memory_store, session_index=session_index,
                             extra_paths=extra_paths).ensure()
        return cls(store)

    # ------------------------------------------------------------------ state
    @property
    def root(self) -> Path:
        return self.store.root

    def refresh(self, *, force: bool = False) -> dict:
        return self.store.ingest(force=force)

    def snapshot(self) -> dict:
        return self.store.load_snapshot()

    def summary(self) -> dict:
        return self.snapshot().get("summary") or {}

    def claims(self) -> list[dict]:
        return self.store.load_claims()

    def conflicts(self) -> dict:
        return self.snapshot().get("conflicts") or {}

    def history(self) -> list[dict]:
        return self.store.history()

    # ------------------------------------------------------------------ deliverables
    def pack(self, *, kind: str = "plan", mode: str = "compact", task_text: str = "",
             question: str = "", budget_chars: int | None = None,
             focus_paths: list[str] | None = None,
             measured_tokens: dict | None = None, save: bool = True) -> dict:
        snapshot = self.snapshot()
        summary = snapshot.get("summary") or {}
        document = packer.build(
            project=summary.get("project") or {"key": self.store.key, "name": self.store.name,
                                               "root": str(self.store.root)},
            summary=summary, claims=self.store.load_claims(),
            conflicts=snapshot.get("conflicts") or {}, kind=kind, mode=mode,
            task_text=task_text, question=question, budget_chars=budget_chars,
            focus_paths=focus_paths, measured_tokens=measured_tokens,
            sources=summary.get("sources") or [],
        )
        if save:
            document["saved"] = self.store.save_pack(document)
        return document

    def taskbook(self, *, mode: str = "full") -> dict:
        snapshot = self.snapshot()
        summary = snapshot.get("summary") or {}
        book = taskbook.build(
            project=summary.get("project") or {"key": self.store.key, "name": self.store.name,
                                               "root": str(self.store.root)},
            summary=summary, claims=self.store.load_claims(),
            conflicts=snapshot.get("conflicts") or {}, mode=mode,
        )
        book["verification"] = taskbook.verify(book, self.store.root)
        return book

    def handoff(self, *, mode: str = "full") -> dict:
        book = self.taskbook(mode=mode)
        return {
            "schema": config.SCHEMA_HANDOFF,
            "mode": mode,
            "project": book["project"],
            "version": book["version"],
            "input_digest": book["input_digest"],
            "text": book["text"],
            "chars": book["chars"],
            "tokens": config.TOKEN_UNKNOWN,
            "token_note": config.TOKEN_NOTE,
            "verification": book["verification"],
            "generated_at": book["generated_at"],
        }

    def panel(self, *, write: bool = False, out_dir: str | Path | None = None) -> dict:
        if write:
            return panel.write(self.store, out_dir)
        return panel.build(self.store)

    def retrieve(self, query: str, paths: list[str] | None = None,
                 max_hits: int = 12) -> dict:
        return retrieval.search(self.store.root, query, paths=paths, max_hits=max_hits)

    def read_lines(self, path: str, start: int, end: int | None = None) -> dict:
        return retrieval.read_lines(self.store.root, path, start, end)

    # ------------------------------------------------------------------ metadata
    def stats(self) -> dict:
        snapshot = self.snapshot()
        return {
            "schema": config.SCHEMA_SUMMARY + ".stats",
            "project": snapshot.get("project"),
            "current_version": snapshot.get("current_version"),
            "counts": snapshot.get("counts"),
            "conflicts": (snapshot.get("conflicts") or {}).get("counts"),
            "revisions": len(self.history()),
            "store": str(self.store.dir),
        }

    def ai_summary_status(self) -> dict:
        return ai_summary.status()


def open_service(root: str | Path, **kwargs) -> ContextService:
    return ContextService.open(root, **kwargs)
