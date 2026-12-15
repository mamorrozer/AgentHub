# -*- coding: utf-8 -*-
"""Three evidence layers, kept apart on purpose.

AC05 already classifies every fact as ``EXECUTOR_CLAIM`` / ``RAW_EVIDENCE`` /
``INDEPENDENT_REVIEW``.  This module does not re-classify anything: it only
re-groups those facts so a human sees three columns instead of one blended
verdict, and it refuses to collapse them into a single "passed" flag.
"""
from __future__ import annotations

from . import SCHEMA_EVIDENCE, source

LAYER_RULE = {
    "EXECUTOR_CLAIM": "执行者说做了什么。可以引用，但不能当作证据。",
    "RAW_EVIDENCE": "本机在导入时重算出来的东西：文件是否存在、sha256、字节数。",
    "INDEPENDENT_REVIEW": "由没参与实现的人给出的复审，必须绑定到这次交付摘要。",
}

RULES = [
    "自述不是证据：状态、测试计数、限制条件都只是执行者声明。",
    "证据不是复审：哈希一致只说明字节没变，不说明做得对。",
    "复审不是验收：即使独立复审通过，产品验收仍由整合者决定，回执里永远是 NOT_ASSERTED。",
    "三层里任何一层缺失，都要在界面上写“缺失”，不能补默认值。",
]


def layer_totals(facts: dict) -> dict:
    counts = facts.get("counts") or {}
    return {name: int(counts.get(name) or 0)
            for name in ("EXECUTOR_CLAIM", "RAW_EVIDENCE", "INDEPENDENT_REVIEW")}


def build(row: dict, receipt: dict | None, annotations: dict | None = None) -> dict:
    """Return the three-layer view for one task."""
    annotations = annotations or {}
    if not receipt:
        return {
            "schema": SCHEMA_EVIDENCE, "task_id": row["task_id"],
            "present": False, "state": row["state"],
            "layers": {"EXECUTOR_CLAIM": {"count": 0, "items": [], "rule": LAYER_RULE["EXECUTOR_CLAIM"]},
                       "RAW_EVIDENCE": {"count": 0, "items": [], "rule": LAYER_RULE["RAW_EVIDENCE"]},
                       "INDEPENDENT_REVIEW": {"count": 0, "items": [], "rule": LAYER_RULE["INDEPENDENT_REVIEW"]}},
            "missing": ["EXECUTOR_CLAIM", "RAW_EVIDENCE", "INDEPENDENT_REVIEW"],
            "rules": RULES,
            "verdict": "NO_RECEIPT",
            "verdict_text": "还没有导入任何回传，所以三层证据都是空的。",
        }

    facts = receipt.get("facts") or {}
    claims = list(facts.get("claims") or [])
    evidence = list(facts.get("evidence") or [])
    reviews = list(facts.get("reviews") or [])

    attached = []
    for item in annotations.get("reviews") or []:
        attached.append({"class": "INDEPENDENT_REVIEW", "subject": "review:attached",
                         "value": {"reviewer": item.get("reviewer"),
                                   "verdict": item.get("verdict"),
                                   "path": item.get("path"),
                                   "sha256": (item.get("sha256") or "")[:16]},
                         "verified": bool(item.get("sha256")),
                         "source": "人工标注的复审文件（未经工具绑定）"})
    reviews_all = reviews + attached

    layers = {}
    for name, items in (("EXECUTOR_CLAIM", claims), ("RAW_EVIDENCE", evidence),
                        ("INDEPENDENT_REVIEW", reviews_all)):
        layers[name] = {"count": len(items), "items": items, "rule": LAYER_RULE[name]}

    missing = [name for name, layer in layers.items() if not layer["count"]]
    arts = receipt.get("artifacts") or []
    verified_evidence = sum(1 for item in evidence if item.get("verified"))
    independent_ok = any(item.get("verified") for item in reviews_all)
    no_declaration = sum(1 for a in arts if not (a.get("declared") or "").strip())

    if receipt.get("state") == "REJECTED_BY_CHECK":
        verdict, text = "REJECTED", "导入被检查拒绝：先处理下面列出的失败项，再重新回传。"
    elif not evidence:
        verdict, text = "UNVERIFIED", "只有自述，没有可重算的原始证据。"
    elif not verified_evidence:
        verdict, text = "UNVERIFIED", "有证据条目，但没有一件能通过哈希重算。"
    elif independent_ok:
        verdict, text = "REVIEWED", "证据可重算，并有一份绑定到交付摘要的独立复审；仍不等于产品验收。"
    else:
        verdict, text = "EVIDENCE_ONLY", "证据可重算，但没有独立复审；这只能支持“已回传”。"
    if no_declaration:
        text += "（%d 件交付本身没有声明哈希，按“不可验证”列出，不当通过。）" % no_declaration

    return {
        "schema": SCHEMA_EVIDENCE, "task_id": row["task_id"],
        "present": True, "state": row["state"], "layers": layers, "missing": missing,
        "verdict": verdict, "verdict_text": text,
        "counts": layer_totals(facts),
        "verified_evidence": verified_evidence,
        "artifacts_total": len(arts),
        "artifacts_no_declaration": no_declaration,
        "delivery_digest": receipt.get("delivery_digest") or "",
        "source": {
            "path": (receipt.get("source") or {}).get("path"),
            "sha256": (receipt.get("source") or {}).get("sha256"),
            "format": (receipt.get("source") or {}).get("format"),
            "confidence": (receipt.get("source") or {}).get("confidence"),
            "schema": receipt.get("source_schema") or "",
            "status": receipt.get("source_status") or "",
            "run_id": receipt.get("run_id") or "",
        },
        "baseline": receipt.get("baseline") or {},
        "tests": receipt.get("tests") or {},
        "open_items": receipt.get("open_items") or [],
        "review_receipt": receipt.get("review") or {},
        "receipt_id": receipt.get("receipt_id") or "",
        "imported_at": receipt.get("imported_at") or "",
        "product_acceptance": receipt.get("product_acceptance") or "NOT_ASSERTED",
        "authority": "observation only; 三层证据并列展示，不合成单一结论",
        "rules": RULES,
    }


def artifacts(receipt: dict | None) -> list[dict]:
    if not receipt:
        return []
    rows = []
    for item in receipt.get("artifacts") or []:
        rows.append({"path": item.get("path"), "declared": item.get("declared"),
                     "actual": item.get("actual"), "exists": item.get("exists"),
                     "verified": item.get("verified"), "bytes": item.get("bytes"),
                     "basis": item.get("basis")})
    return rows


def for_task(project: dict, task_id: str) -> dict:
    from . import board
    rows = board.build_rows([project])
    row = next((r for r in rows if r["task_id"] == task_id), None)
    if row is None:
        return {"schema": SCHEMA_EVIDENCE, "ok": False, "code": "TASK_NOT_FOUND",
                "error": "这个项目里没有任务 %s" % task_id}
    mod = source.modules()
    receipts = source.receipts_of(project)
    index = mod["checks"].latest_receipts(receipts)
    receipt = index.get(task_id)
    doc = build(row, receipt, row["annotations"])
    doc["artifacts"] = artifacts(receipt)
    doc["checks"] = (receipt or {}).get("checks") or []
    doc["ok"] = True
    return doc
