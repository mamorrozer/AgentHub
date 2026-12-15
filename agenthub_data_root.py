# -*- coding: utf-8 -*-
"""AgentHub single data-root authority (W06).

Every writable surface of the product - MCP, CLI, Panel, Controller, N02, N04,
quota and the long-running services - resolves its data root here and nowhere
else.  There is exactly one declaration:

1. ``AGENTHUB_DATA_DIR`` (absolute path), or
2. ``<app_root>/config/data_root.json`` written by the installer wizard.

If both exist they must name the same directory.  A missing declaration,
a version mismatch, a path mismatch or two entries resolving differently are
*refusals* (``DataRootRefusal`` with a stable code), never a silent fallback to
a historical directory, never an implicit ``<app_root>/data`` and never a
newly created second root.

Old installations keep their explicit configuration: this module reads it and
never rewrites or migrates user data.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

SCHEMA = "agenthub.data-root/1"
CONFIG_REL = "config/data_root.json"
META_NAME = "data_root.meta.json"
ALIASES = ("L05_DATA_DIR", "AGENTHUB_S03_DATA")
DRIFT_FLAG = "AGENTHUB_DATA_ROOT_ALLOW_DRIFT"

_ENTRIES: dict[str, str] = {}


def reset_entries(*, entry: str | None = None) -> None:
    """Test-only hook: forget which data root an entry resolved to.

    Production keeps the per-process entry cache so a single process can never
    silently serve two data roots.  Tests deliberately bind a fresh temporary
    root per case; they call this between cases instead of weakening the guard.
    """
    if entry is None:
        _ENTRIES.clear()
    else:
        _ENTRIES.pop(entry, None)


class DataRootRefusal(RuntimeError):
    """A data-root decision that must stop the caller."""

    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message
        self.detail = detail or {}

    def payload(self) -> dict:
        return {"ok": False, "code": self.code, "error": self.message,
                "detail": self.detail}


# --------------------------------------------------------------- primitives
def _env(name: str) -> str:
    return str(os.environ.get(name) or "").strip().strip('"')


def app_root() -> Path:
    return Path(__file__).resolve().parent


def install_root() -> Path:
    """The program directory of this copy - same fact as ``app_root``.

    Named separately for the path consumers that mean "where the release is
    installed" (bundles, templates, generated configs); the single definition
    stays here so an installed copy can never resolve two different roots.
    """
    return app_root()


def _version_doc(root: Path) -> dict:
    try:
        return json.loads((root / "VERSION.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def _read_config(root: Path) -> dict | None:
    path = root / CONFIG_REL
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise DataRootRefusal("DATA_ROOT_CONFIG_INVALID",
                              "无法解析 %s：%s" % (path, exc))
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise DataRootRefusal("DATA_ROOT_CONFIG_INVALID",
                              "%s 的 schema 必须是 %r" % (path, SCHEMA))
    return doc


def _absolute(value: str, code: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise DataRootRefusal(code, "数据根必须是绝对路径：%s" % value)
    text = str(path)
    drive = path.drive.rstrip("\\/")
    if drive and len(text.rstrip("\\/")) <= len(drive):
        raise DataRootRefusal("DATA_ROOT_TOO_BROAD", "数据根不能是盘符根目录：%s" % path)
    return Path(os.path.normpath(text))


def is_inside(root: Path, target: Path) -> bool:
    try:
        Path(target).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def _allow_drift(version: dict) -> bool:
    channel = str(version.get("channel") or "").lower()
    return channel in ("dev", "preview") and _env(DRIFT_FLAG) == "1"


_CORE_RE = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?")


def _version_core(text: str) -> tuple | None:
    """``0.4.2-preview`` / ``v0.4.2`` / ``0.4.2`` all share the core (0, 4, 2).

    The data schema follows the major.minor.patch ladder, not the channel
    suffix: a root stamped by AF05 as ``v0.4.2`` is the same data epoch as a
    program reporting ``0.4.2-preview`` and must not be refused as a stranger.
    """
    match = _CORE_RE.match(str(text or "").strip().lower())
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())


def _versions_agree(declared: str, current: str) -> bool:
    if not declared or not current:
        return True
    if declared == current:
        return True
    left, right = _version_core(declared), _version_core(current)
    return left is not None and left == right


def _check_identity(root: Path, version: dict, declared: dict, source: str) -> None:
    """Version / build binding.  A different product version is always refused."""
    want_version = str(version.get("version") or "")
    want_build = str(version.get("build_id") or "")
    got_version = str((declared or {}).get("version") or "")
    got_build = str((declared or {}).get("build_id") or "")
    if want_version and got_version and not _versions_agree(got_version, want_version):
        raise DataRootRefusal(
            "DATA_ROOT_VERSION_CONFLICT",
            "数据根声明的版本是 %s，当前程序是 %s（%s）" % (got_version, want_version, source),
            {"declared": got_version, "current": want_version})
    if (want_build and got_build and got_build != want_build
            and got_version == want_version and not _allow_drift(version)):
        raise DataRootRefusal(
            "DATA_ROOT_VERSION_CONFLICT",
            "数据根声明的 build_id 是 %s，当前程序是 %s（%s）；"
            "dev 渠道如确认不迁移数据可设置 %s=1" % (got_build, want_build, source, DRIFT_FLAG),
            {"declared": got_build, "current": want_build})
    meta_path = root / META_NAME
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raise DataRootRefusal("DATA_ROOT_META_INVALID",
                                  "数据根元数据无法解析：%s" % meta_path)
        _check_identity_meta(root, version, meta)


def _check_identity_meta(root: Path, version: dict, meta: dict) -> None:
    want_version = str(version.get("version") or "")
    got_version = str(meta.get("version") or "")
    if want_version and got_version and not _versions_agree(got_version, want_version):
        raise DataRootRefusal("DATA_ROOT_VERSION_CONFLICT",
                              "数据根 %s 属于版本 %s，当前程序是 %s"
                              % (root, got_version, want_version),
                              {"declared": got_version, "current": want_version})
    want_build = str(version.get("build_id") or "")
    got_build = str(meta.get("build_id") or "")
    if (want_build and got_build and got_build != want_build
            and got_version == want_version and not _allow_drift(version)):
        raise DataRootRefusal("DATA_ROOT_VERSION_CONFLICT",
                              "数据根 %s 属于 build %s，当前程序是 %s"
                              % (root, got_build, want_build),
                              {"declared": got_build, "current": want_build})


# ------------------------------------------------------------------ resolve
def declarations(root: Path | None = None) -> dict:
    """What the machine declares, without validating existence."""
    root = Path(root or app_root()).resolve()
    cfg = _read_config(root)
    cfg_value = str((cfg or {}).get("data_root") or "").strip()
    env_value = _env("AGENTHUB_DATA_DIR")
    alias_hits = {}
    for name in ALIASES:
        value = _env(name)
        if value:
            alias_hits[name] = value
    return {"app_root": str(root), "config": cfg, "config_root": cfg_value,
            "env_root": env_value, "aliases": alias_hits}


def resolve(entry: str = "runtime", app_root_override=None, *, create: bool = False) -> Path:
    """Resolve the one data root, or refuse with a stable code."""
    root_app = Path(app_root_override or app_root()).resolve()
    version = _version_doc(root_app)

    if _env("AGENTHUB_DATA_ROOT_MODE").lower() == "test":
        return _test_root(root_app)

    decl = declarations(root_app)
    env_value, cfg_value, cfg = decl["env_root"], decl["config_root"], decl["config"]

    candidates = []
    if env_value:
        candidates.append(("env", _absolute(env_value, "DATA_ROOT_RELATIVE")))
    if cfg_value:
        candidates.append(("config", _absolute(cfg_value, "DATA_ROOT_CONFIG_RELATIVE")))
    for name, value in decl["aliases"].items():
        alias_root = _absolute(value, "DATA_ROOT_ALIAS_RELATIVE")
        if candidates and str(alias_root).lower() not in {
                str(c[1]).lower() for c in candidates}:
            raise DataRootRefusal(
                "DATA_ROOT_PATH_CONFLICT",
                "%s=%s 与已声明的数据根不一致；不允许各入口使用不同目录"
                % (name, alias_root),
                {"alias": name, "declared": [str(c[1]) for c in candidates]})
        if not candidates:
            candidates.append(("alias:" + name, alias_root))
    if not candidates:
        raise DataRootRefusal(
            "DATA_ROOT_UNSET",
            "未设置 AGENTHUB_DATA_DIR，且 %s 不存在；拒绝猜测数据根。"
            "请运行 wizard.cmd --data-root <绝对路径>" % (root_app / CONFIG_REL),
            {"config": str(root_app / CONFIG_REL)})
    if len(candidates) > 1 and len({str(c[1]).lower() for c in candidates}) > 1:
        raise DataRootRefusal(
            "DATA_ROOT_PATH_CONFLICT",
            "环境变量与配置文件指向不同数据根：%s" % (
                ", ".join("%s=%s" % (name, path) for name, path in candidates)),
            {"candidates": [{"source": n, "path": str(p)} for n, p in candidates]})

    source, root = candidates[-1]
    if not root.exists():
        if create:
            root.mkdir(parents=True, exist_ok=True)
        else:
            raise DataRootRefusal("DATA_ROOT_MISSING",
                                  "数据根不存在：%s（不会静默创建）" % root,
                                  {"source": source})
    if not root.is_dir():
        raise DataRootRefusal("DATA_ROOT_NOT_DIR", "数据根不是目录：%s" % root)
    if is_inside(root_app, root):
        raise DataRootRefusal("DATA_ROOT_INSIDE_APP",
                              "数据根位于程序目录内部，升级会覆盖用户数据：%s" % root,
                              {"app_root": str(root_app)})
    other_version = _version_doc(root)
    if other_version and str(other_version.get("product")) == str(version.get("product")):
        if str(other_version.get("version") or "") != str(version.get("version") or ""):
            raise DataRootRefusal(
                "DATA_ROOT_VERSION_CONFLICT",
                "数据根 %s 内是另一版本的安装目录（%s），拒绝复用"
                % (root, other_version.get("version")),
                {"declared": other_version.get("version"),
                 "current": version.get("version")})
    _check_identity(root, version, cfg or {}, "config/data_root.json" if cfg else source)

    previous = _ENTRIES.get(entry)
    if previous and Path(previous).resolve() != root.resolve():
        raise DataRootRefusal(
            "DATA_ROOT_ENTRY_CONFLICT",
            "入口 %s 曾解析到 %s，现在解析到 %s；同一进程内不允许两个数据根"
            % (entry, previous, root),
            {"entry": entry, "first": previous, "second": str(root)})
    _ENTRIES[entry] = str(root)
    return root


def _test_root(root_app: Path) -> Path:
    value = _env("AGENTHUB_TEST_DATA_ROOT")
    if not value:
        raise DataRootRefusal("TEST_DATA_ROOT_UNSET",
                              "测试模式必须显式绑定 AGENTHUB_TEST_DATA_ROOT")
    root = _absolute(value, "TEST_DATA_ROOT_RELATIVE")
    if is_inside(root_app, root):
        raise DataRootRefusal("DATA_ROOT_INSIDE_APP", "测试数据根不能位于程序目录内部")
    cfg = _read_config(root_app) or {}
    for production in (_env("AGENTHUB_DATA_DIR"), cfg.get("data_root")):
        if production:
            prod = _absolute(str(production), "DATA_ROOT_RELATIVE")
            if is_inside(prod, root) or is_inside(root, prod):
                raise DataRootRefusal("TEST_DATA_ROOT_SHARED", "测试与生产数据根不能重叠")
    meta = root / META_NAME
    if (root / ".ahmig/authorization_epoch.json").exists():
        raise DataRootRefusal("TEST_DATA_ROOT_SHARED", "测试根包含生产审批纪元")
    if meta.is_file():
        document = json.loads(meta.read_text(encoding="utf-8-sig"))
        if document.get("mode") != "test":
            raise DataRootRefusal("TEST_DATA_ROOT_SHARED", "测试根包含非测试数据标记")
    return root


def subdir(*parts, entry: str = "runtime") -> Path:
    path = resolve(entry).joinpath(*parts)
    path.mkdir(parents=True, exist_ok=True)
    return path


def assert_inside(target, *, entry: str = "runtime", code: str = "PATH_OUTSIDE_DATA_ROOT") -> Path:
    base = resolve(entry)
    if not is_inside(base, Path(target)):
        raise DataRootRefusal(code, "路径不在数据根内：%s" % target)
    return Path(target).resolve()


def describe(entry: str = "runtime") -> dict:
    try:
        root = resolve(entry)
        state, error, code = "ok", "", ""
    except DataRootRefusal as exc:
        root, state, error, code = None, "refused", "%s: %s" % (exc.code, exc.message), exc.code
    return {"schema": "agenthub.data-root-report/1", "entry": entry,
            "app_root": str(app_root()), "root": str(root) if root else "",
            "state": state, "code": code, "error": error,
            "config": str(app_root() / CONFIG_REL),
            "mode": "test" if _env("AGENTHUB_DATA_ROOT_MODE").lower() == "test" else "production"}


# --------------------------------------------------------------- installer
def prepare_selection(root_app, value, *, create: bool = True) -> Path:
    """Validate an installer-selected root *before* creating it.

    The wizard may create the directory the user explicitly picked, but it must
    never create one inside the program tree or at a drive root first and
    refuse afterwards.
    """
    root_app = Path(root_app).resolve()
    selected = _absolute(str(value), "DATA_ROOT_RELATIVE")
    if is_inside(root_app, selected):
        raise DataRootRefusal("DATA_ROOT_INSIDE_APP",
                              "数据根不能位于程序目录内部：%s" % selected)
    if create and not selected.exists():
        selected.mkdir(parents=True, exist_ok=True)
    return selected


def suggested_root(version: str | None = None) -> Path:
    """Per-user portable default offered by the installer (never an author path)."""
    local = _env("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    name = version or str(_version_doc(app_root()).get("version") or "AgentHub")
    return Path(local) / "AgentHub" / "data" / name


def write_config(root_app, data_root, *, force: bool = False,
                 version: dict | None = None, selected_by: str = "installer",
                 write_meta: bool = False) -> dict:
    """Record the owner's explicit choice.  Never migrates existing data."""
    root_app = Path(root_app).resolve()
    version = version or _version_doc(root_app)
    target = root_app / CONFIG_REL
    existing = _read_config(root_app) if target.is_file() else None
    selected = _absolute(str(data_root), "DATA_ROOT_RELATIVE")
    if not selected.exists():
        raise DataRootRefusal("DATA_ROOT_MISSING",
                              "选择的数据根不存在：%s（向导不会静默创建）" % selected)
    if not selected.is_dir():
        raise DataRootRefusal("DATA_ROOT_NOT_DIR", "选择的数据根不是目录：%s" % selected)
    if is_inside(root_app, selected):
        raise DataRootRefusal("DATA_ROOT_INSIDE_APP",
                              "数据根不能位于程序目录内部：%s" % selected)
    if existing and not force and str(existing.get("data_root") or "").lower() != str(selected).lower():
        raise DataRootRefusal(
            "DATA_ROOT_CONFIG_EXISTS",
            "已存在数据根配置 %s；保留旧配置不自动迁移（如需更换请显式 --force）" % target,
            {"existing": existing.get("data_root"), "selected": str(selected)})
    doc = {"schema": SCHEMA, "product": version.get("product") or "AgentHub",
           "version": version.get("version") or "",
           "build_id": version.get("build_id") or "",
           "data_root": str(selected), "selected_by": selected_by,
           "selection": "explicit", "migrated": False}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8", newline="\n")
    meta_written = False
    if write_meta:
        (selected / META_NAME).write_text(
            json.dumps({"schema": SCHEMA, "product": doc["product"],
                        "version": doc["version"], "build_id": doc["build_id"]},
                       ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n")
        meta_written = True
    return {"schema": "agenthub.data-root-selection/1", "ok": True,
            "config": str(target), "data_root": str(selected),
            "existing_preserved": bool(existing and not force),
            "meta_written": meta_written, "doc": doc}


def check_entries(entries=("mcp", "cli", "panel", "controller", "n02", "n04",
                           "quota", "service")) -> dict:
    """Resolve every entry in this process and prove they agree."""
    rows = []
    for entry in entries:
        try:
            rows.append({"entry": entry, "root": str(resolve(entry)), "ok": True})
        except DataRootRefusal as exc:
            rows.append({"entry": entry, "root": "", "ok": False,
                         "code": exc.code, "error": exc.message})
    roots = {r["root"].lower() for r in rows if r["ok"]}
    conflict = len(roots) > 1
    return {"schema": "agenthub.data-root-entries/1",
            "ok": not conflict and all(r["ok"] for r in rows),
            "conflict": conflict, "entries": rows}


def install_sys_path() -> None:
    """Entry points that live in a subdirectory need the product root and src/ importable."""
    base = app_root()
    for extra in (str(base / "src"), str(base)):
        if extra not in sys.path:
            sys.path.insert(0, extra)
