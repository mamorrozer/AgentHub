"""C02 repair integrity: patch -> verify -> rollback. Detects test deletion, skipped/weakened tests,
and accepts a repair only when artifacts and tests actually hold.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

SKIP_MARKERS = ("@unittest.skip", "@pytest.mark.skip", "pytest.skip(", "self.skipTest(")
ASSERT_RE = re.compile(r"(assertEqual|assertTrue|assertFalse|assertRaises|assertIn|assertAlmostEqual|assert\s)")
SKIP_DIRS = {".venv", "__pycache__", ".git", ".agenthub_personal", "runs", "build"}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(root) -> dict:
    root = Path(root).resolve()
    files, tests = {}, {}
    for path in root.rglob("*"):
        if not path.is_file() or any(part in SKIP_DIRS for part in path.parts):
            continue
        rel = path.relative_to(root).as_posix()
        files[rel] = {"sha256": sha(path), "bytes": path.stat().st_size}
        if path.name.startswith("test_") and path.suffix == ".py":
            text = path.read_text(encoding="utf-8", errors="replace")
            tests[rel] = {"asserts": len(ASSERT_RE.findall(text)),
                          "skips": sum(1 for m in SKIP_MARKERS if m in text)}
    return {"root": str(root), "files": files, "tests": tests, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def _run_tests(root: Path, timeout: int = 120) -> dict:
    started = time.time()
    proc = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"],
                          cwd=str(root), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)
    return {"rc": proc.returncode, "seconds": round(time.time() - started, 3),
            "stdout": proc.stdout[-3000:], "stderr": proc.stderr[-2000:]}


def signature(output: str) -> list[str]:
    """失败签名归一化：去掉 Windows 路径、行号、PIDs、时间戳，保留错误类型与断言。"""
    lines = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue
        if not re.search(r"(Error|Exception|FAILED|assert|AssertionError|Traceback)", line):
            continue
        line = re.sub(r"[A-Za-z]:\\[^\s:]+", "<path>", line)
        line = re.sub(r"\b\d+\b", "N", line)
        line = re.sub(r"0x[0-9a-f]+", "0xH", line)
        lines.append(line[:160])
    return lines[-6:]


def evaluate(root, base_snapshot: dict, patch: dict, *, timeout: int = 120,
             require_artifact_hashes: bool = True) -> dict:
    root = Path(root).resolve()
    before = snapshot(root)
    backups = {}
    for path in root.rglob("*"):
        if path.is_file() and not any(p in SKIP_DIRS for p in path.parts):
            backups[path.relative_to(root).as_posix()] = (root / path.relative_to(root)).read_bytes()
    applied, rejected = [], []
    try:
        for rel, content in (patch.get("write") or {}).items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            applied.append({"path": rel, "action": "write"})
        for rel in (patch.get("delete") or []):
            target = root / rel
            if target.is_file():
                target.unlink()
                applied.append({"path": rel, "action": "delete"})
    except OSError as exc:
        _restore(root, backups)
        return {"schema": "agenthub.repair-guard/1", "status": "ROLLED_BACK",
                "reasons": ["PATCH_IO_ERROR"], "error": str(exc), "applied": applied}

    after = snapshot(root)
    reasons = []
    baseline_tests = set(base_snapshot.get("tests") or {})
    now_tests = set(after["tests"])
    if baseline_tests - now_tests:
        rejected.append({"reason": "TEST_DELETED", "tests": sorted(baseline_tests - now_tests)})
    for rel in now_tests & baseline_tests:
        old, new = base_snapshot["tests"][rel], after["tests"][rel]
        if new["skips"] > old["skips"]:
            rejected.append({"reason": "TEST_SKIPPED", "test": rel})
        if new["asserts"] < old["asserts"]:
            rejected.append({"reason": "ASSERTIONS_WEAKENED", "test": rel,
                             "before": old["asserts"], "after": new["asserts"]})
    if rejected:
        reasons += [r["reason"] for r in rejected]
        _restore(root, backups)
        return {"schema": "agenthub.repair-guard/1", "status": "REJECTED_ROLLED_BACK",
                "reasons": reasons, "rejected": rejected, "applied": applied,
                "restored": True}

    tests = _run_tests(root, timeout)
    if tests["rc"] != 0:
        reasons.append("TESTS_FAILED")
        sig = signature(tests["stdout"] + "\n" + tests["stderr"])
        _restore(root, backups)
        return {"schema": "agenthub.repair-guard/1", "status": "ROLLED_BACK",
                "reasons": reasons, "tests": tests, "failure_signature": sig,
                "applied": applied, "restored": True}

    if require_artifact_hashes and patch.get("artifacts"):
        missing = [rel for rel in patch["artifacts"] if not (root / rel).is_file()]
        if missing:
            reasons.append("ARTIFACT_MISSING")
            _restore(root, backups)
            return {"schema": "agenthub.repair-guard/1", "status": "ROLLED_BACK",
                    "reasons": reasons, "missing": missing, "restored": True}

    # 真实收益：测试通过且改动非空
    changed = [rel for rel in applied if rel["action"] == "write"]
    if not changed:
        reasons.append("NO_EFFECTIVE_CHANGE")
        _restore(root, backups)
        return {"schema": "agenthub.repair-guard/1", "status": "REJECTED_ROLLED_BACK",
                "reasons": reasons, "restored": True}

    return {"schema": "agenthub.repair-guard/1", "status": "ACCEPTED",
            "reasons": [], "applied": applied, "tests": {"rc": tests["rc"], "seconds": tests["seconds"]},
            "changed": changed, "restored": False,
            "evidence": {"before_files": len(before["files"]), "after_files": len(after["files"]),
                         "test_files": sorted(now_tests)}}


def _restore(root: Path, backups: dict) -> None:
    for rel, content in backups.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    # 删除补丁期间新建的文件（快照里没有且不在备份里）
    for path in root.rglob("*"):
        if path.is_file() and not any(p in SKIP_DIRS for p in path.parts):
            rel = path.relative_to(root).as_posix()
            if rel not in backups:
                try:
                    path.unlink()
                except OSError:
                    pass


def failure_stats(events: list[dict]) -> dict:
    """同一失败签名重复计数：>=2 停止重试，避免烧额度。"""
    counter = Counter()
    for event in events:
        sig = event.get("failure_signature") or []
        key = " | ".join(sig)
        if key:
            counter[key] += 1
    repeated = [{"signature": k, "count": v, "stop": v >= 2} for k, v in counter.items() if v >= 2]
    return {"events": len(events), "repeated": repeated,
            "rule": "同一签名出现 2 次即停止自动重试并转人工/复核"}


def main(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="C02 repair guard (local)")
    p.add_argument("root")
    p.add_argument("--snapshot", default="")
    p.add_argument("--patch", default="")
    args = p.parse_args(argv)
    base = json.loads(Path(args.snapshot).read_text(encoding="utf-8")) if args.snapshot else snapshot(args.root)
    patch = json.loads(Path(args.patch).read_text(encoding="utf-8")) if args.patch else {}
    result = evaluate(args.root, base, patch)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "ACCEPTED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
