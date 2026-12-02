"""E05 session resume contract: never pretend a client session resumed when it did not."""
from __future__ import annotations

import json
import time
from pathlib import Path

SCHEMA = "agenthub.session-resume/1"
MODES = ("NATIVE_RESUME", "CROSS_CLIENT_HANDOFF", "MANUAL_ONLY", "RECONCILE_FIRST")


def validate(record: dict) -> dict:
    problems = []
    for field in ("session_id", "project", "task_id", "attempt", "client", "model"):
        if record.get(field) in (None, "", "UNKNOWN"):
            problems.append("MISSING:%s" % field)
    for ref in record.get("artifact_refs") or []:
        path = Path(ref.get("path") or "")
        if not path.is_absolute():
            path = Path(record.get("project") or "") / path
        if not path.is_file():
            problems.append("ARTIFACT_MISSING:%s" % ref.get("path"))
        elif ref.get("sha256") and ref["sha256"] != _sha(path):
            problems.append("HASH_MISMATCH:%s" % ref.get("path"))
    if record.get("status") == "UNCERTAIN":
        problems.append("STEP_UNCERTAIN")
    return {"schema": SCHEMA, "valid": not problems, "problems": problems}

def _sha(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def classify(record: dict, *, want_client: str | None = None, want_task: str | None = None,
             want_attempt: int | None = None) -> dict:
    check = validate(record)
    if "STEP_UNCERTAIN" in check["problems"]:
        return {"mode": "RECONCILE_FIRST", "why": "步骤 UNCERTAIN，先显式复核，禁止自动重放",
                "check": check, "auto": False}
    if want_attempt is not None and int(record.get("attempt") or 0) != int(want_attempt):
        return {"mode": "RECONCILE_FIRST", "why": "attempt 不符（可能写到了错误的任务实例）",
                "check": check, "auto": False}
    if any(p.startswith("ARTIFACT_MISSING") or p.startswith("HASH_MISMATCH") for p in check["problems"]):
        return {"mode": "MANUAL_ONLY", "why": "产物缺失或哈希不符，不能声称断点续接成功",
                "check": check, "auto": False}
    if not record.get("native_session") and not record.get("client_session_id"):
        return {"mode": "MANUAL_ONLY", "why": "没有客户端会话 id，只能人工重建（贴 handoff）",
                "check": check, "auto": False}
    if want_task and str(want_task) != str(record.get("task_id")):
        return {"mode": "CROSS_CLIENT_HANDOFF", "why": "task_id 不一致，需按 handoff 换客户端继续",
                "check": check, "auto": False}
    if want_client and str(want_client) != str(record.get("client")):
        return {"mode": "CROSS_CLIENT_HANDOFF",
                "why": "客户端不同：只能读产物+handoff 后在新客户端重建，不叫原生续接",
                "check": check, "auto": False}
    if record.get("native_session"):
        return {"mode": "NATIVE_RESUME", "why": "同一客户端的原生会话可续接", "check": check, "auto": True}
    return {"mode": "MANUAL_ONLY", "why": "有记录但未证明原生会话", "check": check, "auto": False}


def leverage(records: list[dict]) -> dict:
    """Resume 有效性统计：原生/跨客户端/人工/需复核 + 每次写入的 artifact 校验。"""
    buckets = {m: 0 for m in MODES}
    invalid = []
    for rec in records:
        mode = classify(rec)["mode"]
        buckets[mode] += 1
        if not validate(rec)["valid"]:
            invalid.append({"session_id": rec.get("session_id"), "problems": validate(rec)["problems"]})
    return {"schema": "agenthub.session-leverage/1", "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "total": len(records), "modes": buckets, "invalid": invalid,
            "rule": "只有 NATIVE_RESUME 可以声称原生续接；其余必须写明人工/复核"}


def main(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="E05 session resume contract checker")
    p.add_argument("record")
    p.add_argument("--client", default="")
    p.add_argument("--task", default="")
    args = p.parse_args(argv)
    doc = json.loads(Path(args.record).read_text(encoding="utf-8"))
    result = classify(doc, want_client=args.client or None, want_task=args.task or None)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["mode"] in MODES else 1


if __name__ == "__main__":
    raise SystemExit(main())
