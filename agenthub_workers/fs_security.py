"""Filesystem safety primitives for publishing model output into a user project.

Threat model (Windows first, defensive on POSIX)
------------------------------------------------
A publish step takes a path that a *model* produced and turns it into a file in
the user's project.  The name is not authority, and the filesystem is not a
string.  This module therefore treats every one of the following as a refusal:

* a symbolic link, a directory junction / mount point, or any other reparse
  point in any component between the project root and the target
  (``Path.is_symlink()`` alone returns ``False`` for a Windows junction under
  Python 3.12; ``FILE_ATTRIBUTE_REPARSE_POINT`` is the authoritative bit);
* an existing target that is a hard link to a file outside the project
  (replacing the *name* is safe, writing *through* it is not - so it is
  refused instead of being relied on);
* path traversal, absolute / drive-qualified / UNC paths, device paths
  (``\\\\.\\`` and ``\\\\?\\``), alternate data streams (``name:stream``),
  reserved device names (``CON``, ``NUL``, ``COM1`` ...), reserved characters
  (``< > " | ? *``), control characters and trailing dots or spaces - all of
  which Windows silently maps onto a different file;
* case-insensitive aliasing: on Windows ``Tests/x`` and ``tests/x`` are the
  same object, so protected-prefix checks and duplicate checks compare
  case-folded;
* a file/directory conflict between two declared outputs (``a/b`` as a file
  and ``a/b/c`` as a file cannot both exist);
* the TOCTOU window between "check the path" and "write the path": every
  existing directory from the project root down to the target's parent is
  opened and held for the duration of the write with a share mode that denies
  delete / rename, so the path cannot be swapped underneath us; the final path
  is then re-read from a file handle after the write and compared with the
  expected path.

What this is NOT
----------------
This is not an OS sandbox and not a claim of complete isolation.  A process
running as the same user can still change file *contents* while the handles
are held (it cannot change the directory chain, but it can rewrite a file we
are about to replace); the post-write hash check detects that and the batch is
rolled back.  Kernel-level attacks, filters, and a compromised OS are out of
scope.  When any check cannot be completed, the caller must refuse automatic
publication and keep the isolated artifact for human inspection - that policy
lives in ``l01.delivery`` and the ``DELIVERY_SECURITY_CONTRACT``.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import re
import stat
import sys
from pathlib import Path

# Must stay byte-identical with ``u01.contracts.DEFAULT_PROTECTED``; the
# contract test ``test_08_protected_defaults_agree`` fails otherwise.
PROTECTED_DEFAULTS = (
    "tests/", ".agenthub/", ".agenthub_personal/", "config/", "pyproject.toml",
    "setup.cfg", "setup.py", "requirements.txt", ".github/",
)

MAX_COMPONENT = 255
MAX_PATH_COMPONENTS = 64

FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
FILE_ATTRIBUTE_DIRECTORY = 0x0010
FILE_ATTRIBUTE_DEVICE = 0x0040

_RESERVED_CHARS = set('<>"|?*')
_CONTROL_CHARS = set(chr(code) for code in range(0, 32))
_DEVICE_NAMES = ({"con", "prn", "aux", "nul", "clock$"}
                 | {"com%d" % index for index in range(0, 10)}
                 | {"lpt%d" % index for index in range(0, 10)})

_IS_WINDOWS = os.name == "nt"


class PathSafetyError(RuntimeError):
    """A refused path.  ``code`` is stable and machine-readable."""

    def __init__(self, code: str, detail: str):
        super().__init__("%s: %s" % (code, detail))
        self.code = str(code)
        self.detail = str(detail)


# ---------------------------------------------------------------------------
# Path canonicalisation and string-level validation
# ---------------------------------------------------------------------------

def _strip_long_prefix(text: str) -> str:
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def canonical(path) -> str:
    """Return the real, case-folded path used for containment comparisons."""
    raw = os.path.abspath(str(path))
    real = os.path.realpath(raw)
    real = _strip_long_prefix(real)
    return os.path.normcase(real)


def display(path) -> str:
    """Absolute path as the user should see it (no case folding)."""
    return _strip_long_prefix(os.path.realpath(os.path.abspath(str(path))))


def long_path(path) -> str:
    """``\\\\?\\``-prefixed form so Win32 accepts paths beyond MAX_PATH."""
    raw = os.path.abspath(str(path))
    if raw.startswith("\\\\?\\"):
        return raw
    if raw.startswith("\\\\"):
        return "\\\\?\\UNC\\" + raw[2:]
    return "\\\\?\\" + raw


def containment(root, target) -> bool:
    """True when ``target``'s real path is at or below ``root``'s real path."""
    root_real = canonical(root).rstrip("\\")
    target_real = canonical(target)
    if not root_real:
        return False
    return target_real == root_real or target_real.startswith(root_real + "\\")


def _component_problem(part: str) -> tuple[str, str] | None:
    if part in ("", "."):
        return ("PATH_INVALID", "empty path component")
    if part == "..":
        return ("PATH_ESCAPE", "'..' component")
    if any(char in _CONTROL_CHARS for char in part):
        return ("PATH_CONTROL_CHAR", "control character in %r" % part)
    if ":" in part:
        return ("PATH_ALTERNATE_DATA_STREAM",
                "':' in %r would address a drive or an alternate data stream" % part)
    if any(char in _RESERVED_CHARS for char in part):
        return ("PATH_RESERVED_CHARACTER", "reserved character in %r" % part)
    if part[-1] in (" ", "."):
        return ("PATH_TRAILING_DOT_OR_SPACE",
                "%r ends with a dot or space; Windows would strip it" % part)
    stem = part.split(".")[0].strip().lower()
    if stem in _DEVICE_NAMES:
        return ("PATH_DEVICE_NAME", "%r is a reserved device name" % part)
    if len(part) > MAX_COMPONENT:
        return ("PATH_COMPONENT_TOO_LONG",
                "component %r exceeds %d characters" % (part, MAX_COMPONENT))
    return None


def check_relative(value, *, label: str = "path") -> str:
    """Validate one declared project-relative path and return its POSIX form."""
    if not isinstance(value, str) or not value.strip():
        raise PathSafetyError("PATH_INVALID", "%s must be a non-empty string" % label)
    raw = value
    text = raw.replace("\\", "/")
    if "\x00" in text:
        raise PathSafetyError("PATH_NUL_BYTE", "%s contains NUL" % label)
    # Win32 namespace prefixes are checked before the generic UNC rule, because
    # a normalized ``\\?\`` and ``\\.\`` both start with two separators.
    if text.startswith("//?/") or text.startswith("//./"):
        raise PathSafetyError("PATH_DEVICE_PATH", "%s is a Win32 device path" % label)
    if text.startswith("//"):
        raise PathSafetyError("PATH_UNC", "%s is a UNC path" % label)
    if text.startswith("/"):
        raise PathSafetyError("PATH_ABSOLUTE", "%s is absolute" % label)
    if re.match(r"^[A-Za-z]:", text):
        raise PathSafetyError("PATH_ABSOLUTE", "%s is drive-qualified" % label)
    parts = [part for part in text.split("/") if part != ""]
    if not parts:
        raise PathSafetyError("PATH_INVALID", "%s is empty" % label)
    if len(parts) > MAX_PATH_COMPONENTS:
        raise PathSafetyError("PATH_TOO_DEEP", "%s has too many components" % label)
    for part in parts:
        problem = _component_problem(part)
        if problem:
            raise PathSafetyError(problem[0], "%s: %s" % (label, problem[1]))
    return "/".join(parts)


def _protected_norm(item) -> str:
    return str(item or "").replace("\\", "/").strip("/").casefold()


def is_protected(rel: str, protected=PROTECTED_DEFAULTS) -> bool:
    """Case-folded prefix test; a declared list can never remove a default."""
    candidate = str(rel).replace("\\", "/").casefold()
    for item in union_protected(protected):
        prefix = _protected_norm(item)
        if not prefix:
            continue
        if candidate == prefix or candidate.startswith(prefix + "/"):
            return True
    return False


def union_protected(declared=None) -> tuple[str, ...]:
    """Defaults are always enforced; a declaration may only add paths."""
    merged = {_protected_norm(item): item for item in PROTECTED_DEFAULTS}
    for item in declared or []:
        key = _protected_norm(item)
        if key:
            merged.setdefault(key, str(item))
    return tuple(merged.values())


def check_declared_set(rels, protected=PROTECTED_DEFAULTS) -> list[str]:
    """Validate a whole declared output set: names, protected paths, aliases."""
    normalized = [check_relative(rel, label="outputs[]") for rel in rels]
    folded = {}
    for rel in normalized:
        if is_protected(rel, protected):
            raise PathSafetyError("PATH_PROTECTED", "protected path cannot be an output: %s" % rel)
        key = rel.casefold()
        if key in folded:
            raise PathSafetyError("PATH_CASE_COLLISION",
                                  "%r and %r are the same file on Windows"
                                  % (folded[key], rel))
        folded[key] = rel
    for rel in normalized:
        key = rel.casefold()
        parts = key.split("/")
        for depth in range(1, len(parts)):
            prefix = "/".join(parts[:depth])
            if prefix in folded:
                raise PathSafetyError(
                    "PATH_FILE_DIRECTORY_CONFLICT",
                    "%r is declared both as a file and as a directory of %r"
                    % (folded[prefix], rel))
    return normalized


# ---------------------------------------------------------------------------
# Reparse point / hard link inspection
# ---------------------------------------------------------------------------

def _lstat(path) -> os.stat_result | None:
    try:
        return os.lstat(str(path))
    except FileNotFoundError:
        return None
    except OSError:
        # An unreadable path is not a proven-safe path.
        return None


def _attributes(info: os.stat_result | None) -> int:
    return int(getattr(info, "st_file_attributes", 0) or 0)


def reparse_kind(path) -> str | None:
    """Classify a path as a link without trusting ``Path.is_symlink()``."""
    info = _lstat(path)
    if info is None:
        return None
    if stat.S_ISLNK(info.st_mode):
        return "symlink"
    attributes = _attributes(info)
    if attributes & FILE_ATTRIBUTE_REPARSE_POINT:
        if attributes & FILE_ATTRIBUTE_DIRECTORY:
            try:
                if Path(str(path)).is_junction():
                    return "junction"
            except (AttributeError, OSError):
                pass
            return "reparse-directory"
        return "reparse-file"
    if attributes & FILE_ATTRIBUTE_DEVICE:
        return "device"
    return None


def link_report(path) -> dict:
    """Diagnostics used by the negative probes and the publish receipt."""
    info = _lstat(path)
    report = {"path": str(path), "exists": info is not None,
              "lstat": None, "is_symlink": None, "is_junction": None,
              "reparse": None, "nlink": None, "attributes": None,
              "realpath": None}
    if info is not None:
        report["is_symlink"] = Path(str(path)).is_symlink()
        try:
            report["is_junction"] = Path(str(path)).is_junction()
        except (AttributeError, OSError):
            report["is_junction"] = None
        report["lstat"] = "FILE_ATTRIBUTE_REPARSE_POINT" \
            if _attributes(info) & FILE_ATTRIBUTE_REPARSE_POINT else "regular"
        report["attributes"] = _attributes(info)
        report["nlink"] = int(getattr(info, "st_nlink", 0) or 0)
        report["reparse"] = reparse_kind(path)
    try:
        report["realpath"] = display(path)
    except OSError:
        report["realpath"] = None
    return report


def assert_no_links_in_chain(root, target, *, code: str = "PATH_SYMLINK") -> None:
    """Refuse any link/reparse component between ``root`` and ``target``.

    Uses the realpath first (a junction moves the resolved path out of the
    root), then the ``lstat`` reparse bit on every existing component, so a
    junction that points back *inside* the project is refused too.
    """
    root_path = Path(str(root))
    target_path = Path(str(target))
    root_real = canonical(root_path)
    target_real = canonical(target_path)
    if target_real == root_real:
        for path in (root_path, target_path):
            kind = reparse_kind(path)
            if kind is not None:
                raise PathSafetyError(code, "%s is a %s" % (path, kind))
        return
    if not containment(root_path, target_path.parent):
        raise PathSafetyError(code, "target escapes the project root: %s" % target_path)
    cursor = target_path
    while True:
        kind = reparse_kind(cursor)
        if kind is not None:
            raise PathSafetyError(code, "%s is a %s" % (cursor, kind))
        if canonical(cursor) == root_real or cursor.parent == cursor:
            break
        cursor = cursor.parent


# ---------------------------------------------------------------------------
# Pinning: hold directory handles so the checked path cannot be swapped
# ---------------------------------------------------------------------------

if _IS_WINDOWS:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _CreateFileW = _k32.CreateFileW
    _CreateFileW.restype = ctypes.c_void_p
    _CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p,
                             wt.DWORD, wt.DWORD, ctypes.c_void_p]
    _GetFinalPathNameByHandleW = _k32.GetFinalPathNameByHandleW
    _GetFinalPathNameByHandleW.restype = wt.DWORD
    _GetFinalPathNameByHandleW.argtypes = [ctypes.c_void_p, wt.LPWSTR, wt.DWORD, wt.DWORD]
    _CloseHandle = _k32.CloseHandle
    _CloseHandle.restype = wt.BOOL
    _CloseHandle.argtypes = [ctypes.c_void_p]

GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def _open_directory(path) -> int:
    """Open a directory; sharing denies delete/rename so the path is pinned."""
    handle = _CreateFileW(long_path(path), GENERIC_READ,
                          FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                          OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, None)
    if handle in (None, INVALID_HANDLE_VALUE) or ctypes.c_void_p(handle).value == INVALID_HANDLE_VALUE:
        raise PathSafetyError("PATH_OPEN_FAILED",
                              "cannot open directory %s (WinError %d)"
                              % (path, ctypes.get_last_error()))
    return handle


def _final_path(handle) -> str:
    size = 4096
    while size <= 65536:
        buffer = ctypes.create_unicode_buffer(size)
        length = _GetFinalPathNameByHandleW(handle, buffer, size, 0)
        if length == 0:
            raise PathSafetyError("PATH_HANDLE_QUERY_FAILED",
                                  "GetFinalPathNameByHandle failed (WinError %d)"
                                  % ctypes.get_last_error())
        if length < size:
            return _strip_long_prefix(buffer.value)
        size = length + 1
    raise PathSafetyError("PATH_HANDLE_QUERY_FAILED", "final path is absurdly long")


class PinnedDirectory:
    """A directory handle (or, on POSIX, just the verified path)."""

    __slots__ = ("path", "_handle", "_closed")

    def __init__(self, path, handle):
        self.path = Path(str(path))
        self._handle = handle
        self._closed = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if _IS_WINDOWS and self._handle:
            _CloseHandle(self._handle)
            self._handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


class PinnedTarget:
    """The verified chain for one declared artifact.

    ``directories`` holds one pinned handle per existing ancestor from the
    project root down to the target's parent.  ``final_path`` is the path the
    OS reports for the parent, so the caller can record what it really wrote.
    """

    __slots__ = ("root", "rel", "target", "final_parent", "directories",
                 "created", "leaf")

    def __init__(self, root, rel, target, final_parent, directories, created, leaf):
        self.root = Path(str(root))
        self.rel = rel
        self.target = Path(str(target))
        self.final_parent = final_parent
        self.directories = directories
        self.created = created
        self.leaf = leaf

    def close(self) -> None:
        for directory in self.directories:
            directory.close()
        self.directories = []

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


def _open_dir_checked(path) -> PinnedDirectory:
    """Open a directory and prove the OS resolves it to the expected path."""
    expected = canonical(path)
    if _IS_WINDOWS:
        handle = _open_directory(path)
        pinned = PinnedDirectory(path, handle)
        try:
            actual = _final_path(pinned._handle)
        except PathSafetyError:
            pinned.close()
            raise
        if canonical(actual) != expected:
            pinned.close()
            raise PathSafetyError(
                "PATH_ALIAS_OR_REPARSE",
                "%s resolves to %s instead of %s" % (path, actual, display(path)))
        return pinned
    info = os.lstat(str(path))
    if stat.S_ISLNK(info.st_mode):
        raise PathSafetyError("PATH_REPARSE_POINT", "%s is a symlink" % path)
    if not stat.S_ISDIR(info.st_mode):
        raise PathSafetyError("PATH_NOT_A_DIRECTORY", "%s is not a directory" % path)
    return PinnedDirectory(path, None)


def _ancestor_paths(root, rel: str) -> list[Path]:
    cursor = Path(str(root))
    out = []
    for part in rel.split("/")[:-1]:
        cursor = cursor / part
        out.append(cursor)
    return out


def directory_identities(root, rel: str) -> dict[str, tuple[int, int]]:
    """File identity of every existing ancestor directory.

    A rename followed by a re-create keeps the *name* but changes ``(st_dev,
    st_ino)``; comparing these values is how a publish notices that the
    directory it checked is not the directory it is about to write into.
    Paths that do not exist yet (legitimate new subdirectories) are skipped.
    """
    recorded = {}
    for path in _ancestor_paths(root, rel):
        info = _lstat(path)
        if info is None or reparse_kind(path) is not None or not stat.S_ISDIR(info.st_mode):
            continue
        recorded[os.path.normcase(str(path))] = (int(info.st_dev), int(info.st_ino))
    return recorded


def assert_directories_unchanged(root, rel: str,
                                 recorded: dict[str, tuple[int, int]]) -> None:
    """Refuse when a directory checked earlier has been swapped for another."""
    for path in _ancestor_paths(root, rel):
        key = os.path.normcase(str(path))
        if key not in recorded:
            continue
        info = _lstat(path)
        if info is None:
            raise PathSafetyError("PROJECT_DIRECTORY_CHANGED",
                                  "%s disappeared after it was checked" % path)
        current = (int(info.st_dev), int(info.st_ino))
        if current != recorded[key]:
            raise PathSafetyError("PROJECT_DIRECTORY_CHANGED",
                                  "%s was replaced after it was checked" % path)


def pin_target(root, rel, *, create_parents: bool = True,
               allow_hardlink: bool = False) -> PinnedTarget:
    """Walk and pin ``rel`` under ``root``; refuse links, aliases, hard links."""
    rel = check_relative(rel, label="target")
    root_path = Path(str(root))
    if not root_path.is_dir():
        raise PathSafetyError("PROJECT_ROOT_MISSING", "%s is not a directory" % root_path)
    pinned_root = _open_dir_checked(root_path)
    directories = [pinned_root]
    current = pinned_root.path
    created = []
    parts = rel.split("/")
    try:
        for part in parts[:-1]:
            next_path = current / part
            expected = canonical(next_path)
            info = _lstat(next_path)
            if info is None:
                if not create_parents:
                    raise PathSafetyError("PATH_PARENT_MISSING", "%s is missing" % next_path)
                os.mkdir(next_path)
                created.append(str(next_path))
                info = _lstat(next_path)
                if info is None:
                    raise PathSafetyError("PATH_PARENT_MISSING", "%s was not created" % next_path)
            kind = reparse_kind(next_path)
            if kind is not None:
                raise PathSafetyError("PATH_REPARSE_POINT",
                                      "%s is a %s" % (next_path, kind))
            if not stat.S_ISDIR(info.st_mode):
                raise PathSafetyError("PATH_NOT_A_DIRECTORY",
                                      "%s is not a directory" % next_path)
            pinned = _open_dir_checked(next_path)
            if canonical(pinned.path) != expected:
                pinned.close()
                raise PathSafetyError("PATH_ALIAS", "%s is not canonical" % next_path)
            directories.append(pinned)
            current = next_path

        target = current / parts[-1]
        leaf = {"exists": False, "kind": None, "nlink": 0, "size": None}
        info = _lstat(target)
        if info is not None:
            kind = reparse_kind(target)
            if kind is not None:
                raise PathSafetyError("PATH_TARGET_REPARSE_POINT",
                                      "%s is a %s" % (target, kind))
            if not stat.S_ISREG(info.st_mode):
                raise PathSafetyError("PATH_TARGET_NOT_REGULAR",
                                      "%s is not a regular file" % target)
            leaf = {"exists": True, "kind": "file",
                    "nlink": int(getattr(info, "st_nlink", 0) or 0),
                    "size": int(info.st_size)}
            if leaf["nlink"] > 1 and not allow_hardlink:
                raise PathSafetyError(
                    "PATH_TARGET_HARDLINK",
                    "%s has %d hard links; replacing the name is safe but the "
                    "extra link makes the real object ambiguous"
                    % (target, leaf["nlink"]))
        final_parent = _final_path(directories[-1]._handle) if _IS_WINDOWS \
            else display(current)
        if canonical(final_parent) != canonical(current):
            raise PathSafetyError("PATH_ALIAS",
                                  "%s reports parent %s" % (current, final_parent))
        return PinnedTarget(root_path, rel, target, final_parent,
                            directories, created, leaf)
    except BaseException:
        for directory in directories:
            directory.close()
        raise


def open_file_final(path) -> str:
    """Final path of an existing file, read through a handle (not a string)."""
    if _IS_WINDOWS:
        handle = _CreateFileW(long_path(path), GENERIC_READ,
                              FILE_SHARE_READ | FILE_SHARE_WRITE | 0x4, None,
                              OPEN_EXISTING, 0, None)
        if handle in (None, INVALID_HANDLE_VALUE) \
                or ctypes.c_void_p(handle).value == INVALID_HANDLE_VALUE:
            raise PathSafetyError("PATH_OPEN_FAILED",
                                  "cannot open %s (WinError %d)"
                                  % (path, ctypes.get_last_error()))
        try:
            return _final_path(handle)
        finally:
            _CloseHandle(handle)
    return display(path)


def assert_written(pinned: PinnedTarget, expected_sha256: str,
                   hash_function) -> dict:
    """Prove a just-written file is where we meant to put it, byte for byte."""
    if not pinned.target.is_file():
        raise PathSafetyError("PUBLISHED_FILE_MISSING", "%s is absent" % pinned.target)
    final = open_file_final(pinned.target)
    expected = canonical(os.path.join(pinned.final_parent, pinned.rel.split("/")[-1]))
    if canonical(final) != expected:
        raise PathSafetyError("PUBLISHED_PATH_ALIAS",
                              "%s resolves to %s" % (pinned.target, final))
    kind = reparse_kind(pinned.target)
    if kind is not None:
        raise PathSafetyError("PUBLISHED_TARGET_REPARSE_POINT",
                              "%s became a %s after the write" % (pinned.target, kind))
    actual = hash_function(pinned.target)
    if str(actual).lower() != str(expected_sha256).lower():
        raise PathSafetyError("PUBLISHED_HASH_MISMATCH",
                              "%s has %s, expected %s"
                              % (pinned.target, actual, expected_sha256))
    return {"final_path": display(pinned.target), "final_path_from_handle": final,
            "sha256": actual, "bytes": pinned.target.stat().st_size}


# ---------------------------------------------------------------------------
# Staging directory (isolated from the deliverable namespace)
# ---------------------------------------------------------------------------

def prepare_staging(root, name: str) -> PinnedTarget:
    """Create/pin an isolated staging directory and return its pin.

    ``name`` is a caller-generated identifier; the directory is created
    exclusively so a pre-existing link cannot be followed.
    """
    root_path = Path(str(root))
    if not root_path.is_dir():
        raise PathSafetyError("STAGING_ROOT_MISSING", "%s is missing" % root_path)
    pinned_root = _open_dir_checked(root_path)
    target = root_path / name
    try:
        info = _lstat(target)
        if info is not None:
            raise PathSafetyError("STAGING_ALREADY_EXISTS", "%s exists" % target)
        os.mkdir(target)
        pinned = _open_dir_checked(target)
    except BaseException:
        pinned_root.close()
        raise
    return PinnedTarget(root_path, name, target, _final_path(pinned._handle)
                        if _IS_WINDOWS else display(target),
                        [pinned_root, pinned], [str(target)],
                        {"exists": True, "kind": "directory", "nlink": 0, "size": None})


# ---------------------------------------------------------------------------
# Self-description used by the contract document
# ---------------------------------------------------------------------------

def capabilities() -> dict:
    """What this build actually enforces, for evidence - never for marketing."""
    return {
        "platform": sys.platform,
        "windows_handles": bool(_IS_WINDOWS),
        "junction_detection": "lstat:FILE_ATTRIBUTE_REPARSE_POINT",
        "path_is_symlink_trusted_for_links": False,
        "hardlink_detection": "lstat:st_nlink>1",
        "toctou_mitigation": ("directory handles pinned without FILE_SHARE_DELETE"
                              if _IS_WINDOWS else "lstat chain re-check (POSIX)"),
        "residual_risk": ("same-user process can still rewrite file contents "
                          "between the replace and the hash check; detected and "
                          "rolled back. Kernel-level attacks are out of scope."),
    }
