#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""面板自检：启动 server.py，用 urllib 实测静态首页与 /api/status，并验证只绑定 127.0.0.1。

结果写入 personal/panel/evidence/test_results.json。
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

PANEL_DIR = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.abspath(os.path.join(PANEL_DIR, "..", ".."))
SERVER_REL = "personal/panel/server.py"
SERVER_ABS = os.path.join(WORKSPACE, SERVER_REL)
EVIDENCE_DIR = os.path.join(PANEL_DIR, "evidence")
EVIDENCE_FILE = os.path.join(EVIDENCE_DIR, "test_results.json")


def record(results, name, passed, detail, skipped=False):
    results.append({
        "name": name,
        "passed": bool(passed),
        "skipped": bool(skipped),
        "detail": detail,
    })


def http_get(url, timeout=3):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read(), dict(resp.headers)


def wait_ready(port, proc, timeout=10):
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        if proc.poll() is not None:
            return False, "服务进程提前退出，returncode=%s" % proc.returncode
        try:
            status, body, _ = http_get("http://127.0.0.1:%d/" % port, timeout=0.5)
            if status == 200 and b"AgentHub" in body:
                return True, "服务已就绪"
        except Exception as exc:  # noqa: BLE001 - 启动期轮询，任何连接异常都重试
            last = str(exc)
        time.sleep(0.1)
    return False, "等待服务就绪超时: %s" % last


def free_port():
    """Pick an actually free high port; never reuse a port another panel listens on."""
    import random

    for _ in range(30):
        port = random.randint(18000, 19000)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            # No SO_REUSEADDR: on Windows it can bind a port that is already
            # being listened on, which makes the test talk to the wrong server.
            s.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("no free high port in 18000-19000")


def non_loopback_ips():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                ips.add(ip)
    except Exception:  # noqa: BLE001
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            ips.add(ip)
    except Exception:  # noqa: BLE001
        pass
    return sorted(ips)


