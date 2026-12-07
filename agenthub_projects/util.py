# -*- coding: utf-8 -*-
"""Small, dependency-free helpers shared by the S03 package.

Everything here is deliberately conservative: paths are normalized, parsed
lexically and then checked against the real root; reads are stable and size
bounded; writes are atomic.  None of this is a security boundary.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat as stat_module
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


class S03Error(Exception):
    """Base error with a stable machine-readable code."""

    def __init__(self, message: str, code: str = "S03_ERROR", **detail: Any):
        super().__init__(message)
        self.code = code
        self.detail = detail

    def payload(self) -> dict:
        return {"ok": False, "code": self.code, "error": str(self),
                "detail": self.detail}


class PathEscape(S03Error):
    def __init__(self, message: str, **detail: Any):
        super().__init__(message, "E_PATH_ESCAPE", **detail)


RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(("COM%d" % i) for i in range(1, 10)),
    *(("LPT%d" % i) for i in range(1, 10)),
}
CONTROL_CHARS = re.compile(r"[\x00-\x1f]")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def plus_hours(hours: float | int | None) -> str | None:
    if hours is None:
        return None
    return (datetime.now(timezone.utc) + timedelta(hours=float(hours))).isoformat()


def is_expired(value: str | None) -> bool:
    parsed = parse_iso(value)
    return bool(parsed and parsed <= datetime.now(timezone.utc))


def data_root() -> Path:
    """Single authority (W06): no historical fallback, no implicit directory."""
    import sys as _sys
    _root = Path(__file__).resolve().parents[1]
    if str(_root) not in _sys.path:
        _sys.path.insert(0, str(_root))
    from agenthub_data_root import resolve
    return resolve("s03", app_root_override=_root)


def s03_root() -> Path:
    root = data_root() / "s03"
    root.mkdir(parents=True, exist_ok=True)
    return root


def projects_root() -> Path:
    return s03_root() / "projects"


def workspaces_root() -> Path:
    return s03_root() / "workspaces"


# ---------------------------------------------------------------- cross-process writer gate
# C3: catalog.json / grants.json / the project registry / K07 policy / the N02
# allowlist are separate files, but one import updates all of them from one
# read-modify-write transaction.  The thread RLock alone only serialised the
# threads of a single process, so six concurrent import processes still lost
# records (last writer wins).  The gate below is a real OS byte-range lock on
# ``<data>/s03/.s03-writer.lock``; it is re-entrant per thread so the nested
# grant/K07 calls inside one import do not deadlock.
_PROCESS_GATE = threading.RLock()
_HELD_LOCKS: dict[tuple[str, int], list[Any]] = {}
_WRITER_TIMEOUT = 300.0


class WriterBusy(S03Error):
    def __init__(self, message: str, **detail: Any):
        super().__init__(message, "E_S03_WRITER_BUSY", **detail)


def _acquire_os_lock(handle, timeout: float) -> None:
    deadline = time.monotonic() + max(0.0, float(timeout))
    if os.name == "nt":
        import msvcrt
        while True:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise WriterBusy("另一个 S03 写入事务仍在进行（等待 %.1fs 超时）" % timeout)
                time.sleep(0.05)
    import fcntl
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise WriterBusy("另一个 S03 写入事务仍在进行（等待 %.1fs 超时）" % timeout)
            time.sleep(0.05)


def _release_os_lock(handle) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        try:
            handle.close()
        except OSError:
            pass


@contextlib.contextmanager
def writer_lock(*, timeout: float | None = None):
    """Serialise every S03 writer transaction across processes.

    The lock is taken on the S03 data directory (not the program tree), is
    re-entrant for the same thread, and is released by the OS when the process
    dies - so a crashed importer cannot leave a permanent lock behind.
    """
    root = s03_root()
    lock_path = root / ".s03-writer.lock"
    key = (norm_key(lock_path), threading.get_ident())
    waited = _WRITER_TIMEOUT if timeout is None else float(timeout)
    with _PROCESS_GATE:
        entry = _HELD_LOCKS.get(key)
        if entry is None:
            handle = lock_path.open("a+b")
            try:
                _acquire_os_lock(handle, waited)
            except BaseException:
                handle.close()
                raise
            entry = [handle, 0]
            _HELD_LOCKS[key] = entry
        entry[1] += 1
        try:
            yield lock_path
        finally:
            entry[1] -= 1
            if entry[1] <= 0:
                _HELD_LOCKS.pop(key, None)
                _release_os_lock(entry[0])


def k07_dir() -> Path:
    return s03_root() / "k07"


def k07_config_path() -> Path:
    return k07_dir() / "projects.json"


def read_json(path: Path, default: Any = None) -> Any:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    tmp = path.with_name(path.name + ".tmp.%d.%s" % (os.getpid(), uuid.uuid4().hex[:8]))
    tmp.write_text(text, encoding="utf-8")
    os.replace(str(tmp), str(path))


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d.%s" % (os.getpid(), uuid.uuid4().hex[:8]))
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(str(tmp), str(path))


def append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk: int = 65536) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def digest_json(payload: Any) -> str:
    return sha256_bytes(canonical_json(payload).encode("utf-8"))


def norm_key(value: str | Path) -> str:
    """Case-folded absolute path key used only for comparisons."""
    return os.path.normcase(os.path.normpath(str(value)))


def relative_posix(root: Path, path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError as exc:
        raise PathEscape("路径不在根目录内: %s" % path, root=str(root)) from exc


def is_reparse(stat_result: os.stat_result) -> bool:
    attrs = getattr(stat_result, "st_file_attributes", 0) or 0
    flag = getattr(stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attrs & flag)


def is_symlink_or_reparse(stat_result: os.stat_result) -> bool:
    return ((stat_result.st_mode & 0o170000) == 0o120000
            or is_reparse(stat_result))


def lstat(path: Path) -> os.stat_result:
    return os.lstat(str(path))


def validate_rel(rel: str, *, allow_empty: bool = False) -> str:
    """Validate a project-relative path and return a canonical ``a/b`` form.

    Rejects absolute paths, drives, UNC, device paths, ADS, ``..``, control
    characters, trailing dots/spaces and Windows reserved device names.
    """
    raw = str(rel or "").replace("\\", "/").strip()
    if not raw:
        if allow_empty:
            return ""
        raise PathEscape("空路径不允许")
    if len(raw) > 512:
        raise PathEscape("路径过长")
    if raw.startswith("/") or raw.startswith("//"):
        raise PathEscape("绝对路径不允许: %s" % raw)
    if re.match(r"^[A-Za-z]:", raw):
        raise PathEscape("盘符路径不允许: %s" % raw)
    if raw.startswith("//") or raw.startswith("\\\\"):
        raise PathEscape("UNC/设备路径不允许: %s" % raw)
    if CONTROL_CHARS.search(raw):
        raise PathEscape("路径包含控制字符")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise PathEscape("路径包含父目录跳转: %s" % raw)
    if len(parts) > 32:
        raise PathEscape("路径层级过深")
    for part in parts:
        if ":" in part:
            raise PathEscape("备用数据流/盘符标记不允许: %s" % part)
        if part.endswith(".") or part.endswith(" "):
            raise PathEscape("段尾点或空格不允许: %s" % part)
        stem = part.split(".", 1)[0].upper()
        if stem in RESERVED_NAMES:
            raise PathEscape("Windows 保留设备名不允许: %s" % part)
    return "/".join(parts)


def resolve_within(root: Path, rel: str, *, must_exist: bool = False) -> Path:
    """Resolve ``rel`` under ``root`` after lexical and real-path checks."""
    clean = validate_rel(rel)
    root_resolved = Path(root).resolve()
    target = (root_resolved / clean).resolve()
    try:
        common = os.path.commonpath([str(root_resolved), str(target)])
    except ValueError as exc:
        raise PathEscape("跨卷路径不允许", root=str(root_resolved)) from exc
    if norm_key(common) != norm_key(root_resolved):
        raise PathEscape("解析后的路径越界", root=str(root_resolved), target=str(target))
    if must_exist and not target.exists():
        raise S03Error("目标不存在: %s" % clean, "E_NOT_FOUND")
    return target


def read_text_stable(path: Path, max_bytes: int = 2_000_000) -> tuple[str, dict]:
    """Read a small text file without following links and detect replacement.

    Returns ``(text, meta)``.  Decodes UTF-8(BOM) / GB18030 / windows-1252
    fallbacks; rejects NUL-containing content as binary.
    """
    path = Path(path)
    before = lstat(path)
    if not stat_module.S_ISREG(before.st_mode):
        raise S03Error("不是普通文件: %s" % path, "E_NOT_FILE")
    if is_symlink_or_reparse(before):
        raise S03Error("符号链接/reparse point 不允许: %s" % path, "E_REPARSE")
    if getattr(before, "st_nlink", 1) > 1:
        raise S03Error("硬链接文件不允许: %s" % path, "E_HARDLINK")
    if before.st_size > max_bytes:
        raise S03Error("文件超过读取上限: %s" % path, "E_TOO_LARGE",
                       bytes=before.st_size, limit=max_bytes)
    data = path.read_bytes()
    after = lstat(path)
    if (before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns
            or getattr(before, "st_ino", 0) != getattr(after, "st_ino", 0)):
        raise S03Error("读取期间文件发生变化: %s" % path, "E_CHANGED")
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        text = data.decode("utf-16", errors="replace")
    elif b"\x00" in data:
        raise S03Error("二进制内容不读取: %s" % path, "E_BINARY")
    else:
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                text = data.decode(encoding)
                if encoding == "gb18030" and not re.search(r"[\u3400-\u9fff]", text):
                    continue
                break
            except UnicodeDecodeError:
                continue
        else:
            text = data.decode("utf-8", errors="replace")
    return text, {
        "bytes": before.st_size,
        "mtime_ns": before.st_mtime_ns,
        "sha256": sha256_bytes(data),
    }


def file_entry(root: Path, path: Path, *, hash_limit: int = 2_000_000) -> dict | None:
    """Metadata + optional hash for a regular file inside ``root``."""
    try:
        info = lstat(path)
        if not stat_module.S_ISREG(info.st_mode) or is_symlink_or_reparse(info):
            return None
        if getattr(info, "st_nlink", 1) > 1:
            return None
        rel = Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
        record = {"path": rel, "bytes": int(info.st_size),
                  "mtime_ns": int(info.st_mtime_ns)}
        if info.st_size <= hash_limit:
            try:
                record["sha256"] = sha256_file(path)
            except OSError:
                record["sha256"] = ""
        else:
            record["sha256"] = ""
            record["hash_skipped"] = "too_large"
        return record
    except (OSError, ValueError):
        return None


def human_bytes(value: int | float) -> str:
    number = float(value or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if number < 1024 or unit == "TB":
            return "%.1f %s" % (number, unit) if unit != "B" else "%d B" % number
        number /= 1024
    return "%.1f TB" % number


def monotonic_ms() -> int:
    return int(time.monotonic() * 1000)
