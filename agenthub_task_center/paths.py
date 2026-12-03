# -*- coding: utf-8 -*-
"""Path resolution and the "read only outside, write inside" boundary.

The task centre deliberately does **not** reuse ``n02.config.Config``: that
constructor creates directories and validates a live controller tree.  A page
that merely displays state must not create or repair anything, so every N02
fact used here is read from the JSON config as plain data.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

_ENV_TOKEN = re.compile(r"(?:\$\{([A-Za-z_][A-Za-z0-9_]*)\}|%([A-Za-z_][A-Za-z0-9_]*)%)")


class PathError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def module_dir() -> Path:
    return Path(__file__).resolve().parent


def data_root() -> Path:
    """Single authority (W06): no historical fallback, no implicit directory."""
    import sys as _sys
    _root = Path(__file__).resolve().parents[1]
    if str(_root) not in _sys.path:
        _sys.path.insert(0, str(_root))
    from agenthub_data_root import DataRootRefusal, resolve
    try:
        return resolve("task_center", app_root_override=_root)
    except DataRootRefusal as exc:
        raise PathError(exc.code, exc.message)


def data_root_mode() -> str:
    return "test" if str(os.environ.get("AGENTHUB_DATA_ROOT_MODE") or "").strip().lower() == "test" else "production"


def workdir(default: str | None = None) -> Path:
    """Working directory for reports/plans/requests.

    ``AGENTHUB_TASKCENTER_HOME`` wins, but it must stay inside the declared
    data root (production) / test root (test).  Otherwise there is no default
    that silently writes next to the program.
    """
    env = str(os.environ.get("AGENTHUB_TASKCENTER_HOME") or "").strip().strip('"')
    root = data_root()
    if env:
        candidate = Path(env).expanduser()
        if not candidate.is_absolute():
            raise PathError("TASKCENTER_HOME_RELATIVE", "AGENTHUB_TASKCENTER_HOME 必须是绝对路径")
        candidate = candidate.resolve()
        if not is_inside(root, candidate):
            raise PathError("TASKCENTER_HOME_OUTSIDE",
                            "任务中心写目录必须位于数据根之内：%s" % as_posix(root))
        return candidate
    if default:
        candidate = Path(default).resolve()
        if not is_inside(root, candidate):
            raise PathError("TASKCENTER_HOME_OUTSIDE",
                            "任务中心写目录必须位于数据根之内：%s" % as_posix(root))
        return candidate
    return root / "taskcenter"


def expand_env(value: str | Path) -> str:
    """Expand ``${NAME}`` / ``%NAME%``; refuse instead of guessing a missing one."""
    text = str(value)

    def _sub(match):
        name = match.group(1) or match.group(2)
        found = os.environ.get(name)
        if not found:
            raise PathError("ENV_UNSET", "配置引用了未设置的环境变量：%s" % name)
        return found

    return _ENV_TOKEN.sub(_sub, text)


def resolve(base: Path, value: str | Path) -> Path:
    path = Path(expand_env(value))
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def as_posix(value) -> str:
    """Display form for a path: forward slashes, no drive-letter surprises."""
    return str(value or "").replace("\\", "/")


def rel_to(base: Path, target: Path) -> str:
    try:
        return Path(target).resolve().relative_to(Path(base).resolve()).as_posix()
    except (ValueError, OSError):
        return as_posix(target)


def _strip_extended(path: Path) -> Path:
    r"""Drop Windows' ``\\?\`` / ``\\?\UNC\`` prefix.

    ``Path.resolve`` returns the extended form for some paths (and not for
    others), so a plain ``relative_to`` can reject a genuinely inside path.
    """
    text = str(path)
    if text.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + text[len("\\\\?\\UNC\\"):])
    if text.startswith("\\\\?\\"):
        return Path(text[4:])
    return Path(text)


def _stable_resolve(path: Path) -> Path:
    """Resolve without turning a transient Windows sharing error into "outside".

    ``Path.resolve`` can raise OSError while another process is creating or
    replacing a directory on the same path (multi-panel startup).  Retrying a
    few times and falling back to the lexical absolute path keeps containment
    checks deterministic; a genuinely outside path still fails the check.
    """
    for attempt in range(5):
        try:
            return _strip_extended(Path(path).resolve())
        except OSError:
            if attempt == 4:
                break
            time.sleep(0.02)
    return _strip_extended(Path(os.path.abspath(str(path))))


def is_inside(root: Path, target: Path) -> bool:
    root_path = _stable_resolve(Path(root))
    target_path = _stable_resolve(Path(target))
    try:
        target_path.relative_to(root_path)
        return True
    except (ValueError, OSError):
        return False


def ensure_dir(path: Path) -> Path:
    Path(path).mkdir(parents=True, exist_ok=True)
    return Path(path)


def n02_workspace(n02_config: Path) -> Path:
    """The workspace an N02 config belongs to.

    Relative paths inside ``config/n02.json`` are resolved against the
    workspace root (``<workspace>/config/n02.json`` -> ``<workspace>``), which is
    the same rule ``n02.config.WORKSPACE`` uses.
    """
    config = Path(n02_config).resolve()
    if config.parent.name.lower() == "config":
        return config.parent.parent
    return config.parent
