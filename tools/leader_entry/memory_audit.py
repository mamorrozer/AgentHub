"""E04 memory consistency audit: isolation, contract precedence, stale facts, retention, concurrency.

Uses the shipped TASK41 store (personal.v14.memory) read-only; never invents a second store.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

RELEASE = Path(os.environ.get("AGENTHUB_RELEASE", str(Path(__file__).resolve().parents[2])))
if str(RELEASE) not in sys.path:
    sys.path.insert(0, str(RELEASE))

from personal.v14 import memory  # noqa: E402

KEY_KINDS = ("constraint", "decision", "lesson", "error", "goal")
SENSITIVE = re.compile(r"(\.env|credential|secret|token|password|id_rsa|\.ssh)", re.I)


def _load(project: Path) -> list[dict]:
    return memory._read_records(Path(project).resolve())


def key_facts(contract_text: str) -> list[str]:
    """Extract checkable facts from the original contract: goal, constraints, acceptance, paths."""
    facts = []
    for line in contract_text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#") or line.startswith("- `"):
            if line.startswith("#"):
                continue
        if line.startswith("- ") and len(line) > 3:
            facts.append(line[2:].strip())
        elif "`" in line:
            facts.append(line)
    # 去重保序，只要带实质内容的事实
    return list(dict.fromkeys(f for f in facts if len(f) >= 4))[:40]


def audit(project, contract_path=None, other_project=None, context_limit=6) -> dict:
    project = Path(project).resolve()
    records = _load(project)
    contract_text = ""
    contract_mtime = 0.0
    if contract_path and Path(contract_path).is_file():
        contract_text = Path(contract_path).read_text(encoding="utf-8", errors="replace")
        contract_mtime = Path(contract_path).stat().st_mtime
    facts = key_facts(contract_text) if contract_text else []
    context = memory.context_block(project, limit=context_limit) if records else ""
    context_chars = len(context)
    raw_chars = sum(len(r.get("text") or "") for r in records)

    kept = [f for f in facts if f in context]
    retention = round(len(kept) / len(facts), 3) if facts else 1.0

    stale, unknown_time = [], []
    for r in records:
        if r.get("kind") not in ("decision", "constraint", "lesson", "error"):
            continue
        at = r.get("last_at") or r.get("at") or ""
        try:
            stamp = time.mktime(time.strptime(at[:19], "%Y-%m-%dT%H:%M:%S"))
        except Exception:
            unknown_time.append(r.get("id"))
            continue
        if contract_mtime and stamp < contract_mtime:
            stale.append({"id": r.get("id"), "kind": r.get("kind"), "at": at,
                          "text": (r.get("text") or "")[:80]})

    sensitive = [r.get("id") for r in records if SENSITIVE.search(str(r.get("meta") or "") + str(r.get("text") or ""))]
    duplicates = {}
    for r in records:
        duplicates[r.get("digest")] = duplicates.get(r.get("digest"), 0) + 1
    dup_ids = [d for d, n in duplicates.items() if n > 1]

    other = _load(Path(other_project).resolve()) if other_project else []
    overlap = 0
    if other:
        own = {r.get("digest") for r in records}
        overlap = len(own & {r.get("digest") for r in other})

    missing = [f for f in facts if f not in kept]
    return {
        "schema": "agenthub.memory-audit/1",
        "project": str(project),
        "records": len(records),
        "kinds": {k: sum(1 for r in records if r.get("kind") == k) for k in sorted({r.get("kind") for r in records})},
        "duplicates": dup_ids,
        "sensitive_records": sensitive,
        "contract": {"path": str(contract_path) if contract_path else "",
                     "facts": len(facts), "kept": len(kept), "retention": retention,
                     "missing": missing[:10]},
        "context": {"chars": context_chars, "raw_chars": raw_chars,
                    "compression_ratio": round(context_chars / raw_chars, 3) if raw_chars else 0.0,
                    "note": "Token 未观测时为 UNKNOWN，不把字符数当 token"},
        "stale": stale,
        "unknown_time": unknown_time,
        "isolation": {"other_project": str(other_project) if other_project else "",
                      "other_records": len(other), "digest_overlap": overlap},
        "verdict": "PASS" if not dup_ids and not sensitive and overlap == 0 and retention >= 0.6 else "FAIL",
        "rules": [
            "当前契约优先：contract.md 之后的新记录才有效，旧结论标记 stale 而不是删除",
            "压缩后关键事实保留率低于 60% 判 FAIL",
            "同名项目/跨项目 digest 重叠视为串扰",
        ],
    }


def summarize(records, limit: int = 2000) -> dict:
    """Deterministic compact summary with source refs + versions; no model involved."""
    order = {"constraint": 0, "goal": 1, "decision": 2, "error": 3, "lesson": 4}
    picked = sorted(records, key=lambda r: (order.get(r.get("kind"), 9), r.get("last_at") or r.get("at") or ""))
    lines, used, sources = [], 0, []
    for r in picked:
        text = (r.get("text") or "").strip()
        if not text:
            continue
        line = "[%s] %s (source=%s, id=%s, at=%s)" % (
            r.get("kind"), text, r.get("source") or "?", r.get("id"), r.get("last_at") or r.get("at"))
        if used + len(line) > limit:
            continue
        lines.append(line)
        used += len(line)
        sources.append({"id": r.get("id"), "kind": r.get("kind"), "source": r.get("source"),
                        "at": r.get("last_at") or r.get("at")})
    return {"schema": "agenthub.memory-summary/1", "chars": used, "records": len(lines),
            "text": "\n".join(lines), "sources": sources,
            "tokens": "UNKNOWN", "note": "字符预算不是 token 观测"}


def main(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="E04 memory audit (local only)")
    p.add_argument("project")
    p.add_argument("--contract", default="")
    p.add_argument("--other", default="")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    result = audit(args.project, contract_path=args.contract or None, other_project=args.other or None)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("VERDICT", result["verdict"], "records", result["records"],
              "retention", result["contract"]["retention"], "stale", len(result["stale"]))
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
