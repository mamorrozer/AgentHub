# -*- coding: utf-8 -*-
"""Version and data-location facts.

``VERSION.json`` is the single source of truth (N01).  When it is missing the
layer still reports the version it can actually prove (a declared constant in
the panel source) and labels the identity as ``WEAK`` rather than guessing from
a folder or ZIP name.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import paths

SCHEMA = "agenthub.ux.identity/1"

_VERSION_RE = re.compile(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']')


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return default


def manifest() -> dict:
    doc = _read_json(paths.version_file(), None)
    return doc if isinstance(doc, dict) else {}


def _declared_panel_version() -> str | None:
    for candidate in (paths.APP_ROOT / "app" / "l05" / "l05_views.py",
                      paths.APP_ROOT / "src" / "app" / "l05" / "l05_views.py",
                      paths.APP_ROOT / "src" / "personal" / "panel" / "server.py",
                      paths.APP_ROOT / "personal" / "panel" / "server.py"):
        try:
            text = candidate.read_text(encoding="utf-8-sig")
        except OSError:
            continue
        match = _VERSION_RE.search(text)
        if match:
            return match.group(1)
    return None


def identity() -> dict:
    doc = manifest()
    identity_state = "STRONG" if doc.get("version") else "WEAK"
    version = doc.get("version") or _declared_panel_version() or "UNKNOWN"
    app_root = doc.get("app_root") or str(paths.APP_ROOT)
    return {
        "schema": SCHEMA,
        "product": doc.get("product") or "AgentHub",
        "version": version,
        "channel": doc.get("channel") or ("dev" if identity_state == "WEAK" else "unknown"),
        "build_id": doc.get("build_id") or "WEAK",
        "baseline_id": doc.get("baseline_id"),
        "identity_state": identity_state,
        "manifest": paths.rel(paths.version_file()),
        "manifest_present": bool(doc),
        "app_root": app_root,
        "data_root": str(paths.data_root()),
        "l05_data_root": str(paths.l05_data_root()),
        "data_root_env": (paths._env("AGENTHUB_DATA_DIR") or ""),
        "l05_data_root_env": (paths._env("L05_DATA_DIR") or ""),
        "python": sys.version.split()[0],
        "interpreter": paths.python_executable(),
        "venv": bool(paths.venv_python()),
        "source_digest_recorded": doc.get("source_digest"),
        "source_digest_state": "UNCHECKED",
        "components": sorted((doc.get("components") or {}).keys()),
    }


def digest_check() -> dict:
    """Recompute the tree digest through N01 when it is installed."""
    try:
        from agenthub_runtime import version as runtime_version
    except Exception:  # noqa: BLE001 - old install without the runtime package
        return {"state": "UNAVAILABLE", "detail": "agenthub_runtime 未安装，无法重算摘要"}
    recorded = manifest().get("source_digest")
    try:
        current = runtime_version.source_digest(paths.APP_ROOT)
    except Exception as exc:  # noqa: BLE001
        return {"state": "UNAVAILABLE", "detail": "%s: %s" % (type(exc).__name__, exc)}
    if not recorded:
        return {"state": "NO_RECORD", "current": current.get("sha256"),
                "files": current.get("files")}
    state = "MATCH" if current.get("sha256") == recorded else "DRIFT"
    return {"state": state, "recorded": recorded, "current": current.get("sha256"),
            "files": current.get("files"),
            "detail": ("源码与构建记录一致" if state == "MATCH" else
                       "开发副本漂移（正常）；发行渠道下代表程序文件被改动")}


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def human_time(epoch) -> str:
    try:
        return datetime.fromtimestamp(float(epoch)).astimezone().isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return ""
