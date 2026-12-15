"""Stable public facade for the V1.4 memory module.

Typical use:

    from memory import ProjectMemory
    pm = ProjectMemory.open(r"D:\\work\\projA", name="projA")
    pm.refresh_index()
    ctx = pm.context(kind="develop", task_text="实现导出功能", budget_chars=4000)

    with pm.task("实现导出功能", kind="develop", model_name="claude") as t:
        ...                        # edit files
        t.changed("src/export.py")  # optional: auto-detected anyway
        t.decide("导出统一走流式写出", "避免大文件内存峰值")
        t.next_step("补导出失败用例", priority="P1")

Nothing here calls a model: indexing, summarising, packing and updating are all
deterministic local operations.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from . import config as C
from . import context as context_mod
from . import edit as edit_mod
from . import handoff as handoff_mod
from . import model, search as search_mod, tokens
from .fsindex import Indexer
from .registry import Registry
from .updater import TaskBuilder
from .util import now_iso, pretty_json, read_json


class ProjectMemory:
    def __init__(self, store: Any, *, register: bool = True):
        self.store = store
        self.root = Path(store.root)
        self.key = store.key
        self.name = store.name
        self.indexer = Indexer(self.root, store)
        meta = store.load_project() or {}
        memory = store.load_memory()
        if not memory:
            memory = model.new_memory({**meta, "key": self.key, "name": self.name, "root": str(self.root)})
            store.save_memory(memory, author="init", reason="create project memory")
        self.memory = model.ensure_memory(memory, {**meta, "key": self.key, "name": self.name, "root": str(self.root)})
        self._last_index: dict | None = None

    # ------------------------------------------------------------------ open
    @classmethod
    def open(cls, root: str | Path, name: str | None = None, store_root: str | Path | None = None,
             goal: str | None = None) -> "ProjectMemory":
        registry = Registry(store_root)
        existing = None
        try:
            existing = registry.find_by_root(root)
        except Exception:
            existing = None
        store = existing or registry.register(root, name, goal)
        if name and store.name != name:
            # keep the bound root, refresh the display name only when asked
            meta = store.load_project()
            meta["name"] = name
            store.save_project(meta)
            store.name = name
        pm = cls(store)
        if goal and not (pm.memory.get("goal") or {}).get("text"):
            pm.memory["goal"]["text"] = goal
            store.save_memory(pm.memory, author="init", reason="initial goal")
        return pm

    # ------------------------------------------------------------------ index
    @property
    def index(self) -> dict:
        if self._last_index is None:
            self._last_index = self.store.read_index() or {}
        return self._last_index

    def refresh_index(self, force: bool = False) -> dict:
        result = self.indexer.refresh(force=force)
        self._last_index = self.store.read_index() or {}
        return result

    def ensure_index(self) -> dict:
        if not (self.index.get("entries") or []):
            return self.refresh_index()
        return {"project": self.key, "revision": self.index.get("revision"), "added": [], "changed": [],
                "removed": [], "counters": {"cached": True}}

    def lookup(self, rel: str) -> dict | None:
        return self.indexer.lookup(rel)

    def entries(self) -> list[dict]:
        return list(self.index.get("entries") or [])

    # ------------------------------------------------------------------ tasks
    def task(self, title: str, kind: str = "develop", model_name: str = "UNKNOWN",
             session: str = "", task_id: str | None = None, phase: str | None = None,
             percent: int | None = None) -> TaskBuilder:
        return TaskBuilder(self, title, kind=kind, model_name=model_name, session=session,
                           task_id=task_id, phase=phase, percent=percent)

    def record_task(self, record: dict) -> dict:
        return self._record(record)

    def _record(self, record: dict) -> dict:
        from .updater import complete_task

        return complete_task(self, record)

    # ------------------------------------------------------------------ context
    def context(self, kind: str = "plan", question: str = "", task_text: str = "",
                budget_chars: int = C.DEFAULT_BUDGET_CHARS, include_file_snippets: int = 0,
                focus_paths: list[str] | None = None, measured_tokens: dict | None = None,
                save_metric: bool = True) -> dict:
        self.ensure_index()
        pack = context_mod.build(
            self.memory, self.index, self.store.load_project() | {"key": self.key, "name": self.name, "root": str(self.root)},
            kind=kind, question=question, task_text=task_text, budget_chars=budget_chars,
            include_file_snippets=include_file_snippets, focus_paths=focus_paths,
            measured_tokens=measured_tokens, tasks=self.store.tasks(),
        )
        if save_metric:
            self.store.append_context_metric({
                "pack_id": pack["pack_id"], "kind": pack["kind"], "at": pack["generated_at"],
                "raw_chars": pack["sizes"]["raw_chars"], "packed_chars": pack["sizes"]["packed_chars"],
                "ratio": pack["sizes"]["ratio"], "tokens": pack["tokens"],
                "sections": [s["name"] for s in pack["sections"]],
                "dropped": pack["dropped"],
            })
        return pack

    def metrics_summary(self) -> dict:
        rows = self.store.context_metrics()
        if not rows:
            return {"builds": 0, "raw_chars": 0, "packed_chars": 0, "avg_ratio": None, "tokens": "UNKNOWN"}
        raw = sum(int(r.get("raw_chars", 0) or 0) for r in rows)
        packed = sum(int(r.get("packed_chars", 0) or 0) for r in rows)
        measured = [r["tokens"] for r in rows if isinstance(r.get("tokens"), int)]
        return {
            "builds": len(rows),
            "raw_chars": raw,
            "packed_chars": packed,
            "avg_ratio": round(packed / max(1, raw), 4),
            "tokens": (sum(measured) if measured else "UNKNOWN"),
            "by_kind": _count_by(rows, "kind"),
        }

    # ------------------------------------------------------------------ handoff
    def handoff(self, to_model: str, from_model: str = "UNKNOWN", budget_chars: int = C.DEFAULT_BUDGET_CHARS,
                measured_tokens: dict | None = None, write_dir: str | Path | None = None) -> dict:
        self.ensure_index()
        pack = handoff_mod.build(
            self._project(), self.memory, self.index, self.store,
            to_model=to_model, from_model=from_model, budget_chars=budget_chars,
            measured_tokens=measured_tokens, tasks=self.store.tasks(),
        )
        pack["verification"] = handoff_mod.verify(pack, self.root, self.store)
        if write_dir:
            pack["written"] = handoff_mod.write(pack, write_dir, name="HANDOFF")
        self.store.append_event({"event": "handoff", "to": to_model, "from": from_model,
                                 "pack_id": pack["pack_id"], "tokens": pack["tokens"]})
        return pack

    def resume(self, model_name: str = "UNKNOWN", budget_chars: int = C.DEFAULT_BUDGET_CHARS,
               measured_tokens: dict | None = None) -> dict:
        self.ensure_index()
        pack = handoff_mod.build_resume(
            self._project(), self.memory, self.index, self.store, model=model_name,
            budget_chars=budget_chars, measured_tokens=measured_tokens,
        )
        pack["verification"] = handoff_mod.verify(pack, self.root, self.store)
        return pack

    def verify(self, pack: dict) -> dict:
        return handoff_mod.verify(pack, self.root, self.store)

    # ------------------------------------------------------------------ search / edit
    def search(self, query: str, limit: int = 10, types: list[str] | None = None) -> list[dict]:
        self.ensure_index()
        return search_mod.search(self.memory, self.index, self.store.tasks(), query, limit=limit, types=types)

    def edit(self, ops: list[dict], author: str = "operator", reason: str = "manual edit") -> dict:
        result = edit_mod.apply(self.store, ops, author=author, reason=reason)
        self.memory = self.store.load_memory() or self.memory
        return result

    # ------------------------------------------------------------------ versions / backups
    def history(self) -> list[dict]:
        return self.store.history()

    def revision(self, rev: int) -> dict | None:
        return self.store.read_version(rev)

    def rollback(self, rev: int, author: str = "operator") -> dict:
        snapshot = self.store.read_version(rev)
        if not snapshot:
            raise ValueError(f"unknown revision: {rev}")
        work = copy.deepcopy(snapshot)
        work["revision"] = int(self.memory.get("revision", 0) or 0)
        saved = self.store.save_memory(work, author=author, reason=f"rollback to revision {rev}")
        self.memory = saved
        return {"revision": saved.get("revision"), "rolled_back_to": rev}

    def backup(self, label: str = "") -> dict:
        return self.store.backup(label=label)

    def backups(self) -> list[dict]:
        return self.store.list_backups()

    def restore(self, file: str | Path, author: str = "operator") -> dict:
        saved = self.store.restore(file, author=author)
        self.memory = saved
        return {"revision": saved.get("revision")}

    # ------------------------------------------------------------------ rebuild / stats
    def rebuild(self, author: str = "rebuild") -> dict:
        """Recompute memory from the append-only task log (integrity repair path)."""
        meta = self.store.load_project()
        history = (self.memory.get("goal") or {}).get("history") or []
        initial_goal = history[0].get("text", "") if history else (self.memory.get("goal") or {}).get("text", "")
        fresh = model.new_memory({**meta, "key": self.key, "name": self.name, "root": str(self.root),
                                  "goal": initial_goal})
        tasks = self.store.tasks()
        for task in tasks:
            task.setdefault("task_id", "")
            task.setdefault("status", "COMPLETED")
            model.merge_task(fresh, task, self.lookup)
        fresh["revision"] = int(self.memory.get("revision", 0) or 0)
        fresh["last_write"] = {"author": author, "reason": f"rebuild from {len(tasks)} task records"}
        saved = self.store.save_memory(fresh, author=author, reason=f"rebuild from {len(tasks)} task records")
        self.memory = saved
        return {"revision": saved.get("revision"), "tasks": len(tasks), "open_issues": len(saved.get("issues_open") or [])}

    def stats(self) -> dict:
        view = model.public_view(self.memory)
        view.update({
            "key": self.key,
            "memory_chars": len(pretty_json(self.memory)),
            "memory_bytes": len(pretty_json(self.memory).encode("utf-8")),
            "index_revision": self.index.get("revision"),
            "indexed_files": int((self.index.get("totals") or {}).get("files", 0) or 0),
            "indexed_bytes": int((self.index.get("totals") or {}).get("bytes", 0) or 0),
            "by_kind": (self.index.get("totals") or {}).get("by_kind", {}),
            "tasks": len(self.store.tasks()),
            "history_revisions": len(self.store.history()),
            "context_metrics": self.metrics_summary(),
            "updated_at": self.memory.get("updated_at"),
        })
        return view

    # ------------------------------------------------------------------ internal
    def _project(self) -> dict:
        meta = self.store.load_project() or {}
        return {**meta, "key": self.key, "name": self.name, "root": str(self.root)}


def _count_by(rows: list[dict], field: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        key = str(row.get(field) or "unknown")
        out[key] = out.get(key, 0) + 1
    return out
