# -*- coding: utf-8 -*-
"""Path layout for the usability layer.

The app root is resolved from this file, never from a hard-coded drive path.
Two mutable roots exist in the shipped layout and both are reported honestly:

``data_root``      the single authority in ``agenthub_data_root`` (core projects)
``l05_data_root``  the same root; L05_DATA_DIR is only an alias and must agree

There is no ``<app_root>/data`` default any more, and no author path.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip().strip('"')


def data_root() -> Path:
    """Single authority (W06): no historical fallback, no implicit directory."""
    import sys as _sys
    _root = Path(__file__).resolve().parents[2]
    if str(_root) not in _sys.path:
        _sys.path.insert(0, str(_root))
    from agenthub_data_root import resolve
    return resolve("ux", app_root_override=_root)


def l05_data_root() -> Path:
    """Single authority (W06): no historical fallback, no implicit directory."""
    import sys as _sys
    _root = Path(__file__).resolve().parents[2]
    if str(_root) not in _sys.path:
        _sys.path.insert(0, str(_root))
    from agenthub_data_root import resolve
    return resolve("panel", app_root_override=_root)


def state_dir() -> Path:
    """Small, disposable state of this layer (never user project data)."""
    return data_root() / "ux"


def ensure_state_dir() -> Path:
    root = state_dir()
    root.mkdir(parents=True, exist_ok=True)
    return root


def panel_port() -> int:
    raw = _env("AGENTHUB_PANEL_PORT")
    try:
        return int(raw) if raw else 8765
    except ValueError:
        return 8765


def panel_url(port: int | None = None) -> str:
    return "http://127.0.0.1:%d" % int(port or panel_port())


def venv_python() -> Path | None:
    candidate = APP_ROOT / ".venv" / "Scripts" / "python.exe"
    if candidate.is_file():
        return candidate
    candidate = APP_ROOT / ".venv" / "bin" / "python"
    if candidate.is_file():
        return candidate
    return None


def python_executable() -> str:
    """Prefer the product venv; fall back to the interpreter running this code."""
    found = venv_python()
    return str(found) if found else sys.executable


def l05_ctl() -> Path:
    return APP_ROOT / "scripts" / "l05_ctl.py"


def bootstrap_script() -> Path:
    return APP_ROOT / "scripts" / "first_run_bootstrap.py"


def panel_server() -> Path:
    return APP_ROOT / "src" / "app" / "server" / "l05_server.py"


def personal_cli() -> Path:
    return APP_ROOT / "src" / "personal" / "cli.py"


def version_file() -> Path:
    return APP_ROOT / "VERSION.json"


def _service_state() -> Path:
    """Console pid/log live with the data root, exactly like ``scripts/l05_ctl``."""
    import sys as _sys
    _root = Path(__file__).resolve().parents[2]
    if str(_root) not in _sys.path:
        _sys.path.insert(0, str(_root))
    from agenthub_data_root import resolve
    return resolve("service", app_root_override=_root) / "l05_ctl"


def pid_file() -> Path:
    return _service_state() / "l05.pid.json"


def panel_log() -> Path:
    return _service_state() / "l05.log"


def cost_config() -> Path:
    return APP_ROOT / "config" / "cost_mode.json"


def n03_config() -> Path:
    primary = APP_ROOT / "config" / "panel" / "n03_panel_config.json"
    if primary.is_file() or not (APP_ROOT / "panel" / "n03_panel_config.json").is_file():
        return primary
    return APP_ROOT / "panel" / "n03_panel_config.json"


def n02_config_candidates() -> list[Path]:
    explicit = _env("AGENTHUB_N02_CONFIG")
    if explicit:
        return [Path(explicit).expanduser()]
    return [APP_ROOT / "n02" / "config" / "n02.json",
            APP_ROOT / "config" / "n02.json"]


def projects_root() -> Path:
    return data_root() / "projects"


def rel(path) -> str:
    """Display a path relative to the app root when it is inside it."""
    try:
        candidate = Path(str(path)).resolve()
        return candidate.relative_to(APP_ROOT).as_posix()
    except (OSError, ValueError):
        return str(path)


def writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".ux_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False
