#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AgentHub V1.0 personal / E 组：MCP 与工具接入网关（本地测试版）。

对外只暴露两个稳定接口：

    discover(config_path: str | None = None) -> list[dict]
    invoke(tool_id: str, arguments: dict, timeout_seconds: int = 10) -> dict

安全边界（硬性）：

* 只读取项目级配置 ``<repo>/config.example.json``（或调用方显式传入的路径）。
  文件不存在、格式错误或不可读时优雅降级，不抛异常到主线。
* 绝不修改全局 MCP 配置，不读取真实凭据，不访问正式赛事平台。
* 外部/真实客户端工具一律标记为 ``BLOCKED`` 并给出替代方案，绝不尝试自行拉起进程。
* 本地测试工具只运行在 ``personal/mcp/sandbox`` 只读读文件范围内。
* 所有异常在 invoke 内被捕获并转成结构化返回；超时使用 cooperative Event，
  不无限重试、不阻塞主线程。

复用来源及 SHA-256 见 ``evidence/sources.json``。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

# ---------------------------------------------------------------- paths
MCP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = Path(__file__).resolve().parents[3]
from personal import runtime as _runtime
EVIDENCE_DIR = _runtime.data_root() / "mcp" / "evidence"
SANDBOX_DIR = MCP_DIR / "sandbox"
SOURCES_PATH = EVIDENCE_DIR / "sources.json"
INVOCATIONS_PATH = EVIDENCE_DIR / "invocations.jsonl"
DEFAULT_CONFIG_PATH = (
    PROJECT_ROOT / "config" / "config.example.json"
    if (PROJECT_ROOT / "config" / "config.example.json").is_file()
    else PROJECT_ROOT / "config.example.json"
)

# ---------------------------------------------------------------- limits
MAX_FILE_BYTES = 64 * 1024
MAX_TEXT_CHARS = 16 * 1024
MAX_ARG_CHARS = 4 * 1024
MAX_ECHO_DELAY_SECONDS = 5.0
MIN_TIMEOUT_SECONDS = 0.05
MAX_TIMEOUT_SECONDS = 60.0
DEFAULT_TIMEOUT_SECONDS = 10

_RUNTIME_IDENTITY: dict | None = None


def runtime_identity(*, fresh: bool = False) -> dict:
    """N01：网关进程的版本事实；缺 runtime 包时退化为 UNAVAILABLE。"""
    global _RUNTIME_IDENTITY
    if _RUNTIME_IDENTITY is not None and not fresh:
        return _RUNTIME_IDENTITY
    try:
        from agenthub_runtime import handshake as _runtime_handshake
        doc = _runtime_handshake.hello("gateway")
    except Exception:  # 旧安装缺包：保持网关可用
        doc = {"schema": "agenthub.runtime.handshake/1", "component": "gateway",
               "status": "UNAVAILABLE", "compatible": True,
               "detail": "运行环境未安装 agenthub_runtime（旧安装）"}
    doc["gateway"] = {"file": str(Path(__file__).resolve()), "root": str(PROJECT_ROOT)}
    if not fresh:
        _RUNTIME_IDENTITY = doc
    return doc


def _runtime_stamp(doc: dict | None = None) -> dict:
    doc = doc or runtime_identity()
    ident = doc.get("identity") or {}
    return {"status": doc.get("status"),
            "product_version": ident.get("version"),
            "build_id": ident.get("build_id"),
            "channel": ident.get("channel"),
            "source_digest": ident.get("source_digest"),
            "app_root": ident.get("app_root")}


def _runtime_gate(tool_id_str: str, started: float, timeout: float):
    """版本 REFUSE 时返回 BLOCKED 信封；否则 None。"""
    doc = runtime_identity()
    if doc.get("status") != "REFUSE":
        return None
    result = _blocked_result(tool_id_str, "RUNTIME_VERSION_MISMATCH",
                             "AgentHub 版本不兼容，网关拒绝执行工具", started, timeout)
    result["alternative"] = "运行 runtime doctor 确认版本，用 runtime_switch 激活正确基线后重试。"
    result["runtime"] = _runtime_stamp(doc)
    return result

