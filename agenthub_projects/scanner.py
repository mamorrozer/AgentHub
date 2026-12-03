# -*- coding: utf-8 -*-
"""Default read-only project scanner.

The scanner never imports, builds, tests, runs Git or executes anything from
the project.  It walks with ``lstat`` (does not follow symlinks/junctions),
skips credential material by name, skips dependency/build/cache trees, records
only redacted counts for secrets, and hashes at most a bounded number of files
so preservation can be verified later.
"""
from __future__ import annotations

import fnmatch
import os
import stat as stat_module
import time
from datetime import datetime, timezone
from pathlib import Path

from . import detect
from .identity import build_identity
from .util import (S03Error, human_bytes, is_symlink_or_reparse, lstat,
                   monotonic_ms, read_text_stable, sha256_bytes)

MAX_FILES = 20_000
MAX_BYTES = 512 * 1024 * 1024
MAX_DEPTH = 12
MAX_MS = 20_000
MAX_INVENTORY = 8_000
MAX_FINGERPRINT = 3_000
MAX_KEY_TEXT = 256 * 1024
LARGE_FILE_BYTES = 4 * 1024 * 1024

SECRET_DIRS = {".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker",
               ".secrets", ".terraform", ".password-store"}
VCS_DIRS = {".git", ".svn", ".hg", ".bzr"}
VENV_DIRS = {".venv", "venv", "env", "virtualenv", "site-packages"}
CACHE_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
              ".tox", ".nox", ".cache", ".hypothesis", ".pytype", ".parcel-cache"}
BUILD_DIRS = {"build", "dist", "out", "bin", "obj", "debug", "release",
              "cmakefiles", "target", ".vs", ".idea", ".vscode", ".gradle",
              "coverage", "htmlcov", "wheels", "cmake-build-debug",
              "cmake-build-release", "x64", "win32"}
DEPS_DIRS = {"node_modules", "bower_components", "jspm_packages", ".yarn",
             ".pnpm-store"}
AGENTHUB_STATE = ".agenthub_personal"

EXCLUDED_DIR_CATEGORY = {}
for _name in SECRET_DIRS:
    EXCLUDED_DIR_CATEGORY[_name] = "secret"
for _name in VCS_DIRS:
    EXCLUDED_DIR_CATEGORY[_name] = "vcs"
for _name in VENV_DIRS:
    EXCLUDED_DIR_CATEGORY[_name] = "venv"
for _name in CACHE_DIRS:
    EXCLUDED_DIR_CATEGORY[_name] = "cache"
for _name in BUILD_DIRS:
    EXCLUDED_DIR_CATEGORY[_name] = "build"
for _name in DEPS_DIRS:
    EXCLUDED_DIR_CATEGORY[_name] = "deps"
EXCLUDED_DIR_CATEGORY[AGENTHUB_STATE] = "agenthub_state"

SECRET_FILE_PATTERNS = (
    ".env", ".env.local", ".env.production", ".env.development",
    "*.pem", "*.key", "*.pfx", "*.p12", "*.jks", "*.keystore", "*.kdbx",
    "*.ppk", "*.ovpn", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    ".npmrc", ".pypirc", ".netrc", "_netrc", ".git-credentials",
    ".htpasswd", ".pgpass", ".my.cnf", "credentials*.json", "secrets*.json",
    "auth.json", "cookies*.txt", "*.keychain", "*.kdb",
)
SECRET_FILE_ALLOW = (".env.example", ".env.sample", ".env.template",
                     ".env.dist", ".env.defaults")

LARGE_EXTENSIONS = {
    ".o", ".obj", ".a", ".lib", ".dll", ".exe", ".pdb", ".ilk", ".pyc", ".pyo",
    ".class", ".jar", ".war", ".zip", ".7z", ".tar", ".gz", ".tgz", ".bz2",
    ".xz", ".iso", ".dmg", ".msi", ".mp4", ".mov", ".avi", ".mkv", ".wav",
    ".flac", ".psd", ".blend", ".fbx", ".onnx", ".pt", ".pth", ".ckpt",
    ".safetensors", ".bin", ".hex", ".elf", ".map", ".img", ".vmdk",
    ".qcow2", ".sqlite", ".db",
}
BINARY_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp",
                     ".pdf", ".woff", ".woff2", ".ttf", ".otf", ".7z", ".zip",
                     ".gz", ".tar", ".jar", ".dll", ".exe", ".so", ".dylib"}

