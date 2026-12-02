#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V1.2 面板新增 API 的最小离线自检。

不启动任何真实模型、不调用 Codex、不发送测试请求；用一个临时工程验证：
任务 CRUD 持久化到 state.steps、工作流保存/载入、能力证据字段、HTTP 路由。
结果写入 personal/panel/evidence/test_results_v12.json。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

PANEL_DIR = Path(__file__).resolve().parent
WORKSPACE = PANEL_DIR.parent.parent
if str(PANEL_DIR) not in sys.path:
    sys.path.insert(0, str(PANEL_DIR))
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

import task_store  # noqa: E402
from personal import core  # noqa: E402

EVIDENCE = PANEL_DIR / "evidence" / "test_results_v12.json"
RESULTS = []


def record(name, passed, detail):
    RESULTS.append({"name": name, "passed": bool(passed), "detail": str(detail)})


def http_json(url, payload=None, timeout=5):
    if payload is None:
        req = urllib.request.Request(url, method="GET")
    else:
        req = urllib.request.Request(
            url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def free_port():
    for port in (8767, 8768, 8081):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
        finally:
            s.close()
    raise RuntimeError("没有可用测试端口")


def main():
    started = datetime.now().astimezone().isoformat(timespec="seconds")
    # 临时工程放在 panel 目录内（允许写入范围），这样能验证相对路径保存。
    with tempfile.TemporaryDirectory(prefix="v12_selftest_", dir=str(PANEL_DIR)) as tmp:
        project = Path(tmp) / "demo_project"
        core.project_init(project, "V1.2 离线自检目标")

        # 1) 能力证据：只显示真实字段，未知为 UNKNOWN
        caps = task_store.capabilities()
        rows = {a["agent"]: a for a in caps["agents"]}
        record("能力矩阵：opencode QUOTA_BLOCKED 且不可选",
               rows["opencode"]["real_status"] == "QUOTA_BLOCKED" and not rows["opencode"]["selectable"],
               rows["opencode"]["real_status"])
        record("能力矩阵：workbuddy MANUAL_REQUIRED 且不可选",
               rows["workbuddy"]["real_status"] == "MANUAL_REQUIRED" and not rows["workbuddy"]["selectable"],
               rows["workbuddy"]["real_status"])
        record("能力矩阵：codex DISABLED、antigravity NO_SESSION_CONTEXT",
               rows["codex"]["real_status"] == "DISABLED" and rows["antigravity"]["real_status"] == "NO_SESSION_CONTEXT",
               "codex=%s, antigravity=%s" % (rows["codex"]["real_status"], rows["antigravity"]["real_status"]))
        record("模型/额度不伪造", rows["doubao"]["model"] == "seed-lite-7b"
               and rows["local"]["model"] == "UNKNOWN"
               and all(a["quota"] == "UNKNOWN" for a in rows.values()),
               "doubao model=%s, 全部 quota=UNKNOWN" % rows["doubao"]["model"])

        # 2) 项目列举与校验（白名单）
        projects = task_store.list_projects()
        record("项目列举限定工作区且返回相对路径",
               all(p["path"] and ".." not in p["path"] for p in projects["projects"])
               and any(p["initialized"] for p in projects["projects"]),
               "共 %d 个目录" % len(projects["projects"]))
        v_ok = task_store.validate_project(project)
        v_bad = task_store.validate_project(Path(tmp) / "not_exists")
        record("路径规范化校验", v_ok["ok"] and not v_bad["ok"],
               "valid=%s, invalid=%s" % (v_ok["display"], v_bad["reason"]))

        # 3) 自定义任务写入 state.steps
        tasks = [
            {"step_id": "CUSTOM-01", "title": "编写需求", "agent": "local", "role": "requirements",
             "task_type": "requirements", "model": "UNKNOWN",
             "expected_artifacts": ["inputs/requirements.json"], "depends_on": []},
            {"step_id": "CUSTOM-02", "title": "实现模块", "agent": "doubao", "role": "implement",
             "task_type": "implement", "model": "seed-lite-7b",
             "expected_artifacts": ["src/calc.py"], "depends_on": ["CUSTOM-01"]},
        ]
        out = task_store.mutate_tasks(project, "set-list", {"tasks": tasks})
        state = core.load_state(project)
        record("set-list 持久化到 state.json 且可被 dispatch 遍历",
               [s["step_id"] for s in state["steps"]] == ["CUSTOM-01", "CUSTOM-02"]
               and state["steps"][1]["depends_on"] == ["CUSTOM-01"],
               out["detail"])
        view = task_store.get_tasks(project)
        record("任务视图含开始时间/耗时/产物并诚实显示 UNKNOWN",
               view["tasks"][0]["started_at"] == "UNKNOWN"
               and view["tasks"][0]["elapsed_seconds"] == "UNKNOWN"
               and view["tasks"][0]["artifacts"] == [],
               "started_at=%s, elapsed=%s" % (view["tasks"][0]["started_at"], view["tasks"][0]["elapsed_seconds"]))

        added = task_store.mutate_tasks(project, "add", {"task": {
            "step_id": "CUSTOM-03", "title": "验证", "agent": "local", "role": "verify",
            "task_type": "verify", "model": "UNKNOWN",
            "expected_artifacts": ["results/test_results.json"], "depends_on": ["CUSTOM-02"]}})
        updated = task_store.mutate_tasks(project, "update", {
            "step_id": "CUSTOM-03", "title": "真实运行测试"})
        deleted = task_store.mutate_tasks(project, "delete", {"step_id": "CUSTOM-03"})
        record("add/update/delete 均可持久化",
               added["task_count"] == 3 and updated["task_count"] == 3 and deleted["task_count"] == 2,
               "add=%d update=%d delete=%d" % (added["task_count"], updated["task_count"], deleted["task_count"]))

        # 4) 拒绝环依赖与路径穿越
        try:
            task_store.mutate_tasks(project, "set-list", {"tasks": [
                {"step_id": "A", "title": "a", "expected_artifacts": ["a.txt"], "depends_on": ["B"]},
                {"step_id": "B", "title": "b", "expected_artifacts": ["b.txt"], "depends_on": ["A"]}]})
            cycle_ok = False
        except ValueError:
            cycle_ok = True
        try:
            task_store.mutate_tasks(project, "add", {"task": {
                "step_id": "BAD", "title": "bad", "expected_artifacts": ["../secret.txt"]}})
            path_ok = False
        except ValueError:
            path_ok = True
        record("拒绝依赖环与产物路径穿越", cycle_ok and path_ok,
               "cycle_rejected=%s, path_rejected=%s" % (cycle_ok, path_ok))

        # 5) 取消状态不被自动覆盖（reset 是显式操作）
        st = core.load_state(project)
        st["steps"][0]["status"] = "CANCELLED"
        st["steps"][0]["reason_code"] = "STOP_REQUESTED"
        core.save_state(project, st)
        record("取消后视图如实显示 CANCELLED/STOP_REQUESTED",
               task_store.get_tasks(project)["tasks"][0]["status"] == "CANCELLED"
               and task_store.get_tasks(project)["tasks"][0]["reason_code"] == "STOP_REQUESTED",
               "未调用 reset 时状态保持主线值")

        # 6) 工作流保存 / 列出 / 载入 / 删除（相对路径）
        wf = task_store.save_workflow("v12_selftest", {
            "project": str(project), "goal": "workflow goal", "agents": "local,doubao",
            "parallel": "2", "timeout": "120", "budget": "4", "model": "UNKNOWN",
            "default_task_type": "implement", "tasks": tasks})
        wf_list = task_store.list_workflows()
        wf_load = task_store.load_workflow("v12_selftest")
        saved = wf_load["config"]["project"]
        record("工作流保存/载入使用相对路径",
               any(w["name"] == "v12_selftest" for w in wf_list["workflows"])
               and not os.path.isabs(saved)
               and (Path(WORKSPACE) / saved).resolve() == project.resolve(),
               "saved project=%s" % saved)
        task_store.delete_workflow("v12_selftest")

        # 7) HTTP 路由（GET 新端点 + POST 任务/工作流），不启动模型
        port = free_port()
        cmd = [sys.executable, "-B", "-X", "utf8", str(PANEL_DIR / "server.py"), "--port", str(port)]
        proc = subprocess.Popen(cmd, cwd=str(WORKSPACE), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
        try:
            base = "http://127.0.0.1:%d" % port
            ready = False
            deadline = time.time() + 10
            while time.time() < deadline:
                try:
                    s, _ = http_json(base + "/api/capabilities", timeout=0.5)
                    ready = s == 200
                    break
                except Exception:
                    time.sleep(0.1)
            record("V1.2 HTTP 服务启动", ready, "port=%d" % port)
            if ready:
                for path in ("/api/capabilities", "/api/projects", "/api/workflows", "/api/tasks?project=" + urllib.parse.quote(str(project))):
                    s, d = http_json(base + path)
                    record("GET " + path.split("?")[0], s == 200 and d.get("ok") is True, "http=%d ok=%s" % (s, d.get("ok")))
                s, d = http_json(base + "/api/tasks", {"action": "set-list", "project": str(project), "tasks": tasks})
                record("POST /api/tasks set-list", s == 200 and d.get("ok") is True, "http=%d ok=%s" % (s, d.get("ok")))
                s, d = http_json(base + "/api/workflows", {"action": "save", "name": "v12_http", "config": {"project": str(project), "tasks": []}})
                record("POST /api/workflows save", s == 200 and d.get("ok") is True, "http=%d ok=%s" % (s, d.get("ok")))
                http_json(base + "/api/workflows", {"action": "delete", "name": "v12_http"})
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    passed = sum(1 for r in RESULTS if r["passed"])
    failed = len(RESULTS) - passed
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps({
        "suite": "AgentHub V1.2 面板新增 API 离线自检",
        "started_at": started, "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "summary": {"total": len(RESULTS), "passed": passed, "failed": failed},
        "results": RESULTS,
        "notes": ["未启动任何真实模型、未调用 Codex、未发送测试请求。",
                  "临时工程在系统临时目录，测试结束自动删除；工作流测试文件已删除。"],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("[panel-v12-test] %d 通过 / %d 失败" % (passed, failed))
    for r in RESULTS:
        print("  [%s] %s - %s" % ("PASS" if r["passed"] else "FAIL", r["name"], r["detail"]))
    print("[panel-v12-test] 证据: %s" % EVIDENCE)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
