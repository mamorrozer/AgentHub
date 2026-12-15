"""文件交换记录：阶段进度 + 产物哈希。

传输本体仍然走 L02 ``Gateway.file_put/file_get``（客体内 sandbox，单文件 8MB），
本模块只负责：
- 传输前计算 sha256（分块，带进度）；
- 记录阶段（hashing / sending / receiving / verifying / done / failed）；
- 校验客体返回的 sha256 与本地值；
- 产物哈希对外展示（截断用于 UI，完整值用于验收）。
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
import uuid
from typing import Any

MAX_BYTES_DEFAULT = 8 * 1024 * 1024
PHASES = ("queued", "hashing", "sending", "receiving", "verifying", "done", "failed")

# Windows 设备名与危险片段
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
             *(f"lpt{i}" for i in range(1, 10))}


class UnsafeName(ValueError):
    code = "FILE_NAME_UNSAFE"


def safe_remote_name(name: str) -> str:
    raw = str(name or "").strip().replace("\\", "/")
    if ".." in raw.split("/"):
        raise UnsafeName("remote name must not contain '..'")
    base = os.path.basename(raw)
    if not base or base in (".", ".."):
        raise UnsafeName("empty remote name")
    if base.split(".")[0].lower() in _RESERVED:
        raise UnsafeName("reserved device name")
    if len(base) > 120:
        raise UnsafeName("remote name too long")
    if not re.match(r"^[\w\u4e00-\u9fa5.\- ()+@]+$", base, re.UNICODE):
        raise UnsafeName("remote name contains unsupported characters")
    return base


def sha256_file(path: str, *, chunk: int = 65536,
                progress=None) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = os.path.getsize(path)
    done = 0
    with open(path, "rb") as handle:
        while True:
            block = handle.read(max(1024, int(chunk)))
            if not block:
                break
            digest.update(block)
            done += len(block)
            if progress:
                progress(done, total)
    return digest.hexdigest(), total


def check_size(path: str, max_bytes: int = MAX_BYTES_DEFAULT) -> int:
    size = os.path.getsize(path)
    if size > int(max_bytes):
        raise FileTooLarge("FILE_TOO_LARGE",
                           "file %d bytes > limit %d" % (size, int(max_bytes)))
    if size <= 0:
        raise FileTooLarge("FILE_EMPTY", "empty file")
    return size


class FileTooLarge(RuntimeError):
    def __init__(self, code: str, detail: str):
        super().__init__("%s: %s" % (code, detail))
        self.code = code
        self.detail = detail


class TransferBook:
    def __init__(self, *, max_records: int = 30, max_bytes: int = MAX_BYTES_DEFAULT,
                 chunk: int = 65536):
        self.max_records = max(5, int(max_records))
        self.max_bytes = int(max_bytes)
        self.chunk = max(4096, int(chunk))
        self._items: list[dict] = []
        self._lock = threading.Lock()

    def create(self, direction: str, name: str, bytes_total: int = 0,
               *, local_path: str = "") -> dict:
        record = {
            "id": "tr-%s" % uuid.uuid4().hex[:8],
            "direction": direction, "name": name,
            "bytes_total": int(bytes_total), "bytes_done": 0,
            "phase": "queued", "ratio": 0.0, "sha256": "", "remote_sha256": "",
            "verified": None, "local_path": local_path,
            "started_at": _now(), "updated_at": _now(), "error": "",
        }
        with self._lock:
            self._items.insert(0, record)
            del self._items[self.max_records:]
        return dict(record)

    def update(self, transfer_id: str, **fields) -> dict:
        with self._lock:
            for item in self._items:
                if item["id"] != transfer_id:
                    continue
                item.update(fields)
                item["updated_at"] = _now()
                if item.get("bytes_total"):
                    item["bytes_done"] = max(0, min(int(item.get("bytes_done") or 0),
                                                   int(item["bytes_total"])))
                item["ratio"] = round(_ratio(item), 3)
                return dict(item)
        raise KeyError(transfer_id)

    def snapshot(self, limit: int = 10) -> list[dict]:
        with self._lock:
            return [dict(item) for item in self._items[:limit]]

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


def _ratio(item: dict) -> float:
    phase = item.get("phase")
    if phase == "done":
        return 1.0
    if phase == "queued":
        return 0.0
    total = max(1, int(item.get("bytes_total") or 0))
    frac = min(1.0, max(0.0, float(item.get("bytes_done") or 0) / total))
    if phase == "hashing":
        return 0.25 * frac
    if phase == "sending":
        return 0.25 + 0.65 * frac
    if phase == "receiving":
        return 0.25 + 0.65 * frac
    if phase == "verifying":
        return 0.90 + 0.10 * frac
    if phase == "failed":
        return min(0.9, 0.25 + 0.65 * frac)
    return frac


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def public_transfer(item: dict) -> dict[str, Any]:
    out = dict(item)
    out["sha256_short"] = (item.get("sha256") or "")[:16]
    out["remote_sha256_short"] = (item.get("remote_sha256") or "")[:16]
    out["size_label"] = _size_label(int(item.get("bytes_total") or 0))
    return out


def _size_label(size: int) -> str:
    if size >= 1024 * 1024:
        return "%.1f MB" % (size / 1048576.0)
    if size >= 1024:
        return "%.1f KB" % (size / 1024.0)
    return "%d B" % size
