"""Filesystem identity primitives for sealed trust anchors (A6.1-R2).

The deployment lock is just a JSON file.  A caller can write one, set
``production_eligible=true`` and recompute ``config_sha256``.  What a caller
cannot cheaply fake is the *identity of the resource* the lock points at:
whether two names are the same file, whether a path walks through a symlink,
junction, ``subst`` drive or an 8.3 alias.

This module answers exactly that question and nothing more:

* ``identity()`` resolves a path to (volume, file index) plus the resolved
  spelling, and rejects non-canonical spellings;
* ``same_file()`` / ``assert_distinct()`` compare real files, not strings;
* ``contains()`` does a component-wise containment test on resolved paths.

It does **not** verify an owner SID, a DACL, low integrity or a service SID.
Python cannot observe or enforce those; claiming otherwise would be a
REAL_PASS claim this stage must never make.  ``audit_path()["os_isolation"]``
is therefore always ``"NOT_VERIFIED"``.
"""
from __future__ import annotations

import ctypes
import os
import stat
from dataclasses import dataclass
from typing import Iterable

from .errors import A6Error

_WINDOWS = os.name == "nt"
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_DEVICE_PREFIXES = ("\\\\?\\", "\\\\.\\")


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def is_device_path(path: str) -> bool:
    return path.startswith(_DEVICE_PREFIXES)


def long_path(path: str) -> str:
    """Return the Win32 long spelling, or the input when unavailable."""
    if not _WINDOWS:
        return path
    try:
        buf = ctypes.create_unicode_buffer(32768)
        written = ctypes.windll.kernel32.GetLongPathNameW(path, buf, len(buf))
        if written and written < len(buf):
            return buf.value
    except (AttributeError, OSError):
        pass
    return path


def _is_reparse(path: str) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & _FILE_ATTRIBUTE_REPARSE_POINT) or stat.S_ISLNK(info.st_mode)


def _components(path: str) -> list[str]:
    drive, rest = os.path.splitdrive(path)
    parts = [p for p in rest.replace("\\", "/").split("/") if p]
    out = []
    current = drive + os.sep if drive else os.sep
    out.append(current)
    for part in parts:
        current = os.path.join(current, part)
        out.append(current)
    return out


@dataclass(frozen=True)
class FileIdentity:
    """Observed identity of one path. Never claims an OS security property."""

    requested: str
    absolute: str
    real: str
    exists: bool
    volume: int = 0
    index: int = 0
    link_count: int = 0
    size: int = 0
    mtime_ns: int = 0
    redirected_components: tuple[str, ...] = ()
    alias_spelling: bool = False

    @property
    def same_file_key(self) -> tuple[int, int] | None:
        if not self.exists or (self.volume == 0 and self.index == 0):
            return None
        return (self.volume, self.index)

    def as_dict(self) -> dict:
        return {
            "requested": self.requested,
            "absolute": self.absolute,
            "real": self.real,
            "exists": self.exists,
            "same_file_key": list(self.same_file_key) if self.same_file_key else None,
            "link_count": self.link_count,
            "size": self.size,
            "redirected_components": list(self.redirected_components),
            "alias_spelling": self.alias_spelling,
            "os_isolation": "NOT_VERIFIED",
        }


def identity(path: str | os.PathLike, *, allow_missing: bool = False) -> FileIdentity:
    """Resolve one path. Raises ``A6Error`` when the identity is not provable."""
    text = os.fspath(path)
    if not isinstance(text, str) or not text.strip():
        raise A6Error("FS_IDENTITY_UNVERIFIABLE", "path must be a non-empty string")
    if is_device_path(text):
        raise A6Error("PATH_REDIRECTED",
                      "device-namespace path is not an anchor representation", "device_prefix")
    if not os.path.isabs(text):
        raise A6Error("PATH_NOT_ABSOLUTE", f"anchor path must be absolute: {text!r}")
    absolute = os.path.abspath(text)
    real = os.path.realpath(absolute)
    redirected = []
    for component in _components(absolute):
        if os.path.exists(component) and _is_reparse(component):
            redirected.append(component)
    if _norm(real) != _norm(absolute) and not redirected:
        # realpath also resolves subst drives and 8.3 spellings; any difference
        # means the caller supplied a non-canonical representation.
        redirected.append(absolute)
    alias = False
    long_form = long_path(absolute)
    if _norm(long_form) != _norm(absolute):
        alias = True
        if absolute not in redirected:
            redirected.append(absolute)
    exists = os.path.exists(real)
    if not exists:
        if not allow_missing:
            raise A6Error("FS_IDENTITY_UNVERIFIABLE", f"anchor does not exist: {absolute}")
        return FileIdentity(requested=text, absolute=absolute, real=real, exists=False,
                            redirected_components=tuple(redirected),
                            alias_spelling=alias)
    try:
        info = os.stat(real)
    except OSError as exc:
        raise A6Error("FS_IDENTITY_UNVERIFIABLE",
                      f"stat failed for {real}: {exc}") from exc
    return FileIdentity(
        requested=text, absolute=absolute, real=real, exists=True,
        volume=int(getattr(info, "st_dev", 0) or 0),
        index=int(getattr(info, "st_ino", 0) or 0),
        link_count=int(getattr(info, "st_nlink", 0) or 0),
        size=int(info.st_size), mtime_ns=int(info.st_mtime_ns),
        redirected_components=tuple(redirected), alias_spelling=alias)