SENSITIVE_KEY_PARTS = ("token", "secret", "password", "passwd", "cookie", "apikey", "api_key", "credential")

# ---------------------------------------------------------------- helpers
_INVOKE_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _redact(value: Any, depth: int = 0) -> Any:
    """Remove credential-looking values before writing evidence."""
    if depth > 6:
        return "...TRUNCATED..."
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, val in value.items():
            lowered = str(key).lower().replace("-", "_")
            if any(part in lowered for part in SENSITIVE_KEY_PARTS):
                out[str(key)] = "***REDACTED***"
            else:
                out[str(key)] = _redact(val, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact(item, depth + 1) for item in value[:50]]
    if isinstance(value, str) and len(value) > MAX_ARG_CHARS:
        return value[:MAX_ARG_CHARS] + "...TRUNCATED..."
    return value


def _compact(value: Any, limit: int = 2048) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:  # pragma: no cover - defensive only
        text = repr(value)
    return text if len(text) <= limit else text[:limit] + "...TRUNCATED..."


def _envelope(tool_id: str, status: str, started: float, timeout_seconds: float, **extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": status,
        "tool_id": tool_id,
        "timeout_seconds": timeout_seconds,
        "duration_ms": round((time.monotonic() - started) * 1000, 3),
        "timestamp": _now(),
        "gateway": "agenthub-personal-mcp/1.0.0",
    }
    result.update(extra)
    return result


def _error_result(tool_id: str, code: str, message: str, started: float,
                  timeout_seconds: float, **extra: Any) -> dict[str, Any]:
    return _envelope(
        tool_id, "ERROR", started, timeout_seconds,
        error={"code": code, "message": message},
        **extra,
    )


