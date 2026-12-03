# -*- coding: utf-8 -*-
"""Windows-first path helpers shared by every AgentHub surface.

Design rules (see PROJECT_IDENTITY_CONTRACT.md):

* a caller-supplied string is cleaned, never silently reinterpreted;
* absolute / relative / bare-name are three different inputs;
* comparisons use ``normcase(normpath(...))`` so ``D:/Code/App`` and
  ``d:\\code\\app`` are the same key on Windows;
* reparse points (junctions, symlinks) are detected *before* ``resolve()``
  hides them, and are never auto-registered;
* nothing in this module scans a disk.
"""
from __future__ import annotations

import os
import re
import stat as stat_module
from pathlib import Path

CONTROL_CHARS = re.compile(r"[\x00-\x1f]")
_DRIVE_ABS = re.compile(r"^[A-Za-z]:[\\/]")
_DRIVE_RELATIVE = re.compile(r"^[A-Za-z]:(?![\\/])")
_DEVICE = re.compile(r"^[\\/]{2}[?.][\\/]")
_UNC = re.compile(r"^[\\/]{2}[^\\/]")
_TRAILING = re.compile(r"[. ]$")


def clean(value: str | Path | None) -> str:
    """Trim quotes/whitespace and expand ``~`` and ``%VAR%`` style variables."""
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    if not text:
        return ""
    return os.path.expanduser(os.path.expandvars(text))


def is_device_path(value: str) -> bool:
    return bool(_DEVICE.match(value))


def is_unc(value: str) -> bool:
    return bool(_UNC.match(value)) and not is_device_path(value)


def is_drive_relative(value: str) -> bool:
    """``D:foo`` means "relative to D:'s current directory" - never accepted."""
    return bool(_DRIVE_RELATIVE.match(value))


def is_absolute(value: str) -> bool:
    if not value:
        return False
    if _DRIVE_ABS.match(value):
        return True
    if is_device_path(value) or is_unc(value):
        return True
    return os.path.isabs(value)


def has_separator(value: str) -> bool:
    return "/" in value or "\\" in value


def reject_unsafe_text(value: str) -> str:
    if CONTROL_CHARS.search(value):
        raise ValueError("路径包含控制字符")
    return value


def norm_key(value: str | Path) -> str:
    """Comparison key: case-folded, separator-normalized absolute form."""
    text = clean(value)
    return os.path.normcase(os.path.normpath(text))


def norm_display(value: str | Path) -> str:
    """Human-facing normalized path (keeps the original case)."""
    return os.path.normpath(clean(value))


def as_path(value: str | Path) -> Path:
    return Path(clean(value))


def is_reparse(path: str | Path) -> bool:
    try:
        info = os.lstat(str(path))
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0) or 0
    flag = getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if attributes & flag:
        return True
    return (info.st_mode & 0o170000) == 0o120000


def reparse_chain(root: str | Path, target: str | Path) -> list:
    """Return the reparse components on the ``root -> target`` chain.

    Only existing components are inspected; the check is bounded by the
    component count, never by a directory listing.
    """
    base = Path(clean(root))
    leaf = Path(clean(target))
    hits = []
    try:
        relative = leaf.relative_to(base)
    except ValueError:
        return hits
    current = base
    for part in relative.parts:
        current = current / part
        if is_reparse(current):
            hits.append(str(current))
    return hits


def is_under(child: str | Path, parent: str | Path) -> bool:
    try:
        common = os.path.commonpath([os.path.abspath(clean(child)),
                                     os.path.abspath(clean(parent))])
    except ValueError:
        return False
    return norm_key(common) == norm_key(parent)


def looks_slug(value: str) -> bool:
    return bool(re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", value or "")) \
        and not _TRAILING.search(value or "")


def safe_dir_name(value: str, fallback: str = "project") -> str:
    """Turn a display name into one safe directory component.

    Spaces and Chinese characters are preserved; only characters Windows
    forbids in a file name are replaced.
    """
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(value or "").strip())
    text = re.sub(r"\s{2,}", " ", text).strip(" .")
    return text[:64] or fallback


__all__ = [
    "clean", "is_device_path", "is_unc", "is_drive_relative", "is_absolute",
    "has_separator", "norm_key", "norm_display", "as_path", "is_reparse",
    "reparse_chain", "is_under", "looks_slug", "safe_dir_name",
    "reject_unsafe_text",
]
