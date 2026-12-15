# -*- coding: utf-8 -*-
"""Stable project identity derived from the source tree, not from a display name.

A copied import keeps the same ``project_id`` because the identity is computed
from the original source: canonical path, volume serial (when available), Git
HEAD/remote metadata and hashes of key manifests.  Moving or rewriting the
source changes the identity on purpose.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path

from .util import digest_json, sha256_file

KEY_FILES = (
    "README.md", "README.rst", "README.txt", "readme.md",
    "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
    "CMakeLists.txt", "Makefile", "meson.build", "platformio.ini",
    "package.json", "Cargo.toml", "go.mod", "mkdocs.yml",
)


def volume_serial(path: Path) -> str:
    """Return the NTFS volume serial for the drive, or an empty string."""
    if os.name != "nt":
        return ""
    try:
        drive = os.path.splitdrive(str(Path(path).resolve()))[0]
        if not drive:
            return ""
        root = drive + "\\"
        serial = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore[attr-defined]
            ctypes.c_wchar_p(root), None, 0,
            ctypes.byref(serial), None, None, None, 0)
        return ("%08X" % serial.value) if ok else ""
    except Exception:  # noqa: BLE001 - identity still works without it
        return ""


def build_identity(source: Path, *, git: dict | None = None,
                   key_texts: dict[str, str] | None = None) -> dict:
    source = Path(source).resolve()
    key_files = []
    for name in KEY_FILES:
        path = source / name
        if not path.is_file():
            continue
        try:
            key_files.append({
                "path": name,
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            })
        except OSError:
            continue
    top_level = []
    try:
        for child in sorted(source.iterdir(), key=lambda item: item.name.lower()):
            if child.name.lower() in {".git", ".svn", ".hg", ".agenthub_personal",
                                      ".venv", "venv", "node_modules", "__pycache__",
                                      "build", "dist"}:
                continue
            top_level.append({
                "name": child.name,
                "kind": "dir" if child.is_dir() else "file",
            })
            if len(top_level) >= 64:
                break
    except OSError:
        pass
    identity = {
        "schema": "agenthub.s03.source-identity/1",
        "algorithm": "sha256(canonical-json)/1",
        "root": str(source),
        "root_key": os.path.normcase(str(source)),
        "volume_serial": volume_serial(source),
        "git": {
            "state": (git or {}).get("state"),
            "head": (git or {}).get("head") or "",
            "branch": (git or {}).get("branch") or "",
            "remotes": (git or {}).get("remotes") or [],
        },
        "key_files": key_files,
        "top_level": top_level,
    }
    digest = digest_json(identity)
    identity["digest"] = digest
    identity["project_id"] = "prj_" + digest[:16]
    identity["short"] = digest[:10]
    return identity
