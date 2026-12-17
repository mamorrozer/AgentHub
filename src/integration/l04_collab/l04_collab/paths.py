# -*- coding: utf-8 -*-
"""Portable path resolution for the L04 collaboration layer.

There is deliberately **no** hard-coded developer-machine path and **no**
dependency on an old workspace being present on ``PYTHONPATH``.  The tree is
found from:

1. ``AGENTHUB_HOME`` (explicit, absolute) -- the supported install switch;
2. the location of this file, walking upwards;
3. the current working directory, walking upwards.

A candidate only qualifies when the three production anchors exist:

* ``personal/core.py``          -- the single task-state source;
* ``engine/plan_scheduler.py``  -- the bounded DAG executor we reuse;
* ``tools/engineering_ops/quota_state.py`` -- the SQLite quota engine.

Anything else fails closed with a message that names the anchor that is
missing.  Nothing here imports production code at module import time, so a
partially installed tree still produces a readable error instead of an
``ImportError`` from an unrelated module.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ANCHORS = (
    ("personal", "core.py"),
    ("engine", "plan_scheduler.py"),
    ("tools", "engineering_ops", "quota_state.py"),
)


class BootstrapError(RuntimeError):
    """The AgentHub tree could not be identified."""


def _qualifies(candidate: Path) -> bool:
    try:
        return all(
            (candidate.joinpath(*parts)).is_file()
            or (candidate / "src").joinpath(*parts).is_file()
            for parts in ANCHORS
        )
    except OSError:
        return False


def _walk(start: Path):
    current = start
    while True:
        yield current
        if current.parent == current:
            return
        current = current.parent


def _pointer_files():
    explicit = os.environ.get("AGENTHUB_HOME_FILE")
    if explicit:
        yield Path(explicit).expanduser()
    yield Path(__file__).resolve().parents[1] / "AGENTHUB_HOME.txt"


def _read_pointer(path: Path):
    try:
        text = path.read_text(encoding="utf-8-sig").splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    if not text or text.startswith("#"):
        return None
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = (path.parent / candidate)
    return candidate.resolve()


def discover_root(start=None) -> Path:
    explicit = os.environ.get("AGENTHUB_HOME") or os.environ.get("AGENTHUB_ROOT")
    if explicit:
        candidate = Path(explicit).expanduser().resolve()
        if not _qualifies(candidate):
            missing = [str(candidate.joinpath(*p)) for p in ANCHORS
                       if not candidate.joinpath(*p).is_file()]
            raise BootstrapError(
                "AGENTHUB_HOME does not look like an AgentHub tree; missing: %s"
                % ", ".join(missing))
        return candidate
    for pointer in _pointer_files():
        if not pointer.is_file():
            continue
        candidate = _read_pointer(pointer)
        if candidate is not None and _qualifies(candidate):
            return candidate
        raise BootstrapError(
            "AGENTHUB_HOME.txt points at %r, which is not an AgentHub tree "
            "(needs personal/core.py, engine/plan_scheduler.py and "
            "tools/engineering_ops/quota_state.py)" % str(candidate))

    starts = []
    if start is not None:
        starts.append(Path(start).resolve())
    starts.append(Path(__file__).resolve().parent)
    starts.append(Path.cwd().resolve())
    for origin in starts:
        for candidate in _walk(origin):
            if _qualifies(candidate):
                return candidate
    raise BootstrapError(
        "AgentHub tree not found. Set AGENTHUB_HOME to the install root "
        "(the directory containing personal/, engine/ and tools/).")


def l04_home() -> Path:
    explicit = os.environ.get("AGENTHUB_L04_HOME")
    if explicit:
        return Path(explicit).expanduser().resolve()
    return Path(__file__).resolve().parents[1]


_bootstrapped_root = None


def bootstrap(root=None) -> dict:
    """Make the production tree importable and return the resolved facts."""
    global _bootstrapped_root
    resolved = Path(root).resolve() if root else discover_root()
    engine = resolved / "src" / "engine" if (resolved / "src" / "engine").is_dir() else resolved / "engine"
    l04 = l04_home()
    added = []
    # ``engine`` flat imports (plan_store) require the directory on sys.path;
    # ``personal`` is a package so only the tree root (and src/) is needed.
    for entry in (resolved, resolved / "src", engine, l04):
        text = str(entry)
        if text not in sys.path:
            sys.path.insert(0, text)
            added.append(text)
    _bootstrapped_root = resolved
    return {"root": str(resolved), "engine": str(engine), "l04": str(l04),
            "pythonpath_added": added}


def root() -> Path:
    if _bootstrapped_root is not None:
        return _bootstrapped_root
    return discover_root()


def token_saver_dir() -> Path:
    home = root()
    return (home / "src" if (home / "src/personal/core.py").is_file() else home) / "token_saver"


def project_state_dir(project) -> Path:
    from personal import core  # noqa: WPS433
    return Path(project).resolve() / core.STATE_NAME


def rel(project, path) -> str:
    """Project-relative POSIX path used in state and evidence documents."""
    base = Path(project).resolve()
    target = Path(path).resolve()
    try:
        return target.relative_to(base).as_posix()
    except ValueError:
        raise ValueError("path escapes the project: %s" % target)


def is_inside(project, path) -> bool:
    base = Path(project).resolve()
    try:
        Path(path).resolve().relative_to(base)
        return True
    except ValueError:
        return False