KEY_TEXT_NAMES = {
    "README.md", "README.rst", "README.txt", "readme.md",
    "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
    "CMakeLists.txt", "Makefile", "GNUmakefile", "meson.build",
    "platformio.ini", "prj.conf", "sdkconfig", "package.json",
    "Cargo.toml", "go.mod", "mkdocs.yml", "tox.ini", "pytest.ini",
    "package.json", "Dockerfile", ".gitignore", "conanfile.txt",
    "vcpkg.json", "build.gradle", "pom.xml",
}

USER_PROFILE = os.path.normcase(os.path.expanduser("~"))
SYSTEM_ROOTS = {os.path.normcase(p) for p in (
    r"C:\Windows", r"C:\Program Files", r"C:\Program Files (x86)",
    r"C:\ProgramData", r"C:\Users",
)}


def validate_source_root(source: Path) -> Path:
    source = Path(source).expanduser()
    try:
        info = lstat(source)
    except OSError as exc:
        raise S03Error("目录不存在或不可读: %s" % source, "E_ROOT") from exc
    if not stat_module.S_ISDIR(info.st_mode):
        raise S03Error("不是一个目录: %s" % source, "E_ROOT")
    if is_symlink_or_reparse(info):
        raise S03Error("目录是符号链接/junction/reparse point，拒绝扫描", "E_REPARSE")
    resolved = source.resolve()
    key = os.path.normcase(str(resolved))
    drive, tail = os.path.splitdrive(key)
    if not tail.strip("\\/"):
        raise S03Error("拒绝扫描盘符根目录", "E_ROOT")
    if key == USER_PROFILE or key in SYSTEM_ROOTS:
        raise S03Error("拒绝扫描用户主目录或系统目录", "E_ROOT")
    for system in SYSTEM_ROOTS:
        if key == system or key.startswith(system.rstrip("\\") + "\\"):
            raise S03Error("拒绝扫描系统目录", "E_ROOT")
    try:
        from .util import data_root
        data_key = os.path.normcase(str(data_root()))
        if data_key == key or data_key.startswith(key.rstrip("\\") + "\\"):
            raise S03Error("AgentHub 数据根位于源目录内；K07 配置会落入授权根，拒绝",
                           "E_POLICY_STATE")
    except S03Error:
        raise
    except Exception:  # noqa: BLE001
        pass
    return resolved


def _is_secret(name: str) -> bool:
    lower = name.lower()
    if lower in SECRET_FILE_ALLOW:
        return False
    for pattern in SECRET_FILE_PATTERNS:
        if fnmatch.fnmatch(lower, pattern):
            return True
    return False


def _is_large_artifact(name: str, size: int) -> bool:
    return size > LARGE_FILE_BYTES or Path(name).suffix.lower() in LARGE_EXTENSIONS


def _is_state_root(source: Path) -> bool:
    try:
        from .util import data_root
        data = os.path.normcase(str(data_root()))
        key = os.path.normcase(str(source))
        return key == data or key.startswith(data.rstrip("\\") + "\\")
    except Exception:  # noqa: BLE001
        return False


