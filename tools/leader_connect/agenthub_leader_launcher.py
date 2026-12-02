# -*- coding: utf-8 -*-
"""AgentHub Leader Controller MCP launcher / preflight.

Commands
--------
  print-config   Emit the exact command/args/env/cwd to configure a client.
  check          Validate root, interpreter, import path, cwd and tool count.
  selftest       check + a real stdio initialize/tools/list against the server.
  serve          Exec the real Controller MCP server (stdio inherited).

The launcher never substitutes a mock server and refuses the retired
``lab/ah_mcp_live_poc`` gateway.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from h05_common import (  # noqa: E402
    CONTRACTS_DIR, DEFAULT_ROOT, EVIDENCE_DIR, EXPECTED_TOOL_NAMES, H05Error,
    MCPClient, build_env, compare_tool_contract, load_compat, mcp_config_for,
    probe_runtime, select_python, tree_digest, validate_root, write_json,
    RC11_BASELINE_COUNT, RC11_BASELINE_DIGEST,
)


def _check(args: argparse.Namespace) -> dict:
    root = validate_root(args.root)
    python_exe = select_python(args.python, require_version=not args.allow_old_python)
    probe = probe_runtime(root, python_exe, cwd=root)
    neutral = Path(tempfile.gettempdir())
    neutral_probe = probe_runtime(root, python_exe, cwd=neutral)
    digest = tree_digest(root)
    snapshot_matches = (
        digest["file_count"] == RC11_BASELINE_COUNT
        and digest["tree_sha256"] == RC11_BASELINE_DIGEST
    )
    findings = []
    if not probe.get("server_root_matches"):
        findings.append({"code": "IMPORT_ROOT_MISMATCH",
                         "detail": {"server_root": probe.get("server_root"), "root": str(root)}})
    if not probe.get("task45_loaded"):
        findings.append({"code": "TASK45_EXTENSION_NOT_LOADED"})
    if probe.get("tool_count") != len(EXPECTED_TOOL_NAMES):
        findings.append({"code": "TOOL_COUNT_MISMATCH",
                         "detail": {"actual": probe.get("tool_count"),
                                    "expected": len(EXPECTED_TOOL_NAMES)}})
    if sorted(probe.get("tool_names") or []) != sorted(EXPECTED_TOOL_NAMES):
        findings.append({"code": "TOOL_NAMES_MISMATCH"})
    if neutral_probe.get("server_root_matches") is not True:
        findings.append({"code": "CWD_IMPORT_MISMATCH", "detail": neutral_probe})
    version = str(probe.get("python_version") or "0.0.0")
    major_minor = tuple(int(part) for part in version.split(".")[:2]) if version.count(".") >= 1 else (0, 0)
    if major_minor < (3, 10):
        findings.append({"code": "PYTHON_TOO_OLD_FOR_EVIDENCE_TOOL",
                         "detail": {"python": python_exe, "version": version}})
    status = "RUNTIME_OK" if not findings else "RUNTIME_BLOCKED"
    return {
        "status": status,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "root": str(root),
        "python": str(python_exe),
        "probe_root_cwd": probe,
        "probe_neutral_cwd": neutral_probe,
        "tree": {**digest, "rc11_baseline_count": RC11_BASELINE_COUNT,
                 "rc11_baseline_digest": RC11_BASELINE_DIGEST,
                 "snapshot_matches_rc11": snapshot_matches},
        "tool_count": probe.get("tool_count"),
        "tool_names": probe.get("tool_names"),
        "findings": findings,
        "config": mcp_config_for(root, python_exe),
    }


def _selftest(args: argparse.Namespace) -> dict:
    check = _check(args)
    if check["status"] != "RUNTIME_OK":
        return {"status": "SELFTEST_BLOCKED", "check": check}
    root = Path(check["root"])
    config = check["config"]
    python_exe = Path(config["command"])
    run_id = time.strftime("launcher_selftest_%Y%m%d_%H%M%S")
    transcript = EVIDENCE_DIR / (run_id + ".jsonl")
    stderr_log = EVIDENCE_DIR / (run_id + ".stderr.log")
    client = MCPClient([str(python_exe), *config["args"]], cwd=Path(config["cwd"]),
                       env=build_env(root), transcript=transcript,
                       stderr_log=stderr_log, timeout=args.timeout)
    try:
        init = client.initialize()
        tools = client.list_tools()
        contract = compare_tool_contract(tools)
    finally:
        close = client.close()
    status = "SELFTEST_OK" if contract["status"] == "TOOL_LIST_OK" else "SELFTEST_DRIFT"
    return {
        "status": status,
        "check": check,
        "server_info": init.get("serverInfo"),
        "protocol_version": init.get("protocolVersion"),
        "tool_contract": contract,
        "process": close,
        "transcript": str(transcript),
        "stderr_log": str(stderr_log),
    }


def _serve(args: argparse.Namespace) -> int:
    root = validate_root(args.root)
    python_exe = select_python(args.python, require_version=False)
    config = mcp_config_for(root, python_exe)
    env = build_env(root)
    if args.quiet is not True:
        print("[h05-launcher] root=%s python=%s" % (root, python_exe), file=sys.stderr, flush=True)
    command = [str(python_exe), "-u", str(root / "personal" / "controller" / "mcp_server.py")]
    proc = subprocess.Popen(command, cwd=str(root), env=env)
    return proc.wait()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="print-config",
                        choices=["print-config", "check", "selftest", "serve"])
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--python", default=None)
    parser.add_argument("--allow-old-python", action="store_true")
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--out", default=None, help="write the JSON report here")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "serve":
        return _serve(args)

    if args.command == "print-config":
        try:
            root = validate_root(args.root)
            python_exe = select_python(args.python, require_version=not args.allow_old_python)
            config = mcp_config_for(root, python_exe)
            payload = {"status": "CONFIG_READY", **config, "server": str(root / "personal" / "controller" / "mcp_server.py")}
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        except H05Error as exc:
            print(json.dumps({"status": "CONFIG_BLOCKED", "code": exc.code,
                              "message": str(exc), "detail": exc.detail},
                             ensure_ascii=False, indent=2))
            return 2

    try:
        report = _check(args) if args.command == "check" else _selftest(args)
    except H05Error as exc:
        report = {"status": "BLOCKED", "code": exc.code, "message": str(exc), "detail": exc.detail}
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2

    if args.out:
        write_json(Path(args.out), report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if str(report.get("status", "")).endswith("OK") else 2


if __name__ == "__main__":
    raise SystemExit(main())
