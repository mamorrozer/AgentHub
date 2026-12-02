"""E02 project_probe: static project recognition and minimal dependency analysis.

Read-only. Never executes build/test commands from the scanned project.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

LANG_BY_EXT = {
    ".py": "python", ".pyw": "python", ".pyi": "python",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".jsx": "javascript",
    ".java": "java", ".go": "go", ".rs": "rust", ".cs": "csharp",
}
BUILD_FILES = {
    "pyproject.toml": "python", "setup.py": "python", "setup.cfg": "python",
    "requirements.txt": "python", "Pipfile": "python", "poetry.lock": "python",
    "CMakeLists.txt": "cmake", "Makefile": "make", "meson.build": "meson",
    "package.json": "node", "tsconfig.json": "typescript",
    "Cargo.toml": "rust", "go.mod": "go", "pom.xml": "java", "build.gradle": "java",
}
TEST_DIRS = ("tests", "test", "__tests__", "spec")
SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".agenthub_personal",
             "build", "dist", ".idea", ".vscode"}
MAX_SCAN_FILES = 20000
BIG_FILE_BYTES = 2 * 1024 * 1024


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _is_link(path: Path) -> bool:
    """符号链接或 Windows junction（两者都不能跟随）。"""
    try:
        if path.is_symlink():
            return True
        st = os.stat(path, follow_symlinks=False)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def _walk(root: Path):
    files, symlinks, truncated = [], [], False
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        linked = []
        for name in list(dirnames):
            p = Path(dirpath) / name
            if _is_link(p):
                symlinks.append(_rel(p, root))
                linked.append(name)
        for name in linked:
            dirnames.remove(name)
        for name in filenames:
            p = Path(dirpath) / name
            if _is_link(p):
                symlinks.append(_rel(p, root))
                continue
            files.append(p)
            if len(files) >= MAX_SCAN_FILES:
                truncated = True
                return files, symlinks, truncated
    return files, symlinks, truncated


def _tool(name: str) -> str:
    found = shutil.which(name)
    return found or "UNKNOWN"


def probe(root, big_file_bytes: int = BIG_FILE_BYTES) -> dict:
    root = Path(root).resolve()
    if not root.is_dir():
        return {"schema": "agenthub.project-probe/1", "root": str(root),
                "status": "BLOCKED", "reason": "ROOT_NOT_A_DIRECTORY",
                "languages": [], "build_systems": [], "commands": [], "warnings": ["路径不是目录"]}
    files, symlinks, truncated = _walk(root)
    languages, build_systems, big_files = {}, set(), []
    tests, readmes, entries, total_bytes = [], [], [], 0
    unknown_build = []
    for p in files:
        try:
            size = p.stat().st_size
        except OSError:
            continue
        total_bytes += size
        if size >= big_file_bytes:
            big_files.append({"path": _rel(p, root), "bytes": size})
        name = p.name
        if name in BUILD_FILES:
            build_systems.add(BUILD_FILES[name])
        elif name.lower().startswith(("readme",)):
            readmes.append(_rel(p, root))
        lang = LANG_BY_EXT.get(p.suffix.lower())
        if lang:
            languages[lang] = languages.get(lang, 0) + 1
            if p.suffix.lower() in (".py", ".js", ".mjs", ".c", ".cpp", ".ts"):
                entries.append(_rel(p, root))
        if p.suffix.lower() in (".mk", ".cmake", ".gradle") and name not in BUILD_FILES:
            unknown_build.append(_rel(p, root))
        if any(part in TEST_DIRS for part in p.parts):
            tests.append(_rel(p, root))
    if not build_systems and languages.get("python"):
        build_systems.add("python(implicit)")
    if not build_systems and languages.get("cpp"):
        build_systems.add("cpp(unknown-build)")
    minimal = []
    for candidate in sorted(build_systems):
        for fname, kind in BUILD_FILES.items():
            if kind == candidate and (root / fname).is_file():
                minimal.append(fname)
    minimal += readmes[:1]
    if tests:
        minimal.append(sorted(tests)[0])
    entries_sorted = sorted(entries, key=lambda s: (s.count("/"), len(s), s))
    minimal += entries_sorted[:3]
    minimal = list(dict.fromkeys(minimal))

    commands = []
    if languages.get("python"):
        py = _tool("python")
        has_tests = any(p.endswith(".py") and ("test" in Path(p).name.lower()) for p in tests)
        commands.append({
            "id": "python_unittest", "argv": ["python", "-m", "unittest", "discover", "-s", "tests", "-v"],
            "source": "tests/ 目录" if has_tests else "推测（发现测试文件）",
            "available": py != "UNKNOWN", "tool": py,
            "confidence": "HIGH" if has_tests else "MEDIUM",
        })
        commands.append({"id": "python_pytest", "argv": ["python", "-m", "pytest", "-q"],
                         "source": "pytest 约定", "available": _tool("pytest") != "UNKNOWN",
                         "tool": _tool("pytest"), "confidence": "MEDIUM"})
    if "cmake" in build_systems:
        commands.append({"id": "cmake_build", "argv": ["cmake", "-S", ".", "-B", "build"],
                         "source": "CMakeLists.txt", "available": _tool("cmake") != "UNKNOWN",
                         "tool": _tool("cmake"), "confidence": "HIGH"})
    if "node" in build_systems:
        pkg = root / "package.json"
        scripts = {}
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}
        except Exception:
            pass
        if "test" in scripts:
            commands.append({"id": "npm_test", "argv": ["npm", "test"], "source": "package.json scripts.test",
                             "available": _tool("npm") != "UNKNOWN", "tool": _tool("npm"),
                             "confidence": "HIGH"})
    warnings = []
    if not languages:
        warnings.append("NO_SOURCE_FILES")
    if not commands:
        warnings.append("NO_TEST_COMMAND_CANDIDATE")
    for cmd in commands:
        if not cmd["available"]:
            cmd["status"] = "BLOCKED"
            warnings.append("TOOL_MISSING:%s" % cmd["id"])
    if truncated:
        warnings.append("SCAN_TRUNCATED:%d" % MAX_SCAN_FILES)
    if symlinks:
        warnings.append("SYMLINKS_NOT_FOLLOWED:%d" % len(symlinks))
    if big_files:
        warnings.append("BIG_FILES:%d" % len(big_files))
    return {
        "schema": "agenthub.project-probe/1",
        "root": str(root),
        "status": "OK",
        "languages": [{"name": k, "files": v} for k, v in sorted(languages.items(), key=lambda kv: -kv[1])],
        "build_systems": sorted(build_systems),
        "readmes": readmes[:5],
        "test_files": tests[:20],
        "minimal_files": minimal,
        "large_files": sorted(big_files, key=lambda x: -x["bytes"])[:10],
        "symlinks": symlinks[:10],
        "unknown_build_files": unknown_build[:10],
        "commands": commands,
        "warnings": warnings,
        "facts": {
            "files_scanned": len(files),
            "bytes_scanned": total_bytes,
            "entry_candidates": entries_sorted[:5],
            "source": {k: "扩展名统计" for k in languages},
        },
        "note": "静态扫描；未执行任何构建/测试命令，未知构建需人工确认",
    }


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="AgentHub E02 static project probe")
    parser.add_argument("root")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--big-file-bytes", type=int, default=BIG_FILE_BYTES)
    args = parser.parse_args(argv)
    result = probe(args.root, big_file_bytes=args.big_file_bytes)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("ROOT", result["root"], "STATUS", result["status"])
        print("languages", ", ".join("%s(%d)" % (x["name"], x["files"]) for x in result["languages"]) or "-")
        print("build", ", ".join(result["build_systems"]) or "-")
        print("minimal", ", ".join(result["minimal_files"]) or "-")
        print("warnings", ", ".join(result["warnings"]) or "-")
    return 0 if result["status"] == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
