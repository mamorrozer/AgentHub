# -*- coding: utf-8 -*-
"""版本事实源：VERSION.json + 源码摘要 + 模块解析。

设计要点

* ``VERSION.json`` 位于程序根（app root），是唯一“产品版本”事实；
  任何组件自身声明的版本只作为子版本，不再冒充产品版本。
* 源码摘要 = 对确定的源码文件集合做 ``sha256(relpath + "\\0" + file_sha256)``。
  排除运行数据、虚拟环境、构建产物，因此“复制安装目录”不会改变摘要，
  “只改代码”一定会改变摘要。
* 所有函数只读，不 import 业务模块（避免 doctor 触发副作用）。
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_NAME = "VERSION.json"
SCHEMA = "agenthub.release/1"

# 这些目录属于运行数据 / 环境 / 构建产物，不参与源码摘要。
DIGEST_EXCLUDE_DIRS = {
    ".venv", "venv", "node_modules", "__pycache__", ".git", ".github",
    "data", "projects", "evidence", "runtime", "snapshots", "logs",
    ".l01_backup", ".pytest_cache", ".mypy_cache",
}
DIGEST_EXCLUDE_FILES = {MANIFEST_NAME, "INSTALL_MANIFEST.json", "MANIFEST.json",
                        "SHA256SUMS", "SHA256SUMS.txt",
                        # V08: wizard/install receipts are user or installer
                        # state, not source. Counting them made a stock install
                        # report "files were modified" right after wizard.cmd.
                        "config.json", "config.local.json", "first_run.receipt.json",
                        "install_provenance.json"}
DIGEST_EXCLUDE_REL = {
    "workspace/runtime",
    "panel/state",
    "scripts/state",
}
DIGEST_EXCLUDE_SUFFIX = {".pyc", ".pyo", ".log", ".zip", ".sha256", ".tmp", ".swp"}

MANIFEST_DEFAULTS = {
    "schema": SCHEMA,
    "product": "AgentHub",
    "version": "UNKNOWN",
    "channel": "unknown",
    "build_id": "UNKNOWN",
    "baseline_id": "UNKNOWN",
    "source_digest": "",
    "source_file_count": 0,
    "components": {},
    "compatibility": {},
    "data_root_policy": "",
}


# ----------------------------------------------------------------- helpers
def is_inside(path, root) -> bool:
    """``path`` 是否位于 ``root`` 之内（大小写不敏感，Windows 友好）。"""
    try:
        p = Path(str(path)).resolve()
        r = Path(str(root)).resolve()
    except (OSError, ValueError):
        return False
    parts_p = [part.lower() for part in p.parts]
    parts_r = [part.lower() for part in r.parts]
    return parts_p[: len(parts_r)] == parts_r


def manifest_path(root=None) -> Path:
    return Path(root or APP_ROOT) / MANIFEST_NAME


def load_manifest(root=None) -> dict:
    """读取 VERSION.json；缺失或损坏时返回带 ``_error`` 的安全默认值。"""
    path = manifest_path(root)
    doc = dict(MANIFEST_DEFAULTS)
    doc["components"] = {}
    doc["compatibility"] = {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("VERSION.json 顶层必须是对象")
        doc.update(raw)
        doc["manifest_path"] = str(path)
        doc["manifest_present"] = True
        doc["_error"] = None
    except FileNotFoundError:
        doc["manifest_path"] = str(path)
        doc["manifest_present"] = False
        doc["_error"] = "MANIFEST_MISSING"
    except (OSError, ValueError) as exc:
        doc["manifest_path"] = str(path)
        doc["manifest_present"] = False
        doc["_error"] = "%s: %s" % (type(exc).__name__, exc)
    return doc


def _under_excluded_rel(rel: str) -> bool:
    low = rel.replace("\\", "/").lower()
    for item in DIGEST_EXCLUDE_REL:
        if low == item.lower() or low.startswith(item.lower() + "/"):
            return True
    return False


def _iter_source_files(root: Path, subdir: Path | None = None):
    base = root / subdir if subdir else root
    if not base.exists():
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(
            d for d in dirnames
            if d.lower() not in DIGEST_EXCLUDE_DIRS
            and not (Path(dirpath) / d).is_symlink()
        )
        for name in sorted(filenames):
            p = Path(dirpath) / name
            rel = p.relative_to(root).as_posix()
            if name in DIGEST_EXCLUDE_FILES:
                continue
            if p.suffix.lower() in DIGEST_EXCLUDE_SUFFIX:
                continue
            if _under_excluded_rel(rel):
                continue
            try:
                if p.is_symlink() or not p.is_file():
                    continue
            except OSError:
                continue
            yield p, rel


def _hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def digest_files(files) -> dict:
    """对 (path, relpath) 序列做确定性摘要。"""
    outer = hashlib.sha256()
    count = 0
    for path, rel in files:
        try:
            file_hash = _hash_file(path)
        except OSError:
            continue
        outer.update(rel.replace("\\", "/").encode("utf-8"))
        outer.update(b"\0")
        outer.update(file_hash.encode("ascii"))
        outer.update(b"\n")
        count += 1
    return {"sha256": "sha256:" + outer.hexdigest(), "files": count}


def source_digest(root=None, subdir=None) -> dict:
    root_path = Path(root or APP_ROOT)
    sub = Path(subdir) if subdir else None
    files = list(_iter_source_files(root_path, sub))
    result = digest_files(files)
    result.update({
        "root": str(root_path),
        "scope": str(subdir or "."),
        "algorithm": "sha256(relpath\\0 file-sha256, sorted)",
        "excluded_dirs": sorted(DIGEST_EXCLUDE_DIRS),
    })
    return result


def component_digest(root, rel_path) -> dict:
    return source_digest(root, subdir=rel_path)


# ------------------------------------------------------------- 版本常量读取
def read_constant(rel_file, name, root=None) -> str | None:
    """从 .py 常量或 package.json 读取版本字符串，不 import 模块。"""
    root_path = Path(root or APP_ROOT)
    path = root_path / rel_file
    if not path.is_file():
        return None
    try:
        if path.suffix.lower() == ".json":
            doc = json.loads(path.read_text(encoding="utf-8"))
            value = doc.get(name) if isinstance(doc, dict) else None
            return str(value) if value not in (None, "") else None
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, SyntaxError):
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id == name:
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    return node.value.value
    return None


# --------------------------------------------------------------- 模块解析
def resolve_module(name, extra_paths=None) -> dict:
    """返回 ``name`` 实际会被 import 到的文件（不 import 模块）。"""
    full = str(name or "")
    parts = [p for p in full.split(".") if p]
    if not parts:
        return {"module": name, "resolved": False, "file": None, "origin": None}
    loaded = sys.modules.get(full)
    if loaded is not None:
        file = getattr(loaded, "__file__", None)
        if file:
            return {"module": full, "resolved": True, "file": os.path.realpath(file),
                    "origin": "sys.modules", "namespace": False}
    entries = list(extra_paths or [])
    entries.extend(sys.path)
    for entry in entries:
        base = Path(entry or os.getcwd())
        try:
            base = base.resolve()
        except OSError:
            continue
        current = base
        ok = True
        for index, part in enumerate(parts):
            last = index == len(parts) - 1
            pkg_init = current / part / "__init__.py"
            plain = current / (part + ".py")
            if last:
                if pkg_init.is_file():
                    return {"module": full, "resolved": True,
                            "file": os.path.realpath(pkg_init), "origin": str(base),
                            "namespace": False}
                if plain.is_file():
                    return {"module": full, "resolved": True,
                            "file": os.path.realpath(plain), "origin": str(base),
                            "namespace": False}
                if (current / part).is_dir():
                    return {"module": full, "resolved": True,
                            "file": os.path.realpath(current / part), "origin": str(base),
                            "namespace": True}
                ok = False
                break
            if (current / part).is_dir():
                current = current / part
                continue
            ok = False
            break
        if not ok:
            continue
    return {"module": full, "resolved": False, "file": None, "origin": None}


def product_identity(component=None) -> dict:
    """当前进程认为的版本事实（不含任何探测，纯读盘）。"""
    doc = load_manifest()
    compat = doc.get("compatibility") or {}
    return {
        "schema": "agenthub.identity/1",
        "product": doc.get("product"),
        "version": doc.get("version"),
        "channel": doc.get("channel"),
        "build_id": doc.get("build_id"),
        "baseline_id": doc.get("baseline_id"),
        "source_digest": doc.get("source_digest"),
        "component": component,
        "app_root": str(APP_ROOT),
        "manifest": doc.get("manifest_path"),
        "manifest_present": bool(doc.get("manifest_present")),
        "python": sys.executable,
        "python_version": "%d.%d.%d" % sys.version_info[:3],
        "compatibility": {
            "schema": compat.get("schema", "agenthub.runtime.compat/1"),
            "refuse_channels": compat.get("refuse_channels", ["release"]),
            "peer_rule": compat.get("peer_rule", ""),
        },
    }
