"""V1.4 追加的本地确定性角色（不依赖任何模型）。

只做两类"事实清点"，不生成业务内容，也不声称任何模型结论：

  * ``analyze``      — 目录/扩展名/入口/测试/TODO 清点 → results/project_analysis.json
  * ``import_audit`` — 按 inputs/import_manifest.json 复核导入文件哈希 → results/import_audit.json

这两个角色让"导入外部工程"这条链路可以纯离线跑完，而不需要真的让模型去读一个陌生仓库。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".agenthub_personal",
             "runs", ".mypy_cache", ".pytest_cache", "dist", "build"}
TEXT_EXT = {".py", ".md", ".txt", ".json", ".toml", ".cfg", ".ini", ".yml", ".yaml",
            ".html", ".css", ".js", ".ts", ".c", ".h", ".cpp", ".rs", ".go", ".java"}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def role_analyze(project: Path) -> dict:
    ext_counts, dirs, entries, tests_hit, todos = {}, set(), [], [], []
    files = total = 0
    for root, subdirs, names in os.walk(project):
        subdirs[:] = [d for d in subdirs if d not in SKIP_DIRS]
        rel_root = Path(root).relative_to(project)
        if rel_root.parts:
            dirs.add(rel_root.parts[0])
        for name in names:
            files += 1
            path = Path(root, name)
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            total += size
            suffix = path.suffix.lower()
            ext_counts[suffix or "(no ext)"] = ext_counts.get(suffix or "(no ext)", 0) + 1
            rel = str(Path(rel_root, name)).replace(os.sep, "/")
            if name.startswith("test_") or rel_root.parts[:1] == ("tests",):
                tests_hit.append(rel)
            if suffix == ".py" and name in ("main.py", "app.py", "cli.py", "__main__.py"):
                entries.append(rel)
            if size < 512 * 1024 and suffix in TEXT_EXT and len(todos) < 40:
                try:
                    body = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    body = ""
                for idx, line in enumerate(body.splitlines(), start=1):
                    if "TODO" in line or "FIXME" in line:
                        todos.append({"path": rel, "line": idx, "text": line.strip()[:120]})
        if files > 5000:
            break
    payload = {
        "schema": "agenthub.v14.project-analysis/1",
        "project": str(project),
        "files": files,
        "bytes": total,
        "top_dirs": sorted(dirs)[:20],
        "extensions": dict(sorted(ext_counts.items(), key=lambda kv: kv[1], reverse=True)[:12]),
        "entry_candidates": entries[:10],
        "tests": tests_hit[:30],
        "test_count": len(tests_hit),
        "todos": todos[:20],
        "note": "纯确定性清点，不含任何模型判断；truncated 表示文件数超过 5000 提前停止。",
        "truncated": files > 5000,
    }
    path = project / "results" / "project_analysis.json"
    _write(path, payload)
    return {"status": "RESULT_READY", "artifacts": ["results/project_analysis.json"]}


def role_import_audit(project: Path) -> dict:
    manifest_path = project / "inputs" / "import_manifest.json"
    if not manifest_path.is_file():
        return {"status": "REJECTED", "reason_code": "IMPORT_MANIFEST_MISSING"}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    checks = []
    for item in manifest.get("files") or []:
        rel = str(item.get("path") or "")
        path = project / rel
        exists = path.is_file()
        actual = _sha256(path) if exists else ""
        expected = str(item.get("sha256") or "")
        checks.append({"path": rel, "exists": exists, "expected_sha256": expected,
                       "actual_sha256": actual, "sha_match": bool(exists and expected and actual == expected)})
    payload = {
        "schema": "agenthub.v14.import-audit/1",
        "source_project": manifest.get("source_project", "UNKNOWN"),
        "imported_at": manifest.get("imported_at", ""),
        "checks": checks,
        "checked": len(checks),
        "matched": sum(1 for c in checks if c["sha_match"]),
        "all_match": all(c["sha_match"] for c in checks) and bool(checks),
        "note": "只核验导入文件与清单里的 SHA-256；不执行、不修改这些文件。",
    }
    _write(project / "results" / "import_audit.json", payload)
    ok = payload["all_match"]
    return {"status": "RESULT_READY" if ok else "REJECTED",
            "reason_code": "IMPORT_AUDIT_OK" if ok else "IMPORT_AUDIT_MISMATCH",
            "artifacts": ["results/import_audit.json"]}


EXTRA_ROLES = {
    "analyze": role_analyze,
    "import_audit": role_import_audit,
}
