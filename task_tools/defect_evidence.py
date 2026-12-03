#!/usr/bin/env python3
"""Extract defect evidence from the recorded real test run."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path.cwd()
RESULTS = ROOT / "results"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_failures(log_text: str) -> list[dict]:
    blocks = []
    pattern = re.compile(r"^(FAIL|ERROR): (\S+) \((\S+)\)", re.MULTILINE)
    matches = list(pattern.finditer(log_text))
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(log_text)
        block = log_text[start:end]
        assertion = re.search(r"(AssertionError: .+)", block)
        expected = observed = ""
        if assertion:
            text = assertion.group(1).strip()
            diff = re.search(r"(.*?)\s+!=\s+(.*)", text)
            if diff:
                observed = diff.group(1).replace("AssertionError: ", "").strip()
                expected = diff.group(2).strip()
            else:
                expected = text
        blocks.append({
            "kind": match.group(1),
            "test": match.group(2),
            "test_path": match.group(3),
            "expected": expected,
            "observed": observed,
            "traceback": block.strip()[:1200],
        })
    return blocks


def main() -> int:
    outcome = json.loads((RESULTS / "test_outcome.json").read_text(encoding="utf-8-sig"))
    log_path = ROOT / outcome["log_path"]
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    failures = parse_failures(log_text)
    defects = []
    for index, failure in enumerate(failures, start=1):
        defects.append({
            "defect_id": "DEF-%03d" % index,
            "severity": "major" if failure["kind"] == "FAIL" else "blocker",
            "test": failure["test"],
            "test_path": failure["test_path"],
            "expected": failure["expected"] or "未解析出期望值，见日志",
            "observed": failure["observed"] or "未解析出实际值，见日志",
            "source_hint": "src/pricing.py",
            "evidence": {"log": outcome["log_path"],
                         "sha256": outcome["log_sha256"]},
            "reproduction": [
                "python -m unittest discover -s tests -v",
                "python -m unittest %s -v" % failure["test_path"],
            ],
        })
    doc = {
        "schema": "n04.defect-evidence/1",
        "suite": outcome,
        "defect_count": len(defects),
        "defects": defects,
        "conclusion": ("FAIL" if defects else "PASS"),
        "note": ("evidence is extracted from the real unittest log; no defect is "
                 "invented and a clean run produces zero defects"),
    }
    (RESULTS / "defect_evidence.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    print(json.dumps({"defects": len(defects)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
