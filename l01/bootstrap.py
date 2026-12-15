"""Locate the frozen mainline tree and the K01/K02/K03 adapter workspaces.

Nothing here guesses a development path silently: every candidate must contain
the marker files below.  A missing K01/K02/K03 root disables that adapter
instead of importing a look-alike module.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parents[1]
_ROOT = _HERE  # this package ships at <AgentHub>/l01

DEFAULT_CORE_ROOT = _ROOT
DEFAULT_K01_ROOT = _ROOT
DEFAULT_K02_ROOT = _ROOT
DEFAULT_K03_ROOT = _ROOT / "vendor" / "K03_clients"

_CORE_MARKERS = (("agenthub_workers", "base.py"), ("personal", "authorization.py"))
_K01_MARKERS = (("k01", "adapter.py"),)
_K02_MARKERS = (("agenthub_codex", "adapter.py"),)
_K03_MARKERS = (("k03_common", "axes.py"),)
_AGY_MARKERS = (("antigravity_worker", "adapter.py"),)

_installed: dict[str, Path] = {}


class RootError(RuntimeError):
    """A required source root is missing or is not the expected tree."""


def _valid(path: Path, markers) -> bool:
    return path.is_dir() and all(
        (path / pkg / name).is_file() or (path / "src" / pkg / name).is_file()
        for pkg, name in markers
    )


def _resolve(explicit, env_name, default: Path, markers, label: str) -> Path:
    candidates = []
    for value in (explicit, os.environ.get(env_name)):
        if value:
            candidates.append(Path(value))
    candidates.append(default)
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if _valid(resolved, markers):
            return resolved
    raise RootError("%s root not found; checked: %s" % (
        label, ", ".join(str(item) for item in candidates)))


def core_root(explicit=None) -> Path:
    return _resolve(explicit, "AGENTHUB_CORE_ROOT", DEFAULT_CORE_ROOT,
                    _CORE_MARKERS, "mainline")


def k01_root(explicit=None) -> Path:
    return _resolve(explicit, "AGENTHUB_K01_ROOT", DEFAULT_K01_ROOT,
                    _K01_MARKERS, "K01")


def k02_root(explicit=None) -> Path:
    return _resolve(explicit, "AGENTHUB_K02_ROOT", DEFAULT_K02_ROOT,
                    _K02_MARKERS, "K02")


def k03_root(explicit=None) -> Path:
    return _resolve(explicit, "AGENTHUB_K03_ROOT", DEFAULT_K03_ROOT,
                    _K03_MARKERS, "K03")


def _add(path: Path) -> None:
    text = str(path)
    if text not in sys.path:
        sys.path.insert(0, text)


def install(core=None, *, k01=True, k02=True, k03=True) -> dict[str, str]:
    """Put the mainline tree first, then the external adapter packages.

    Returns a path map instead of a bare bool so evidence can record exactly
    which trees were used.  Import failures are reported, never swallowed.
    """
    root = core_root(core)
    _add(root)
    if (root / "src").is_dir():
        _add(root / "src")
    out = {"core": str(root)}
    if k01:
        try:
            value = k01_root()
            _add(value)
            if (value / "src").is_dir():
                _add(value / "src")
            out["k01"] = str(value)
        except RootError as exc:
            out["k01_error"] = str(exc)
    if k02:
        try:
            value = k02_root()
            _add(value)
            if (value / "src").is_dir():
                _add(value / "src")
            out["k02"] = str(value)
        except RootError as exc:
            out["k02_error"] = str(exc)
    if k03:
        try:
            value = k03_root()
            for child in (value, value / "K03A_doubao", value / "K03B_workbuddy",
                          value / "K03C_opencode"):
                if child.is_dir():
                    _add(child)
            out["k03"] = str(value)
        except RootError as exc:
            out["k03_error"] = str(exc)
    for agy_src in (root / "adapters" / "antigravity" / "src", root / "antigravity" / "src"):
        if _valid(agy_src, _AGY_MARKERS):
            _add(agy_src)
            out["antigravity"] = str(agy_src)
            break
    _installed.clear()
    _installed.update(out)
    return out


def installed() -> dict[str, str]:
    return dict(_installed)


def module_available(module: str) -> bool:
    try:
        __import__(module)
        return True
    except Exception:  # noqa: BLE001 - availability is data, not a crash
        return False
