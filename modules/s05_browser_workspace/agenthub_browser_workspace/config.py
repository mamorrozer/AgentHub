"""S05 configuration.

Every path this module hands out lives under the S05 workspace root. Nothing is
inherited from the user's daily browser: no Chrome/Edge ``User Data`` directory,
no cookie jar, no history. The K06 adapter is referenced read-only.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .errors import ErrorCode, WorkspaceError

MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(MODULE_DIR)
# V08: the module sits at <program_root>/modules/s05_browser_workspace, so the
# bundled K06 stack lives two levels up. The old candidates only looked inside
# the module directory and therefore failed with BROWSER_LAUNCH on a stock
# install.
PROGRAM_ROOT = os.path.dirname(os.path.dirname(ROOT))

# v0.4.0: reuse the browser stack shipped inside this program root.  No
# experiment-machine absolute path and no second browser install.
DEFAULT_K06_CANDIDATES = [
    os.path.join(PROGRAM_ROOT, "tools", "browser"),
    os.path.join(PROGRAM_ROOT, "tools", "l03"),
    os.path.join(ROOT, "tools", "browser"),
    os.path.join(ROOT, "tools", "l03"),
]

_TRUE = ("1", "true", "yes", "on")


def _bool(value: Any, fallback: bool) -> bool:
    if value is None or value == "":
        return fallback
    return str(value).strip().lower() in _TRUE


def _int(value: Any, fallback: int, minimum: int = 0, maximum: int = 1 << 30) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(minimum, min(maximum, parsed))


def _split(value: Any) -> List[str]:
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [part.strip() for part in str(value).split(";") if part.strip()]


@dataclass
class Config(object):
    root: str = ROOT
    var_dir: str = os.path.join(ROOT, "var")
    evidence_dir: str = os.path.join(ROOT, "evidence")
    ui_dir: str = os.path.join(ROOT, "ui")
    fixtures_dir: str = os.path.join(ROOT, "fixtures")
    k06_root: str = ""
    node_exe: str = "node"

    panel_host: str = "127.0.0.1"
    panel_port: int = 8799
    site_host: str = "127.0.0.1"
    site_port: int = 8899

    # -- browser policy (passed to K06, never widened here) ------------------
    network_policy: str = "local_only"
    allow_loopback: bool = True
    loopback_ports: List[int] = field(default_factory=lambda: [8799, 8899])
    allow_private_network: bool = False
    resolve_guard: bool = False
    allowed_hosts: List[str] = field(default_factory=list)
    max_workspaces: int = 4
    op_timeout_ms: int = 15000
    nav_timeout_ms: int = 30000
    viewport_width: int = 1280
    viewport_height: int = 800

    # -- profiles -----------------------------------------------------------
    # "project" -> one profile per project, "task" -> one profile per task.
    profile_scope: str = "project"

    # -- displays -----------------------------------------------------------
    display_prefer: str = "secondary"     # secondary | primary
    display_margin: int = 0
    task_window_width: int = 980
    task_window_height: int = 940
    ui_window_width: int = 720
    ui_window_height: int = 1000

    # -- service ------------------------------------------------------------
    pair_seconds: int = 90
    frame_interval_ms: int = 2000
    state_interval_ms: int = 1500
    log_tail_lines: int = 400
    source_config: str = ""

    # -- resolved lazily ----------------------------------------------------
    workspaces_dir: str = ""
    archive_dir: str = ""
    state_dir: str = ""
    logs_dir: str = ""
    live_dir: str = ""
    runtime_dir: str = ""

    def finalize(self) -> "Config":
        self.var_dir = os.path.abspath(self.var_dir)
        self.evidence_dir = os.path.abspath(self.evidence_dir)
        self.workspaces_dir = os.path.join(self.var_dir, "workspaces")
        self.archive_dir = os.path.join(self.var_dir, "archive")
        self.state_dir = os.path.join(self.var_dir, "state")
        self.logs_dir = os.path.join(self.var_dir, "logs")
        self.live_dir = os.path.join(self.var_dir, "live")
        self.runtime_dir = os.path.join(self.var_dir, "run")
        if self.profile_scope not in ("project", "task"):
            self.profile_scope = "project"
        if self.network_policy not in ("local_only", "sensitive_blocklist", "allow_all"):
            self.network_policy = "local_only"
        return self

    # -- derived paths ------------------------------------------------------
    def workspace_dir(self, ws_id: str) -> str:
        return os.path.join(self.workspaces_dir, ws_id)

    def browser_home(self, ws_id: str) -> str:
        return os.path.join(self.workspace_dir(ws_id), "browser_home")

    def payload_dir(self, ws_id: str) -> str:
        return os.path.join(self.workspace_dir(ws_id), "payloads")

    def ops_log_path(self, ws_id: str) -> str:
        return os.path.join(self.workspace_dir(ws_id), "ops.jsonl")

    def live_frame_path(self, ws_id: str) -> str:
        return os.path.join(self.live_dir, ws_id, "frame.jpg")

    def ensure(self) -> "Config":
        for path in (self.var_dir, self.evidence_dir, self.workspaces_dir, self.archive_dir,
                     self.state_dir, self.logs_dir, self.live_dir, self.runtime_dir):
            os.makedirs(path, exist_ok=True)
        return self

    def resolve_k06_root(self) -> str:
        if self.k06_root:
            return self._validate_k06(self.k06_root)
        env = os.environ.get("AGENTHUB_BROWSER_WS_K06_ROOT")
        if env:
            return self._validate_k06(env)
        for candidate in DEFAULT_K06_CANDIDATES:
            try:
                return self._validate_k06(candidate)
            except WorkspaceError:
                continue
        raise WorkspaceError(
            ErrorCode.BROWSER_LAUNCH,
            "未找到可复用的 K06 浏览器适配器",
            hint="设置 AGENTHUB_BROWSER_WS_K06_ROOT 指向 tools/browser 目录",
        )

    @staticmethod
    def _validate_k06(candidate: str) -> str:
        root = os.path.abspath(candidate)
        adapter = os.path.join(root, "src", "adapter.mjs")
        playwright = os.path.join(root, "node_modules", "playwright-core", "package.json")
        if not os.path.isfile(adapter):
            raise WorkspaceError(ErrorCode.BROWSER_LAUNCH, "K06 目录缺少 src/adapter.mjs: %s" % root)
        if not os.path.isfile(playwright):
            raise WorkspaceError(ErrorCode.BROWSER_LAUNCH,
                                 "K06 目录缺少 playwright-core（不应重新安装浏览器）: %s" % root)
        return root

    def policy_snapshot(self) -> Dict[str, Any]:
        return {
            "networkPolicy": self.network_policy,
            "allowLoopback": self.allow_loopback,
            "loopbackPorts": list(self.loopback_ports),
            "allowPrivateNetwork": self.allow_private_network,
            "resolveGuard": self.resolve_guard,
            "allowedHosts": list(self.allowed_hosts),
            "profileScope": self.profile_scope,
            "maxWorkspaces": self.max_workspaces,
        }

    def public(self) -> Dict[str, Any]:
        return {
            "schema": "s05.workspace.config/1",
            "root": self.root,
            "k06Root": self.k06_root or None,
            "panel": "%s:%d" % (self.panel_host, self.panel_port),
            "site": "%s:%d" % (self.site_host, self.site_port),
            "profileScope": self.profile_scope,
            "displayPrefer": self.display_prefer,
            "policy": self.policy_snapshot(),
            "sourceConfig": self.source_config or None,
        }


def _read_config_file(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise WorkspaceError(ErrorCode.INVALID_INPUT, "配置 JSON 解析失败: %s" % exc, details={"path": path})


def load_config(config_path: Optional[str] = None, overrides: Optional[Dict[str, Any]] = None) -> Config:
    """Load ``config/s05.json`` (if present), then apply explicit overrides."""
    path = config_path or os.environ.get("AGENTHUB_BROWSER_WS_CONFIG") or os.path.join(ROOT, "config", "s05.json")
    raw = _read_config_file(path) if path else {}
    cfg = Config()
    # v0.4.0: mutable browser-workspace state belongs to the external data root,
    # never to the read-only program tree.
    if str(os.environ.get("AGENTHUB_DATA_ROOT_MODE") or "").strip().lower() == "test":
        data_root = os.environ.get("AGENTHUB_TEST_DATA_ROOT")
    else:
        data_root = os.environ.get("AGENTHUB_DATA_DIR") or os.environ.get("AGENTHUB_TEST_DATA_ROOT")
    if not data_root:
        try:
            import sys
            app_root = os.path.abspath(os.path.join(ROOT, "..", ".."))
            if app_root not in sys.path:
                sys.path.insert(0, app_root)
            from agenthub_data_root import resolve
            data_root = str(resolve("s05", app_root_override=app_root))
        except Exception:
            data_root = ""
    if data_root:
        cfg.var_dir = os.path.join(os.path.abspath(data_root), "s05", "var")
        cfg.evidence_dir = os.path.join(os.path.abspath(data_root), "s05", "evidence")
    cfg.source_config = path if os.path.isfile(path) else ""

    browser = raw.get("browser") or {}
    cfg.k06_root = str(browser.get("k06Root") or raw.get("k06Root") or "")
    cfg.node_exe = str(raw.get("nodeExe") or os.environ.get("AGENTHUB_NODE") or "node")
    cfg.network_policy = str(browser.get("networkPolicy") or cfg.network_policy)
    cfg.allow_loopback = _bool(browser.get("allowLoopback"), cfg.allow_loopback)
    cfg.loopback_ports = [int(p) for p in _split(browser.get("loopbackPorts")) if p.isdigit()] \
        if browser.get("loopbackPorts") is not None else cfg.loopback_ports
    cfg.allow_private_network = _bool(browser.get("allowPrivateNetwork"), cfg.allow_private_network)
    cfg.resolve_guard = _bool(browser.get("resolveGuard"), cfg.resolve_guard)
    cfg.allowed_hosts = _split(browser.get("allowedHosts"))
    cfg.max_workspaces = _int(browser.get("maxWorkspaces"), cfg.max_workspaces, 1, 16)
    cfg.op_timeout_ms = _int(browser.get("opTimeoutMs"), cfg.op_timeout_ms, 1000, 120000)
    cfg.nav_timeout_ms = _int(browser.get("navTimeoutMs"), cfg.nav_timeout_ms, 1000, 180000)
    cfg.viewport_width = _int(browser.get("viewportWidth"), cfg.viewport_width, 320, 3840)
    cfg.viewport_height = _int(browser.get("viewportHeight"), cfg.viewport_height, 240, 2160)
    cfg.profile_scope = str(raw.get("profileScope") or cfg.profile_scope)

    panel = raw.get("panel") or {}
    cfg.panel_host = str(panel.get("host") or cfg.panel_host)
    cfg.panel_port = _int(panel.get("port"), cfg.panel_port, 1024, 65535)
    cfg.pair_seconds = _int(panel.get("pairSeconds"), cfg.pair_seconds, 5, 600)

    site = raw.get("site") or {}
    cfg.site_host = str(site.get("host") or cfg.site_host)
    cfg.site_port = _int(site.get("port"), cfg.site_port, 1024, 65535)

    display = raw.get("display") or {}
    cfg.display_prefer = str(display.get("prefer") or cfg.display_prefer)
    cfg.display_margin = _int(display.get("margin"), cfg.display_margin, 0, 200)
    cfg.task_window_width = _int(display.get("taskWindowWidth"), cfg.task_window_width, 480, 2400)
    cfg.task_window_height = _int(display.get("taskWindowHeight"), cfg.task_window_height, 360, 1600)
    cfg.ui_window_width = _int(display.get("uiWindowWidth"), cfg.ui_window_width, 420, 1600)
    cfg.ui_window_height = _int(display.get("uiWindowHeight"), cfg.ui_window_height, 480, 1600)

    paths = raw.get("paths") or {}
    if not data_root:
        if paths.get("var"):
            cfg.var_dir = paths["var"] if os.path.isabs(paths["var"]) else os.path.join(ROOT, paths["var"])
        if paths.get("evidence"):
            cfg.evidence_dir = paths["evidence"] if os.path.isabs(paths["evidence"]) \
                else os.path.join(ROOT, paths["evidence"])

    for key, value in (overrides or {}).items():
        if hasattr(cfg, key) and value is not None:
            setattr(cfg, key, value)
    return cfg.finalize()
