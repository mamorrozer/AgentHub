"""ComputerUseSession：12 个工具的统一执行管线。

每次调用依次经过：
1. 紧急停止检查（session/task stop flag）
2. 失联检查（LinkGuard）
3. 任务锁（同一 task 只允许一个会话）
4. 速率限制
5. 目标白名单 + 禁止目标
6. 后端能力声明
7. 执行（带超时）
8. 结果验证（后端返回 ok/业务状态）
9. 审计落盘（含截图编号、证据、超时）
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from pathlib import Path

from .audit import AuditLog, wall_ms
from .contracts import TOOL_NAMES
from .errors import (BackendUnavailable, CuError, LockContended, PolicyDenied,
                     RateLimited, Stopped, TargetError, TimeoutExceeded)
from .lock import LinkGuard, StopFlag, TaskLock
from .models import WindowInfo
from .policy import Policy
from .ratelimit import RateLimiter

DEFAULT_TASK_ID = "k05-default-task"


def _safe_token(text: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in str(text))[:32].strip("-") or "default"


class ComputerUseSession:
    def __init__(self, policy: Policy, *, backend, session_id: str, task_id: str = DEFAULT_TASK_ID,
                 workspace_root=None, timeout_ms: int | None = None,
                 isolated_environment: bool = False, allow_foreground: bool = False,
                 link_timeout_seconds: float = 90.0, worker: str = "k05"):
        self.policy = policy
        self.backend = backend
        self.session_id = _safe_token(session_id)
        self.task_id = _safe_token(task_id)
        self.worker = worker
        self.isolated_environment = isolated_environment
        self.allow_foreground = allow_foreground
        root = Path(workspace_root or Path(__file__).resolve().parents[1] / "evidence")
        self.root = root
        self.workspace = root / self.session_id
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.audit = AuditLog(self.workspace / "operations.jsonl", task_id=self.task_id,
                              session_id=self.session_id, workspace=str(self.workspace))
        self.limiter = RateLimiter(
            max_ops_per_second=policy.limits.max_ops_per_second,
            min_interval_ms=policy.limits.min_interval_ms,
            max_ops_per_session=policy.limits.max_ops_per_session)
        self.lock = TaskLock(root / "locks" / ("%s.lock" % self.task_id),
                             task_id=self.task_id, session_id=self.session_id)
        self.stop_flag = StopFlag(self.workspace / "STOP",
                                  root / "locks" / ("%s.stop" % self.task_id),
                                  session_id=self.session_id, task_id=self.task_id)
        self.guard = LinkGuard(timeout_seconds=link_timeout_seconds)
        self.default_timeout_ms = int(timeout_ms or policy.limits.default_timeout_ms)
        self.started_at = time.time()
        self.current_target = None
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._closed = False
        self.opened = False

    # -- 生命周期 ----------------------------------------------------------
    def open(self) -> dict:
        if self.opened:
            return {"session_id": self.session_id, "task_id": self.task_id}
        self.lock.acquire_or_raise()
        self.opened = True
        if self.stop_flag.check():
            self.close()
            raise Stopped("STOPPED", "该会话/任务存在未清除的停止标志")
        self.audit.record(action="session_open", target={}, result="ok",
                          backend=getattr(self.backend, "name", None),
                          params={"worker": self.worker,
                                  "environment": getattr(self.backend, "environment", ""),
                                  "isolated_environment": self.isolated_environment},
                          evidence=[str(self.workspace)])
        return {"session_id": self.session_id, "task_id": self.task_id,
                "backend": getattr(self.backend, "name", None),
                "workspace": str(self.workspace)}

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._executor.shutdown(wait=False)
        except Exception:
            pass
        try:
            self.backend.close()
        finally:
            if self.opened:
                self.audit.record(action="session_close", target={}, result="ok",
                                  backend=getattr(self.backend, "name", None),
                                  params={"ops": self.limiter.ops},
                                  evidence=[str(self.workspace)])
                self.lock.release()
                self.opened = False

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    # -- 执行管线 ----------------------------------------------------------
    def _guards(self, tool: str, target=None, timeout_ms=None):
        self.stop_flag.require_clear(action=tool)
        try:
            self.guard.check()
        except Stopped:
            self.stop_flag.set(scope="session", reason="link_timeout")
            raise
        self.limiter.acquire()
        self.backend.require(tool)
        if tool in ("stop_execution", "list_windows"):
            return None
        if target is None and self.current_target is None:
            raise TargetError("TARGET_REQUIRED", "%s 需要 target" % tool)
        identity = self.resolve_target(target or self.current_target, tool=tool)
        return identity

    def resolve_target(self, target, *, tool: str) -> dict:
        # 后端解析 + 策略校验；返回身份（hwnd/title/pid/exe/app_id/workspace）
        if tool == "launch_allowed_app":
            return {}
        # 先按调用方给的标题做禁止词检查：即使窗口不存在也拒绝，避免
        # "找不到窗口" 掩盖 "这是禁止目标"。
        requested_title = (target if isinstance(target, str)
                           else (target or {}).get("title"))
        if requested_title:
            forbidden = self.policy.forbidden_reason(requested_title)
            if forbidden:
                raise PolicyDenied("FORBIDDEN_TARGET",
                                   "目标标题命中禁止词 %r" % forbidden,
                                   title=requested_title, fragment=forbidden)
        resolver = getattr(self.backend, "resolve", None)
        if resolver is None:
            raise BackendUnavailable("BACKEND_NO_RESOLVE",
                                     "后端 %s 不支持窗口解析" % self.backend.name)
        info = resolver(target)
        info = WindowInfo.from_dict(info).to_dict() | {
            k: v for k, v in info.items() if k in ("allowlisted", "app_id", "workspace",
                                                   "denied_reason")
        }
        forbidden = self.policy.forbidden_reason(info.get("title") or "")
        if forbidden:
            raise PolicyDenied("FORBIDDEN_TARGET",
                               "窗口命中禁止词 %r" % forbidden, title=info.get("title"))
        rule = self.policy.match_app(info)
        if rule is None:
            raise PolicyDenied("NOT_ALLOWLISTED",
                               "窗口不在白名单：%r" % info.get("title"),
                               title=info.get("title"))
        if not self.policy.tool_allowed(rule, tool):
            raise PolicyDenied("TOOL_NOT_ALLOWED_FOR_APP",
                               "app %s 未授权工具 %s" % (rule.app_id, tool))
        info.update({"app_id": rule.app_id, "workspace": rule.workspace,
                     "backend_rule": rule.backend})
        self.current_target = {"hwnd": info["hwnd"], "title": info["title"],
                               "pid": info["pid"], "exe": info.get("exe", "")}
        return info

    def _run(self, tool: str, identity: dict | None, call, *, params: dict,
             timeout_ms: int, screenshot_id=None, evidence=None) -> dict:
        started = time.time()
        future = self._executor.submit(call)
        try:
            result = future.result(timeout=max(0.1, timeout_ms / 1000.0))
            outcome = "ok"
        except FuturesTimeout:
            outcome = "timeout"
            result = {"ok": False, "timeout": True}
            self.guard.lost = True
            raise TimeoutExceeded("OPERATION_TIMEOUT",
                                  "%s 超时 %dms" % (tool, timeout_ms),
                                  timeout_ms=timeout_ms)
        except CuError as exc:
            outcome = "error"
            self._audit(tool, identity, outcome, params, started, timeout_ms,
                        screenshot_id, evidence, error=exc.to_dict())
            raise
        except Exception as exc:
            outcome = "error"
            detail = {"code": "BACKEND_EXCEPTION", "detail": repr(exc)}
            self._audit(tool, identity, outcome, params, started, timeout_ms,
                        screenshot_id, evidence, error=detail)
            raise CuError("BACKEND_EXCEPTION", repr(exc))
        else:
            self.guard.touch()
            result_evidence = evidence
            if isinstance(result, dict) and result.get("evidence"):
                result_evidence = list(result["evidence"])
            self._audit(tool, identity, outcome, params, started, timeout_ms,
                        screenshot_id, result_evidence, detail=result)
            return result

    def _audit(self, tool, identity, outcome, params, started, timeout_ms,
               screenshot_id, evidence, *, error=None, detail=None):
        target_app = {}
        if identity:
            target_app = {"title": identity.get("title"), "hwnd": identity.get("hwnd"),
                          "pid": identity.get("pid"), "exe": identity.get("exe"),
                          "app_id": identity.get("app_id"),
                          "app_workspace": identity.get("workspace")}
        self.audit.record(action=tool, target=target_app, result=outcome,
                          params=_redact_params(params), backend=self.backend.name,
                          screenshot_id=screenshot_id, timeout_ms=int(timeout_ms),
                          duration_ms=wall_ms(started), evidence=evidence or [],
                          error=error, operation_id=None)

    # -- 12 个工具 ---------------------------------------------------------
    def tool_screenshot(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        identity = self._guards("screenshot", arguments.get("target"), timeout)
        sid = self.audit.next_screenshot_id()
        path = arguments.get("save_path") or str(self.workspace / "screenshots" / ("%s.png" % sid))
        if str(path).lower().endswith(".bmp"):
            fmt = "bmp"
        else:
            fmt = arguments.get("format") or "png"
        call = lambda: self.backend.screenshot(
            arguments.get("target") or self.current_target, save_path=path, fmt=fmt,
            max_width=arguments.get("max_width", 1600), screenshot_id=sid,
            timeout_seconds=timeout / 1000.0)
        result = self._run("screenshot", identity, call,
                           params={"target": arguments.get("target"), "save_path": path,
                                   "max_width": arguments.get("max_width", 1600)},
                           timeout_ms=timeout, screenshot_id=sid,
                           evidence=[path])
        result["screenshot_id"] = sid
        result["evidence"] = [result.get("path", path)]
        return result

    def tool_list_windows(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        self._guards("list_windows", None, timeout)
        call = lambda: self.backend.list_windows(
            filter=arguments.get("filter"), only_allowed=arguments.get("only_allowed", False))
        result = self._run("list_windows", None, call,
                           params={"filter": arguments.get("filter")},
                           timeout_ms=timeout)
        windows = result if isinstance(result, list) else (result or {}).get("windows", [])
        return {"windows": [_window_public(w) for w in windows], "count": len(windows)}

    def tool_get_window(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        identity = self._guards("get_window", arguments.get("target"), timeout)
        call = lambda: self.backend.get_window(arguments.get("target") or self.current_target)
        result = self._run("get_window", identity, call,
                           params={"target": arguments.get("target")},
                           timeout_ms=timeout)
        return _window_public(result)

    def tool_launch_allowed_app(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        self.stop_flag.require_clear(action="launch_allowed_app")
        self.limiter.acquire()
        self.backend.require("launch_allowed_app")
        rule = self.policy.app_by_id(str(arguments["app_id"]))
        token = _safe_token("%s-%s" % (self.session_id, int(time.time() * 1000)))
        call = lambda: self._launch(rule, arguments.get("arguments") or [], token, timeout)
        result = self._run("launch_allowed_app", {"app_id": rule.app_id,
                                                  "workspace": rule.workspace},
                           call, params={"app_id": rule.app_id,
                                         "arguments": arguments.get("arguments") or []},
                           timeout_ms=timeout)
        result["workspace"] = result.get("workspace") or rule.workspace
        return result

    def _launch(self, rule, arguments, token, timeout):
        # 优先专用 fixture 后端，否则用当前后端的 launch
        launcher = self.backend
        if rule.app_id == "fixture_probe" and hasattr(self.backend, "launch") and \
                self.backend.name == "win32":
            from .backends.fixture import FixtureBackend
            launcher = FixtureBackend(self.policy, context={
                "evidence_dir": str(self.workspace)})
        try:
            result = launcher.launch(rule, arguments, token=token,
                                     evidence_dir=str(self.workspace),
                                     timeout_ms=timeout)
        finally:
            if launcher is not self.backend:
                # 保留进程句柄以便 stop；挂到会话上
                self._fixture_launcher = launcher
        return result

    def tool_click(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        identity = self._guards("click", arguments.get("target"), timeout)
        call = lambda: self.backend.click(arguments.get("target") or self.current_target,
                                          int(arguments["x"]), int(arguments["y"]),
                                          button=arguments.get("button", "left"))
        return self._run("click", identity, call,
                         params={"x": arguments["x"], "y": arguments["y"],
                                 "button": arguments.get("button", "left")},
                         timeout_ms=timeout)

    def tool_double_click(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        identity = self._guards("double_click", arguments.get("target"), timeout)
        call = lambda: self.backend.double_click(
            arguments.get("target") or self.current_target,
            int(arguments["x"]), int(arguments["y"]))
        return self._run("double_click", identity, call,
                         params={"x": arguments["x"], "y": arguments["y"]},
                         timeout_ms=timeout)

    def tool_type_text(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        identity = self._guards("type_text", arguments.get("target"), timeout)
        text = str(arguments.get("text") or "")
        if len(text) > 4000:
            raise PolicyDenied("TEXT_TOO_LONG", "单次输入上限 4000 字符")
        call = lambda: self.backend.type_text(
            arguments.get("target") or self.current_target, text,
            replace=arguments.get("replace", False), submit=arguments.get("submit", False))
        return self._run("type_text", identity, call,
                         params={"text_length": len(text),
                                 "text_sha256_12": hashlib.sha256(
                                     text.encode("utf-8")).hexdigest()[:12],
                                 "replace": arguments.get("replace", False),
                                 "submit": arguments.get("submit", False)},
                         timeout_ms=timeout)

    def tool_press_key(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        identity = self._guards("press_key", arguments.get("target"), timeout)
        call = lambda: self.backend.press_key(
            arguments.get("target") or self.current_target, str(arguments["key"]),
            times=int(arguments.get("times") or 1))
        return self._run("press_key", identity, call,
                         params={"key": arguments["key"], "times": arguments.get("times", 1)},
                         timeout_ms=timeout)

    def tool_scroll(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        identity = self._guards("scroll", arguments.get("target"), timeout)
        call = lambda: self.backend.scroll(
            arguments.get("target") or self.current_target,
            int(arguments["x"]), int(arguments["y"]), int(arguments["delta"]),
            horizontal=arguments.get("horizontal", False))
        return self._run("scroll", identity, call,
                         params={"x": arguments["x"], "y": arguments["y"],
                                 "delta": arguments["delta"],
                                 "horizontal": arguments.get("horizontal", False)},
                         timeout_ms=timeout)

    def tool_wait_for(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        self.stop_flag.require_clear(action="wait_for")
        self.limiter.acquire()
        self.backend.require("wait_for")
        state_path = arguments.get("state_path") or str(self.workspace / "state.json")
        call = lambda: self.backend.wait_for(
            str(arguments["condition"]), target=arguments.get("target"),
            value=arguments.get("value"), timeout_ms=timeout,
            interval_ms=int(arguments.get("interval_ms") or 250),
            state_path=state_path)
        result = self._run("wait_for", {"title": "wait_for"},
                           call, params={"condition": arguments["condition"],
                                         "value": arguments.get("value")},
                           timeout_ms=timeout)
        if not result.get("matched"):
            self.audit.record(action="wait_for", target={}, result="timeout",
                              params={"condition": arguments["condition"]},
                              backend=self.backend.name, timeout_ms=timeout,
                              duration_ms=0, evidence=[])
            raise TimeoutExceeded("WAIT_CONDITION_NOT_MET",
                                  "等待条件未满足：%s" % arguments["condition"])
        return result

    def tool_read_ui_tree(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        identity = self._guards("read_ui_tree", arguments.get("target"), timeout)
        call = lambda: self.backend.read_ui_tree(
            arguments.get("target") or self.current_target,
            max_depth=int(arguments.get("max_depth") or 4),
            max_nodes=int(arguments.get("max_nodes") or 200),
            include_values=arguments.get("include_values", True),
            timeout_seconds=timeout / 1000.0)
        result = self._run("read_ui_tree", identity, call,
                           params={"max_depth": arguments.get("max_depth", 4),
                                   "max_nodes": arguments.get("max_nodes", 200)},
                           timeout_ms=timeout)
        if result.get("error"):
            raise CuError("UIA_FAILED", result["error"])
        return result

    def tool_stop_execution(self, arguments: dict) -> dict:
        timeout = self._timeout(arguments)
        self.limiter.acquire()
        flag = self.stop_flag.set(scope=arguments.get("scope", "session"),
                                  reason=str(arguments.get("reason") or "manual_stop"))
        try:
            ack = self.backend.stop(reason=flag.get("reason"))
        except CuError:
            ack = {"backend_ack": False}
        self.audit.record(action="stop_execution", target={}, result="ok",
                          params={"scope": flag.get("scope"), "reason": flag.get("reason")},
                          backend=self.backend.name, timeout_ms=timeout, duration_ms=0,
                          evidence=[flag.get("path")])
        return {"stopped": True, "flag": flag, "backend_ack": bool(ack.get("backend_ack"))}

    # -- 分发 --------------------------------------------------------------
    def call(self, tool: str, arguments: dict | None = None) -> dict:
        if self._closed:
            raise CuError("SESSION_CLOSED", "会话已关闭")
        if tool not in TOOL_NAMES:
            raise CuError("UNKNOWN_TOOL", "未知工具 %r" % tool)
        arguments = dict(arguments or {})
        if not self.opened:
            self.open()
        handler = getattr(self, "tool_" + tool)
        return handler(arguments)

    def _timeout(self, arguments: dict) -> int:
        value = int(arguments.get("timeout_ms") or self.default_timeout_ms)
        return max(100, min(int(self.policy.limits.max_timeout_ms), value))

    def status(self) -> dict:
        return {"session_id": self.session_id, "task_id": self.task_id,
                "backend": self.backend.name,
                "environment": getattr(self.backend, "environment", ""),
                "workspace": str(self.workspace),
                "ops": self.limiter.snapshot(),
                "stop": self.stop_flag.check(),
                "link": self.guard.snapshot(),
                "current_target": self.current_target,
                "capabilities": self.backend.capabilities()}


def _window_public(window: dict) -> dict:
    """对外只返回窗口元数据；不返回任何窗口内容。"""
    if not isinstance(window, dict):
        return {"raw": str(window)}
    allowed = ("hwnd", "title", "class_name", "class", "pid", "exe", "rect",
               "client_rect", "client_origin", "visible", "is_foreground",
               "allowlisted", "app_id", "workspace", "denied_reason")
    return {k: window.get(k) for k in allowed if k in window}


def _redact_params(params: dict) -> dict:
    clean = {}
    for key, value in (params or {}).items():
        if key in ("text", "password", "secret"):
            clean[key] = "<redacted>"
        else:
            clean[key] = value
    return clean


def create_session(policy_path=None, *, backend_name="auto", session_id=None,
                   task_id=DEFAULT_TASK_ID, workspace_root=None,
                   isolated_environment=False, allow_foreground=False,
                   context=None, timeout_ms=None) -> ComputerUseSession:
    from .backends import build_backends
    policy = Policy.load(policy_path) if not isinstance(policy_path, Policy) else policy_path
    context = dict(context or {})
    context.setdefault("isolated_environment", isolated_environment)
    context.setdefault("allow_foreground", allow_foreground)
    context.setdefault("evidence_dir", str(Path(workspace_root or
                                                Path(__file__).resolve().parents[1] / "evidence")
                                           / _safe_token(session_id or "session")))
    backends = build_backends(policy, backend_name=backend_name, context=context)
    chosen = _pick_backend(backends, backend_name)
    session = ComputerUseSession(policy, backend=chosen,
                                 session_id=session_id or ("s%d" % int(time.time())),
                                 task_id=task_id, workspace_root=workspace_root,
                                 timeout_ms=timeout_ms,
                                 isolated_environment=isolated_environment,
                                 allow_foreground=allow_foreground)
    return session


def _pick_backend(backends, backend_name):
    if backend_name != "auto":
        return backends[0]
    for backend in backends:
        if backend.name == "win32" and backend.available():
            return backend
    return backends[0]
