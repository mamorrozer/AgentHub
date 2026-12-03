# -*- coding: utf-8 -*-
"""Fail-closed data-root policy for every v0.4.0 component.

Rules (C. 数据根隔离):

* production: only ``AGENTHUB_DATA_DIR`` (absolute) is ever used;
* test: ``AGENTHUB_DATA_ROOT_MODE=test`` requires an explicit
  ``AGENTHUB_TEST_DATA_ROOT`` which must not sit inside the production root;
* no implicit fallback to ``D:\\AgentHub\\runtime\\v030_user``, no lab ledger,
  no directory next to the program tree.
"""
from __future__ import annotations

import os
from pathlib import Path


class DataRootRefusal(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _env(name: str) -> str:
    return str(os.environ.get(name) or "").strip().strip('"')


def mode() -> str:
    return "test" if _env("AGENTHUB_DATA_ROOT_MODE").lower() == "test" else "production"


def is_inside(root: Path, target: Path) -> bool:
    try:
        Path(target).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def production_root() -> Path:
    value = _env("AGENTHUB_DATA_DIR") or _env("L05_DATA_DIR")
    if not value:
        raise DataRootRefusal("DATA_ROOT_UNSET",
                              "未设置 AGENTHUB_DATA_DIR，拒绝猜测数据根")
    root = Path(value).expanduser()
    if not root.is_absolute():
        raise DataRootRefusal("DATA_ROOT_RELATIVE", "AGENTHUB_DATA_DIR 必须是绝对路径")
    return root.resolve()


def test_root() -> Path:
    value = _env("AGENTHUB_TEST_DATA_ROOT")
    if not value:
        raise DataRootRefusal("TEST_DATA_ROOT_UNSET",
                              "测试模式必须显式绑定 AGENTHUB_TEST_DATA_ROOT")
    root = Path(value).expanduser()
    if not root.is_absolute():
        raise DataRootRefusal("TEST_DATA_ROOT_RELATIVE", "测试数据根必须是绝对路径")
    root = root.resolve()
    prod = _env("AGENTHUB_DATA_DIR")
    if prod and is_inside(Path(prod).resolve(), root):
        raise DataRootRefusal("TEST_DATA_ROOT_SHARED", "测试数据根不能位于生产数据根之内")
    return root


def root() -> Path:
    return test_root() if mode() == "test" else production_root()


def assert_inside(target: Path, *, code: str = "PATH_OUTSIDE_DATA_ROOT") -> Path:
    base = root()
    if not is_inside(base, Path(target)):
        raise DataRootRefusal(code, "路径不在数据根内：%s" % target)
    return Path(target).resolve()


def subdir(*parts: str) -> Path:
    path = root().joinpath(*parts)
    path.mkdir(parents=True, exist_ok=True)
    return path


def describe() -> dict:
    try:
        value = str(root())
        state = "ok"
        error = ""
    except DataRootRefusal as exc:
        value = ""
        state = "refused"
        error = "%s: %s" % (exc.code, exc.message)
    return {"mode": mode(), "root": value.replace("\\", "/"), "state": state,
            "error": error}
