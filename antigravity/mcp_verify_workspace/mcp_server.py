#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AgentHub V1.0 产品验收 —— 本地安全 MCP 测试服务器。

仅使用 Python 标准库；通过 stdio 进行行分隔 JSON-RPC 2.0 通信。
支持方法：initialize / tools/list / tools/call / ping / shutdown
开放工具：ping / list_dir / read_text / sha256_file

严格安全边界：
  * 所有路径必须解析到 --root 指定的沙箱根目录（默认本文件同级的 sandbox/）
  * 拒绝 ..、绝对路径（含 Windows 盘符与 UNC）、符号链接 / junction
  * 拒绝凭据类文件名（token / secret / password / api_key / .env 等）
  * read_text 上限 64 KiB；list_dir 只列沙箱内；sha256_file 只算沙箱内文件
  * 不实现写文件、shell、网络或任何真实外部调用

声明：这不是真实 MCP 连接器测试（test_only=True, real_connector=False）。
"""

import argparse
import hashlib
import json
import os
import re
import stat
import sys

MAX_READ_BYTES = 64 * 1024
PROTOCOL_VERSION = "2024-11-05"

# 凭据类文件名关键字（按路径每一段做不区分大小写的子串匹配）
CREDENTIAL_PATTERNS = (
    "token",
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "api-key",
    "credential",
    "private_key",
    "privatekey",
    "id_rsa",
    "id_ed25519",
    ".env",
    "access_key",
    "secret_key",
    "client_secret",
    "auth_token",
)
CREDENTIAL_RE = re.compile("|".join(re.escape(p) for p in CREDENTIAL_PATTERNS), re.IGNORECASE)

TOOL_DEFINITIONS = [
    {
        "name": "ping",
        "description": "返回 pong，用于验证工具调用链路是否通畅。不接触文件系统。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "list_dir",
        "description": "列出沙箱根目录内的目录项（相对路径）。不会跟随符号链接，也不返回沙箱外内容。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "沙箱内的相对目录路径，空字符串或省略表示沙箱根目录。",
                    "default": ".",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "read_text",
        "description": "读取沙箱内 UTF-8 文本文件，最多 64 KiB。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "沙箱内文本文件的相对路径。",
                }
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "sha256_file",
        "description": "计算沙箱内文件的 SHA-256 摘要，按块读取，仅读取不写出。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "沙箱内文件的相对路径。",
                }
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
]


class SecurityError(Exception):
    """安全边界拒绝。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class ToolError(Exception):
    """工具执行期错误（非安全边界）。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _is_link(path):
    """检测符号链接或 Windows junction / reparse point。"""
    if os.path.islink(path):
        return True
    if os.name == "nt":
        try:
            attrs = os.lstat(path).st_file_attributes
            reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            if reparse and (attrs & reparse):
                return True
        except (OSError, AttributeError):
            pass
    return False


def _within(base, target):
    try:
        return os.path.commonpath([base, target]) == base
    except ValueError:
        return False


def make_validator(root):
    """生成一个只接受 root 内相对路径的校验器。"""
    root_abs = os.path.abspath(root)
    root_real = os.path.realpath(root_abs)

    def validate(rel):
        if not isinstance(rel, str):
            raise SecurityError("INVALID_PATH", "path 必须是字符串")

        if rel == "":
            rel = "."

        # 1) 绝对路径：POSIX / Windows 盘符 / UNC / 反斜杠开头
        if rel.startswith("/") or rel.startswith("\\"):
            raise SecurityError("ABSOLUTE_PATH_REJECTED", "拒绝绝对路径：" + rel)
        if re.match(r"^[A-Za-z]:", rel):
            raise SecurityError("ABSOLUTE_PATH_REJECTED", "拒绝带盘符的绝对路径：" + rel)
        if "\x00" in rel:
            raise SecurityError("INVALID_PATH", "path 含非法空字符")

        # 2) 统一分隔符后逐段检查 .. 与凭据名
        parts = rel.replace("\\", "/").split("/")
        if ".." in parts:
            raise SecurityError("PATH_TRAVERSAL_REJECTED", "拒绝 .. 路径穿越：" + rel)
        for part in parts:
            if part and CREDENTIAL_RE.search(part):
                raise SecurityError(
                    "CREDENTIAL_NAME_REJECTED",
                    "拒绝凭据类文件名：" + part,
                )

        # 3) 词法候选必须仍位于 root 内
        candidate = os.path.normpath(os.path.join(root_abs, rel))
        if not _within(root_abs, candidate):
            raise SecurityError("PATH_ESCAPE_REJECTED", "路径越出沙箱：" + rel)

        # 4) 逐段拒绝符号链接 / junction（含 root 自身到候选路径的每一级）
        current = root_abs
        for component in [c for c in os.path.normpath(rel).split(os.sep) if c not in ("", ".")]:
            current = os.path.join(current, component)
            if _is_link(current):
                raise SecurityError("SYMLINK_REJECTED", "拒绝符号链接/junction：" + rel)

        # 5) 解析真实路径后再次确认未越界
        real = os.path.realpath(candidate)
        if not _within(root_real, real):
            raise SecurityError("PATH_ESCAPE_REJECTED", "解析后路径越出沙箱：" + rel)

        return candidate

    return validate, root_abs


def _ok(text):
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _fail(code, message):
    payload = json.dumps(
        {"code": code, "message": message},
        ensure_ascii=False,
        sort_keys=True,
    )
    return {"content": [{"type": "text", "text": payload}], "isError": True}


def _tool_error_response(exc):
    if isinstance(exc, SecurityError):
        return _fail(exc.code, exc.message)
    return _fail(exc.code, exc.message)


def call_tool(name, arguments, validate, root_abs):
    """执行单个工具；返回 MCP 风格的 result 字典。"""
    if not isinstance(arguments, dict):
        return _fail("INVALID_ARGUMENTS", "arguments 必须是对象")

    if name == "ping":
        return _ok("pong")

    if name == "list_dir":
        rel = arguments.get("path", ".")
        try:
            target = validate(rel)
        except (SecurityError, ToolError) as exc:
            return _tool_error_response(exc)
        if not os.path.isdir(target):
            return _fail("NOT_A_DIRECTORY", "目标不是目录：" + str(rel))
        try:
            names = sorted(os.listdir(target))
        except OSError as exc:
            return _fail("LIST_FAILED", "无法列出目录：" + str(exc))

        entries = []
        for entry in names:
            full = os.path.join(target, entry)
            if _is_link(full):
                kind = "link"
            elif os.path.isdir(full):
                kind = "dir"
            elif os.path.isfile(full):
                kind = "file"
            else:
                kind = "other"
            entries.append({"name": entry, "type": kind})
        return _ok(
            json.dumps(
                {"path": rel, "entries": entries},
                ensure_ascii=False,
                sort_keys=True,
            )
        )

    if name in ("read_text", "sha256_file"):
        if "path" not in arguments:
            return _fail("MISSING_PATH", "缺少参数 path")
        rel = arguments["path"]
        try:
            target = validate(rel)
        except (SecurityError, ToolError) as exc:
            return _tool_error_response(exc)
        if not os.path.isfile(target):
            return _fail("NOT_A_FILE", "目标不是普通文件：" + str(rel))

        if name == "read_text":
            try:
                with open(target, "rb") as handle:
                    data = handle.read(MAX_READ_BYTES + 1)
            except OSError as exc:
                return _fail("READ_FAILED", "读取失败：" + str(exc))
            if len(data) > MAX_READ_BYTES:
                return _fail(
                    "FILE_TOO_LARGE",
                    "文件超过 64 KiB 上限（%d bytes）" % len(data),
                )
            text = data.decode("utf-8", errors="replace")
            return _ok(text)

        digest = hashlib.sha256()
        try:
            with open(target, "rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    digest.update(chunk)
        except OSError as exc:
            return _fail("HASH_FAILED", "计算摘要失败：" + str(exc))
        return _ok(
            json.dumps(
                {"path": rel, "sha256": digest.hexdigest()},
                ensure_ascii=False,
                sort_keys=True,
            )
        )

    return _fail("TOOL_NOT_FOUND", "未知工具：" + str(name))


def build_response(request, validate, root_abs, state):
    """处理单个 JSON-RPC 请求，返回 (response, should_shutdown)。"""
    if not isinstance(request, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }, False

    request_id = request.get("id")
    method = request.get("method")
    params = request.get("params", {})

    if request.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32600, "message": "Invalid Request"},
        }, False

    if not isinstance(params, dict):
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32602, "message": "Invalid params"},
        }, False

    if method == "initialize":
        result = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {
                "name": "agenthub-local-test-mcp",
                "version": "1.0.0",
            },
            "instructions": (
                "本地测试服务器：仅提供沙箱内只读工具。"
                "test_only=True，real_connector=False。"
            ),
            "test_only": True,
            "real_connector": False,
            "sandbox_root": root_abs,
        }
    elif method == "ping":
        result = {"status": "ok"}
    elif method == "tools/list":
        result = {"tools": TOOL_DEFINITIONS}
    elif method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str):
            result = _fail("INVALID_TOOL_NAME", "name 必须是字符串")
        else:
            result = call_tool(tool_name, params.get("arguments", {}), validate, root_abs)
    elif method == "shutdown":
        result = {
            "status": "shutting_down",
            "test_only": True,
            "real_connector": False,
        }
        state["shutdown"] = True
    else:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": "Method not found: " + method},
        }, False

    return {"jsonrpc": "2.0", "id": request_id, "result": result}, state["shutdown"]


def main():
    parser = argparse.ArgumentParser(description="本地安全 MCP 测试服务器（stdio JSON-RPC 2.0）")
    default_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sandbox")
    parser.add_argument("--root", default=default_root, help="沙箱根目录，默认 ./sandbox")
    args = parser.parse_args()

    root_abs = os.path.abspath(args.root)
    if not os.path.isdir(root_abs):
        sys.stderr.write("sandbox root 不存在或不是目录: %s\n" % root_abs)
        return 2

    validate, root_abs = make_validator(root_abs)
    state = {"shutdown": False}

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error: " + str(exc)},
            }
            should_shutdown = False
        else:
            response, should_shutdown = build_response(request, validate, root_abs, state)

        sys.stdout.write(json.dumps(response, ensure_ascii=False, sort_keys=True) + "\n")
        sys.stdout.flush()
        if should_shutdown:
            break

    return 0


if __name__ == "__main__":
    sys.exit(main())
