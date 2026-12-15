# -*- coding: utf-8 -*-
"""Facts about paths, data root, port preference and disk - read-only."""
from __future__ import annotations

import json
import os
import shutil
import socket
from pathlib import Path


def path_profile(path) -> dict:
    """Classify a path for the three cases the task must verify."""
    text = str(path or "")
    has_non_ascii = any(ord(ch) > 127 for ch in text)
    has_space = " " in text
    label = ("中文" if has_non_ascii else "ASCII") + ("+空格" if has_space else "")
    return {"path": text, "label": label, "has_non_ascii": has_non_ascii,
            "has_space": has_space, "length": len(text),
            "segments": len([p for p in text.replace("/", "\\").split("\\") if p])}


def _env(name: str) -> str:
    return str(os.environ.get(name) or "").strip().strip('"')


def read_version(root) -> dict:
    try:
        doc = json.loads((Path(root) / "VERSION.json").read_text(encoding="utf-8-sig"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def version_facts(root) -> dict:
    doc = read_version(root)
    return {"version": doc.get("version") or "UNKNOWN",
            "channel": doc.get("channel") or "unknown",
            "build_id": doc.get("build_id") or "UNKNOWN",
            "built_at": doc.get("built_at") or "",
            "baseline": doc.get("baseline_id") or "",
            "identity_state": "STRONG" if doc.get("version") else "WEAK",
            "manifest": str(Path(root) / "VERSION.json")}


def data_root_state(root) -> dict:
    """Resolve the one declared data root without creating or moving anything."""
    root = Path(root).resolve()
    try:
        from agenthub_data_root import describe
        doc = describe("onboarding")
        if doc.get("state") == "ok":
            path = Path(doc["root"])
            return {"resolved": True, "path": str(path), "source": "declared",
                    "exists": path.is_dir(), "inside_app": False,
                    "writable": _writable(path), "profile": path_profile(path),
                    "config": doc.get("config")}
        return {"resolved": False, "path": "", "code": doc.get("code") or "DATA_ROOT_UNSET",
                "reason": doc.get("error") or "", "suggestion": str(_suggest(root)),
                "config": doc.get("config") or str(root / "config" / "data_root.json"),
                "profile": path_profile(_suggest(root))}
    except Exception as exc:  # noqa: BLE001
        return {"resolved": False, "path": "", "code": "DATA_ROOT_PROBE_FAILED",
                "reason": "%s: %s" % (type(exc).__name__, exc),
                "suggestion": str(_suggest(root)), "profile": path_profile(_suggest(root))}


def _suggest(root) -> Path:
    local = _env("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    version = read_version(root).get("version") or "AgentHub"
    return Path(local) / "AgentHub" / "data" / version


def suggested_root(root) -> Path:
    return _suggest(root)


def _writable(path: Path) -> bool:
    """Predict access without creating directories or touching user-owned files.

    This is a preflight hint, not proof that a later write will succeed: ACLs,
    disk space and concurrent changes still have to be handled by the writer.
    """
    try:
        candidate = Path(path)
        while not candidate.exists():
            parent = candidate.parent
            if parent == candidate:
                return False
            candidate = parent
        return candidate.is_dir() and os.access(candidate, os.W_OK)
    except OSError:
        return False


def panel_port(root) -> dict:
    """env > config/panel_port.json > 8765, with the source named."""
    env = _env("AGENTHUB_PANEL_PORT")
    if env:
        try:
            return {"port": int(env), "source": "AGENTHUB_PANEL_PORT"}
        except ValueError:
            return {"port": 8765, "source": "default (env not numeric: %r)" % env}
    cfg = Path(root) / "config" / "panel_port.json"
    if cfg.is_file():
        try:
            doc = json.loads(cfg.read_text(encoding="utf-8-sig"))
            return {"port": int(doc.get("port") or 8765), "source": str(cfg)}
        except (OSError, ValueError, TypeError):
            return {"port": 8765, "source": "default (panel_port.json unreadable)"}
    return {"port": 8765, "source": "default"}


def write_panel_port(root, port: int) -> dict:
    cfg = Path(root) / "config" / "panel_port.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    doc = {"schema": "agenthub.onboarding.port-pref/1", "port": int(port),
           "written_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%S")}
    cfg.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "path": str(cfg), "port": int(port)}


def port_free(port: int) -> bool:
    if not 1 <= int(port) <= 65535:
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.0)
            sock.bind(("127.0.0.1", int(port)))
        return True
    except OSError:
        return False


def next_free_port(start: int, limit: int = 40) -> int:
    for port in range(max(1, int(start) + 1), min(65536, int(start) + limit)):
        if port_free(port):
            return port
    return 0


def disk(path) -> dict:
    try:
        usage = shutil.disk_usage(str(path))
        return {"free_gb": round(usage.free / 1024 ** 3, 2),
                "total_gb": round(usage.total / 1024 ** 3, 2),
                "enough_for_install": usage.free > 3 * 1024 ** 3}
    except OSError as exc:
        return {"free_gb": None, "total_gb": None, "error": str(exc),
                "enough_for_install": False}


def venv_state(root) -> dict:
    root = Path(root)
    vpy = root / ".venv" / "Scripts" / "python.exe"
    marker = root / ".venv" / ".agenthub-venv.json"
    return {"python": str(vpy), "present": vpy.is_file(),
            "marker": str(marker) if marker.is_file() else "",
            "wheels": len(list((root / "wheels").glob("*.whl"))) if (root / "wheels").is_dir() else 0}