def run():
    results = []
    port = free_port()
    cmd = [sys.executable, "-B", "-X", "utf8", SERVER_REL, "--port", str(port)]
    cmd_str = " ".join(cmd)
    started = datetime.now().astimezone().isoformat(timespec="seconds")

    # 源码级断言：服务绑定地址硬编码为 127.0.0.1，且不出现 0.0.0.0
    try:
        with open(SERVER_ABS, "r", encoding="utf-8") as fh:
            source = fh.read()
        bind_ok = bool(re.search(r'HOST\s*=\s*["\']127\.0\.0\.1["\']', source))
        no_wildcard = "0.0.0.0" not in source
        record(results, "源码绑定地址仅 127.0.0.1", bind_ok and no_wildcard,
               "HOST=127.0.0.1: %s；源码无 0.0.0.0: %s" % (bind_ok, no_wildcard))
    except OSError as exc:
        record(results, "源码绑定地址仅 127.0.0.1", False, "读取 server.py 失败: %s" % exc)

    proc = None
    status_result = None
    try:
        proc = subprocess.Popen(
            cmd, cwd=WORKSPACE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
        )
        ready, detail = wait_ready(port, proc)
        record(results, "服务启动并可访问", ready, detail)
        if port != 8765:
            record(results, "server.py --port 参数生效", ready,
                   "以 --port %d 启动并在该端口收到 HTTP 200（默认端口为 8765，参数已生效）" % port)
        else:
            record(results, "server.py --port 参数生效", False,
                   "非默认端口 8080/8888 均被占用，回退到 8765，无法区分参数是否被忽略",
                   skipped=True)
        if not ready:
            return finalize(results, cmd_str, proc, port, started, status_result)

        base = "http://127.0.0.1:%d" % port

        # 1) 静态首页
        try:
            status, body, headers = http_get(base + "/")
            text = body.decode("utf-8", errors="replace")
            ok = status == 200 and ("用户操作面板" in text or "智能工作台" in text) and "text/html" in headers.get("Content-Type", "")
            record(results, "静态首页 GET /", ok,
                   "HTTP %d，Content-Type=%s，含中文标题=%s" % (
                       status, headers.get("Content-Type"),
                       ("用户操作面板" in text or "智能工作台" in text)))
        except Exception as exc:  # noqa: BLE001
            record(results, "静态首页 GET /", False, "请求失败: %s" % exc)

        # 2) /api/status
        try:
            status, body, headers = http_get(base + "/api/status")
            data = json.loads(body.decode("utf-8"))
            ok = (status == 200 and isinstance(data, dict) and "ok" in data
                  and "json" in headers.get("Content-Type", ""))
            status_result = {
                "http_status": status,
                "ok": data.get("ok"),
                "degraded": data.get("degraded"),
                "error": data.get("error"),
                "returncode": data.get("returncode"),
                "data": data.get("data"),
            }
            record(results, "API 状态 GET /api/status", ok,
                   "HTTP %d，JSON 字段 ok=%s, degraded=%s, error=%s" % (
                       status, data.get("ok"), data.get("degraded"), data.get("error")))
        except Exception as exc:  # noqa: BLE001
            record(results, "API 状态 GET /api/status", False, "请求或解析失败: %s" % exc)

        # 3) 真实 CLI 联调：日志与产物（默认项目为 demo 下首个已初始化项目）
        for name, path in (("API 日志 GET /api/logs", "/api/logs"),
                           ("API 产物 GET /api/artifacts", "/api/artifacts")):
            try:
                status, body, _ = http_get(base + path)
                data = json.loads(body.decode("utf-8"))
                ok = status == 200 and isinstance(data, dict) and "ok" in data and bool(data.get("ok"))
                record(results, name, ok,
                       "HTTP %d，ok=%s，error=%s" % (status, data.get("ok"), data.get("error")))
            except Exception as exc:  # noqa: BLE001
                record(results, name, False, "请求或解析失败: %s" % exc)

        # 4) 主线 CLI 的 panel 子命令以 main(host, port) 调用本服务，需兼容
        port2 = free_port()
        cmd2 = [sys.executable, "-B", "-X", "utf8", "personal/cli.py", "panel", "--port", str(port2)]
        proc2 = None
        try:
            proc2 = subprocess.Popen(
                cmd2, cwd=WORKSPACE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
            )
            ready2, detail2 = wait_ready(port2, proc2)
            record(results, "CLI panel 子命令启动面板", ready2, detail2)
        finally:
            if proc2 is not None:
                if proc2.poll() is None:
                    proc2.terminate()
                try:
                    proc2.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc2.kill()
                    proc2.wait(timeout=5)

        # 5) 功能级绑定验证：非回环本机 IP 上不应能连接
        ips = non_loopback_ips()
        if not ips:
            record(results, "局域网地址不可连接", True,
                   "未发现非回环 IPv4 地址，跳过连接探测（源码断言已覆盖）", skipped=True)
        else:
            reachable = []
            for ip in ips:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(0.5)
                try:
                    rc = s.connect_ex((ip, port))
                    if rc == 0:
                        reachable.append(ip)
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    s.close()
            record(results, "局域网地址不可连接", not reachable,
                   "探测 %s，可连接地址=%s" % (ips, reachable))
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    return finalize(results, cmd_str, proc, port, started, status_result)


def finalize(results, cmd_str, proc, port, started, status_result):
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    passed = sum(1 for r in results if r["passed"])
    failed = sum(1 for r in results if not r["passed"] and not r["skipped"])
    skipped = sum(1 for r in results if r["skipped"])
    payload = {
        "suite": "AgentHub V1.0 个人版 · 面板自检",
        "started_at": started,
        "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "workspace": WORKSPACE,
        "server_command": cmd_str,
        "server_returncode": proc.returncode if proc is not None else None,
        "port": port,
        "cli_exists": os.path.isfile(os.path.join(WORKSPACE, "personal", "cli.py")),
        "status_probe": status_result,
        "summary": {"total": len(results), "passed": passed, "failed": failed, "skipped": skipped},
        "results": results,
        "notes": [
            "cli.py 不存在时 /api/status 返回 degraded=true，属预期降级行为；当前主线 CLI 已就位。",
            "logs/artifacts 使用默认项目（demo 下首个含 .agenthub_personal 的目录）联调。",
            "绑定验证结合源码断言与非回环地址连接探测；无可用非回环地址时标记 skipped。",
            "CLI 的 panel 子命令通过 main(host, port) 调用，已加入兼容性实测。",
        ],
    }
    with open(EVIDENCE_FILE, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    print("[panel-test] 结果: %d 通过 / %d 失败 / %d 跳过" % (passed, failed, skipped))
    for r in results:
        mark = "PASS" if r["passed"] else ("SKIP" if r["skipped"] else "FAIL")
        print("  [%s] %s - %s" % (mark, r["name"], r["detail"]))
    print("[panel-test] 证据: %s" % EVIDENCE_FILE)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run())
