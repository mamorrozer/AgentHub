# -*- coding: utf-8 -*-
"""Project directory scanner and compact index builder."""
from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path
from typing import Any

from .schema import PROJECT_INDEX_SCHEMA

SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", ".venv", "venv", "env", "__pycache__",
    "node_modules", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "dist", "build", "runs", ".idea", ".vscode",
})
BUILD_CONFIG_NAMES = frozenset({
    "requirements.txt", "pyproject.toml", "setup.py", "setup.cfg",
    "package.json", "cmakelists.txt", "makefile", "cargo.toml",
    "meson.build", "go.mod", "pom.xml",
})
README_PATTERNS = ("readme", "goal.md", "contract.md")
_C_FUNC_RE = re.compile(
    r"^\s*(?:static\s+|inline\s+|extern\s+)?[A-Za-z_][A-Za-z0-9_\s\*]+\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^;]*\)\s*(?:\{|;)",
    re.MULTILINE,
)
_C_STRUCT_RE = re.compile(r"\b(?:struct|enum|typedef\s+struct)\s+([A-Za-z_][A-Za-z0-9_]*)", re.MULTILINE)


def _safe_read_text(path: Path, limit: int = 4096) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")[:limit]
    except OSError:
        return ""


def _parse_python_symbols(path: Path) -> dict[str, Any]:
    text = _safe_read_text(path, limit=65536)
    lines = len(text.splitlines())
    funcs: list[str] = []
    classes: list[str] = []
    imports: list[str] = []
    test_count = 0
    try:
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                funcs.append(node.name)
                if node.name.startswith("test_"):
                    test_count += 1
            elif isinstance(node, ast.AsyncFunctionDef):
                funcs.append(node.name)
            elif isinstance(node, ast.ClassDef):
                classes.append(node.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append(node.module.split(".")[0])
    except SyntaxError:
        pass
    return {
        "lines": lines,
        "functions": funcs[:30],
        "classes": classes[:20],
        "imports": sorted(set(imports))[:20],
        "test_count": test_count,
    }


def _parse_c_symbols(path: Path) -> dict[str, Any]:
    text = _safe_read_text(path, limit=65536)
    funcs = [m.group(1) for m in _C_FUNC_RE.finditer(text) if m.group(1) not in {"if", "for", "while", "switch"}]
    structs = [m.group(1) for m in _C_STRUCT_RE.finditer(text)]
    return {
        "lines": len(text.splitlines()),
        "functions": list(dict.fromkeys(funcs))[:30],
        "structs": list(dict.fromkeys(structs))[:20],
    }


def _parse_dependencies(path: Path) -> list[str]:
    name = path.name.lower()
    text = _safe_read_text(path, limit=16384)
    deps: list[str] = []
    if name == "requirements.txt":
        for raw in text.splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and not line.startswith("-"):
                deps.append(re.split(r"[<>=!~;\[]", line, maxsplit=1)[0].strip())
    elif name == "pyproject.toml":
        in_deps = False
        for raw in text.splitlines():
            s = raw.strip()
            if s.startswith("dependencies") and "=" in s:
                in_deps = True
                continue
            if in_deps:
                if s.startswith("]"):
                    in_deps = False
                else:
                    cleaned = s.strip("\",' ")
                    if cleaned and not cleaned.startswith("#"):
                        deps.append(re.split(r"[<>=!~;\[]", cleaned, maxsplit=1)[0].strip())
    elif name == "package.json":
        try:
            doc = json.loads(text)
            for key in ("dependencies", "devDependencies"):
                if isinstance(doc.get(key), dict):
                    deps.extend(doc[key].keys())
        except ValueError:
            pass
    elif name in {"cmakelists.txt", "makefile"}:
        for m in re.finditer(r"(?:find_package|target_link_libraries)\s*\(\s*([A-Za-z0-9_.-]+)", text):
            deps.append(m.group(1))
    elif name == "cargo.toml":
        in_deps = False
        for raw in text.splitlines():
            s = raw.strip()
            if s.startswith("["):
                in_deps = s.lower() in {"[dependencies]", "[dev-dependencies]"}
            elif in_deps and "=" in s and not s.startswith("#"):
                deps.append(s.split("=", 1)[0].strip())
    return list(dict.fromkeys(d for d in deps if d))[:40]


def _read_existing_state(project: Path) -> dict[str, Any]:
    state_file = project / ".agenthub_personal" / "state.json"
    if not state_file.is_file():
        return {"initialized": False, "steps": [], "goal": "", "budget": {}, "review": {}}
    try:
        doc = json.loads(state_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"initialized": True, "corrupted": True, "steps": [], "goal": ""}
    steps = []
    for s in doc.get("steps", []):
        steps.append({
            "step_id": s.get("step_id"),
            "title": s.get("title"),
            "agent": s.get("agent"),
            "role": s.get("role"),
            "status": s.get("status"),
            "depends_on": s.get("depends_on", []),
            "expected_artifacts": s.get("expected_artifacts", []),
            "error": s.get("error", ""),
            "reason_code": s.get("reason_code", ""),
        })
    return {
        "initialized": True,
        "goal": doc.get("goal", ""),
        "mode": doc.get("mode", ""),
        "config": doc.get("config", {}),
        "budget": doc.get("budget", {}),
        "review": doc.get("review", {}),
        "steps": steps,
    }


def scan_project(project_dir: str | Path, *, max_files: int = 200, max_depth: int = 5) -> dict[str, Any]:
    """Scan a project directory read-only and build a structured project index."""
    root = Path(project_dir).resolve()
    exists = root.is_dir()
    directory_tree: list[str] = []
    readme_excerpts: list[dict[str, str]] = []
    build_configs: list[str] = []
    dependencies: list[str] = []
    source_files: list[dict[str, Any]] = []
    test_files: list[dict[str, Any]] = []
    assets: list[str] = []
    languages: set[str] = set()

    if exists:
        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = Path(dirpath).relative_to(root)
            depth = len(rel_dir.parts)
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in SKIP_DIRS
                and not (rel_dir.parts == (".agenthub_personal",) and d == "antigravity")
                and depth < max_depth
            )
            for fname in sorted(filenames):
                if len(directory_tree) >= max_files:
                    break
                fpath = Path(dirpath) / fname
                rel = fpath.relative_to(root).as_posix()
                if rel.startswith(".agenthub_personal/") and fname != "state.json":
                    continue
                directory_tree.append(rel)
                lower = fname.lower()
                ext = fpath.suffix.lower()

                if lower in BUILD_CONFIG_NAMES:
                    build_configs.append(rel)
                    dependencies.extend(_parse_dependencies(fpath))

                if any(pat in lower for pat in README_PATTERNS) or (
                    rel.startswith("docs/") and ext in {".md", ".txt"}
                ):
                    excerpt = _safe_read_text(fpath, limit=1500).strip()
                    if excerpt:
                        readme_excerpts.append({"path": rel, "excerpt": excerpt})

                if rel.startswith("assets/") or rel.startswith("docs/"):
                    assets.append(rel)

                is_test = (
                    rel.startswith("tests/")
                    or "/tests/" in f"/{rel}"
                    or lower.startswith("test_")
                    or lower.endswith("_test.py")
                )
                if ext == ".py":
                    languages.add("python")
                    sym = _parse_python_symbols(fpath)
                    entry = {"path": rel, "language": "python", **sym}
                    if is_test:
                        test_files.append(entry)
                    else:
                        source_files.append(entry)
                elif ext in {".c", ".h", ".cpp", ".hpp"}:
                    languages.add("c_cpp")
                    sym = _parse_c_symbols(fpath)
                    entry = {"path": rel, "language": "c_cpp", **sym}
                    if is_test:
                        test_files.append(entry)
                    else:
                        source_files.append(entry)
                elif ext in {".js", ".ts"}:
                    languages.add("js_ts")
                    entry = {"path": rel, "language": "js_ts", "lines": len(_safe_read_text(fpath, 32768).splitlines())}
                    if is_test:
                        test_files.append(entry)
                    else:
                        source_files.append(entry)

    existing_state = _read_existing_state(root) if exists else {"initialized": False, "steps": []}
    all_text = " ".join(
        [r["excerpt"].lower() for r in readme_excerpts]
        + [p.lower() for p in directory_tree]
    )
    has_protocol_docs = any(
        kw in all_text for kw in ("protocol", "uart", "spi", "i2c", "can", "modbus", "crc", "frame", "协议", "帧")
    )
    has_ai_code = any(
        kw in all_text for kw in ("onnx", "tflite", "quantiz", "tensor", "inference", "npu", "k230", "量化", "推理")
    )
    completed_steps = [s["step_id"] for s in existing_state.get("steps", []) if s.get("status") == "COMPLETED"]
    failed_steps = [
        s["step_id"] for s in existing_state.get("steps", [])
        if s.get("status") in {"FAILED", "BLOCKED", "UNCERTAIN", "CANCELLED"}
    ]

    return {
        "schema": PROJECT_INDEX_SCHEMA,
        "project_dir": str(root),
        "exists": exists,
        "directory_tree": directory_tree,
        "readme_excerpts": readme_excerpts[:8],
        "build_configs": build_configs,
        "dependencies": list(dict.fromkeys(dependencies))[:40],
        "source_files": source_files[:40],
        "test_files": test_files[:40],
        "assets": assets[:30],
        "existing_state": existing_state,
        "signals": {
            "is_empty_project": len(source_files) == 0 and len(test_files) == 0 and len(build_configs) == 0,
            "languages": sorted(languages),
            "has_tests": len(test_files) > 0,
            "has_readme": len(readme_excerpts) > 0,
            "has_protocol_docs": has_protocol_docs,
            "has_embedded_code": "c_cpp" in languages or has_protocol_docs,
            "has_ai_model_code": has_ai_code,
            "has_existing_state": bool(existing_state.get("initialized")),
            "completed_steps": completed_steps,
            "failed_steps": failed_steps,
            "source_count": len(source_files),
            "test_count": len(test_files),
        },
    }