def _blocked_result(tool_id: str, blocker: str, reason: str,
                    started: float | None = None,
                    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
    started = time.monotonic() if started is None else started
    return _envelope(
        tool_id, "BLOCKED", started, timeout_seconds,
        blocker=blocker,
        reason=reason,
        alternative=alternative_for(blocker),
        evidence="personal/mcp/TOOL_MATRIX.json",
    )


def alternative_for(blocker: str) -> str:
    """Every unavailable tool must carry a concrete, permission-preserving fallback."""
    fallbacks = {
        "UNKNOWN_TOOL": (
            "使用本地 VERIFIED_LOCAL 工具 local.echo / local.read_local_file；"
            "未知工具不会被执行，也不尝试猜测其命令。"
        ),
        "REAL_CLIENT_NOT_VERIFIED": (
            "使用 local.echo / local.read_local_file 做本地连通性验证；"
            "真实客户端需先完成 preflight 与显式授权，当前不绕过权限。"
        ),
        "TOOL_DISABLED_IN_CONFIG": (
            "该工具在项目级配置中未启用；请先由配置方（F 组）显式启用并授权后重试，"
            "或使用 local.echo / local.read_local_file。"
        ),
        "CODEX_DISABLED": (
            "Codex 通道已禁用（见 upstream/task28/ADAPTER_CAPABILITY_MATRIX.md）；"
            "改用本地 VERIFIED_LOCAL 工具，不得绕过禁用策略。"
        ),
        "INVALID_ARGUMENT": "按工具 schema 修正参数后重试；可参考 TOOL_MATRIX.json 的参数说明。",
        "PATH_OUTSIDE_SANDBOX": "只读取 personal/mcp/sandbox 内的文件，或使用 local.echo。",
        "FILE_NOT_FOUND": "检查相对路径是否存在于 personal/mcp/sandbox；或使用 local.echo。",
        "FILE_TOO_LARGE": "缩小读取范围（上限 64 KiB）；或使用 local.echo 验证连通性。",
    }
    return fallbacks.get(blocker, "使用 local.echo / local.read_local_file 做本地验证；不绕过工具权限。")


def _append_invocation(record: dict[str, Any]) -> None:
    """Best-effort append-only evidence log; evidence failure never breaks invoke."""
    try:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        line = json.dumps(_redact(record), ensure_ascii=False, sort_keys=True, default=str) + "\n"
        with _INVOKE_LOCK:
            with INVOCATIONS_PATH.open("a", encoding="utf-8") as handle:
                handle.write(line)
    except Exception:  # pragma: no cover - evidence write must not break the caller
        pass


# ---------------------------------------------------------------- local tools
def _run_echo(arguments: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
    text = arguments.get("text", "")
    if not isinstance(text, str):
        return {"status": "ERROR", "error": {"code": "INVALID_ARGUMENT", "message": "text 必须是字符串"},
                "alternative": alternative_for("INVALID_ARGUMENT")}
    if len(text) > MAX_TEXT_CHARS:
        return {"status": "ERROR", "error": {"code": "INVALID_ARGUMENT", "message": "text 过长"},
                "alternative": alternative_for("INVALID_ARGUMENT")}
    delay = arguments.get("delay_seconds", 0)
    if isinstance(delay, bool) or not isinstance(delay, (int, float)):
        return {"status": "ERROR", "error": {"code": "INVALID_ARGUMENT", "message": "delay_seconds 必须是数字"},
                "alternative": alternative_for("INVALID_ARGUMENT")}
    delay = float(delay)
    if delay < 0 or delay > MAX_ECHO_DELAY_SECONDS:
        return {"status": "ERROR", "error": {
            "code": "INVALID_ARGUMENT",
            "message": f"delay_seconds 必须在 0..{MAX_ECHO_DELAY_SECONDS} 之间",
        }, "alternative": alternative_for("INVALID_ARGUMENT")}
    if cancel.is_set() or cancel.wait(delay):
        return {"status": "TIMEOUT", "error": {"code": "TOOL_TIMEOUT", "message": "本地工具执行超时"}}
    return {"status": "SUCCESS", "result": {
        "echo": text,
        "length_chars": len(text),
        "delay_seconds": delay,
        "note": "本地回显；不访问网络、不访问外部工具。",
    }}


def _run_read_local_file(arguments: dict[str, Any], cancel: threading.Event) -> dict[str, Any]:
    rel = arguments.get("path")
    if not isinstance(rel, str) or not rel.strip():
        return {"status": "ERROR", "error": {"code": "INVALID_ARGUMENT", "message": "path 必须是非空字符串"},
                "alternative": alternative_for("INVALID_ARGUMENT")}
    rel = rel.strip()
    if os.path.isabs(rel) or (len(rel) >= 2 and rel[1] == ":"):
        return {"status": "ERROR", "error": {"code": "PATH_OUTSIDE_SANDBOX", "message": "只接受 sandbox 内相对路径"},
                "alternative": alternative_for("PATH_OUTSIDE_SANDBOX")}
    base = SANDBOX_DIR.resolve()
    target = (base / rel).resolve()
    if target != base and base not in target.parents:
        return {"status": "ERROR", "error": {"code": "PATH_OUTSIDE_SANDBOX", "message": "路径越出 sandbox"},
                "alternative": alternative_for("PATH_OUTSIDE_SANDBOX")}
    if cancel.is_set():
        return {"status": "TIMEOUT", "error": {"code": "TOOL_TIMEOUT", "message": "本地工具执行超时"}}
    if not target.is_file():
        return {"status": "ERROR", "error": {"code": "FILE_NOT_FOUND", "message": "sandbox 内文件不存在"},
                "alternative": alternative_for("FILE_NOT_FOUND")}
    try:
        size = target.stat().st_size
        if size > MAX_FILE_BYTES:
            return {"status": "ERROR", "error": {"code": "FILE_TOO_LARGE", "message": "文件超过 64 KiB"},
                    "alternative": alternative_for("FILE_TOO_LARGE")}
        data = target.read_bytes()
    except Exception as exc:
        return {"status": "ERROR", "error": {"code": "READ_FAILED", "message": str(exc)},
                "alternative": alternative_for("PATH_OUTSIDE_SANDBOX")}
    if cancel.is_set():
        return {"status": "TIMEOUT", "error": {"code": "TOOL_TIMEOUT", "message": "本地工具执行超时"}}
    try:
        content = data.decode("utf-8")
        encoding = "utf-8"
    except UnicodeDecodeError:
        import base64
        content = base64.b64encode(data).decode("ascii")
        encoding = "base64"
    return {"status": "SUCCESS", "result": {
        "path": rel,
        "size_bytes": len(data),
        "encoding": encoding,
        "content": content[:MAX_TEXT_CHARS],
        "truncated": len(content) > MAX_TEXT_CHARS,
        "note": "仅限 personal/mcp/sandbox 只读访问。",
    }}


Handler = Callable[[dict[str, Any], threading.Event], dict[str, Any]]

LOCAL_TOOLS: dict[str, dict[str, Any]] = {
    "local.echo": {
        "handler": _run_echo,
        "name": "echo",
        "description": "本地回显，用于验证网关连通性、参数传递与超时路径。",
        "schema": {"text": "str（必填，<=16384 字符）", "delay_seconds": "number（可选，0..5，用于超时测试）"},
        "limits": {"max_text_chars": MAX_TEXT_CHARS, "max_delay_seconds": MAX_ECHO_DELAY_SECONDS,
                   "network": False, "filesystem": False},
    },
    "local.read_local_file": {
        "handler": _run_read_local_file,
        "name": "read_local_file",
        "description": "读取 personal/mcp/sandbox 内的只读文件；拒绝绝对路径与目录穿越。",
        "schema": {"path": "str（必填，sandbox 内相对路径）"},
        "limits": {"max_file_bytes": MAX_FILE_BYTES, "max_text_chars": MAX_TEXT_CHARS,
                   "network": False, "filesystem": "sandbox-read-only"},
    },
}


def _local_descriptor(tool_id: str, spec: dict[str, Any]) -> dict[str, Any]:
    return {
        "tool_id": tool_id,
        "name": spec["name"],
        "description": spec["description"],
        "status": "VERIFIED_LOCAL",
        "source": "personal/mcp/gateway.py",
        "evidence": "personal/mcp/evidence/invocations.jsonl",
        "schema": spec["schema"],
        "limits": spec["limits"],
        "alternative": None,
    }


# ---------------------------------------------------------------- config discovery
def _load_project_config(config_path: str | None) -> dict[str, Any] | None:
    """Read-only project-level config loader. Missing/invalid -> None (never raise)."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    try:
        path = path.resolve()
        # Hard rule: never read from the global MCP config location.
        lowered = str(path).replace("\\", "/").lower()
        if "/.codebuddy/" in lowered or "/.claude/" in lowered or lowered.endswith("/settings.json"):
            return None
        if not path.is_file():
            return None
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _iter_config_tools(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize mcpServers / servers / allowed_tools into candidate descriptors."""
    candidates: list[dict[str, Any]] = []

    def add(name: Any, entry: Any = None, origin: str = "config") -> None:
        if not isinstance(name, str) or not name.strip():
            return
        normalized = name.strip()
        info: dict[str, Any] = {}
        if isinstance(entry, dict):
            info = dict(entry)
        info.setdefault("origin", origin)
        candidates.append({"tool_id": normalized, "entry": info})

    servers = config.get("mcpServers")
    if isinstance(servers, dict):
        for name, entry in servers.items():
            add(name, entry, "mcpServers")
    elif isinstance(servers, list):
        for entry in servers:
            if isinstance(entry, dict):
                add(entry.get("name") or entry.get("tool_id"), entry, "mcpServers")

    for key in ("servers", "tools"):
        section = config.get(key)
        if isinstance(section, dict):
            for name, entry in section.items():
                add(name, entry, key)
        elif isinstance(section, list):
            for entry in section:
                if isinstance(entry, dict):
                    add(entry.get("name") or entry.get("tool_id"), entry, key)
                else:
                    add(entry, None, key)

    mcp_section = config.get("mcp")
    if isinstance(mcp_section, dict):
        for key in ("servers", "tools"):
            section = mcp_section.get(key)
            if isinstance(section, dict):
                for name, entry in section.items():
                    add(name, entry, f"mcp.{key}")
            elif isinstance(section, list):
                for entry in section:
                    if isinstance(entry, dict):
                        add(entry.get("name") or entry.get("tool_id"), entry, f"mcp.{key}")
                    else:
                        add(entry, None, f"mcp.{key}")

    for key in ("allowed_tools", "mcp_required_tools"):
        section = config.get(key)
        if isinstance(section, list):
            for name in section:
                add(name, None, key)

    return candidates


def discover(config_path: str | None = None) -> list[dict]:
    """Discover capabilities.

    Always returns the two built-in VERIFIED_LOCAL tools. Config-driven tools are
    read from the project-level ``config.example.json`` only; when that file is
    absent or invalid the config portion is an empty list (no exception).
    """
    tools: list[dict[str, Any]] = [_local_descriptor(tool_id, spec)
                                   for tool_id, spec in LOCAL_TOOLS.items()]
    seen = {tool["tool_id"] for tool in tools}

    config = _load_project_config(config_path)
    if config is None:
        return tools

    config_enabled = config.get("enabled", True)
    for candidate in _iter_config_tools(config):
        tool_id = candidate["tool_id"]
        if tool_id in seen:
            continue
        seen.add(tool_id)
        entry = candidate["entry"]
        origin = entry.get("origin", "config")
        entry_enabled = entry.get("enabled", config_enabled)
        if entry_enabled is False:
            blocker = "TOOL_DISABLED_IN_CONFIG"
        elif "codex" in tool_id.lower():
            blocker = "CODEX_DISABLED"
        else:
            blocker = "REAL_CLIENT_NOT_VERIFIED"
        reason = (
            f"项目级配置来源 {origin} 声明了工具 {tool_id}，但没有本地可验证的执行通道；"
            "未获得客户端授权，不执行真实平台/客户端动作。"
        )
        tools.append({
            "tool_id": tool_id,
            "name": tool_id,
            "description": "配置声明的外部工具（未本地验证）",
            "status": "BLOCKED",
            "source": "config.example.json" if config_path is None else str(config_path),
            "evidence": "upstream/task28/ADAPTER_CAPABILITY_MATRIX.json",
            "schema": {},
            "limits": {"execution": "BLOCKED", "retry": "FORBIDDEN"},
            "blocker": blocker,
            "reason": reason,
            "alternative": alternative_for(blocker),
        })
    return tools


# ---------------------------------------------------------------- invoke
def _normalize_timeout(timeout_seconds: Any) -> float | None:
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        return None
    value = float(timeout_seconds)
    if value < MIN_TIMEOUT_SECONDS:
        return None
    return min(value, MAX_TIMEOUT_SECONDS)


def _execute_local(spec: dict[str, Any], arguments: dict[str, Any],
                   timeout: float, started: float) -> dict[str, Any]:
    """Run a local handler with a cooperative, cross-platform timeout."""
    cancel = threading.Event()
    box: dict[str, Any] = {}

    def worker() -> None:
        try:
            box["result"] = spec["handler"](arguments, cancel)
        except BaseException as exc:  # noqa: BLE001 - must never escape to main thread
            box["exception"] = exc

    thread = threading.Thread(target=worker, name="agenthub-mcp-local-tool", daemon=True)
    thread.start()
    thread.join(timeout=timeout)
    if thread.is_alive():
        cancel.set()
        return _envelope(
            spec["name"], "TIMEOUT", started, timeout,
            error={"code": "TOOL_TIMEOUT", "message": f"工具在 {timeout}s 内未完成，已标记 TIMEOUT"},
            alternative="降低 delay_seconds 或增大 timeout_seconds；不重试超过配置预算。",
        )
    if "exception" in box:
        exc = box["exception"]
        return _error_result(spec["name"], "HANDLER_EXCEPTION",
                             f"{type(exc).__name__}: {exc}", started, timeout)
    raw = box.get("result")
    if not isinstance(raw, dict):
        return _error_result(spec["name"], "INVALID_HANDLER_RESULT", "工具返回格式无效", started, timeout)
    status = raw.get("status", "ERROR")
    if status == "SUCCESS":
        return _envelope(spec["name"], "SUCCESS", started, timeout, result=raw.get("result", {}))
    if status == "TIMEOUT":
        return _envelope(spec["name"], "TIMEOUT", started, timeout,
                         error=raw.get("error", {"code": "TOOL_TIMEOUT", "message": "本地工具执行超时"}))
    return _envelope(spec["name"], "ERROR", started, timeout,
                     error=raw.get("error", {"code": "LOCAL_ERROR", "message": "本地工具执行失败"}),
                     alternative=raw.get("alternative", alternative_for("INVALID_ARGUMENT")))


def invoke(tool_id: str, arguments: dict, timeout_seconds: int = 10) -> dict:
    """Invoke a discovered tool. Never raises; always returns a structured dict."""
    started = time.monotonic()
    timeout = _normalize_timeout(timeout_seconds)
    effective_timeout = DEFAULT_TIMEOUT_SECONDS if timeout is None else timeout
    tool_id_str = "" if not isinstance(tool_id, str) else tool_id.strip()
    gate = _runtime_gate(tool_id_str, started, effective_timeout)
    if gate is not None:
        result = gate
    elif timeout is None:
        result = _error_result(
            tool_id_str, "INVALID_ARGUMENT",
            "timeout_seconds 必须为正数（0.05..60）", started, effective_timeout,
            alternative="使用默认 timeout_seconds=10 或合法正数后重试。",
        )
    elif not tool_id.strip():
        result = _blocked_result(tool_id_str, "UNKNOWN_TOOL", "tool_id 无效", started, timeout)
    else:
        tool_id_str = tool_id.strip()
        args = arguments if isinstance(arguments, dict) else {}
        try:
            spec = LOCAL_TOOLS.get(tool_id_str)
            if spec is None:
                # Re-check config: declared but unavailable -> BLOCKED, not executed.
                result = _blocked_result(
                    tool_id_str, "UNKNOWN_TOOL",
                    "工具未在本地注册；未发起任何外部进程、网络或凭据访问。", started, timeout,
                )
            else:
                result = _execute_local(spec, args, timeout, started)
        except Exception as exc:  # noqa: BLE001 - hard boundary
            result = _error_result(tool_id_str, "INTERNAL_ERROR",
                                   f"{type(exc).__name__}: {exc}", started, timeout)

    record = {
        "timestamp": _now(),
        "tool_id": tool_id_str,
        "arguments": _redact(args if isinstance(arguments, dict) else {"__raw__": str(arguments)}),
        "status": result.get("status"),
        "error_code": (result.get("error") or {}).get("code"),
        "blocker": result.get("blocker"),
        "duration_ms": result.get("duration_ms"),
        "timeout_seconds": result.get("timeout_seconds"),
        "result": _redact(result.get("result", {})),
        "result_digest": None,
    }
    import hashlib
    summary = _compact({"status": record["status"], "result": record["result"]}, 4096)
    record["result_digest"] = hashlib.sha256(summary.encode("utf-8")).hexdigest().upper()
    _append_invocation(record)
    result.setdefault("runtime", _runtime_stamp())
    return result


__all__ = ["discover", "invoke", "runtime_identity", "alternative_for"]
