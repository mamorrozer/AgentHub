"""A03 — prompt assembly audit and context budget.

The unit under test is the **actual prompt written to the worker**, not the
handoff summary.  The audit answers:

* how many characters are spent on contract / history / tool text / file bodies;
* whether the same contract block appears twice (duplication is waste, and
  duplicated contracts drift apart);
* whether the required facts and acceptance criteria survived;
* whether the budget was respected without truncating the contract.

Token counts are only reported when a caller supplies observed values — this
module never estimates tokens from characters.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Iterable

SCHEMA = "agenthub.effops.context-audit/1"

SECTION_RE = re.compile(r"^(#{1,3})\s+(.*)$")
DEFAULT_KINDS = (
    ("contract", ("contract", "acceptance", "验收", "契约")),
    ("history", ("history", "transcript", "历史", "对话")),
    ("tools", ("tool", "tools", "工具")),
    ("files", ("file", "files", "代码", "source", "正文")),
)


def normalise(text: str) -> str:
    return " ".join((text or "").split()).strip().lower()


def shingles(text: str, size: int = 64) -> set[str]:
    norm = normalise(text)
    if len(norm) <= size:
        return {norm} if norm else set()
    return {norm[i:i + size] for i in range(0, len(norm) - size + 1, 8)}


def split_sections(prompt: str) -> list[dict]:
    sections: list[dict] = []
    current = {"title": "(preamble)", "body": []}
    for line in (prompt or "").splitlines():
        match = SECTION_RE.match(line)
        if match:
            sections.append(current)
            current = {"title": match.group(2).strip(), "body": []}
        elif line.strip() == "---":
            sections.append(current)
            current = {"title": "(separator)", "body": []}
        else:
            current["body"].append(line)
    sections.append(current)
    prepared = [{"title": s["title"], "text": "\n".join(s["body"]).strip()} for s in sections]
    return [s for s in prepared if s["text"] or s["title"] != "(preamble)"]


def classify(title: str) -> str:
    lowered = title.lower()
    for kind, markers in DEFAULT_KINDS:
        if any(marker in lowered for marker in markers):
            return kind
    return "other"


def duplicate_chars(prompt: str, *, size: int = 64, min_repeat: int = 3) -> dict:
    """Estimate characters that repeat a block seen at least ``min_repeat`` times."""
    norm = normalise(prompt)
    if len(norm) < size * min_repeat:
        return {"duplicated_chars": 0, "blocks": []}
    counts: dict[str, int] = {}
    for shingle in shingles(prompt, size):
        counts[shingle] = norm.count(shingle)
    repeated = {k: v for k, v in counts.items() if v >= min_repeat}
    duplicated = sum(size for _ in repeated)
    return {"duplicated_chars": duplicated, "blocks": sorted(repeated)[:8]}


def audit(prompt: str, *, contract: str | None = None, budget_chars: int | None = None,
          required_facts: Iterable[str] | None = None,
          observed_tokens: int | None = None) -> dict:
    prompt = prompt or ""
    sections = split_sections(prompt)
    by_kind: dict[str, int] = {}
    for section in sections:
        kind = classify(section["title"])
        by_kind[kind] = by_kind.get(kind, 0) + len(section["text"])

    duplicated = duplicate_chars(prompt)
    contract_occurrences = 0
    if contract:
        normalised_contract = normalise(contract)
        if normalised_contract:
            contract_occurrences = normalise(prompt).count(normalised_contract)

    normalised_prompt = normalise(prompt)
    missing = [fact for fact in (required_facts or [])
               if fact and normalise(fact) not in normalised_prompt]
    budget_ok = True if budget_chars is None else len(prompt) <= budget_chars
    truncated_risk = bool(budget_chars and len(prompt) > budget_chars * 1.5)

    findings = []
    if contract_occurrences > 1:
        findings.append({"code": "CONTRACT_DUPLICATED", "severity": "HIGH",
                         "detail": "contract block appears %d times" % contract_occurrences})
    if missing:
        findings.append({"code": "REQUIRED_FACT_LOST", "severity": "HIGH",
                         "detail": "missing: %s" % ", ".join(missing[:5])})
    if not budget_ok:
        findings.append({"code": "OVER_BUDGET", "severity": "MEDIUM",
                         "detail": "%d chars > budget %d" % (len(prompt), budget_chars)})
    if duplicated["duplicated_chars"] > max(200, len(prompt) // 10):
        findings.append({"code": "DUPLICATED_CONTENT", "severity": "MEDIUM",
                         "detail": "~%d duplicated chars" % duplicated["duplicated_chars"]})

    return {
        "schema": SCHEMA,
        "chars": len(prompt),
        "budget_chars": budget_chars,
        "budget_ok": budget_ok,
        "truncated_risk": truncated_risk,
        "sections": [{"title": s["title"], "kind": classify(s["title"]), "chars": len(s["text"])}
                     for s in sections],
        "by_kind_chars": by_kind,
        "contract_occurrences": contract_occurrences,
        "duplicated_chars": duplicated["duplicated_chars"],
        "required_facts_missing": missing,
        "observed_tokens": observed_tokens if isinstance(observed_tokens, int) else "UNKNOWN",
        "findings": findings,
    }


@dataclass
class SelectedFile:
    path: str
    chars: int
    score: float
    reason: str


def select_files(files: dict[str, str], task_terms: Iterable[str], *, budget_chars: int,
                 max_files: int | None = None) -> dict:
    """Pick the smallest relevant file set that fits the budget.

    Relevance = task-term hits per 1000 chars, with identical content collapsed
    (same file pasted twice never doubles the budget), and unrelated huge files
    ranked last instead of being truncated mid-contract.
    """
    terms = [t.lower() for t in (task_terms or []) if t]
    seen_hashes: dict[str, str] = {}
    candidates = []
    for path, text in (files or {}).items():
        text = text or ""
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        if digest in seen_hashes:
            continue
        seen_hashes[digest] = path
        hits = sum(text.lower().count(term) for term in terms)
        density = (hits / max(1, len(text))) * 1000
        score = density + (0.5 if any(term in path.lower() for term in terms) else 0.0)
        candidates.append(SelectedFile(path, len(text), round(score, 3),
                                       "duplicate" if hits == 0 else "relevance"))
    candidates.sort(key=lambda c: (-c.score, c.chars, c.path))
    chosen: list[SelectedFile] = []
    used = 0
    skipped: list[dict] = []
    for candidate in candidates:
        if max_files is not None and len(chosen) >= max_files:
            skipped.append({"path": candidate.path, "reason": "max_files"})
            continue
        if used + candidate.chars > budget_chars:
            skipped.append({"path": candidate.path, "reason": "budget"})
            continue
        chosen.append(candidate)
        used += candidate.chars
    return {
        "schema": SCHEMA + ".selection",
        "selected": [c.path for c in chosen],
        "selected_detail": [{"path": c.path, "chars": c.chars, "score": c.score} for c in chosen],
        "skipped": skipped,
        "chars_used": used,
        "budget_chars": budget_chars,
    }
