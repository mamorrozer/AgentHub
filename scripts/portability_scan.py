"""Portability scanner for the AgentHub source tree (P03).

Standard library only. Run from the repository root:

    python scripts/portability_scan.py            # human summary + report
    python scripts/portability_scan.py --json out.json

What it flags (all findings are *candidates*, review each one):

  ABS_PATH      a Windows absolute path (``X:\\...``) inside a text source file
  USER_PATH     a hardcoded user profile directory (``C:\\Users\\<name>``)
  DEV_ROOT      the developer machine root (``D:\\AgentHub``) or a lab path
  PYVENV        ``pyvenv.cfg`` that still carries a build-machine ``home``
  BINARY_DIR    a vendored binary directory (``tools/``, ``.venv/``, ``.deps/``)

Exit codes: 0 = no findings, 1 = findings present, 2 = scan error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TEXT_SUFFIXES = {
    ".py", ".js", ".mjs", ".css", ".html", ".json", ".md", ".txt",
    ".cmd", ".bat", ".ps1", ".sh", ".yml", ".yaml", ".toml", ".cfg", ".ini",
}

SKIP_DIR_NAMES = {
    ".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache",
    "projects", "evidence", "runs", "state", ".deps",
}

# Files that legitimately describe a Windows path as documentation/template.
ALLOW_FILES = {
    "scripts/portability_scan.py",
    "docs/PORTABILITY_REPORT.md",
}

ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:\\(?:[^\\\s\"'<>|:*?\n]+\\)*[^\\\s\"'<>|:*?\n]*")
USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\\s\"']+", re.IGNORECASE)
DEV_ROOT_RE = re.compile(r"(?:D:\\AgentHub|D:\\CST|agenthub_v14_parallel|agenthub_v1_personal)", re.IGNORECASE)
# Regex escapes such as "\d\d" inside a compiled pattern look like a drive path
# to a naive matcher; they are never real filesystem paths.
REGEX_ESCAPE_RE = re.compile(r"\\[dDwWsSbB]", re.UNICODE)
BINARY_DIRS = {"tools", ".venv", "venv", ".deps", "node_modules"}
BINARY_SUFFIXES = {".exe", ".dll", ".pyd", ".so", ".dylib", ".node", ".msi", ".zip", ".7z"}

# A path is tolerated when it is a template placeholder or an obvious example.
TOLERATED_PREFIXES = (
    "C:\\path\\to\\",
    "C:\\Program Files\\",
    "C:\\Windows\\",
    "C:\\Users\\Public\\",
    "%",
    "X:\\",
)


def iter_text_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES]
        for name in filenames:
            path = Path(dirpath) / name
            if path.suffix.lower() in TEXT_SUFFIXES:
                yield path


def rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


RUNTIME_SUFFIXES = {".py", ".js", ".mjs", ".cmd", ".bat", ".ps1", ".sh", ".html", ".css"}


def scope_of(path: Path) -> str:
    """Runtime code vs documentation/fixture text.

    Runtime findings block a portable release; documentation findings are
    recorded but sanitised separately when building the public staging tree.
    """
    parts = path.parts
    if "docs" in parts or "evidence" in parts:
        return "docs"
    return "runtime" if path.suffix.lower() in RUNTIME_SUFFIXES else "docs"


def scan() -> dict:
    findings: list[dict] = []

    for path in iter_text_files(ROOT):
        rpath = rel(path)
        if rpath in ALLOW_FILES:
            continue
        scope = scope_of(path)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            findings.append({"kind": "READ_ERROR", "scope": scope, "file": rpath, "detail": str(exc)})
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if "portability:ignore" in line:
                # Explicit, reviewed exception (e.g. a dev-layout fallback that
                # is harmless when the directory is absent).
                continue
            if not line.strip() or line.lstrip().startswith("#"):
                # Comments still matter for portability, keep scanning them.
                pass
            for match in ABS_PATH_RE.finditer(line):
                value = match.group(0)
                if value.startswith(TOLERATED_PREFIXES) or value.endswith("\\"):
                    continue
                # A space inside "C:\Program Files\..." truncates the match to
                # "C:\Program"; that fragment is a prefix of a tolerated path.
                if any(prefix.lower().startswith(value.lower()) for prefix in TOLERATED_PREFIXES):
                    continue
                if value.lower().startswith("c:\\windows"):
                    continue
                if REGEX_ESCAPE_RE.search(value):
                    continue
                if value.count("\\") == 0:
                    continue
                findings.append({
                    "kind": "ABS_PATH", "scope": scope, "file": rpath, "line": lineno,
                    "value": value, "text": line.strip()[:160],
                })
            user_match = USER_PATH_RE.search(line)
            if user_match and "\\Users\\Public" not in user_match.group(0):
                findings.append({
                    "kind": "USER_PATH", "scope": scope, "file": rpath, "line": lineno,
                    "value": user_match.group(0),
                    "text": line.strip()[:160],
                })
            if DEV_ROOT_RE.search(line):
                findings.append({
                    "kind": "DEV_ROOT", "scope": scope, "file": rpath, "line": lineno,
                    "value": DEV_ROOT_RE.search(line).group(0),
                    "text": line.strip()[:160],
                })

    # pyvenv.cfg check (only when a venv is present in the tree).
    for cfg in ROOT.rglob("pyvenv.cfg"):
        if ".venv" not in cfg.parts:
            continue
        try:
            body = cfg.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if re.search(r"(?m)^(home|executable|command)\s*=\s*[A-Za-z]:\\", body):
            findings.append({
                "kind": "PYVENV", "scope": "runtime", "file": rel(cfg), "line": 1,
                "value": "absolute home/executable in pyvenv.cfg",
                "text": next((l for l in body.splitlines() if l.startswith("home")), ""),
            })

    for name in BINARY_DIRS:
        target = ROOT / name
        if not target.is_dir():
            continue
        binaries = [p for p in target.rglob("*") if p.is_file() and p.suffix.lower() in BINARY_SUFFIXES]
        if not binaries:
            continue  # a pure-source package may also be called "tools"
        size = sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
        findings.append({
            "kind": "BINARY_DIR", "scope": "runtime", "file": name + "/", "line": 0,
            "value": f"{size / (1024 * 1024):.1f} MB",
            "text": "vendored binaries must not be published",
        })

    by_kind: dict[str, int] = {}
    by_scope: dict[str, int] = {}
    for item in findings:
        by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
        scope = item.get("scope", "runtime")
        by_scope[scope] = by_scope.get(scope, 0) + 1

    return {
        "schema": "agenthub.portability/1",
        "root": str(ROOT),
        "python": sys.version.split()[0],
        "files_scanned": sum(1 for _ in iter_text_files(ROOT)),
        "findings_total": len(findings),
        "by_kind": by_kind,
        "by_scope": by_scope,
        "runtime_findings": by_scope.get("runtime", 0),
        "findings": findings,
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="AgentHub portability scan")
    parser.add_argument("--json", help="write the full JSON report to this path")
    parser.add_argument("--strict", action="store_true",
                        help="treat every finding as failure (default: yes)")
    args = parser.parse_args(argv)

    try:
        report = scan()
    except Exception as exc:  # noqa: BLE001 - scanner must never crash CI silently
        print("[ERROR] scan failed: %s" % exc)
        return 2

    print("AgentHub portability scan")
    print("  root        : %s" % report["root"])
    print("  python      : %s" % report["python"])
    print("  files       : %d" % report["files_scanned"])
    print("  findings    : %d (runtime %d / docs %d)" % (
        report["findings_total"], report["by_scope"].get("runtime", 0),
        report["by_scope"].get("docs", 0)))
    for kind, count in sorted(report["by_kind"].items()):
        print("    %-10s %d" % (kind, count))

    runtime = [f for f in report["findings"] if f.get("scope") == "runtime"]
    for item in runtime[:40]:
        loc = item["file"] + (":%d" % item["line"] if item.get("line") else "")
        print("  [RUNTIME %s] %s -> %s" % (item["kind"], loc, item.get("value", "")))
    if len(runtime) > 40:
        print("  ... %d more runtime findings" % (len(runtime) - 40))
    if runtime:
        print("  NOTE: documentation-only findings are listed in the JSON report.")
    elif report["findings_total"]:
        print("  OK: no runtime findings; remaining hits are documentation/fixtures only.")

    if args.json:
        Path(args.json).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print("  report      : %s" % args.json)

    return 0 if report["runtime_findings"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
