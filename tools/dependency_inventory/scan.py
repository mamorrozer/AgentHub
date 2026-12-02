# -*- coding: utf-8 -*-
"""Static import and requirement scanning; no execution of project code."""

from __future__ import annotations

import ast
import re
from pathlib import Path

SKIP_DIRS = {".venv", "venv", "node_modules", "__pycache__", ".git",
             "upstream", "dist", "build", ".mypy_cache", "results", ".deps"}
MAX_FILES = 4000

REQ = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*(==|>=|<=|~=|>|<|!=)?\s*([^\s;#]*)")


def scan_source(root, skip_dirs=None):
    """Return modules imported by ``root`` with file counts and examples."""
    root = Path(root)
    skip = set(SKIP_DIRS) | set(skip_dirs or [])
    modules = {}
    files = 0
    for path in sorted(root.rglob("*.py")):
        if any(part in skip for part in path.relative_to(root).parts):
            continue
        files += 1
        if files > MAX_FILES:
            break
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    names = [node.module.split(".")[0]]
            for name in names:
                entry = modules.setdefault(name, {"files": 0, "examples": []})
                entry["files"] += 1
                relative = str(path.relative_to(root))
                if relative not in entry["examples"] and len(entry["examples"]) < 3:
                    entry["examples"].append(relative)
    return {"files_scanned": files, "modules": modules}


def scan_requirements(path):
    """Parse ``requirements.lock`` style pins without touching the network."""
    path = Path(path)
    declarations = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = REQ.match(stripped)
        if not match:
            continue
        name, operator, version = match.groups()
        key = name.lower().replace("_", "-")
        if operator and version and not version.startswith("#"):
            declarations[key] = {"name": name, "operator": operator,
                                 "version": version}
    return declarations


def local_modules(root):
    """Names that resolve inside the project tree (scripts add dirs to sys.path).

    The release runs many scripts from subdirectories, so ``import config`` or
    ``import adapters`` is first-party even when the directory has no
    ``__init__.py``.  Only names with a real ``.py`` file/dir are claimed.
    """
    root = Path(root)
    names = set()
    for path in root.rglob("*.py"):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        names.add(path.stem)
        names.add(path.parent.name)
    for child in root.iterdir():
        if child.is_dir() and child.name not in SKIP_DIRS:
            names.add(child.name)
    return {name for name in names if name and name != root.name}


def scan_vendored(root):
    """Distributions copied under ``*/\.deps`` (separate from the venv)."""
    root = Path(root)
    rows = []
    for dist_info in sorted(root.rglob("*.dist-info")):
        if ".deps" not in dist_info.parts:
            continue
        meta = dist_info / "METADATA"
        if not meta.is_file():
            continue
        fields = {}
        for line in meta.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                break
            if ":" in line:
                key, value = line.split(":", 1)
                fields.setdefault(key.strip(), value.strip())
        rows.append({
            "distribution": fields.get("Name"),
            "version": fields.get("Version"),
            "license": fields.get("License-Expression") or fields.get("License"),
            "location": "deps",
            "dist_info": dist_info.name,
        })
    return rows
