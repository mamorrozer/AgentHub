"""Portability scanner for the AgentHub source tree (P03, AB02 increment).

Standard library only. Run from the repository root:

    python scripts/portability_scan.py                 # human summary + report
    python scripts/portability_scan.py --json out.json
    python scripts/portability_scan.py --mode package  # a staged release tree

What it flags

  MACHINE_PATH   a path that points at a developer machine, grouped by class:
                 AUTHOR_DEV_ROOT / INTERNAL_PROJECT_ROOT / AUTHOR_TOOLCHAIN /
                 USER_PATH
  PYVENV         ``pyvenv.cfg`` that still carries a build-machine ``home``
  BINARY_DIR     an unexpected vendored binary directory (``.venv``, ``.deps``)

Rules

* A hit is **acknowledged** only by ``portability:ignore: <reason>`` (or the
  legacy ``portability:ignore <reason>``) on the
  same line; a bare marker without a reason is still a finding.
* A hit inside a path the release policy already excludes from the package
  (internal reports, runtime state) is reported as ``excluded`` and does not
  block a source-tree scan.  In ``--mode package`` nothing may be excluded any
  more: excluded content in a staged tree is itself a violation.
* Vendored upstream code (``node_modules``, ``wheels``) is not scanned for
  machine paths; it is covered by the hash allowlist in ``release_guard``.

Exit codes: 0 = no blocking findings, 1 = blocking findings, 2 = scan error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TEXT_SUFFIXES = {
    ".py", ".js", ".mjs", ".cjs", ".css", ".html", ".json", ".md", ".txt",
    ".cmd", ".bat", ".ps1", ".sh", ".yml", ".yaml", ".toml", ".cfg", ".ini",
}

SKIP_DIR_NAMES = {
    ".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "projects", "evidence", "runs", "state",
    ".deps", "wheels",
}

# (literal path fragment, class).  Compared case-insensitively after the line
# has been un-escaped (JSON doubles the backslashes, source code does not).
MACHINE_TOKENS = (
    ("D:\\AI\\", "AUTHOR_DEV_ROOT"),  # portability:ignore: scanner token table entry
    ("D:\\AgentHub", "INTERNAL_PROJECT_ROOT"),  # portability:ignore: scanner token table entry
    ("D:\\npm-global", "AUTHOR_TOOLCHAIN"),  # portability:ignore: scanner token table entry
    ("D:\\ISO", "AUTHOR_TOOLCHAIN"),  # portability:ignore: scanner token table entry
    ("D:\\工具", "AUTHOR_TOOLCHAIN"),  # portability:ignore: scanner token table entry
    ("D:\\CST", "AUTHOR_TOOLCHAIN"),  # portability:ignore: scanner token table entry
    ("D:\\VMware", "AUTHOR_TOOLCHAIN"),  # portability:ignore: scanner token table entry
    ("D:\\mingw64", "AUTHOR_TOOLCHAIN"),  # portability:ignore: scanner token table entry
    ("C:\\Python312", "AUTHOR_TOOLCHAIN"),  # portability:ignore: scanner token table entry
    ("C:\\mingw810", "AUTHOR_TOOLCHAIN"),  # portability:ignore: scanner token table entry
    ("C:\\codex", "AUTHOR_TOOLCHAIN"),  # portability:ignore: scanner token table entry
)

USER_PATH_RE = re.compile(r"(?i)([A-Za-z]:\\Users\\)([^\\\s\"'<>|:*?]+)")
IGNORE_RE = re.compile(r"portability:ignore(?::|\s)\s*(.*)")

# Vendored/upstream code is checked by hash, not by machine-path grep.
VENDOR_DIR_NAMES = {"node_modules", "wheels"}
UNEXPECTED_BINARY_DIRS = {".venv", "venv", ".deps"}
BINARY_SUFFIXES = {".exe", ".dll", ".pyd", ".so", ".dylib", ".node", ".msi", ".zip", ".7z"}


def iter_text_files(root: Path, *, skip_root_dirs=()):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES
                      and not (Path(dirpath) == root and d in skip_root_dirs)]
        for name in filenames:
            path = Path(dirpath) / name
            if path.suffix.lower() in TEXT_SUFFIXES:
                yield path


def rel(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def scope_of(path: Path) -> str:
    """runtime vs docs; only runtime hits used to block a release."""
    parts = {part.lower() for part in path.parts}
    if "docs" in parts or "evidence" in parts or path.suffix.lower() in {".md", ".txt"}:
        return "docs"
    return "runtime"


def unescape(line: str) -> str:
    return line.replace("\\\\", "\\")


def is_excluded(rel_path: str, deny_paths, deny_prefixes) -> bool:
    if rel_path in deny_paths:
        return True
    for prefix in deny_prefixes:
        prefix = prefix.rstrip("/")
        if rel_path == prefix or rel_path.startswith(prefix + "/"):
            return True
    return False


def machine_hits(line: str) -> list[tuple[str, str]]:
    """Return (class, token) pairs for one line, de-duplicated."""
    hits: list[tuple[str, str]] = []
    probe = unescape(line)
    probes = (probe, probe.replace("/", "\\"))
    seen = set()
    for text in probes:
        low = text.lower()
        for token, klass in MACHINE_TOKENS:
            if token.lower() in low and (klass, token) not in seen:
                seen.add((klass, token))
                hits.append((klass, token))
        for match in USER_PATH_RE.finditer(text):
            user = match.group(2)
            if user.lower() == "public":
                continue
            key = ("USER_PATH", "C:\\Users\\" + user)
            if key not in seen:
                seen.add(key)
                hits.append(key)
    return hits


def scan_tree(root: Path, *, mode: str = "tree", deny_paths=(), deny_prefixes=(),
              exclude_fn=None) -> dict:
    """Scan ``root``.

    ``deny_*`` describe what the release policy excludes; ``exclude_fn`` lets
    the caller supply the full policy predicate instead.  A hit inside excluded
    material is reported but does not block a *tree* scan, because internal
    evidence is allowed to live in the repository.  In ``package`` mode nothing
    may be excluded any more.
    """
    deny_paths = {p.strip("/") for p in deny_paths or ()}
    deny_prefixes = tuple(p.strip("/") for p in deny_prefixes or ())

    def excluded_path(rel_path: str) -> bool:
        if exclude_fn is not None:
            return bool(exclude_fn(rel_path))
        return is_excluded(rel_path, deny_paths, deny_prefixes)

    findings: list[dict] = []
    scanned = 0

    # Worktree-local acceptance keeps disposable apps, data and deliberately
    # broken link fixtures here. The release already excludes root runtime/.
    # Package scans must still inspect it if it was accidentally shipped.
    skip_root_dirs = {"runtime"} if mode == "tree" else set()
    for path in iter_text_files(root, skip_root_dirs=skip_root_dirs):
        scanned += 1
        rel_path = rel(root, path)
        # Classify files within the scanned tree.  Using the absolute path
        # lets an ancestor directory named "evidence" incorrectly turn every
        # temporary runtime fixture into documentation.
        scope = scope_of(Path(rel_path))
        excluded = excluded_path(rel_path)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:  # pragma: no cover - unreadable file
            findings.append({"kind": "READ_ERROR", "scope": scope, "file": rel_path,
                             "detail": str(exc), "blocking": True})
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if "portability:ignore" in line:
                marker = IGNORE_RE.search(line)
                reason = (marker.group(1) or "").strip() if marker else ""
                if reason:
                    acknowledged = True
                else:
                    acknowledged = False
            else:
                acknowledged = False
                reason = ""
            for klass, token in machine_hits(line):
                if klass == "USER_PATH":
                    display = token.split("\\")[-1]
                    token_text = "C:\\Users\\<%s>" % display
                else:
                    token_text = token
                blocking = (not acknowledged) and (mode == "package" or not excluded)
                findings.append({
                    "kind": "MACHINE_PATH", "scope": scope, "file": rel_path, "line": lineno,
                    "class": klass, "token": token_text, "text": line.strip()[:160],
                    "acknowledged": acknowledged, "ignore_reason": reason,
                    "excluded": excluded, "blocking": blocking,
                })

    for name in UNEXPECTED_BINARY_DIRS:
        target = root / name
        if not target.is_dir():
            continue
        binaries = [p for p in target.rglob("*") if p.is_file()
                    and p.suffix.lower() in BINARY_SUFFIXES]
        findings.append({
            "kind": "BINARY_DIR", "scope": "runtime", "file": name + "/", "line": 0,
            "class": "VENDORED_BINARY",
            "blocking": mode == "package" or not excluded_path(name + "/"),
            "detail": "%d binary files must not be published" % len(binaries),
        })

    if mode == "tree":
        configs = (cfg for entry in root.iterdir()
                   if entry.name not in skip_root_dirs and not entry.is_symlink()
                   and not (getattr(entry.lstat(), "st_file_attributes", 0)
                            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
                   and entry.is_dir()
                   for cfg in entry.rglob("pyvenv.cfg"))
    else:
        configs = root.rglob("pyvenv.cfg")
    for cfg in configs:
        if ".venv" not in cfg.parts:
            continue
        try:
            body = cfg.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if re.search(r"(?m)^(home|executable|command)\s*=\s*[A-Za-z]:\\", body):
            cfg_rel = rel(root, cfg)
            findings.append({
                "kind": "PYVENV", "scope": "runtime", "file": cfg_rel, "line": 1,
                "class": "BUILD_MACHINE_VENV",
                "blocking": mode == "package" or not excluded_path(cfg_rel),
                "detail": "pyvenv.cfg carries an absolute build-machine home",
            })

    by_class: dict[str, int] = {}
    by_scope: dict[str, int] = {}
    for item in findings:
        by_class[item.get("class", item["kind"])] = by_class.get(item.get("class", item["kind"]), 0) + 1
        by_scope[item["scope"]] = by_scope.get(item["scope"], 0) + 1

    blocking = [f for f in findings if f.get("blocking")]
    return {
        "schema": "agenthub.portability/2",
        "root": str(root),
        "mode": mode,
        "skipped_runtime_root": mode == "tree" and (root / "runtime").is_dir(),
        "python": sys.version.split()[0],
        "files_scanned": scanned,
        "findings_total": len(findings),
        "blocking_total": len(blocking),
        "acknowledged_total": sum(1 for f in findings if f.get("acknowledged")),
        "excluded_total": sum(1 for f in findings if f.get("excluded")),
        "by_class": by_class,
        "by_scope": by_scope,
        "findings": findings,
        "ok": not blocking,
    }


def _summary(report: dict) -> str:
    lines = [
        "AgentHub portability scan",
        "  root        : %s" % report["root"],
        "  mode        : %s" % report["mode"],
        "  python      : %s" % report["python"],
        "  files       : %d" % report["files_scanned"],
        "  findings    : %d (blocking %d / acknowledged %d / excluded %d)" % (
            report["findings_total"], report["blocking_total"],
            report["acknowledged_total"], report["excluded_total"]),
    ]
    for klass, count in sorted(report["by_class"].items()):
        lines.append("    %-22s %d" % (klass, count))
    for item in [f for f in report["findings"] if f.get("blocking")][:40]:
        loc = item["file"] + (":%d" % item["line"] if item.get("line") else "")
        lines.append("  [BLOCKING %s] %s -> %s" % (
            item.get("class", item["kind"]), loc, item.get("token", item.get("detail", ""))))
    if report["blocking_total"] > 40:
        lines.append("  ... %d more blocking findings" % (report["blocking_total"] - 40))
    if not report["blocking_total"]:
        lines.append("  OK: no blocking machine-path findings.")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="AgentHub portability scan")
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--json", help="write the full JSON report to this path")
    parser.add_argument("--mode", default="tree", choices=["tree", "package"],
                        help="package = staged release tree; excluded paths become violations")
    parser.add_argument("--deny-list", help="JSON file with {\"deny_paths\": [...], \"deny_prefixes\": [...]}")
    parser.add_argument("--strict", action="store_true",
                        help="kept for compatibility: blocking findings already fail the run")
    args = parser.parse_args(argv)

    deny_paths, deny_prefixes = [], []
    if args.deny_list:
        doc = json.loads(Path(args.deny_list).read_text(encoding="utf-8"))
        deny_paths = doc.get("deny_paths") or []
        deny_prefixes = doc.get("deny_prefixes") or []

    try:
        report = scan_tree(Path(args.root), mode=args.mode,
                           deny_paths=deny_paths, deny_prefixes=deny_prefixes)
    except Exception as exc:  # noqa: BLE001 - scanner must never crash CI silently
        print("[ERROR] scan failed: %s" % exc)
        return 2

    print(_summary(report))
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                   encoding="utf-8")
        print("  report      : %s" % args.json)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
