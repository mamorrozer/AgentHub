#!/usr/bin/env python3
"""Privacy / credential scan for the release candidate.

This scans the frozen source and reports findings.  It exits 0 even when
findings exist: the packaging step decides whether a finding blocks release.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

ROOT = Path.cwd()
DIRS = ("src", "tests", "docs")
FILES = ("VERSION", "README.md")

PATTERNS = [
    ("api_key", re.compile(r"api[_-]?key\s*=\s*['\"]?[A-Za-z0-9_\-]{6,}", re.I)),
    ("secret", re.compile(r"secret\s*=\s*['\"]?[A-Za-z0-9_\-]{6,}", re.I)),
    ("token", re.compile(r"token\s*=\s*['\"]?[A-Za-z0-9_\-]{8,}", re.I)),
    ("openai_key", re.compile(r"sk-[A-Za-z0-9]{12,}")),
    ("private_key", re.compile(r"-----BEGIN (RSA |OPENSSH |EC )?PRIVATE KEY-----")),
    ("password", re.compile(r"password\s*=\s*['\"][^'\"]{3,}", re.I)),
    ("absolute_drive", re.compile(r"[A-Za-z]:\\\\|/[A-Za-z]:/")),
    ("home_path", re.compile(r"/Users/|/home/[A-Za-z0-9_]+/")),
]


def scan_file(path: Path) -> list[dict]:
    findings = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return findings
    for number, line in enumerate(text.splitlines(), start=1):
        for name, pattern in PATTERNS:
            if pattern.search(line):
                findings.append({
                    "file": path.relative_to(ROOT).as_posix(),
                    "line": number,
                    "rule": name,
                    "preview": line.strip()[:120],
                })
    return findings


def main() -> int:
    files = []
    for name in DIRS:
        base = ROOT / name
        if base.is_dir():
            files.extend(p for p in sorted(base.rglob("*"))
                         if p.is_file() and "__pycache__" not in p.parts)
    for name in FILES:
        path = ROOT / name
        if path.is_file():
            files.append(path)
    findings = []
    for path in files:
        findings.extend(scan_file(path))
    doc = {
        "schema": "n04.privacy-report/1",
        "passed": not findings,
        "finding_count": len(findings),
        "findings": findings,
        "scanned_files": [p.relative_to(ROOT).as_posix() for p in files],
        "rules": [name for name, _ in PATTERNS],
        "scanned_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "note": "pattern scan is a gate, not a proof of absence of secrets",
    }
    out = ROOT / "results"
    out.mkdir(parents=True, exist_ok=True)
    (out / "privacy_report.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    print(json.dumps({"passed": doc["passed"], "findings": len(findings)},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
