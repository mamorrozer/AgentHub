# -*- coding: utf-8 -*-
"""Named roots for the running installation - a thin W06 delegation layer.

W06 (``agenthub_data_root``) owns two facts and only two:

* the **install root** - where this particular program copy lives;
* the **data root** - the single writable location, resolved fail-closed.

Every other directory the release needs is derived from those two, so no
shipped file has to carry an author machine path.  Nothing here falls back to a
historical directory, a drive root, ``%LOCALAPPDATA%`` or the current working
directory: a missing declaration is a refusal with a stable code, exactly like
W06.

Named roots
-----------
``browser_root()``
    ``AGENTHUB_BROWSER_ROOT`` when set, otherwise ``<data root>/browser``.
    Holds browser evidence, downloads, uploads and profiles.
``media_root()``
    ``AGENTHUB_MEDIA_ROOT`` only.  ``None`` means "not configured" and the
    caller must say so instead of guessing a directory.
``bundle_root(name)``
    ``<install root>/tools/<name>`` - a shipped component, never optional.
``rendered_root(create=False)``
    ``<data root>/rendered`` - where generated client configs are written so
    the install directory stays read-only.
"""
from __future__ import annotations

import os
from pathlib import Path

import agenthub_data_root as _w06


def install_root() -> Path:
    """Program root of this copy (W06 ``app_root``)."""
    return _w06.install_root()


def data_root(entry: str = "roots") -> Path:
    """The one data root, or ``DataRootRefusal`` (W06 ``resolve``)."""
    return _w06.resolve(entry)


def _env_path(name: str) -> Path | None:
    value = str(os.environ.get(name) or "").strip().strip('"')
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise _w06.DataRootRefusal(
            "ROOT_RELATIVE", "%s 必须是绝对路径：%s" % (name, value))
    return Path(os.path.normpath(str(path)))


def browser_root() -> Path:
    """Browser runtime root: ``AGENTHUB_BROWSER_ROOT`` else ``<data>/browser``.

    A browser root inside the install directory is refused: upgrades replace the
    program directory and would take the evidence with it.
    """
    override = _env_path("AGENTHUB_BROWSER_ROOT")
    if override:
        if _w06.is_inside(install_root(), override):
            raise _w06.DataRootRefusal(
                "BROWSER_ROOT_INSIDE_APP",
                "浏览器根不能位于程序目录内部：%s" % override,
                {"install_root": str(install_root())})
        return override
    return data_root("browser") / "browser"


def media_root() -> Path | None:
    """Optional read-only media root; ``None`` when ``AGENTHUB_MEDIA_ROOT`` is unset."""
    return _env_path("AGENTHUB_MEDIA_ROOT")


def bundle_root(name: str) -> Path:
    """A component shipped under ``tools/``; missing means a broken package."""
    path = install_root() / "tools" / name
    if not path.is_dir():
        raise _w06.DataRootRefusal(
            "BUNDLE_MISSING", "随包组件不存在：%s" % path,
            {"install_root": str(install_root()), "bundle": name})
    return path


def rendered_root(create: bool = False) -> Path:
    """Where rendered client configs live; created only on explicit request."""
    path = data_root("render") / "rendered"
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def describe() -> dict:
    """Machine-readable snapshot for doctor/CI output - never creates anything."""
    doc: dict = {"schema": "agenthub.roots/1"}
    for name, fn in (("install_root", install_root), ("browser_root", browser_root),
                     ("media_root", media_root)):
        try:
            value = fn()
            doc[name] = {"state": "ok" if value else "not_configured",
                         "path": str(value) if value else ""}
        except _w06.DataRootRefusal as exc:
            doc[name] = {"state": "refused", "code": exc.code, "error": exc.message}
    try:
        doc["data_root"] = {"state": "ok", "path": str(data_root("doctor"))}
    except _w06.DataRootRefusal as exc:
        doc["data_root"] = {"state": "refused", "code": exc.code, "error": exc.message}
    return doc
