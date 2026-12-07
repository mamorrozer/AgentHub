# -*- coding: utf-8 -*-
"""Small shared helpers (stdlib only)."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Optional


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(path: Path, default: Optional[Any] = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, obj: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")
    return path


def write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def rel(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def data_root() -> Path:
    """v0.4.2: testing state never lands in the program root."""
    import sys
    app_root = Path(__file__).resolve().parents[2]
    if str(app_root) not in sys.path:
        sys.path.insert(0, str(app_root))
    try:
        from agenthub_data_root import resolve
        return resolve("testing", app_root_override=app_root)
    except ImportError:
        pass
    mode = str(os.environ.get("AGENTHUB_DATA_ROOT_MODE") or "production").strip().lower()
    if mode == "test":
        value = str(os.environ.get("AGENTHUB_TEST_DATA_ROOT") or "").strip().strip('"')
        if not value:
            raise RuntimeError("TEST_DATA_ROOT_UNSET: 测试模式必须绑定独立数据根")
        test = Path(value).expanduser()
        if not test.is_absolute():
            raise RuntimeError("TEST_DATA_ROOT_RELATIVE")
        production = str(os.environ.get("AGENTHUB_DATA_DIR") or "").strip().strip('"')
        if production:
            try:
                test.resolve().relative_to(Path(production).resolve())
            except ValueError:
                pass
            else:
                raise RuntimeError("TEST_DATA_ROOT_SHARED: 测试根不能位于生产根之内")
        return test.resolve()
    value = str(os.environ.get("AGENTHUB_DATA_DIR") or "").strip().strip('"')
    if not value:
        raise RuntimeError("DATA_ROOT_UNSET: 未设置 AGENTHUB_DATA_DIR")
    root = Path(value).expanduser()
    if not root.is_absolute():
        raise RuntimeError("DATA_ROOT_RELATIVE: AGENTHUB_DATA_DIR 必须是绝对路径")
    return root.resolve()


def runs_dir(root: Path) -> Path:
    return data_root() / "testing_studio" / "runs"


def evidence_dir(root: Path) -> Path:
    return data_root() / "testing_studio" / "evidence"


def specs_dir(root: Path) -> Path:
    return data_root() / "testing_studio" / "specs"


def tools_dir(root: Path) -> Path:
    return data_root() / "testing_studio" / "tools"


def read_cases(root: Path) -> Optional[dict]:
    """Read generated cases from writable data root first, then read-only shipped specs."""
    for candidate in (specs_dir(root) / "cases_v1.json", Path(root) / "specs" / "cases_v1.json"):
        doc = read_json(candidate)
        if doc:
            return doc
    return None
