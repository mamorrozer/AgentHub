# -*- coding: utf-8 -*-
"""Task-centre configuration.

One JSON document names every source the centre may read and every directory it
may write.  A missing or broken source degrades to an explicit ``state`` instead
of an exception, so the page can still render the sources that do work.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import paths

SCHEMA = "agenthub.taskcenter.config/1"
DEFAULT_CONFIG_NAME = "task_center.json"


@dataclass
class Source:
    id: str
    label: str
    kind: str = "n02"
    config_path: Path | None = None
    workspace: Path | None = None
    inbox: Path | None = None
    outbox: Path | None = None
    ledger: Path | None = None
    engineering_root: Path | None = None
    projects: dict = field(default_factory=dict)
    workflow_enabled: bool = False
    workflow_templates: list = field(default_factory=list)
    controller_tree: str = ""
    code_root: Path | None = None
    submitter: str = "chatgpt-rdc"
    approval_entry: str = ""
    approval_config_arg: str = ""
    state: str = "ok"
    detail: str = ""
    read_only: bool = True

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "workspace": paths.as_posix(self.workspace),
            "code_root": paths.as_posix(self.code_root or ""),
            "inbox": paths.as_posix(self.inbox),
            "outbox": paths.as_posix(self.outbox),
            "ledger": paths.as_posix(self.ledger),
            "engineering_root": paths.as_posix(self.engineering_root),
            "controller_tree": paths.as_posix(self.controller_tree),
            "submitter": self.submitter,
            "workflow_enabled": bool(self.workflow_enabled),
            "workflow_templates": list(self.workflow_templates),
            "projects": sorted(self.projects),
            "approval_entry": self.approval_entry,
            "state": self.state,
            "detail": self.detail,
            "read_only": True,
        }


@dataclass
class TaskCentreConfig:
    path: Path
    home: Path
    sources: list
    reports_dir: Path
    plans_dir: Path
    requests_dir: Path
    staged_dir: Path
    panel_config: Path | None
    templates_dir: Path | None
    version_root: Path | None = None
    max_tasks: int = 400
    approval_entry: str = ""
    approval_config_arg: str = ""
    issues: list = field(default_factory=list)

    def source(self, source_id: str) -> Source | None:
        for item in self.sources:
            if item.id == source_id:
                return item
        return None

    def to_dict(self) -> dict:
        return {
            "schema": SCHEMA,
            "config": paths.as_posix(self.path),
            "home": paths.as_posix(self.home),
            "sources": [item.to_dict() for item in self.sources],
            "reports_dir": paths.as_posix(self.reports_dir),
            "plans_dir": paths.as_posix(self.plans_dir),
            "requests_dir": paths.as_posix(self.requests_dir),
            "staged_dir": paths.as_posix(self.staged_dir),
            "panel_config": paths.as_posix(self.panel_config or ""),
            "templates_dir": paths.as_posix(self.templates_dir or ""),
            "version_root": paths.as_posix(self.version_root or ""),
            "max_tasks": int(self.max_tasks),
            "approval_entry": self.approval_entry,
            "approval_config_arg": self.approval_config_arg,
            "issues": list(self.issues),
            "rule": "账本与工程工作区只读；写只发生在 reports/plans/requests/staged 与 N02 草稿箱",
        }


def _read_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _load_source(raw: dict, home: Path, defaults: dict) -> Source:
    source_id = str(raw.get("id") or "n02").strip()
    label = str(raw.get("label") or source_id)
    kind = str(raw.get("kind") or "n02").lower()
    item = Source(id=source_id, label=label, kind=kind)
    item.approval_entry = str(raw.get("approval_entry") or defaults.get("approval_entry") or "")
    item.approval_config_arg = str(raw.get("approval_config_arg")
                                   or defaults.get("approval_config_arg") or "")

    config_value = str(raw.get("config") or "").strip()
    if not config_value:
        item.state = "unconfigured"
        item.detail = "source has no n02 config path"
        return item
    item.config_path = paths.resolve(home, config_value)
    if not item.config_path.is_file():
        item.state = "missing"
        item.detail = "n02 config not found: %s" % paths.as_posix(item.config_path)
        return item

    try:
        body = _read_json(item.config_path)
    except (OSError, ValueError) as exc:
        item.state = "invalid"
        item.detail = "n02 config unreadable: %s" % exc
        return item

    item.workspace = paths.n02_workspace(item.config_path)
    base = item.workspace
    item.inbox = paths.resolve(base, body.get("inbox_dir") or "inbox/drafts")
    item.outbox = paths.resolve(base, body.get("outbox_dir") or "outbox/results")
    item.ledger = paths.resolve(base, body.get("ledger_db") or "var/n02.db")
    workflow = body.get("workflow_bridge") or {}
    engineering = raw.get("engineering_root") or workflow.get("engineering_dir") or "var/engineering"
    item.engineering_root = paths.resolve(base, engineering)
    item.workflow_enabled = bool(workflow.get("enabled"))
    item.workflow_templates = [str(x) for x in (workflow.get("templates") or
                                                ["A_quick_fix", "B_parallel_dev",
                                                 "C_software_testing", "D_release"])]
    item.controller_tree = str(body.get("controller_tree") or "")
    # Where the `n02` package itself lives (needed to run its own validator).
    code_value = str(raw.get("code_root") or "").strip()
    if code_value:
        item.code_root = paths.resolve(home, code_value)
    elif (Path(item.workspace) / "src" / "n02" / "__init__.py").is_file():
        item.code_root = Path(item.workspace)
    elif item.approval_entry:
        candidate = Path(item.approval_entry).parent
        if (candidate / "src" / "n02" / "__init__.py").is_file():
            item.code_root = candidate
    item.submitter = str(body.get("submitter_id") or "chatgpt-rdc")
    projects = body.get("projects") or {}
    for project_id, entry in projects.items():
        root = paths.resolve(base, str((entry or {}).get("root") or ""))
        # ``paths.resolve`` may hand back a str (project_bridge writes relative
        # roots); every consumer treats this as a Path, so normalise here.
        item.projects[str(project_id)] = Path(root)
    if not item.ledger.is_file():
        item.state = "no-ledger"
        item.detail = "账本尚未创建：%s" % paths.as_posix(item.ledger)
    return item


def default_config_path(home: Path) -> Path:
    env = str(os.environ.get("AGENTHUB_TASKCENTER_CONFIG") or "").strip().strip('"')
    if env:
        return Path(env).resolve()
    return Path(home) / "config" / DEFAULT_CONFIG_NAME


def load(path: Path | None = None, home: Path | None = None) -> TaskCentreConfig:
    home_dir = Path(home).resolve() if home else paths.workdir(default=None)
    config_path = Path(path).resolve() if path else default_config_path(home_dir)
    raw = _read_json(config_path) if config_path.is_file() else {
        "schema": SCHEMA, "sources": [], "issues": ["config missing: %s"
                                                    % paths.as_posix(config_path)],
    }
    if raw.get("schema") != SCHEMA:
        raise paths.PathError("CONFIG_SCHEMA", "config schema must be %r" % SCHEMA)

    home = paths.resolve(home_dir, raw.get("home") or ".")
    reports_dir = paths.resolve(home, raw.get("reports_dir") or "reports")
    plans_dir = paths.resolve(home, raw.get("plans_dir") or "plans")
    requests_dir = paths.resolve(home, raw.get("requests_dir") or "requests")
    staged_dir = paths.resolve(home, raw.get("staged_dir") or "staged_drafts")

    defaults = {
        "approval_entry": str(raw.get("approval_entry") or ""),
        "approval_config_arg": str(raw.get("approval_config_arg") or ""),
    }
    sources = [_load_source(item, home, defaults) for item in (raw.get("sources") or [])]

    panel_config = raw.get("panel_config")
    templates_dir = raw.get("templates_dir")
    doc = TaskCentreConfig(
        path=config_path,
        home=home,
        sources=sources,
        reports_dir=reports_dir,
        plans_dir=plans_dir,
        requests_dir=requests_dir,
        staged_dir=staged_dir,
        panel_config=paths.resolve(home, panel_config) if panel_config else None,
        templates_dir=paths.resolve(home, templates_dir) if templates_dir else None,
        version_root=paths.resolve(home, raw["version_root"]) if raw.get("version_root") else None,
        max_tasks=int(raw.get("max_tasks") or 400),
        approval_entry=defaults["approval_entry"],
        approval_config_arg=defaults["approval_config_arg"],
        issues=list(raw.get("issues") or []),
    )
    try:  # v0.4.0: S03 is the project authority; project into the read model
        from agenthub_integration import project_bridge
        for item in doc.sources:
            project_bridge.augment_configured(item.projects)
    except Exception:  # noqa: BLE001 - older trees keep working
        pass
    _enforce_data_root(doc)
    return doc


def _enforce_data_root(doc: "TaskCentreConfig") -> None:
    """v0.4.0: every read/write path must sit inside the declared data root.

    A source that points at an experiment ledger (``lab/.../var/n02.db``) is
    refused outright instead of being silently read.  Tests bind a separate
    root through ``AGENTHUB_DATA_ROOT_MODE=test``.
    """
    root = paths.data_root()
    if not paths.is_inside(root, doc.home):
        raise paths.PathError("HOME_OUTSIDE_DATA_ROOT",
                              "任务中心 home 不在数据根内：%s" % paths.as_posix(doc.home))
    for attr in ("reports_dir", "plans_dir", "requests_dir", "staged_dir"):
        value = getattr(doc, attr)
        if not paths.is_inside(root, value):
            raise paths.PathError("WRITE_DIR_OUTSIDE_DATA_ROOT",
                                  "%s 不在数据根内：%s" % (attr, paths.as_posix(value)))
    for item in doc.sources:
        for attr in ("config_path", "workspace", "inbox", "outbox", "ledger",
                     "engineering_root"):
            value = getattr(item, attr, None)
            if value is not None and not paths.is_inside(root, value):
                raise paths.PathError(
                    "SOURCE_OUTSIDE_DATA_ROOT",
                    "来源 %s 的 %s 指向数据根之外：%s"
                    % (item.id, attr, paths.as_posix(value)))
