"""合成端到端验收（phase 5）。不接触真实 VM、不移动真实鼠标。

覆盖：
1) 九个命令在合成 Guest 上全部可执行；
2) 点击确实改变客体画面（截图哈希变化）；
3) 文件交换 + 凭据内容拦截；
4) 暂停后点击被拒；
5) 紧急停止后冻结；
6) 本地回环 Guest Agent 走完整签名协议（连接时延、能力范围、握手认证）；
7) 真机 VM：只读状态 + 明确 unsupported（无 Tools 通道）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime, timezone

from agenthub_ws.controller import WorkspaceManager


def _iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run_demo(mgr: WorkspaceManager, out_dir: str) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    checks: list[dict] = []

    def record(name: str, ok: bool, detail: dict) -> None:
        checks.append({"step": name, "ok": bool(ok), "detail": detail})

    # 1. list
    env = mgr.list_workspaces()
    record("list_workspaces", env["ok"] and env["data"]["count"] >= 4,
           {"count": env["data"]["count"], "names": [w["name"] for w in env["data"]["workspaces"]]})

    # 2. status
    env = mgr.workspace_status("sim-guest-01")
    record("workspace_status", env["ok"], {"state": env["data"]["workspaces"][0].get("state")})

    # 3. connection_check
    env = mgr.connection_check("sim-guest-01")
    record("connection_check", env["ok"], {"latency_ms": env["data"]["latency_ms"],
                                           "auth": env["data"]["detail"].get("auth")})

    # 4. guest_info
    env = mgr.guest_info("sim-guest-01")
    record("guest_info", env["ok"], {"hostname": env["data"].get("info", {}).get("hostname")})

    # 5. screenshot baseline
    env, png0, meta0 = mgr.screenshot("sim-guest-01")
    p0 = os.path.join(out_dir, "01_sim_before.png")
    open(p0, "wb").write(png0)
    h0 = hashlib.sha256(png0).hexdigest()
    record("screenshot_before", env["ok"] and len(png0) > 1000, {"sha256": h0[:16], "bytes": len(png0)})

    # 6. click inside guest
    env = mgr.click("sim-guest-01", 430, 216)
    record("click_in_guest", env["ok"] and env["data"].get("executed_in") == "guest",
           {"executed_in": env["data"].get("executed_in"), "clicks": env["data"].get("clicks_total")})

    env, png1, _ = mgr.screenshot("sim-guest-01")
    p1 = os.path.join(out_dir, "02_sim_after_click.png")
    open(p1, "wb").write(png1)
    h1 = hashlib.sha256(png1).hexdigest()
    record("frame_changed_after_click", h0 != h1, {"sha256_before": h0[:16], "sha256_after": h1[:16]})

    # 7. file exchange
    sample = os.path.join(out_dir, "agent_note.txt")
    open(sample, "w", encoding="utf-8").write("K04 synthetic exchange\nline2\n")
    env = mgr.file_exchange("sim-guest-01", "put", sample, "agent_note.txt")
    record("file_put", env["ok"], {"bytes": env["data"].get("bytes"), "name": env["data"].get("name")})

    leak = os.path.join(out_dir, "should_not_pass.txt")
    open(leak, "w", encoding="utf-8").write('password = "EXAMPLE-NOT-A-PASSWORD"\n')
    env = mgr.file_exchange("sim-guest-01", "put", leak, "should_not_pass.txt")
    record("file_put_blocks_credentials", (not env["ok"]) and env["data"].get("error_code") == "E_CREDENTIAL_CONTENT",
           {"error_code": env["data"].get("error_code")})

    # 8. pause blocks input
    mgr.pause("sim-guest-01", "demo pause")
    env = mgr.click("sim-guest-01", 100, 100)
    record("pause_blocks_click", not env["ok"], {"error_code": env["data"].get("error_code")})
    mgr.resume("sim-guest-01")

    # 9. emergency stop
    env = mgr.emergency_stop("sim-guest-01", "demo emergency stop")
    record("emergency_stop", env["ok"] and env["data"].get("level") == "freeze",
           {"level": env["data"].get("level"), "vm_power_off": env["data"].get("vm_power_off")})
    env = mgr.click("sim-guest-01", 100, 100)
    record("click_after_stop_blocked", not env["ok"], {"error_code": env["data"].get("error_code")})
    mgr.resume("sim-guest-01")

    # 10. 真实回环 Agent：需要人工授权
    ap = mgr.request_approval("guest_agent.start", "local-guest-01", "demo")
    record("approval_required_for_agent", ap["ok"], {"approval_id": ap["data"]["approval_id"]})
    env = mgr.guest_agent_start("local-guest-01")
    record("agent_start_without_approval_blocked",
           (not env["ok"]) and env["data"].get("error_code") == "E_APPROVAL_REQUIRED",
           {"error_code": env["data"].get("error_code")})
    granted = mgr.grant_approval(ap["data"]["approval_id"], ap["data"]["confirm_code"])
    record("approval_granted_by_operator", granted["ok"], {"state": granted["data"].get("state")})
    env = mgr.guest_agent_start("local-guest-01")
    record("agent_started_after_approval", env["ok"], {"pid": env["data"].get("pid"),
                                                       "capability": str(env["data"].get("capability"))[:18]})

    env = mgr.connection_check("local-guest-01")
    record("loopback_connection_check", env["ok"],
           {"latency_ms": env["data"]["latency_ms"], "auth": env["data"]["detail"].get("auth"),
            "scopes": env["data"]["detail"].get("scopes")})

    env = mgr.guest_info("local-guest-01")
    info = env["data"].get("info", {})
    record("loopback_guest_info", env["ok"], {"hostname": info.get("hostname"),
                                              "virtual_machine": (info.get("machine") or {}).get("virtual"),
                                              "input_policy": info.get("input_policy")})

    env, png2, meta2 = mgr.screenshot("local-guest-01")
    if env["ok"]:
        p2 = os.path.join(out_dir, "03_loopback_screen.png")
        open(p2, "wb").write(png2)
    record("loopback_screenshot", env["ok"], {"source": meta2.get("source"), "bytes": meta2.get("bytes")})

    env = mgr.file_exchange("local-guest-01", "put", sample, "agent_note.txt")
    record("loopback_file_put", env["ok"], {"bytes": env["data"].get("bytes")})

    # 模拟"客体任务产出一个结果文件"：直接写进 guest sandbox 的 outbox
    outbox = os.path.join(mgr.runtime, "workspaces", "local-guest-01", "guest_sandbox", "outbox")
    os.makedirs(outbox, exist_ok=True)
    result_src = os.path.join(outbox, "task_result.txt")
    open(result_src, "w", encoding="utf-8").write("result: click verified at 430,216\n")
    env = mgr.file_exchange("local-guest-01", "get",
                            os.path.join(out_dir, "agent_note_back.txt"), "task_result.txt")
    record("loopback_file_roundtrip", env["ok"],
           {"bytes": env["data"].get("bytes"), "sha256": str(env["data"].get("sha256"))[:16]})

    ap = mgr.request_approval("guest_agent.stop", "local-guest-01", "demo cleanup")
    mgr.grant_approval(ap["data"]["approval_id"], ap["data"]["confirm_code"])
    env = mgr.guest_agent_stop("local-guest-01")
    record("loopback_agent_stop", env["ok"], {"exit_code": env["data"].get("exit_code")})

    # 11. 真机 VM 只读
    env = mgr.workspace_status("vmiso02-canary")
    st = env["data"]["workspaces"][0]
    record("vm_isolation_readonly_status", env["ok"],
           {"vmx_exists": st.get("vmx_exists"), "power_state": st.get("power_state"),
            "snapshots": st.get("snapshots"), "tools": st.get("vmware_tools")})
    env, _png, _meta = mgr.screenshot("vmiso02-canary")
    record("vm_screenshot_reported_unsupported",
           (not env["ok"]) and env["data"].get("error_code") == "E_UNSUPPORTED",
           {"reason": str(env["data"].get("reason"))[:110]})

    summary = {
        "schema": "k04.demo/1",
        "at": _iso(),
        "passed": sum(1 for c in checks if c["ok"]),
        "total": len(checks),
        "all_ok": all(c["ok"] for c in checks),
        "checks": checks,
    }
    with open(os.path.join(out_dir, "demo_result.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)
    return summary
