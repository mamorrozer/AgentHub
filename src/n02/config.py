# -*- coding: utf-8 -*-
"""N02 configuration: bounded directories, registered projects, controller pin.

Everything the entry point is allowed to touch is named here, once.  The
project registry is an allowlist: a draft naming a project that is not listed
is refused at intake and can never reach the Controller.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

SCHEMA = "agenthub.n02.config/1"
WORKSPACE = Path(__file__).resolve().parents[2]
CONFIG_PATH = Path(os.environ.get("AGENTHUB_N02_CONFIG")
                    or (WORKSPACE / "config" / "n02.json"))


def data_root() -> Path:
    """Single authority (W06): no historical fallback, no implicit directory."""
    import sys as _sys
    _root = Path(__file__).resolve().parents[2]
    if str(_root) not in _sys.path:
        _sys.path.insert(0, str(_root))
    from agenthub_data_root import resolve
    return resolve("n02", app_root_override=_root)


class ConfigError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def _resolve(base: Path, rel: str) -> Path:
    path = Path(rel)
    if path.is_absolute():
        return path
    return (base / path).resolve()


class Config:
    def __init__(self, raw: dict, *, host_root=None):
        if raw.get("schema") != SCHEMA:
            raise ConfigError("CONFIG_SCHEMA", "config schema must be %r" % SCHEMA)
        self.raw = raw
        self.source_path: Path | None = None
        self.workspace = WORKSPACE
        base = data_root() if host_root is None else Path(host_root)
        self.data_root = base

        tree = Path(str(raw.get("controller_tree") or ""))
        if not tree.is_absolute():
            tree = (WORKSPACE / tree).resolve()
        self.tree = tree
        self.engine = (
            tree / "src" / "engine"
            if (tree / "src" / "engine" / "agenthub.py").is_file()
            else tree / "engine"
        )
        if not (self.engine / "agenthub.py").is_file():
            raise ConfigError("CONFIG_TREE", "frozen Controller not found at %s" % self.engine)

        self.inbox = _resolve(base, raw.get("inbox_dir") or "inbox/drafts")
        self.reject_dir = _resolve(base, raw.get("reject_dir") or "inbox/rejected")
        self.outbox = _resolve(base, raw.get("outbox_dir") or "outbox/results")
        self.ledger = _resolve(base, raw.get("ledger_db") or "var/n02.db")
        self.logs = _resolve(base, raw.get("logs_dir") or "var/logs")
        for path in (self.inbox, self.reject_dir, self.outbox, self.logs):
            path.mkdir(parents=True, exist_ok=True)
        self.ledger.parent.mkdir(parents=True, exist_ok=True)

        python = str(raw.get("python") or tree / ".venv" / "Scripts" / "python.exe")
        self.python = Path(python)
        if not self.python.is_file():
            raise ConfigError("CONFIG_PYTHON", "controller interpreter not found: %s" % self.python)

        self.submitter = str(raw.get("submitter_id") or "chatgpt-rdc")
        self.projects: dict[str, Path] = {}
        self.missing_projects: dict[str, str] = {}
        for project_id, entry in (raw.get("projects") or {}).items():
            root = _resolve(base, str((entry or {}).get("root") or ""))
            if not root.is_dir():
                # v0.3.0: the external data root is authoritative; a stale
                # registry entry must not stop task intake for other projects.
                self.missing_projects[project_id] = str(root)
                continue
            self.projects[project_id] = root

        approval = raw.get("approval") or {}
        self.default_expiry = int(approval.get("default_expiry_seconds", 7200))
        self.max_expiry = int(approval.get("max_expiry_seconds", 86400))
        if not 60 <= self.default_expiry <= self.max_expiry <= 30 * 86400:
            raise ConfigError("CONFIG_APPROVAL", "approval expiry bounds are invalid")

        workflow = raw.get("workflow_bridge") or {}
        self.workflow_enabled = bool(workflow.get("enabled"))
        self.workflow_root = _resolve(base, workflow.get("engineering_dir")
                                      or "var/engineering")
        self.n04_root = Path(str(workflow.get("n04_root") or ""))
        if not self.n04_root.is_absolute() and str(self.n04_root):
            self.n04_root = (WORKSPACE / self.n04_root).resolve()
        self.workflow_templates = [str(item) for item in
                                   workflow.get("templates")
                                   or ["A_quick_fix", "B_parallel_dev",
                                       "C_software_testing", "D_release"]]
        if self.workflow_enabled:
            if not self.n04_root.is_absolute():
                raise ConfigError("CONFIG_WORKFLOW",
                                  "workflow_bridge.n04_root must be absolute")
            pkg_root = (
                self.n04_root / "src"
                if (self.n04_root / "src" / "n04_workflows" / "batch.py").is_file()
                else self.n04_root
            )
            asset_root = (
                self.n04_root / "config" / "n04"
                if (self.n04_root / "config" / "n04" / "task_tools").is_dir()
                else self.n04_root
            )
            if not (pkg_root / "n04_workflows" / "batch.py").is_file() or not (
                    pkg_root / "n041_bridge" / "adapter.py").is_file():
                # v0.3.0: a data root may be built before the bridge package is
                # deployed; degrade to L0 instead of refusing every task.
                self.workflow_enabled = False
                self.workflow_error = "workflow bridge package missing at %s" % self.n04_root
            else:
                if not (asset_root / "task_tools").is_dir() or not (
                        asset_root / "payloads").is_dir():
                    raise ConfigError("CONFIG_WORKFLOW",
                                      "N04 task_tools/payloads are not initialized at %s"
                                      % self.n04_root)
                self.workflow_root.mkdir(parents=True, exist_ok=True)
                import sys
                for path in (str(pkg_root), str(self.n04_root), str(self.n04_root.parent)):
                    if path not in sys.path:
                        sys.path.insert(0, path)

        execution = raw.get("execution") or {}
        self.timeout_grace = int(execution.get("timeout_grace_seconds", 60))
        if not 1 <= self.timeout_grace <= 300:
            raise ConfigError("CONFIG_EXECUTION", "timeout_grace_seconds must be 1-300")

    def project_root(self, project_id: str) -> Path:
        root = self.projects.get(project_id)
        if root is None:
            raise ConfigError("PROJECT_NOT_REGISTERED",
                              "project %r is not in the local registry" % project_id)
        return root


def load(path: Path | None = None, *, host_root=None) -> Config:
    path = Path(path) if path else CONFIG_PATH
    if not path.is_file():
        raise ConfigError("CONFIG_MISSING", "config not found: %s" % path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise ConfigError("CONFIG_JSON", "config is not valid JSON: %s" % exc)
    if not isinstance(raw, dict):
        raise ConfigError("CONFIG_JSON", "config must be one JSON object")
    cfg = Config(raw, host_root=host_root)
    cfg.source_path = path.absolute()
    return cfg
