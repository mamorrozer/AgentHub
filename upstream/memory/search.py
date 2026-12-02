"""Deterministic search over memory + index.

Ranking: exact substring hit > token overlap; structured entries (issues,
decisions, next steps, key paths) outrank raw file digests, because they are
what an agent usually needs.
"""
from __future__ import annotations

from typing import Any

from .util import short_sha, truncate, tokens as tok


def _score(text: str, query: str, query_tokens: set[str]) -> float:
    low = text.lower()
    if not query:
        return 0.0
    score = 0.0
    if query.lower() in low:
        score += 3.0
    score += sum(1.0 for t in query_tokens if t in low)
    return score


TYPE_WEIGHT = {
    "issue": 1.6,
    "next_step": 1.5,
    "decision": 1.4,
    "key_path": 1.3,
    "file": 1.0,
    "task": 0.9,
}


def search(memory: dict, index: dict, tasks: list[dict], query: str, limit: int = 10,
           types: list[str] | None = None, kind_filter: str | None = None) -> list[dict]:
    q = (query or "").strip()
    qt = tok(q)
    seen: set[tuple[str, str]] = set()
    hits: list[dict] = []

    def add(kind: str, ident: str, title: str, path: str = "", snippet: str = "", sha: str = "") -> None:
        if types and kind not in types:
            return
        key = (kind, ident)
        if key in seen:
            return
        seen.add(key)
        score = _score(f"{title} {path} {snippet}", q, qt) * TYPE_WEIGHT.get(kind, 1.0)
        if score <= 0:
            return
        hits.append({
            "type": kind,
            "id": ident,
            "title": truncate(title, 160),
            "path": path,
            "snippet": truncate(snippet, 220),
            "sha256": sha,
            "short": short_sha(sha),
            "score": round(score, 3),
        })

    for issue in (memory.get("issues_open") or []) + (memory.get("issues_resolved") or []):
        add("issue", issue.get("id", ""), issue.get("title", ""), snippet=issue.get("detail", ""))
    for step in (memory.get("next_steps") or []) + (memory.get("next_steps_retired") or []):
        add("next_step", step.get("id", ""), step.get("text", ""), snippet=step.get("done_when", ""))
    for dec in memory.get("decisions") or []:
        add("decision", dec.get("id", ""), dec.get("title", ""), snippet=dec.get("rationale", ""))
    for path in memory.get("key_paths") or []:
        add("key_path", path.get("path", ""), path.get("note", "") or path.get("path", ""),
            path=path.get("path", ""), sha=path.get("sha256", ""), snippet=path.get("digest", ""))
    for entry in index.get("entries") or []:
        if entry.get("kind") == "secret":
            continue
        if kind_filter and entry.get("kind") != kind_filter:
            continue
        add("file", entry.get("path", ""), entry.get("path", ""), path=entry.get("path", ""),
            snippet=entry.get("digest", ""), sha=entry.get("sha256", ""))
    for task in tasks:
        add("task", task.get("task_id", ""), task.get("title", ""),
            snippet=(task.get("summary") or "") + " " + " ".join(task.get("files_changed") or []))

    hits.sort(key=lambda h: (-h["score"], h["type"], h["id"]))
    return hits[:limit]


def format_hits(hits: list[dict]) -> str:
    lines = []
    for hit in hits:
        loc = f" ({hit['path']})" if hit.get("path") else ""
        lines.append(f"{hit['score']:>5}  {hit['type']:<9} {hit['id']}{loc}  {hit['title']}")
        if hit.get("snippet"):
            lines.append(f"        {hit['snippet']}")
    return "\n".join(lines) if lines else "（无匹配）"