def compact_index_for_prompt(index: dict[str, Any], max_chars: int = 5500) -> dict[str, Any]:
    """Return a token-efficient project index summary for planner & worker prompts."""
    compact = {
        "schema": index.get("schema", PROJECT_INDEX_SCHEMA),
        "project_dir": index.get("project_dir"),
        "signals": index.get("signals", {}),
        "build_configs": index.get("build_configs", []),
        "dependencies": index.get("dependencies", [])[:20],
        "source_files": [
            {
                "path": s["path"],
                "language": s.get("language"),
                "lines": s.get("lines"),
                "functions": s.get("functions", [])[:12],
                "classes": s.get("classes", [])[:8],
            }
            for s in index.get("source_files", [])[:15]
        ],
        "test_files": [
            {"path": t["path"], "test_count": t.get("test_count", 0), "lines": t.get("lines")}
            for t in index.get("test_files", [])[:15]
        ],
        "assets": index.get("assets", [])[:15],
        "readme_excerpts": [
            {"path": r["path"], "excerpt": r["excerpt"][:500]}
            for r in index.get("readme_excerpts", [])[:3]
        ],
        "existing_state_summary": {
            "initialized": (index.get("existing_state") or {}).get("initialized", False),
            "goal": (index.get("existing_state") or {}).get("goal", ""),
            "steps": [
                {"step_id": s.get("step_id"), "status": s.get("status"), "role": s.get("role")}
                for s in (index.get("existing_state") or {}).get("steps", [])
            ],
        },
    }
    serialized = json.dumps(compact, ensure_ascii=False)
    if len(serialized) > max_chars:
        compact["readme_excerpts"] = [
            {"path": r["path"], "excerpt": r["excerpt"][:200]}
            for r in compact["readme_excerpts"][:2]
        ]
    return compact
