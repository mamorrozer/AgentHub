# -*- coding: utf-8 -*-
"""Where the collaboration data lives, and how a manifest is read/written.

Fail-closed, like the rest of AgentHub: there is **no** implicit fallback to a
historical data root.  The console either finds an explicit collaboration
workspace or it says so on screen instead of inventing one.

Resolution order for the workspace root:

1. ``AGENTHUB_COLLAB_ROOT`` (absolute path, the operator's explicit choice);
2. ``<AGENTHUB_DATA_DIR>/collab`` when the data root is configured and the
   directory already exists;
3. otherwise: not configured (read-only pages explain how to set it).

One JSON file in the root is one *project* (one AA04 batch).  Adding a project
therefore means dropping another manifest next to the first one — this console
never keeps a project registry of its own.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

ENV_ROOT = "AGENTHUB_COLLAB_ROOT"
ENV_MANIFEST = "AGENTHUB_COLLAB_MANIFEST"
ENV_DATA_DIR = "AGENTHUB_DATA_DIR"

HINT = ("在环境变量里指定 %s（绝对路径），例如 "
        "set %s=<drill_workspace 的绝对路径>" % (ENV_ROOT, ENV_ROOT))


class CollabRootError(RuntimeError):
    """Raised when the console was asked to write without a configured root."""

    code = "COLLAB_ROOT_NOT_CONFIGURED"


def _abs(value: str) -> Path | None:
    text = str(value or "").strip()
    if not text:
        return None
    path = Path(text)
    if not path.is_absolute():
        return None
    return path


def root() -> Path | None:
    """Return the configured collaboration workspace, or ``None``."""
    explicit = _abs(os.environ.get(ENV_ROOT, ""))
    if explicit is not None:
        return explicit
    data_dir = _abs(os.environ.get(ENV_DATA_DIR, ""))
    if data_dir is not None:
        candidate = data_dir / "collab"
        if candidate.is_dir():
            return candidate
    return None


def require_root() -> Path:
    found = root()
    if found is None:
        raise CollabRootError("协作工作区未配置。" + HINT)
    if not found.is_dir():
        raise CollabRootError("协作工作区不存在：%s" % found)
    return found


def list_manifests(base: Path) -> list[Path]:
    """Every top-level ``*.json`` is a project manifest (one AA04 batch)."""
    explicit = _abs(os.environ.get(ENV_MANIFEST, ""))
    if explicit is not None and explicit.is_file():
        return [explicit]
    out = []
    for path in sorted(Path(base).glob("*.json")):
        name = path.name
        if name.startswith("_") or name.endswith(".receipt.json"):
            continue
        out.append(path)
    return out


def read_json(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise
    except ValueError as exc:
        raise ValueError("%s 不是合法 JSON：%s" % (Path(path).name, exc))


def write_json_atomic(path: Path, doc: dict) -> Path:
    """Write through a temp file in the same folder, then replace.

    A half-written manifest would make every task in the project unreadable, so
    the replace is atomic on purpose.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n",
                                         dir=str(path.parent), prefix=".tmp-",
                                         suffix=".json", delete=False)
    try:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.replace(handle.name, str(path))
    finally:
        if not handle.closed:
            handle.close()
        if os.path.exists(handle.name):
            try:
                os.unlink(handle.name)
            except OSError:
                pass
    return path


def describe() -> dict:
    base = root()
    if base is None:
        return {"configured": False, "root": "", "manifests": [], "hint": HINT}
    manifests = list_manifests(base) if base.is_dir() else []
    return {"configured": True, "root": str(base), "exists": base.is_dir(),
            "manifests": [str(p) for p in manifests],
            "names": [p.stem for p in manifests], "hint": HINT}
