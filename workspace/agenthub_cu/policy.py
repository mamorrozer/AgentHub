"""策略：应用白名单、禁止目标、速率限制、前台输入开关、启动模板。

默认拒绝（deny-by-default）：窗口必须命中某条 app 的 match 规则才可操作；
命中 forbidden_fragments 的窗口即使伪造了白名单前缀也一律拒绝。
"""
from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .errors import PolicyDenied

POLICY_SCHEMA = "agenthub.cu.policy/1"

DEFAULT_FORBIDDEN = (
    "cst", "etest", "竞赛", "考试", "exam", "contest", "比赛", "定速巡航",
    "支付", "收银", "付款", "checkout", "payment", "alipay", "支付宝",
    "微信支付", "bank", "网银", "证券", "交易", "券商", "password", "密码",
)


@dataclass
class AppRule:
    app_id: str
    title_prefix: str = ""
    title_glob: str = ""
    class_prefix: str = ""
    exe: str = ""
    backend: str = "win32"
    launch: dict = field(default_factory=dict)
    allowed_tools: tuple[str, ...] = ()
    workspace: str = "default"

    def matches(self, window: dict) -> bool:
        title = str(window.get("title") or "")
        title_l = title.lower()
        if self.title_prefix and not title_l.startswith(self.title_prefix.lower()):
            return False
        if self.title_glob and not fnmatch.fnmatch(title_l, self.title_glob.lower()):
            return False
        if self.class_prefix and not str(window.get("class") or "").startswith(self.class_prefix):
            return False
        if self.exe:
            exe_name = Path(str(window.get("exe") or "")).name.lower()
            if exe_name and exe_name != self.exe.lower():
                return False
            if not exe_name and str(window.get("exe") or ""):
                return False
        return bool(self.title_prefix or self.title_glob)

    def to_dict(self) -> dict:
        return {"app_id": self.app_id, "title_prefix": self.title_prefix,
                "title_glob": self.title_glob, "class_prefix": self.class_prefix,
                "exe": self.exe, "backend": self.backend,
                "allowed_tools": list(self.allowed_tools), "workspace": self.workspace}


@dataclass
class Limits:
    max_ops_per_second: float = 4.0
    min_interval_ms: int = 150
    max_ops_per_session: int = 500
    default_timeout_ms: int = 8000
    max_timeout_ms: int = 120000


class Policy:
    def __init__(self, document: dict, *, source: str | None = None):
        if document.get("schema") != POLICY_SCHEMA:
            raise ValueError("unexpected policy schema: %r" % document.get("schema"))
        self.document = document
        self.source = source
        self.apps = [AppRule(**{k: v for k, v in item.items()
                                if k in AppRule.__dataclass_fields__})
                     for item in document.get("apps") or []]
        if not self.apps:
            raise ValueError("policy must declare at least one app rule")
        limits = document.get("limits") or {}
        self.limits = Limits(**{k: v for k, v in limits.items()
                                if k in Limits.__dataclass_fields__})
        self.forbidden = tuple(str(x).lower() for x in
                               (document.get("forbidden_fragments") or DEFAULT_FORBIDDEN))
        front = document.get("front_input") or {}
        self.front_input_enabled = bool(front.get("enabled"))
        self.require_isolated = bool(front.get("require_isolated_environment", True))
        self.workspace_id = str((document.get("workspace") or {}).get("id") or "default")
        self.evidence_dir = str((document.get("workspace") or {}).get("evidence_dir")
                                or "evidence")
        self.allow_screen_capture_without_allowlist = bool(
            document.get("allow_screen_capture_without_allowlist", False))

    # -- 加载 --------------------------------------------------------------
    @staticmethod
    def load(path=None) -> "Policy":
        if path is None:
            path = Path(__file__).resolve().parents[1] / "config" / "default_policy.json"
        target = Path(path)
        document = json.loads(target.read_text(encoding="utf-8"))
        return Policy(document, source=str(target))

    # -- 规则 --------------------------------------------------------------
    def forbidden_reason(self, text: str) -> str | None:
        lowered = str(text or "").lower()
        for fragment in self.forbidden:
            if fragment and fragment in lowered:
                return fragment
        return None

    def match_app(self, window: dict) -> AppRule | None:
        for rule in self.apps:
            if rule.matches(window):
                return rule
        return None

    def require_app(self, window: dict) -> AppRule:
        reason = self.forbidden_reason(window.get("title") or "")
        if reason:
            raise PolicyDenied("FORBIDDEN_TARGET", "窗口标题命中禁止词 %r" % reason,
                               fragment=reason, title=window.get("title"))
        rule = self.match_app(window)
        if rule is None:
            raise PolicyDenied("NOT_ALLOWLISTED",
                               "窗口不在应用白名单内：%r" % window.get("title"),
                               title=window.get("title"), class_name=window.get("class"))
        return rule

    def app_by_id(self, app_id: str) -> AppRule:
        for rule in self.apps:
            if rule.app_id == app_id:
                return rule
        raise PolicyDenied("APP_NOT_ALLOWLISTED", "未声明的 app_id: %r" % app_id)

    def tool_allowed(self, rule: AppRule | None, tool: str) -> bool:
        if rule is None:
            return False
        if not rule.allowed_tools:
            return True
        return tool in rule.allowed_tools

    def expand_launch(self, rule: AppRule, arguments: list[str], *, token: str,
                      evidence_dir: str) -> list[str]:
        """只允许替换 {token}/{workspace}/{app_id} 占位符，不允许自由参数。"""
        launch = rule.launch or {}
        if not launch.get("exe"):
            raise PolicyDenied("APP_NOT_LAUNCHABLE", "app 未声明可启动", app_id=rule.app_id)
        allowed_slots = set(launch.get("argument_slots") or [])
        for index, value in enumerate(arguments):
            if index not in allowed_slots:
                raise PolicyDenied("ARGUMENT_NOT_ALLOWED",
                                   "参数位 %d 未在策略中开放" % index, app_id=rule.app_id)
            if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", str(value)):
                raise PolicyDenied("ARGUMENT_VALUE_REJECTED",
                                   "参数值含不允许字符", app_id=rule.app_id)
        template = list(launch.get("args") or [])
        rendered = []
        for item in template:
            rendered.append(str(item).format(token=token, workspace=evidence_dir,
                                             app_id=rule.app_id))
        rendered.extend(str(v) for v in arguments)
        return rendered
