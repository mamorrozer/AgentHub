# -*- coding: utf-8 -*-
"""Read-only stack, build, test, README and Git detection.

No detector executes a project command.  Every conclusion carries the file
paths that produced it, and a low-signal repository is allowed to stay
``unknown`` instead of being guessed into a stack.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterable

LANG_EXT = {
    ".py": "Python", ".pyi": "Python",
    ".c": "C", ".h": "C/C++ header",
    ".cc": "C++", ".cpp": "C++", ".cxx": "C++", ".hpp": "C++ header",
    ".hh": "C++ header", ".hxx": "C++ header",
    ".cs": "C#", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".jsx": "JavaScript",
    ".rs": "Rust", ".go": "Go", ".java": "Java", ".kt": "Kotlin",
    ".sh": "Shell", ".ps1": "PowerShell", ".lua": "Lua", ".m": "Objective-C",
    ".swift": "Swift", ".rb": "Ruby", ".php": "PHP", ".sql": "SQL",
    ".ino": "Arduino",
}

STACK_LABELS = {
    "python": "Python 工程",
    "cpp": "C/C++ 工程",
    "embedded": "嵌入式工程",
    "docs": "文档工程",
    "mixed": "多栈工程",
    "unknown": "未识别",
}

EMBEDDED_MARKERS = {
    "platformio.ini": "PlatformIO",
    "sdkconfig": "ESP-IDF",
    "sdkconfig.defaults": "ESP-IDF",
    "prj.conf": "Zephyr",
    "west.yml": "Zephyr west",
    "FreeRTOSConfig.h": "FreeRTOS",
    "rtconfig.h": "RT-Thread",
    "mbed_app.json": "Mbed OS",
    "CMakePresets.json": "CMake presets",
}
EMBEDDED_SUFFIX = {".ioc": "STM32CubeMX", ".uvprojx": "Keil MDK",
                   ".uvproj": "Keil MDK", ".ewp": "IAR EWARM",
                   ".eww": "IAR EWARM", ".ld": "linker script",
                   ".sct": "Keil scatter file", ".icf": "IAR linker config"}

BUILD_FILES = {
    "pyproject.toml": ("python", "PEP 621 / setuptools / poetry"),
    "setup.py": ("python", "setuptools"),
    "setup.cfg": ("python", "setuptools"),
    "requirements.txt": ("python", "pip requirements"),
    "requirements-dev.txt": ("python", "pip requirements"),
    "Pipfile": ("python", "Pipenv"),
    "poetry.lock": ("python", "Poetry lock"),
    "tox.ini": ("python", "tox"),
    "CMakeLists.txt": ("cmake", "CMake"),
    "Makefile": ("make", "Make"),
    "GNUmakefile": ("make", "GNU Make"),
    "meson.build": ("meson", "Meson"),
    "conanfile.txt": ("conan", "Conan"),
    "conanfile.py": ("conan", "Conan"),
    "vcpkg.json": ("vcpkg", "vcpkg"),
    "compile_commands.json": ("cmake", "compilation database"),
    "platformio.ini": ("platformio", "PlatformIO"),
    "package.json": ("npm", "npm"),
    "Cargo.toml": ("cargo", "Cargo"),
    "go.mod": ("go", "Go modules"),
    "build.gradle": ("gradle", "Gradle"),
    "pom.xml": ("maven", "Maven"),
    "mkdocs.yml": ("mkdocs", "MkDocs"),
    "book.toml": ("mdbook", "mdBook"),
}

TEST_MARKERS = {
    "pytest.ini": "pytest",
    "conftest.py": "pytest/conftest",
    "tox.ini": "tox",
    "noxfile.py": "nox",
    "phpunit.xml": "PHPUnit",
    "jest.config.js": "Jest",
    "vitest.config.ts": "Vitest",
}


def _present(files: list[str], name: str) -> bool:
    return name in files or name.lower() in {f.lower() for f in files}


def _suffix(files: Iterable[str], suffix: str) -> list[str]:
    suffix = suffix.lower()
    return [f for f in files if f.lower().endswith(suffix)]


def detect_stack(files: list[str], texts: dict[str, str], root: Path) -> dict:
    py = _suffix(files, ".py")
    c = _suffix(files, ".c")
    cpp = [f for f in files if f.lower().endswith((".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx"))]
    h = _suffix(files, ".h")
    md = [f for f in files if f.lower().endswith((".md", ".rst", ".txt"))]
    docs_dir = any(f.lower().startswith(("docs/", "doc/")) for f in files)
    score = {"python": 0, "cpp": 0, "embedded": 0, "docs": 0}
    evidence: dict[str, list[dict]] = {k: [] for k in score}

    def add(stack: str, weight: int, path: str, kind: str, note: str = "") -> None:
        score[stack] += weight
        evidence[stack].append({"path": path, "kind": kind, "weight": weight,
                                "note": note})

    for name, (kind, label) in BUILD_FILES.items():
        if _present(files, name):
            target = "python" if kind == "python" else (
                "docs" if kind in ("mkdocs", "mdbook") else "cpp")
            weight = 45 if name in ("pyproject.toml", "CMakeLists.txt") else 25
            add(target, weight, name, "build", label)
    for marker, label in EMBEDDED_MARKERS.items():
        if _present(files, marker):
            add("embedded", 45, marker, "toolchain", label)
    for file in files:
        suffix = Path(file).suffix.lower()
        if suffix in EMBEDDED_SUFFIX:
            add("embedded", 30, file, "toolchain", EMBEDDED_SUFFIX[suffix])
    for file in py[:30]:
        add("python", 4, file, "source", "Python source")
        if file.startswith("tests/") or file.split("/")[-1].startswith("test_"):
            add("python", 6, file, "test", "Python test")
    for file in c[:30]:
        add("cpp", 4, file, "source", "C source")
    for file in cpp[:30]:
        add("cpp", 4, file, "source", "C/C++ source")
    for file in h[:20]:
        add("cpp", 2, file, "source", "C header")
    for file in md[:20]:
        if not file.lower().startswith(("build/", "dist/", "node_modules/")):
            add("docs", 4, file, "docs", "prose document")
    if docs_dir:
        add("docs", 10, "docs/", "structure", "documentation directory")
    if any("arm-none-eabi" in (texts.get(f) or "").lower() or "stm32" in (texts.get(f) or "").lower()
           for f in ("CMakeLists.txt", "Makefile") if f in texts):
        add("embedded", 20, "CMakeLists.txt", "toolchain", "ARM/STM32 reference")
    if any("freertos" in (texts.get(f) or "").lower() for f in ("CMakeLists.txt",) if f in texts):
        add("embedded", 15, "CMakeLists.txt", "toolchain", "FreeRTOS reference")

    # Cap source-count contribution so a big repo does not dominate markers.
    for key in ("python", "cpp", "docs"):
        score[key] = min(score[key], 90)
    # A docs-only repository with a handful of prose files.  Do not override a
    # real embedded/C++/Python signal just because a README exists.
    code_count = len(py) + len(c) + len(cpp)
    if (md and code_count <= 2 and score["embedded"] < 20
            and score["cpp"] < 20 and score["python"] < 20):
        score["docs"] = max(score["docs"], 55)

    ranked = sorted(score.items(), key=lambda item: item[1], reverse=True)
    primary, top = ranked[0]
    if top < 20:
        primary = "unknown"
    secondary = [name for name, value in ranked[1:] if value >= 30 and name != primary]
    if len(secondary) >= 2 or (top >= 30 and secondary and secondary[0] != "unknown"):
        if primary != "docs":
            primary_label = STACK_LABELS.get(primary, primary)
        else:
            primary_label = STACK_LABELS["docs"]
    else:
        primary_label = STACK_LABELS.get(primary, primary)
    confidence = "high" if top >= 65 else ("medium" if top >= 35 else "low")
    if primary == "embedded" and "cpp" not in secondary and (c or cpp):
        secondary.append("cpp")

    frameworks = _frameworks(files, texts, primary)
    return {
        "primary": primary,
        "primary_label": primary_label,
        "secondary": secondary,
        "confidence": confidence,
        "score": top,
        "signals": {
            "python_files": len(py), "c_files": len(c), "cpp_files": len(cpp),
            "headers": len(h), "markdown_files": len(md),
            "code_files": code_count, "docs_dir": docs_dir,
        },
        "evidence": evidence.get(primary, [])[:12],
        "evidence_by_stack": {key: value[:8] for key, value in evidence.items() if value},
        "frameworks": frameworks,
        "disclaimer": "依据文件名与关键文件文本推断；未执行任何构建或测试命令。",
    }


def _frameworks(files: list[str], texts: dict[str, str], primary: str) -> list[dict]:
    found: list[dict] = []
    joined = "\n".join(texts.get(name, "") for name in
                       ("pyproject.toml", "requirements.txt", "setup.py", "CMakeLists.txt",
                        "platformio.ini", "prj.conf", "sdkconfig", "package.json"))
    lower = joined.lower()
    checks = [
        ("fastapi", "FastAPI", "python"), ("django", "Django", "python"),
        ("flask", "Flask", "python"), ("pytest", "pytest", "python"),
        ("pyqt", "PyQt", "python"), ("numpy", "NumPy", "python"),
        ("cmake", "CMake", "cpp"), ("gtest", "GoogleTest", "cpp"),
        ("catch2", "Catch2", "cpp"), ("qt", "Qt", "cpp"),
        ("freertos", "FreeRTOS", "embedded"), ("zephyr", "Zephyr", "embedded"),
        ("esp-idf", "ESP-IDF", "embedded"), ("stm32", "STM32 HAL", "embedded"),
        ("arduino", "Arduino", "embedded"),
        ("mkdocs", "MkDocs", "docs"), ("sphinx", "Sphinx", "docs"),
    ]
    for token, label, stack in checks:
        if token in lower and stack == primary:
            found.append({"name": label, "evidence": "keyword:%s" % token})
    if primary == "cpp" and "CMakeLists.txt" in files:
        found.append({"name": "CMake", "evidence": "CMakeLists.txt"})
    if primary == "docs" and "mkdocs.yml" in files:
        found.append({"name": "MkDocs", "evidence": "mkdocs.yml"})
    seen = set()
    unique = []
    for item in found:
        if item["name"] not in seen:
            seen.add(item["name"])
            unique.append(item)
    return unique[:6]


def detect_build(files: list[str], texts: dict[str, str]) -> list[dict]:
    items: list[dict] = []
    if "CMakeLists.txt" in files:
        items.append({
            "id": "cmake", "label": "CMake",
            "evidence": ["CMakeLists.txt"],
            "commands": [
                {"command": "cmake -S . -B build", "purpose": "configure"},
                {"command": "cmake --build build", "purpose": "build"},
            ],
        })
    if "Makefile" in files or "GNUmakefile" in files:
        items.append({"id": "make", "label": "Make", "evidence": ["Makefile"],
                      "commands": [{"command": "make", "purpose": "build"}]})
    if "meson.build" in files:
        items.append({"id": "meson", "label": "Meson", "evidence": ["meson.build"],
                      "commands": [{"command": "meson setup build", "purpose": "configure"},
                                   {"command": "meson compile -C build", "purpose": "build"}]})
    if "mkdocs.yml" in files:
        items.append({"id": "mkdocs", "label": "MkDocs", "evidence": ["mkdocs.yml"],
                      "commands": [{"command": "mkdocs build --strict", "purpose": "build docs"}]})
    if "pyproject.toml" in files or "setup.py" in files or "setup.cfg" in files:
        items.append({"id": "python-build", "label": "Python 打包",
                      "evidence": [f for f in ("pyproject.toml", "setup.py", "setup.cfg") if f in files],
                      "commands": [{"command": "python -m build", "purpose": "build"}]})
    if "platformio.ini" in files:
        items.append({"id": "platformio", "label": "PlatformIO",
                      "evidence": ["platformio.ini"],
                      "commands": [{"command": "pio run", "purpose": "build firmware"}]})
    if "package.json" in files:
        pkg = _json(texts.get("package.json", ""))
        scripts = (pkg or {}).get("scripts") or {}
        commands = []
        for name in ("build", "test"):
            if name in scripts:
                commands.append({"command": "npm run %s" % name, "purpose": name})
        items.append({"id": "npm", "label": "npm", "evidence": ["package.json"],
                      "commands": commands})
    if "Cargo.toml" in files:
        items.append({"id": "cargo", "label": "Cargo", "evidence": ["Cargo.toml"],
                      "commands": [{"command": "cargo build", "purpose": "build"}]})
    if "go.mod" in files:
        items.append({"id": "go", "label": "Go modules", "evidence": ["go.mod"],
                      "commands": [{"command": "go build ./...", "purpose": "build"}]})
    for item in items:
        item["executed"] = False
        item["note"] = "仅检测，导入过程未执行"
    return items


def _json(text: str):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def detect_tests(files: list[str], texts: dict[str, str]) -> list[dict]:
    items: list[dict] = []

    def add(test_id: str, label: str, evidence: list[str], command: str,
            note: str = "") -> None:
        items.append({"id": test_id, "label": label, "evidence": evidence,
                      "command": command, "detected": True, "executed": False,
                      "note": note or "仅检测，未执行"})

    test_files = [f for f in files if f.lower().startswith("tests/")
                  or "test" in Path(f).name.lower() and f.lower().endswith((".py", ".c", ".cpp", ".cc"))]
    cmake = texts.get("CMakeLists.txt", "").lower()
    if "enable_testing()" in cmake or "add_test(" in cmake:
        add("ctest", "CTest", ["CMakeLists.txt"], "ctest --test-dir build --output-on-failure",
            "CMake 测试需要先 configure/build")
    if test_files:
        py_tests = [f for f in test_files if f.lower().endswith(".py")]
        if py_tests:
            add("pytest", "pytest", py_tests[:5], "python -m pytest -q",
                "仅在 pytest 已安装且项目明确使用 pytest 时执行")
            add("unittest", "unittest", py_tests[:5],
                "python -m unittest discover -s tests",
                "标准库入口；与 pytest 二选一")
        c_tests = [f for f in test_files if f.lower().endswith((".c", ".cpp", ".cc"))]
        if c_tests and not any(i["id"] == "ctest" for i in items):
            add("native-tests", "原生 C/C++ 测试", c_tests[:5],
                "ctest --test-dir build --output-on-failure",
                "需由项目构建系统注册测试")
    for marker, label in TEST_MARKERS.items():
        if marker in files and not any(i["label"] == label for i in items):
            add(marker.replace(".", "-"), label, [marker],
                {"pytest.ini": "python -m pytest -q"}.get(marker, ""),
                "配置文件存在；命令需按项目约定确认")
    if "platformio.ini" in files:
        add("pio-test", "PlatformIO Test", ["platformio.ini"], "pio test",
            "需要 PlatformIO 与目标环境")
    pkg = _json(texts.get("package.json", "")) or {}
    if "test" in (pkg.get("scripts") or {}):
        add("npm-test", "npm test", ["package.json"], "npm test")
    make = texts.get("Makefile", "")
    if re.search(r"(?m)^test\s*:", make):
        add("make-test", "make test", ["Makefile"], "make test")
    workflows = [f for f in files if f.lower().startswith(".github/workflows/")]
    if workflows:
        items.append({"id": "ci-workflow", "label": "CI 工作流",
                      "evidence": workflows[:4], "command": "",
                      "detected": True, "executed": False,
                      "note": "存在 CI 配置；未读取 secret，也未触发流水线"})
    return items


README_NAMES = ("README.md", "README.rst", "README.txt", "readme.md",
                "Readme.md", "README_EN.md")


def detect_readme(root: Path, texts: dict[str, str], files: list[str]) -> dict:
    name = next((candidate for candidate in README_NAMES if candidate in files), None)
    if not name:
        return {"exists": False, "path": None, "title": "", "summary": "",
                "bytes": 0, "note": "根目录没有 README"}
    text = texts.get(name) or ""
    if not text:
        return {"exists": True, "path": name, "title": Path(name).stem,
                "summary": "", "bytes": 0, "note": "README 无法读取或为空"}
    lines = text.replace("\r\n", "\n").splitlines()
    title = ""
    for index, line in enumerate(lines[:12]):
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            break
        if stripped and index + 1 < len(lines) and set(lines[index + 1].strip()) <= {"=", "-"}:
            title = stripped
            break
    paragraph: list[str] = []
    in_code = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not stripped:
            if paragraph:
                break
            continue
        if stripped.startswith(("#", "!", "[!", "<", "---", "===")):
            continue
        if re.match(r"^!\[.*\]\(.*\)$", stripped):
            continue
        paragraph.append(stripped)
        if len(" ".join(paragraph)) > 600:
            break
    summary = re.sub(r"\s+", " ", " ".join(paragraph)).strip()
    if len(summary) > 600:
        summary = summary[:597].rstrip() + "..."
    return {"exists": True, "path": name, "title": title or Path(name).stem,
            "summary": summary, "bytes": len(text.encode("utf-8")),
            "lines": text.count("\n") + 1}


def detect_languages(files: list[str], sizes: dict[str, int]) -> list[dict]:
    buckets: dict[str, dict] = {}
    for file in files:
        suffix = Path(file).suffix.lower()
        label = LANG_EXT.get(suffix)
        if not label:
            continue
        row = buckets.setdefault(label, {"language": label, "files": 0, "bytes": 0})
        row["files"] += 1
        row["bytes"] += int(sizes.get(file, 0))
    return sorted(buckets.values(), key=lambda row: row["bytes"], reverse=True)[:10]


def detect_entrypoints(files: list[str], texts: dict[str, str]) -> list[dict]:
    found: list[dict] = []
    for name in ("__main__.py", "main.py", "app.py", "src/main.py", "src/__main__.py"):
        if name in files:
            found.append({"path": name, "kind": "python entry"})
    for name, text in texts.items():
        if name.lower().endswith((".c", ".cpp", ".cc")) and re.search(r"\bint\s+main\s*\(", text):
            found.append({"path": name, "kind": "C/C++ main"})
            break
    if "platformio.ini" in files:
        found.append({"path": "platformio.ini", "kind": "firmware target"})
    return found[:6]


def detect_git(source: Path) -> dict:
    """Parse Git metadata without running git or reading object payloads."""
    dotgit = source / ".git"
    result = {
        "state": "none", "head": "", "branch": "", "detached": False,
        "remotes": [], "repository_format": "", "dirty": "UNKNOWN",
        "note": "只读解析 .git 元数据；未执行 git 命令，因此无法判定工作区是否 dirty",
    }
    if not dotgit.exists():
        return result
    gitdir = dotgit
    if dotgit.is_file():
        try:
            pointer = dotgit.read_text(encoding="utf-8", errors="replace").strip()
            if pointer.lower().startswith("gitdir:"):
                gitdir = (source / pointer.split(":", 1)[1].strip()).resolve()
                result["state"] = "worktree"
        except OSError:
            return result
    elif dotgit.is_dir():
        result["state"] = "repository"
    else:
        return result
    head_text = ""
    try:
        head_text = (gitdir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        pass
    if head_text.startswith("ref:"):
        ref = head_text.split(":", 1)[1].strip()
        result["branch"] = ref.split("/")[-1]
        for base in (gitdir,):
            ref_path = base / ref
            if ref_path.is_file():
                try:
                    result["head"] = ref_path.read_text(encoding="utf-8").strip()
                except OSError:
                    pass
        if not result["head"]:
            packed = gitdir / "packed-refs"
            if packed.is_file():
                try:
                    for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                        if line and not line.startswith(("#", "^")):
                            sha, _, name = line.partition(" ")
                            if name.strip() == ref:
                                result["head"] = sha.strip()
                                break
                except OSError:
                    pass
    elif re.match(r"^[0-9a-f]{40,64}$", head_text):
        result["head"] = head_text
        result["detached"] = True
    config = gitdir / "config"
    if config.is_file():
        try:
            text = config.read_text(encoding="utf-8", errors="replace")
            for match in re.finditer(r"(?m)^\s*url\s*=\s*(.+)$", text):
                url = match.group(1).strip()
                if url and url not in result["remotes"]:
                    result["remotes"].append(url)
            fmt = re.search(r"(?m)^\s*repositoryformatversion\s*=\s*(\S+)", text)
            if fmt:
                result["repository_format"] = fmt.group(1)
        except OSError:
            pass
    result["has_index"] = (gitdir / "index").is_file()
    result["has_objects"] = (gitdir / "objects").is_dir()
    return result