def scan(source: Path, *, max_files: int = MAX_FILES,
         max_bytes: int = MAX_BYTES, max_depth: int = MAX_DEPTH,
         max_ms: int = MAX_MS, fingerprint_limit: int = MAX_FINGERPRINT) -> dict:
    source = validate_source_root(source)
    if _is_state_root(source):
        raise S03Error("拒绝扫描 AgentHub 数据根（K07 配置会落入授权根）", "E_POLICY_STATE")
    started = monotonic_ms()
    total_files = 0
    total_bytes = 0
    inventory: list[str] = []
    sizes: dict[str, int] = {}
    texts: dict[str, str] = {}
    text_errors: list[dict] = []
    key_files: list[dict] = []
    fingerprint_entries: list[dict] = []
    structure: list[dict] = []
    dir_file_counts: dict[str, int] = {}
    counts = {"secret": 0, "vcs": 0, "venv": 0, "cache": 0, "build": 0,
              "deps": 0, "agenthub_state": 0, "large_file": 0, "reparse": 0,
              "hardlink": 0, "binary": 0, "special": 0}
    examples: dict[str, list[str]] = {key: [] for key in
                                     ("build", "cache", "venv", "deps", "large_file")}
    truncated = False
    truncation_reason = ""
    symlink_examples: list[str] = []
    hardlink_examples: list[str] = []

    git = detect.detect_git(source)
    stack_of_dirs: list[tuple[Path, str, int]] = [(source, "", 0)]
    while stack_of_dirs:
        directory, rel_dir, depth = stack_of_dirs.pop()
        if monotonic_ms() - started > max_ms:
            truncated, truncation_reason = True, "time_limit"
            break
        try:
            entries = list(os.scandir(str(directory)))
        except OSError:
            continue
        entries.sort(key=lambda entry: entry.name.lower())
        for entry in entries:
            if monotonic_ms() - started > max_ms:
                truncated, truncation_reason = True, "time_limit"
                break
            name = entry.name
            rel = ("%s/%s" % (rel_dir, name)) if rel_dir else name
            try:
                info = lstat(Path(entry.path))
            except OSError:
                counts["special"] += 1
                continue
            if stat_module.S_ISDIR(info.st_mode):
                lower = name.lower()
                if is_symlink_or_reparse(info):
                    counts["reparse"] += 1
                    if len(symlink_examples) < 5:
                        symlink_examples.append(rel)
                    continue
                category = EXCLUDED_DIR_CATEGORY.get(lower)
                if category:
                    counts[category] += 1
                    if category in examples and len(examples[category]) < 5:
                        examples[category].append(rel)
                    continue
                if depth < 2:
                    structure.append({"path": rel, "depth": depth + 1,
                                      "name": name, "kind": "dir"})
                if depth + 1 < max_depth:
                    stack_of_dirs.append((Path(entry.path), rel, depth + 1))
                continue
            if not stat_module.S_ISREG(info.st_mode):
                counts["special"] += 1
                continue
            if is_symlink_or_reparse(info):
                counts["reparse"] += 1
                if len(symlink_examples) < 5:
                    symlink_examples.append(rel)
                continue
            if getattr(info, "st_nlink", 1) > 1:
                counts["hardlink"] += 1
                if len(hardlink_examples) < 5:
                    hardlink_examples.append(rel)
                continue
            total_files += 1
            total_bytes += int(info.st_size)
            if total_files > max_files or total_bytes > max_bytes:
                truncated, truncation_reason = True, (
                    "file_limit" if total_files > max_files else "byte_limit")
                break
            lower = name.lower()
            if _is_secret(name):
                counts["secret"] += 1
                continue
            if _is_large_artifact(name, info.st_size):
                counts["large_file"] += 1
                if len(examples["large_file"]) < 5:
                    examples["large_file"].append(rel)
                continue
            parent = rel_dir or ""
            dir_file_counts[parent] = dir_file_counts.get(parent, 0) + 1
            if len(inventory) < MAX_INVENTORY:
                inventory.append(rel)
            sizes[rel] = int(info.st_size)
            suffix = Path(name).suffix.lower()
            if suffix in BINARY_EXTENSIONS:
                counts["binary"] += 1
                continue
            if len(key_files) < 40 and (
                    name in KEY_TEXT_NAMES or lower.startswith("readme")
                    or lower.endswith((".ioc", ".uvprojx", ".ewp"))):
                try:
                    key_files.append({
                        "path": rel, "bytes": int(info.st_size),
                        "sha256": _sha(path=Path(entry.path), limit=2 * 1024 * 1024),
                    })
                except OSError:
                    pass
            if name in KEY_TEXT_NAMES and name not in texts and info.st_size <= MAX_KEY_TEXT:
                try:
                    text, _ = read_text_stable(Path(entry.path), MAX_KEY_TEXT)
                    texts[name] = text
                except S03Error as exc:
                    text_errors.append({"path": rel, "code": exc.code})
            if (len(fingerprint_entries) < fingerprint_limit
                    and info.st_size <= 2 * 1024 * 1024):
                try:
                    data = Path(entry.path).read_bytes()
                    fingerprint_entries.append({
                        "path": rel, "bytes": int(info.st_size),
                        "sha256": sha256_bytes(data),
                    })
                except OSError:
                    pass
        if truncated:
            break

    if total_files > max_files:
        truncated, truncation_reason = True, "file_limit"

    identity = build_identity(source, git=git)
    stack = detect.detect_stack(inventory, texts, source)
    build = detect.detect_build(inventory, texts)
    tests = detect.detect_tests(inventory, texts)
    readme = detect.detect_readme(source, texts, inventory)
    languages = detect.detect_languages(inventory, sizes)
    entrypoints = detect.detect_entrypoints(inventory, texts)
    fingerprint = {
        "algorithm": "sha256(relative-path + bytes + sha256)",
        "entries": fingerprint_entries,
        "file_count": len(fingerprint_entries),
        "total_bytes": sum(item["bytes"] for item in fingerprint_entries),
        "complete": len(fingerprint_entries) < fingerprint_limit and not truncated,
        "sampled": len(fingerprint_entries) >= fingerprint_limit or truncated,
        "digest": sha256_bytes("\n".join(
            "%s\t%d\t%s" % (item["path"], item["bytes"], item["sha256"])
            for item in fingerprint_entries).encode("utf-8")),
    }
    for node in structure:
        node["files"] = dir_file_counts.get(node["path"], 0)
    return {
        "schema": "agenthub.s03.scan/1",
        "source": str(source),
        "project_id": identity["project_id"],
        "identity": identity,
        "read_only": True,
        "executed": False,
        "commands_executed": [],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "limits": {"max_files": max_files, "max_bytes": max_bytes,
                   "max_depth": max_depth, "max_ms": max_ms,
                   "fingerprint_limit": fingerprint_limit,
                   "large_file_bytes": LARGE_FILE_BYTES},
        "totals": {"files": total_files, "bytes": total_bytes,
                   "bytes_human": human_bytes(total_bytes),
                   "inventory": len(inventory)},
        "structure": {"source": str(source), "tree": structure[:80]},
        "readme": readme,
        "stack": stack,
        "build": build,
        "tests": tests,
        "git": git,
        "languages": languages,
        "entrypoints": entrypoints,
        "key_files": key_files,
        "text_read_errors": text_errors[:10],
        "exclusions": {
            "counts": counts,
            "examples": examples,
            "secret_redacted": True,
            "note": ("凭据/密钥按名称排除，只返回数量，不返回名称或内容；"
                     "构建产物、虚拟环境、缓存与 VCS 内部对象不计入源码清单。"),
        },
        "reparse": {"count": counts["reparse"], "examples": symlink_examples,
                    "note": "扫描与 K07 拒绝 symlink/junction；非 symlink reparse 仍有盲区"},
        "hardlink": {"count": counts["hardlink"], "examples": hardlink_examples,
                     "note": "nlink>1 的文件被跳过；竞态窗口仍存在"},
        "truncated": truncated,
        "truncation_reason": truncation_reason,
        "fingerprint": fingerprint,
        "notes": [
            "扫描只读；没有执行项目脚本、构建、测试或 git 命令。",
            "测试命令只是检测结果，导入过程不会运行它们。",
            "目录字符串检查不是 OS 隔离。",
        ],
    }


def _sha(path: Path, limit: int) -> str:
    info = lstat(path)
    if info.st_size > limit:
        return ""
    return sha256_bytes(path.read_bytes())
