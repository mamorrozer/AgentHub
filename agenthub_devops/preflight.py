# -*- coding: utf-8 -*-
"""Pre-release exclusion check: sources, dependencies, runtime data, credentials.

S09 treats a release payload as untrusted until proven otherwise.  The scan is
name-based *and* content-based, and it never reads a credential value into a
report — only the path, the rule and a redacted match.
"""
from __future__ import annotations

import re
from pathlib import Path

from agenthub_devops import util

SCHEMA = "s09.preflight/1"

CREDENTIAL_NAMES = {
    ".env", ".env.local", ".env.production", "credentials.json", "secrets.json",
    "id_rsa", "id_ed25519", "id_dsa", "auth.json", "cookies.txt", ".netrc",
    "token.txt", "access_token.json", "service-account.json",
}
CREDENTIAL_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".jks", ".keystore")
CREDENTIAL_PATTERNS = (
    ("openai_key", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}")),
    ("aws_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("password_assignment", re.compile(r"(?i)(password|passwd|secret)\s*=\s*['\"][^'\"]{6,}['\"]")),
)
RUNTIME_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".log", ".pid", ".tmp", ".bak")
RUNTIME_DIRS = ("var", "runtime", "state", "results", "evidence", ".agenthub_personal",
                "logs", "cache")
DEPENDENCY_DIRS = ("node_modules", ".venv", "venv", "site-packages", "wheels",
                   "dist", "build", "__pycache__", ".pytest_cache", ".mypy_cache")
DEPENDENCY_SUFFIXES = (".whl", ".pyc", ".egg-info")
ALLOWED_METADATA = {".writer.json", "BUILD_INFO.json", "SHA256SUMS", "MERGE_PLAN.md"}
TEXT_SUFFIXES = (".py", ".md", ".json", ".txt", ".yaml", ".yml", ".ini", ".cfg",
                 ".toml", ".sh", ".cmd", ".ps1", ".js", ".html", ".css", ".diff")
MAX_SCAN_BYTES = 1024 * 1024


def _redact(value: str) -> str:
    if len(value) <= 8:
        return "***"
    return value[:4] + "…" + value[-2:]


def _classify(rel: str, path: Path) -> dict | None:
    name = path.name.lower()
    parts = rel.split("/")
    if rel in ALLOWED_METADATA:
        return None
    if name in CREDENTIAL_NAMES or name.endswith(CREDENTIAL_SUFFIXES):
        return {"category": "credential", "rule": "credential-name",
                "path": rel, "detail": "凭据类文件名，必须排除"}
    if any(part in DEPENDENCY_DIRS for part in parts):
        return {"category": "dependency", "rule": "dependency-dir",
                "path": rel, "detail": "依赖/缓存目录，不进发行包"}
    if name.endswith(DEPENDENCY_SUFFIXES):
        return {"category": "dependency", "rule": "dependency-file",
                "path": rel, "detail": "构建/依赖产物，不进发行包"}
    if any(part in RUNTIME_DIRS for part in parts[:-1]):
        return {"category": "runtime", "rule": "runtime-dir",
                "path": rel, "detail": "运行数据目录，不进发行包"}
    if name.endswith(RUNTIME_SUFFIXES):
        return {"category": "runtime", "rule": "runtime-file",
                "path": rel, "detail": "运行数据文件，不进发行包"}
    return None


def _scan_content(rel: str, path: Path) -> list:
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return []
    try:
        if path.stat().st_size > MAX_SCAN_BYTES:
            return []
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    rows = []
    for rule, pattern in CREDENTIAL_PATTERNS:
        for match in pattern.finditer(text):
            rows.append({"category": "credential", "rule": "content:" + rule,
                         "path": rel,
                         "detail": "疑似凭据（已脱敏 %s）" % _redact(match.group(0))})
            break
    return rows


def scan(directory) -> dict:
    directory = Path(directory).resolve()
    if not directory.is_dir():
        return {"schema": "s09.preflight-target/1", "path": str(directory),
                "exists": False, "ok": False,
                "findings": [{"category": "missing", "path": "",
                              "detail": "target directory does not exist"}]}
    findings = []
    scanned = 0
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(directory).as_posix()
        scanned += 1
        row = _classify(rel, path)
        if row:
            findings.append(row)
        findings.extend(_scan_content(rel, path))
    by_category = {}
    for row in findings:
        by_category[row["category"]] = by_category.get(row["category"], 0) + 1
    return {"schema": "s09.preflight-target/1", "path": str(directory),
            "exists": True, "files_scanned": scanned,
            "findings": findings, "counts": by_category,
            "ok": not findings, "checked_at": util.now()}


def run(root, targets: list, *, write: bool = True) -> dict:
    root = Path(root).resolve()
    rows = []
    for target in targets:
        path = Path(target)
        if not path.is_absolute():
            path = root / path
        rows.append(scan(path))
    doc = {"schema": SCHEMA, "targets": rows, "ok": all(row["ok"] for row in rows),
           "checked_at": util.now(),
           "policy": ["凭据文件名与疑似凭据内容一律拒绝",
                      "依赖目录/构建产物不进发行包",
                      "运行数据（数据库/日志/var/state）不进发行包"]}
    if write:
        util.write_json(root / "preflight" / "preflight_report.json", doc)
        util.write_text(root / "preflight" / "PREFLIGHT.md", render_markdown(doc))
    return doc


def render_markdown(doc: dict) -> str:
    lines = ["# 发行前排除检查", "",
             "总体结果: **%s**" % ("通过" if doc["ok"] else "未通过"), ""]
    for row in doc["targets"]:
        lines += ["## %s" % row["path"], "",
                  "扫描文件 %s，问题 %s" % (row.get("files_scanned", 0),
                                          len(row.get("findings") or [])), ""]
        if not row.get("findings"):
            lines += ["- 无", ""]
            continue
        lines += ["| 类别 | 规则 | 路径 | 说明 |", "| --- | --- | --- | --- |"]
        for finding in row["findings"][:40]:
            lines.append("| %s | `%s` | `%s` | %s |" % (
                finding.get("category"), finding.get("rule"),
                finding.get("path"), finding.get("detail")))
        if len(row["findings"]) > 40:
            lines.append("| … | | | 其余 %d 项见 JSON |" % (len(row["findings"]) - 40))
        lines.append("")
    return "\n".join(lines)


def gate(root) -> dict:
    doc = util.read_json(Path(root) / "preflight" / "preflight_report.json", {})
    return {"ok": bool(doc.get("ok")), "targets": len(doc.get("targets") or []),
            "at": doc.get("checked_at")}
