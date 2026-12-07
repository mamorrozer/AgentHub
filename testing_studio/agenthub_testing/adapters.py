# -*- coding: utf-8 -*-
"""External test-tool adapters: unittest, pytest, C/C++ command, generic CLI.

Every adapter runs a subprocess with a fixed cwd, a timeout, no shell and a
minimal environment.  Missing tools are reported as SKIPPED/BLOCKED, never
silently bypassed.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import codec, util


def _base_env(root: Path) -> Dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "TEMP": os.environ.get("TEMP", ""),
        "TMP": os.environ.get("TMP", ""),
        "PYTHONPATH": str(root),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    return {k: v for k, v in env.items() if v}


def _record(root: Path, check_id: str, argv: List[str], cwd: Path,
            timeout: int, env: Dict[str, str], kind: str,
            extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    started = util.now_iso()
    try:
        proc = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              env=env, shell=False)
        rc = proc.returncode
        out = (proc.stdout or "") + ("\n[stderr]\n" + proc.stderr if proc.stderr else "")
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        rc = 124
        out = "TIMEOUT after %ss: %s" % (timeout, exc)
        timed_out = True
    except OSError as exc:
        rc = 126
        out = "OSError: %s" % exc
        timed_out = False
    log_dir = util.tools_dir(root)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / ("%s.log" % check_id)
    log_path.write_text(out, encoding="utf-8", newline="\n")
    status = "PASS" if rc == 0 else ("TIMEOUT" if timed_out else "FAIL")
    doc: Dict[str, Any] = {
        "check_id": check_id, "kind": kind, "argv": argv, "cwd": str(cwd),
        "exit_code": rc, "status": status, "started_at": started,
        "finished_at": util.now_iso(), "log": util.rel(root, log_path),
        "log_sha256": util.sha256_file(log_path), "output_tail": out[-600:],
    }
    if extra:
        doc.update(extra)
    return doc


def run_unittest(root: Path) -> Dict[str, Any]:
    argv = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"]
    if not (root / "tests").is_dir():
        # The release package deliberately ships no internal test suite. Running
        # `unittest discover` against a missing directory would mark every
        # acceptance run as FAILED for a reason unrelated to the DUT.
        return {
            "check_id": "unittest", "kind": "unittest", "argv": argv,
            "cwd": str(root), "exit_code": None, "status": "SKIPPED",
            "reason": "自测目录 tests/ 未随发行包提供；不判定为工具失败",
            "started_at": util.now_iso(), "finished_at": util.now_iso(),
            "log": "", "log_sha256": "", "output_tail": "",
        }
    doc = _record(root, "unittest", argv, root, 180, _base_env(root), "unittest")
    if doc["exit_code"] == 0:
        doc["status"] = "PASS"
    return doc


def run_pytest(root: Path) -> Dict[str, Any]:
    argv = [sys.executable, "-m", "pytest", "-q", "tests"]
    doc = _record(root, "pytest", argv, root, 180, _base_env(root), "pytest")
    if doc["exit_code"] != 0 and "No module named pytest" in doc["output_tail"]:
        doc["status"] = "SKIPPED"
        doc["reason"] = "当前 Python 环境未安装 pytest；不自动联网安装"
    return doc


def run_c_probe(root: Path) -> Dict[str, Any]:
    gcc = shutil.which("gcc")
    probe_src = root / "targets" / "c_probe" / "probe.c"
    if not gcc:
        return {
            "check_id": "c_probe", "kind": "c_command", "status": "BLOCKED",
            "reason": "未找到 gcc，无法编译 C 探针；不联网下载工具链",
            "argv": [], "exit_code": None,
        }
    out_dir = util.tools_dir(root)
    out_dir.mkdir(parents=True, exist_ok=True)
    exe = out_dir / "snap1_probe.exe"
    compile_argv = [gcc, "-std=c99", "-O2", "-Wall", "-Wextra",
                    str(probe_src), "-o", str(exe)]
    compiled = _record(root, "c_probe_build", compile_argv, root, 120,
                       _base_env(root), "c_command")
    if compiled["status"] != "PASS":
        compiled.update({"check_id": "c_probe", "status": "FAIL"})
        return compiled
    selftest = _record(root, "c_probe_selftest", [str(exe), "--selftest"], root, 30,
                       _base_env(root), "c_command")
    try:
        payload = json.loads(selftest["output_tail"].strip().splitlines()[-1])
    except (ValueError, IndexError):
        payload = {}
    expected_crc = "0x%04X" % codec.crc16_ccitt_false(
        codec.encode_frame(codec.HELLO, 1, b"\x00\x00\x12\x34")[2:12])
    selftest["probe"] = payload
    selftest["crc_cross_check"] = {
        "expected": expected_crc,
        "observed": payload.get("crc"),
        "ok": payload.get("crc") == expected_crc,
    }
    if selftest["status"] == "PASS" and not selftest["crc_cross_check"]["ok"]:
        selftest["status"] = "FAIL"
    selftest["kind"] = "c_command"
    return selftest


def run_external_tool(root: Path) -> Dict[str, Any]:
    probe = root / "tools" / "snap1_probe.exe"
    if not probe.is_file():
        return {
            "check_id": "external_tool", "kind": "external", "status": "BLOCKED",
            "reason": "C 探针未构建，外部工具适配无法演示",
            "argv": [], "exit_code": None,
        }
    frame = codec.build_get_status(7)
    argv = [str(probe), "--decode", codec.frame_hex(frame)]
    doc = _record(root, "external_tool", argv, root, 30, _base_env(root), "external")
    try:
        probe_doc = json.loads(doc["output_tail"].strip().splitlines()[-1])
    except (ValueError, IndexError):
        probe_doc = {}
    expected_crc = codec.parse_frame(frame)["crc_calculated"]
    doc["probe"] = probe_doc
    doc["cross_check"] = {
        "expected_msg_type": 2, "observed_msg_type": probe_doc.get("msg_type"),
        "expected_seq": 7, "observed_seq": probe_doc.get("seq"),
        "crc_ok": probe_doc.get("ok") is True
                   and probe_doc.get("crc_calc") == "0x%04X" % expected_crc,
    }
    if doc["status"] == "PASS" and not doc["cross_check"]["crc_ok"]:
        doc["status"] = "FAIL"
    return doc


def run_tool_checks(root: Path, include_pytest: bool = True) -> List[Dict[str, Any]]:
    checks = [run_unittest(root), run_c_probe(root), run_external_tool(root)]
    if include_pytest:
        checks.append(run_pytest(root))
    checks.append({
        "check_id": "serial_hardware", "kind": "hardware", "status": "BLOCKED",
        "reason": "本轮明确不连接硬件；真实 COM 口保持阻断",
        "argv": [], "exit_code": None,
    })
    return checks
