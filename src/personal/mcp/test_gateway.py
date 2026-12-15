#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E 组网关实测：成功 / 超时 / BLOCKED 三条路径，输出到 evidence/test_results.json。

运行：python personal/mcp/test_gateway.py
退出码：0 = 全部用例通过；1 = 有用例失败。
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gateway  # noqa: E402

EVIDENCE = HERE / "evidence"
RESULTS_PATH = EVIDENCE / "test_results.json"
TEST_CONFIG_PATH = EVIDENCE / "test_config.example.json"
INVOCATIONS_PATH = EVIDENCE / "invocations.jsonl"


def record(name: str, passed: bool, detail: str) -> dict:
    return {"name": name, "passed": bool(passed), "detail": detail}


def run_all() -> list[dict]:
    cases: list[dict] = []

    # 1. 默认 discover：项目级 config.example.json 缺失时优雅返回本地能力
    try:
        tools = gateway.discover()
        ids = {t.get("tool_id") for t in tools}
        local_ok = {"local.echo", "local.read_local_file"}.issubset(ids)
        verified = all(
            t.get("status") == "VERIFIED_LOCAL"
            for t in tools if t.get("tool_id") in {"local.echo", "local.read_local_file"}
        )
        cases.append(record(
            "discover_default_local_capabilities",
            isinstance(tools, list) and local_ok and verified,
            f"tool_count={len(tools)} ids={sorted(ids)}",
        ))
    except Exception as exc:  # pragma: no cover
        cases.append(record("discover_default_local_capabilities", False, f"raised {exc!r}"))

    # 2. 显式不存在的配置路径：返回本地能力，不抛异常
    try:
        tools = gateway.discover(str(EVIDENCE / "does_not_exist.example.json"))
        cases.append(record(
            "discover_missing_config_graceful",
            isinstance(tools, list) and len(tools) == 2,
            f"missing-config returned {len(tools)} local tools",
        ))
    except Exception as exc:  # pragma: no cover
        cases.append(record("discover_missing_config_graceful", False, f"raised {exc!r}"))

    # 3. 配置声明的外部工具自动 BLOCKED + 替代方案
    try:
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        TEST_CONFIG_PATH.write_text(json.dumps({
            "enabled": True,
            "mcpServers": {
                "external.fetch_profile": {"command": "not-executed", "enabled": True},
                "codex.run": {"enabled": True},
                "local.echo": {"enabled": True},
                "disabled.tool": {"enabled": False},
            },
            "allowed_tools": ["claim_task"],
        }, ensure_ascii=False), encoding="utf-8")
        tools = gateway.discover(str(TEST_CONFIG_PATH))
        by_id = {t["tool_id"]: t for t in tools}
        checks = [
            by_id.get("external.fetch_profile", {}).get("blocker") == "REAL_CLIENT_NOT_VERIFIED",
            by_id.get("codex.run", {}).get("blocker") == "CODEX_DISABLED",
            by_id.get("disabled.tool", {}).get("blocker") == "TOOL_DISABLED_IN_CONFIG",
            by_id.get("claim_task", {}).get("status") == "BLOCKED",
            sum(1 for t in tools if t["tool_id"] == "local.echo") == 1,
            all(t.get("alternative") for t in tools if t.get("status") == "BLOCKED"),
        ]
        cases.append(record(
            "discover_config_tools_blocked_with_alternatives",
            all(checks),
            f"checks={checks} blocked={sorted(t['tool_id'] for t in tools if t['status'] == 'BLOCKED')}",
        ))
    except Exception as exc:  # pragma: no cover
        cases.append(record("discover_config_tools_blocked_with_alternatives", False, f"raised {exc!r}"))

    # 4. 本地 echo 成功路径
    try:
        result = gateway.invoke("local.echo", {"text": "agenthub-echo-ok"}, timeout_seconds=5)
        cases.append(record(
            "invoke_echo_success",
            result.get("status") == "SUCCESS" and result.get("result", {}).get("echo") == "agenthub-echo-ok",
            f"status={result.get('status')} duration_ms={result.get('duration_ms')}",
        ))
    except Exception as exc:  # pragma: no cover
        cases.append(record("invoke_echo_success", False, f"raised {exc!r}"))

    # 5. 本地只读文件成功路径
    try:
        result = gateway.invoke("local.read_local_file", {"path": "sample.txt"}, timeout_seconds=5)
        content = result.get("result", {}).get("content", "")
        cases.append(record(
            "invoke_read_local_file_success",
            result.get("status") == "SUCCESS" and "read-only test material" in content,
            f"status={result.get('status')} size={result.get('result', {}).get('size_bytes')}",
        ))
    except Exception as exc:  # pragma: no cover
        cases.append(record("invoke_read_local_file_success", False, f"raised {exc!r}"))

    # 6. 目录穿越被拒绝（带替代方案）
    try:
        result = gateway.invoke("local.read_local_file", {"path": "../gateway.py"}, timeout_seconds=5)
        error = result.get("error") or {}
        cases.append(record(
            "invoke_sandbox_path_traversal_rejected",
            result.get("status") == "ERROR" and error.get("code") == "PATH_OUTSIDE_SANDBOX"
            and bool(result.get("alternative")),
            f"status={result.get('status')} code={error.get('code')}",
        ))
    except Exception as exc:  # pragma: no cover
        cases.append(record("invoke_sandbox_path_traversal_rejected", False, f"raised {exc!r}"))

    # 7. 超时路径
    try:
        started = time.monotonic()
        result = gateway.invoke("local.echo", {"text": "slow", "delay_seconds": 3}, timeout_seconds=1)
        elapsed_ms = round((time.monotonic() - started) * 1000, 1)
        error = result.get("error") or {}
        cases.append(record(
            "invoke_timeout",
            result.get("status") == "TIMEOUT" and error.get("code") == "TOOL_TIMEOUT" and elapsed_ms < 2500,
            f"status={result.get('status')} elapsed_ms={elapsed_ms}",
        ))
    except Exception as exc:  # pragma: no cover
        cases.append(record("invoke_timeout", False, f"raised {exc!r}"))

    # 8. 未知工具 BLOCKED（不拉起进程）
    try:
        result = gateway.invoke("external.fetch_profile", {"url": "https://example.invalid"}, timeout_seconds=5)
        cases.append(record(
            "invoke_unknown_tool_blocked",
            result.get("status") == "BLOCKED" and bool(result.get("alternative")),
            f"status={result.get('status')} blocker={result.get('blocker')}",
        ))
    except Exception as exc:  # pragma: no cover
        cases.append(record("invoke_unknown_tool_blocked", False, f"raised {exc!r}"))

    # 9. 恶意参数 / 非法超时不拖垮主线
    try:
        result = gateway.invoke("local.echo", "not-a-dict", timeout_seconds=-1)
        cases.append(record(
            "invoke_bad_arguments_no_exception",
            isinstance(result, dict) and result.get("status") in {"BLOCKED", "ERROR", "TIMEOUT"},
            f"status={result.get('status')}",
        ))
    except Exception as exc:  # pragma: no cover
        cases.append(record("invoke_bad_arguments_no_exception", False, f"raised {exc!r}"))

    # 10. 调用记录落盘且可解析
    try:
        lines = [line for line in INVOCATIONS_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
        parsed = [json.loads(line) for line in lines]
        has_states = {item.get("status") for item in parsed}
        cases.append(record(
            "invocations_jsonl_recorded",
            len(parsed) >= 6 and "SUCCESS" in has_states and "TIMEOUT" in has_states and "BLOCKED" in has_states,
            f"records={len(parsed)} statuses={sorted(s for s in has_states if s)}",
        ))
    except Exception as exc:  # pragma: no cover
        cases.append(record("invocations_jsonl_recorded", False, f"raised {exc!r}"))

    try:
        TEST_CONFIG_PATH.unlink(missing_ok=True)
    except Exception:
        pass

    return cases


def main() -> int:
    cases = run_all()
    passed = sum(1 for case in cases if case["passed"])
    failed = len(cases) - passed
    exit_code = 0 if failed == 0 else 1
    payload = {
        "schema_version": "1.0.0",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "module": "personal/mcp/gateway.py",
        "total": len(cases),
        "passed": passed,
        "failed": failed,
        "exit_code": exit_code,
        "cases": cases,
        "boundary": "local sandbox only; no global MCP config, no real credentials, no official platform access",
    }
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
