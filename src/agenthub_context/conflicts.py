# -*- coding: utf-8 -*-
"""Conflict, staleness and dead-reference detection.

Four independent questions, never collapsed into one "status" field:

1. do two current reports disagree about the same measurement?
2. does an old-version conclusion still look current?
3. does a referenced artifact exist and match its declared hash?
4. does a referenced path/line still exist?

The output is a list of conflict records, each pointing at the exact claims and
file references that produced it.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from . import claims as cl
from . import config as C
from .util import canonical_json, now_iso, sha256_text, short_sha


def _cid(code: str, subject: str, detail: str = "") -> str:
    return "CFT-" + sha256_text(canonical_json([code, subject, detail]))[:10]


def _scalar(value) -> bool:
    return isinstance(value, (str, int, float, bool)) or value is None


def _fmt(value) -> str:
    text = str(value)
    return text if len(text) <= 80 else text[:77] + "..."


CONTRADICTION_FAMILIES = ("task", "tests", "acceptance", "benchmark", "project",
                          "baseline", "step", "goal", "decision")


def _in_family(subject: str) -> bool:
    if subject.endswith((".title", ".completed_at")):
        # Two reports may legitimately carry different display titles or
        # timestamps; those are not measurements and must not be flagged.
        return False
    return subject.split(".")[0] in CONTRADICTION_FAMILIES


def _record(code: str, subject: str, summary: str, rows: Iterable[dict],
            values: list, resolution: str, extra: dict | None = None) -> dict:
    rows = list(rows)
    evidence = []
    seen = set()
    for row in rows:
        for ref in row.get("evidence") or []:
            key = (ref.get("path"), ref.get("line_start"))
            if key in seen:
                continue
            seen.add(key)
            evidence.append(ref)
    record = {
        "id": _cid(code, subject, "|".join(_fmt(v) for v in values)),
        "code": code,
        "severity": C.SEVERITY.get(code, "medium"),
        "subject": subject,
        "summary": summary,
        "claims": [r.get("claim_id") for r in rows],
        "values": values,
        "versions": [cl.label_of(r) for r in rows],
        "classes": [r.get("class") for r in rows],
        "evidence": evidence[:C.MAX_EVIDENCE_REFS],
        "resolution": resolution,
        "detected_at": now_iso(),
    }
    if extra:
        record.update(extra)
    return record


def detect(claims: list[dict], sources: list[dict], root: str | Path,
           current_seq: int) -> dict:
    root = Path(root).resolve()
    conflicts: list[dict] = []
    line_counts: dict[str, int] = {}

    def _lines(path: str) -> int:
        if path not in line_counts:
            try:
                text = (root / path).read_text(encoding="utf-8", errors="replace")
                line_counts[path] = text.count("\n") + 1 if text else 0
            except OSError:
                line_counts[path] = 0
        return line_counts[path]

    # ---------------------------------------------------------------- contradictions
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in claims:
        if row.get("status") != C.ACTIVE:
            continue
        if not _in_family(row.get("subject", "")):
            continue
        if not _scalar(row.get("value")):
            continue
        groups.setdefault((row["subject"], row["predicate"]), []).append(row)

    for (subject, predicate), rows in sorted(groups.items()):
        distinct = []
        for row in rows:
            if row.get("value") not in distinct:
                distinct.append(row.get("value"))
        if len(distinct) < 2:
            continue
        same_version = len({cl.version_seq(r) for r in rows}) == 1
        code = C.CONTRADICTION if same_version else C.VERSION_CONTRADICTION
        conflicts.append(_record(
            code, subject,
            "%s.%s 出现 %d 个互相矛盾的取值：%s" % (subject, predicate, len(distinct),
                                                 " / ".join(_fmt(v) for v in distinct)),
            rows, distinct,
            "以最新版本且证据更强的一方为准；无法判定时保留双方并标记待验证。"
            if same_version else "新版优先；旧版结论保留但不得覆盖新版事实。"))

    # ---------------------------------------------------------------- stale versions
    if current_seq > 0:
        by_topic: dict[tuple[str, str], list[dict]] = {}
        for row in claims:
            if not _in_family(row.get("subject", "")):
                continue
            if cl.version_seq(row) < current_seq:
                by_topic.setdefault((row["subject"], row["predicate"]), []).append(row)
        for (subject, predicate), rows in sorted(by_topic.items()):
            newer = [r for r in claims
                     if r.get("subject") == subject and r.get("predicate") == predicate
                     and cl.version_seq(r) >= current_seq]
            if not newer:
                continue
            old = cl.sort_newest(rows)[0]
            newest = cl.sort_newest(newer)[0]
            if old.get("value") == newest.get("value"):
                continue
            conflicts.append(_record(
                C.STALE_VERSION, subject,
                "旧版本结论仍存在且与当前版本不一致：%s=%s（新版 %s）"
                % (predicate, _fmt(old.get("value")), _fmt(newest.get("value"))),
                [old, newest], [old.get("value"), newest.get("value")],
                "旧结论标记为过时，从当前摘要与上下文中移除；只保留可追溯引用。"))

    # ---------------------------------------------------------------- artifacts
    for row in claims:
        if row.get("subject", "").startswith("artifact.") and isinstance(row.get("value"), dict):
            value = row["value"]
            path = value.get("path", "")
            if not value.get("exists"):
                conflicts.append(_record(
                    C.ARTIFACT_MISSING, row["subject"],
                    "声明的产物不存在：%s" % path, [row], [path],
                    "产物清单与磁盘不一致；重新生成或从交付清单中移除。",
                    {"artifact": path}))
                continue
            declared = value.get("declared") or ""
            actual = value.get("actual") or ""
            if declared and declared != actual:
                conflicts.append(_record(
                    C.ARTIFACT_HASH_MISMATCH, row["subject"],
                    "产物哈希不符：%s declared=%s actual=%s"
                    % (path, short_sha(declared), short_sha(actual)),
                    [row], [declared, actual],
                    "不得以声明哈希验收；按实际文件重算或确认文件已被替换。",
                    {"artifact": path}))

    # ---------------------------------------------------------------- dead paths
    for row in claims:
        if row.get("subject", "").startswith("path.") and row.get("value") is False \
                and row.get("status") == C.ACTIVE:
            refs = row.get("evidence") or [{}]
            ref = refs[0]
            conflicts.append(_record(
                C.PATH_MISSING, row["subject"],
                "引用路径已失效：%s" % (ref.get("path") or row.get("text")),
                [row], [False],
                "更新引用或恢复文件；不要把失效路径当作当前证据。"))

    # ---------------------------------------------------------------- line ranges
    for row in claims:
        for ref in row.get("evidence") or []:
            start = ref.get("line_start")
            path = ref.get("path")
            if not start or not path:
                continue
            total = _lines(path)
            if total and start > total:
                conflicts.append(_record(
                    C.EVIDENCE_OUT_OF_RANGE, row["subject"],
                    "证据行号超出文件范围：%s#L%s (共 %d 行)" % (path, start, total),
                    [row], [start, total],
                    "重新定位证据；行号引用已过期，需按内容检索。"))
                break

    # ---------------------------------------------------------------- dedupe
    unique: dict[tuple[str, str], dict] = {}
    for item in conflicts:
        key = (item["code"], item["subject"])
        if key in unique:
            if item["severity"] == "high" and unique[key]["severity"] != "high":
                unique[key] = item
            continue
        unique[key] = item
    ordered = sorted(unique.values(),
                     key=lambda c: ({"high": 0, "medium": 1, "low": 2}.get(c["severity"], 3),
                                    c["code"], c["subject"]))
    counts: dict[str, int] = {}
    for item in ordered:
        counts[item["code"]] = counts.get(item["code"], 0) + 1
    return {
        "conflicts": ordered,
        "counts": counts,
        "blocking": [c["id"] for c in ordered if c["severity"] == "high"],
        "checked": {
            "active_claims": sum(1 for c in claims if c.get("status") == C.ACTIVE),
            "current_version_seq": current_seq,
            "artifact_claims": sum(1 for c in claims if c.get("subject", "").startswith("artifact.")),
            "path_claims": sum(1 for c in claims if c.get("subject", "").startswith("path.")),
        },
    }