def require_canonical(path: str | os.PathLike, *, allow_missing: bool = False) -> FileIdentity:
    """Identity for a production anchor: no redirect, no alias, provable file."""
    found = identity(path, allow_missing=allow_missing)
    if found.redirected_components:
        raise A6Error("PATH_REDIRECTED",
                      f"anchor path resolves through a link or alias: {found.absolute}",
                      "redirect")
    if found.exists and found.same_file_key is None:
        raise A6Error("FS_IDENTITY_UNVERIFIABLE",
                      "platform did not expose a stable file identity", "no_file_key")
    return found


def same_file(left: str | os.PathLike, right: str | os.PathLike) -> bool:
    a = identity(left, allow_missing=True)
    b = identity(right, allow_missing=True)
    if a.same_file_key is not None and b.same_file_key is not None:
        return a.same_file_key == b.same_file_key
    # At least one side does not exist: only the resolved spelling is comparable.
    return _norm(a.real) == _norm(b.real)


def assert_distinct(left_label: str, left: str | os.PathLike,
                    right_label: str, right: str | os.PathLike) -> None:
    """Reject two anchor names that resolve to one resource."""
    if same_file(left, right):
        raise A6Error("RESOURCE_IDENTITY_OVERLAP",
                      f"{left_label} and {right_label} are the same file/resource",
                      "same_resource")


def contains(root: str | os.PathLike, path: str | os.PathLike) -> bool:
    root_real = os.path.realpath(os.path.abspath(os.fspath(root)))
    path_real = os.path.realpath(os.path.abspath(os.fspath(path)))
    try:
        common = os.path.commonpath([_norm(root_real), _norm(path_real)])
    except ValueError:
        return False
    return common == _norm(root_real)


def audit_paths(paths: dict[str, str], *, allow_missing: bool = False) -> dict:
    """Identity audit for a whole anchor set. Never raises for missing entries.

    The caller decides what a missing/unverifiable entry means.  Production
    treats any ``verified=False`` entry as fail-closed.
    """
    entries = {}
    for name, value in sorted(paths.items()):
        try:
            found = require_canonical(value, allow_missing=allow_missing)
            present = bool(found.exists)
            clean = not found.redirected_components and not found.alias_spelling
            keyed = found.same_file_key is not None
            entry = {"verified": bool(present and clean and keyed), **found.as_dict()}
            if not present:
                entry.update({"error_code": "FS_IDENTITY_UNVERIFIABLE",
                              "error_branch": "missing"})
            elif not clean:
                entry.update({"error_code": "PATH_REDIRECTED",
                              "error_branch": "redirect"})
            elif not keyed:
                entry.update({"error_code": "FS_IDENTITY_UNVERIFIABLE",
                              "error_branch": "no_file_key"})
            entries[name] = entry
        except A6Error as exc:
            entries[name] = {"verified": False, "error_code": exc.code,
                             "error_branch": exc.branch, "requested": str(value)}
        except (OSError, ValueError, TypeError) as exc:
            entries[name] = {"verified": False, "error_code": "FS_IDENTITY_UNVERIFIABLE",
                             "error_branch": "exception", "detail": str(exc),
                             "requested": str(value)}
    return {
        "entries": entries,
        "verified": all(item["verified"] for item in entries.values()),
        "unverified": sorted(name for name, item in entries.items() if not item["verified"]),
        "os_isolation": "NOT_VERIFIED",
        "note": "file identity only; owner/ACL/integrity/service-SID isolation is A6.2",
    }


def pairwise_overlaps(paths: dict[str, str]) -> list[dict]:
    """Every pair of anchor names that resolve to the same resource."""
    overlaps = []
    names: Iterable[str] = sorted(paths)
    ordered = list(names)
    for i, left in enumerate(ordered):
        for right in ordered[i + 1:]:
            try:
                if same_file(paths[left], paths[right]):
                    overlaps.append({"left": left, "right": right})
            except A6Error:
                continue
    return overlaps
