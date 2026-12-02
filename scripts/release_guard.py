"""Scan a release candidate for developer-only state before handing it to a friend.

Not a security scanner: it flags things that make a "first use" look like the developer's machine.
Run:  python scripts/release_guard.py --source <distribution root> --out evidence\release_guard.json
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

STATE_FILES = ("panel/state/projects.json", "panel/state/session_index.json")
ABS_PATH = re.compile(r"[A-Za-z]:\\\\+(?:Users|AgentHub|Temp)\\\\+", re.I)


def scan(source: Path) -> dict:
    findings, warnings = [], []
    if (source / ".venv").exists():
        findings.append({"code": "SHIPPED_VENV", "path": ".venv"})
    deps = source / "client_integration" / ".deps"
    if deps.exists():
        findings.append({"code": "SHIPPED_VENDORED_DEPS", "path": "client_integration/.deps",
                         "hint": "venv 为权威；.deps 只能是历史副本，不能与 venv 同时生效"})
    for rel in STATE_FILES:
        path = source / rel
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            abs_hits = sorted(set(ABS_PATH.findall(text)))[:5]
            findings.append({"code": "SHIPPED_PERSONAL_STATE", "path": rel, "bytes": path.stat().st_size,
                             "absolute_path_markers": abs_hits})
    for name in ("auth.json", "credentials.json", "token.json", ".netrc"):
        for path in source.rglob(name):
            findings.append({"code": "CREDENTIAL_FILE", "path": path.relative_to(source).as_posix()})
    if (source / "projects").is_dir():
        warnings.append({"code": "SHIPPED_PROJECTS_DIR", "path": "projects",
                         "hint": "演示项目可以保留，但必须在文档说明；真实用户数据不能随包"})
    return {"schema": "agenthub.release-guard/1", "source": str(source),
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "findings": findings, "warnings": warnings,
            "ok": not findings,
            "rule": "发布前必须没有开发机 venv、.deps 双份依赖、panel/state 私人注册表和凭据文件"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    doc = scan(Path(args.source))
    text = json.dumps(doc, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0 if doc["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
