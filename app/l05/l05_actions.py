# -*- coding: utf-8 -*-
"""L05 state-changing actions.

Every action is project-scoped, calls the single core, and never fabricates a
result.  Fixture actions live in ``l05_fixture`` and never reach this module.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import l05_approval, l05_authz, l05_core, l05_paths, l05_probe


class ActionConflict(Exception):
    """HTTP 409: the capability exists but has no managed session/resource."""


def _project(project: str) -> Path:
    target = l05_probe._project_bounds(project)
    if target is None:
        raise ValueError("项目不在 L05 授权数据区: %s" % (project or "(空)"))
    return target


def _abs(project: str) -> str:
    return str(_project(project))


def _ensure_local_smoke_test(target: Path) -> None:
    """A real, tiny contract test so Local verify has something to execute.

    It asserts the project contract files exist; it is written by the plan
    action, not presented as a model artifact.
    """
    path = target / "tests" / "test_l05_contract.py"
    if path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "import unittest\n"
        "from pathlib import Path\n\n"
        "ROOT = Path(__file__).resolve().parents[1]\n\n"
        "class L05ContractTests(unittest.TestCase):\n"
        "    def test_goal_exists(self):\n"
        "        self.assertTrue((ROOT / 'inputs' / 'goal.md').is_file())\n\n"
        "    def test_contract_exists(self):\n"
        "        self.assertTrue((ROOT / 'inputs' / 'contract.md').is_file())\n\n"
        "if __name__ == '__main__':\n"
        "    unittest.main()\n", encoding="utf-8")


def plan(payload: dict) -> dict:
    goal = str(payload.get("goal") or payload.get("text") or "").strip()
    if not goal:
        raise ValueError("请先描述目标")
    project = str(payload.get("project") or "").strip()
    if project:
        target = _project(project)
    else:
        name = goal[:24]
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        created = l05_core.mod("workbench").create_project(
            display_name=name, goal=goal, folder="proj_l05_" + stamp)
        project = created["path"]
        target = _project(project)
    specs = [
        {"step_id": "STEP-01", "title": "提取真实需求边界", "agent": "local",
         "role": "requirements", "expected_artifacts": ["inputs/requirements.json"],
         "acceptance_criteria": ["目标、范围、禁止项来自 inputs/goal.md"]},
        {"step_id": "STEP-02", "title": "本机真实执行测试", "agent": "local",
         "role": "verify", "depends_on": ["STEP-01"],
         "expected_artifacts": ["results/test_results.json", "results/test_stdout.log",
                                "results/test_stderr.log"],
         "acceptance_criteria": ["本机 subprocess 真实执行，退出码写入 results/test_results.json"]},
        {"step_id": "STEP-03", "title": "按实际产物审查", "agent": "local",
         "role": "review", "depends_on": ["STEP-02"],
         "expected_artifacts": ["results/review.json", "results/review_evidence.json"],
         "acceptance_criteria": ["审查结论绑定前序产物的真实哈希"]},
    ]
    configured = l05_core.mod("workbench").save_dag(target, specs, goal=goal)
    _ensure_local_smoke_test(target)
    l05_core.audit("plan", project)
    return {"project": project, "display_name": goal[:24], "route": "local-dag",
            "route_label": "Local 确定性 DAG（无模型请求）", "steps": specs,
            "configured": configured, "local": True,
            "warning": "仅生成 Local 步骤；在线 Worker 执行在本轮被禁用。",
            "note": "计划已写入项目草稿；执行前仍可在任务中心查看。"}


def _local_only(target: Path, action: str) -> None:
    """One online-execution gate for every entry that can start work."""
    view = l05_core.mod("workbench").view(target)
    agents = {str(s.get("agent") or "") for s in view.get("steps") or []}
    if agents - {"local"}:
        raise ValueError("%s 被在线授权门禁拒绝：项目含非 local 步骤: %s"
                         % (action, ", ".join(sorted(agents - {"local"}))))


def execute(payload: dict) -> dict:
    project = str(payload.get("project") or "").strip()
    target = _project(project)
    _local_only(target, "execute")
    run = l05_core.mod("workbench").start_run(target)
    l05_core.audit("execute", project)
    return {"project": project, "run": run,
            "note": "Local 子进程由唯一 Controller 启动；进度来自 state.json。"}


def task_control(payload: dict) -> dict:
    project = str(payload.get("project") or "").strip()
    action = str(payload.get("control") or payload.get("control_action") or "").strip()
    if action not in ("pause", "resume", "stop"):
        raise ValueError("control 只能是 pause/resume/stop")
    target = _project(project)
    if action == "resume":
        _local_only(target, "resume")
    result = l05_core.mod("workbench").control(target, action)
    l05_core.audit("task_control", "%s:%s" % (project, action))
    return {"project": project, "control": action, "result": result,
            "note": "控制写入核心 state.json control 字段并触发 Controller 取消逻辑。"}


def task_rerun(payload: dict) -> dict:
    project = str(payload.get("project") or "").strip()
    target = _project(project)
    _local_only(target, "task_rerun")
    result = l05_core.mod("workbench").start_run(target)
    l05_core.audit("task_rerun", project)
    return {"project": project, "run": result}


def task_takeover(payload: dict) -> dict:
    project = str(payload.get("project") or "").strip()
    step = str(payload.get("step") or "").strip()
    by = str(payload.get("by") or "").strip()
    reason = str(payload.get("reason") or "").strip()
    if not (project and step and by and reason):
        raise ValueError("人工接管需要 project、step、by、reason")
    target = _abs(project)
    cmd = [sys.executable, "-B", "-X", "utf8",
           str(l05_paths.core_dir() / "personal" / "cli.py"),
           "--project", target, "reconcile",
           "--step", step, "--by", by, "--reason", reason]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=45)
    except subprocess.TimeoutExpired as exc:
        raise ActionConflict("reconcile 超时") from exc
    stdout = (proc.stdout or "").strip()
    try:
        data = json.loads(stdout) if stdout else {}
    except ValueError:
        data = {"raw": stdout}
    l05_core.audit("task_takeover", "%s:%s" % (project, step))
    if proc.returncode != 0:
        raise ValueError((proc.stderr or "").strip() or "reconcile 失败")
    return data


def workspace_control(payload: dict) -> dict:
    kind = str(payload.get("kind") or payload.get("environment") or "").strip()
    action = str(payload.get("action") or "").strip()
    if action not in ("pause", "resume", "stop"):
        raise ValueError("action 只能是 pause/resume/stop")
    session = l05_probe.managed_session(kind)
    if not session:
        raise ActionConflict("没有由 L05 托管的 %s 会话；不执行模拟控制" % (kind or "该"))
    endpoint = str(payload.get("endpoint") or "")
    if not endpoint or not l05_probe.is_loopback(endpoint):
        raise ActionConflict("托管会话没有配置回环控制 endpoint")
    raise ActionConflict("托管会话控制由 Local Bridge 执行；当前 Bridge 未配置控制通道")


def files_revoke(payload: dict) -> dict:
    project = str(payload.get("project") or "").strip()
    by = str(payload.get("by") or "").strip()
    reason = str(payload.get("reason") or "").strip()
    if str(payload.get("confirm") or "") != "REVOKE":
        raise ValueError("撤销授权需要 confirm=REVOKE")
    result = l05_authz.revoke(project, reason, by)
    if not result.get("ok"):
        raise ValueError(result.get("note") or "授权撤销未通过复核")
    return result


def files_restore(payload: dict) -> dict:
    project = str(payload.get("project") or "").strip()
    by = str(payload.get("by") or "").strip()
    if str(payload.get("confirm") or "") != "RESTORE":
        raise ValueError("恢复授权需要 confirm=RESTORE")
    return l05_authz.restore(project, by)


def handoff(payload: dict) -> dict:
    project = str(payload.get("project") or "").strip()
    target = _project(project)
    content = _handoff_text(project, target)
    stamp = l05_core.now_iso().replace(":", "").replace("+", "_")
    name = "handoff_%s.md" % stamp
    path = l05_paths.state_dir() / "handoffs" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    l05_core.audit("handoff_write", project)
    return {"name": name, "content": content,
            "note": "交接文档由 state/events 生成，不调用模型。"}


def _handoff_text(project: str, target: Path) -> str:
    view = l05_core.mod("workbench").view(target)
    lines = ["# L05 精简交接", "",
             "- 项目：`%s`" % project,
             "- 名称：%s" % (view.get("display_name") or "UNKNOWN"),
             "- 目标：%s" % (view.get("goal") or "UNKNOWN"),
             "- 完成度：%s / %s" % ((view.get("counts") or {}).get("completed"),
                                  (view.get("counts") or {}).get("total")),
             "", "## 步骤"]
    for step in view.get("steps") or []:
        lines.append("- %s %s：%s（%s）" % (
            step.get("step_id"), step.get("title"), step.get("status"),
            step.get("reason_code") or "OK"))
    lines += ["", "## 真实来源", "- state.json + events.jsonl；未使用模型总结。"]
    return "\n".join(lines) + "\n"


def history_resume(payload: dict) -> dict:
    project = str(payload.get("project") or "").strip()
    target = _project(project)
    sid = str(payload.get("session") or "").strip()
    sessions_mod = l05_core.mod("sessions")
    session = sessions_mod.load(target, sid) if sid else {}
    resume = sessions_mod.resume(target)
    l05_core.audit("history_resume", "%s:%s" % (project, sid))
    return {"session": session, "resume": resume,
            "note": "只读取会话与草稿；不覆盖当前任务 DAG。"}


def settings_mode(payload: dict) -> dict:
    return l05_core.save_settings({"ui_mode": payload.get("ui_mode")})


def budget_request(payload: dict) -> dict:
    return l05_approval.create_request(
        project=str(payload.get("project") or "").strip(),
        client=str(payload.get("client") or "").strip(),
        amount=int(payload.get("amount") or 0),
        requested_by=str(payload.get("requested_by") or "l05-panel"),
        role=str(payload.get("role") or "execute"))


def budget_approve(payload: dict) -> dict:
    raise PermissionError("PANEL_APPROVAL_REMOVED: 预算审批只能在真实控制台通过 "
                          "agenthub-admin.cmd 完成")


def budget_reject(payload: dict) -> dict:
    raise PermissionError("PANEL_APPROVAL_REMOVED: 预算拒绝只能在真实控制台通过 "
                          "agenthub-admin.cmd 完成")


def project_open(payload: dict) -> dict:
    project = str(payload.get("project") or "").strip()
    _project(project)
    l05_core.audit("project_open", project)
    return {"project": project}


ACTIONS = {
    "plan": plan,
    "execute": execute,
    "task/control": task_control,
    "task/rerun": task_rerun,
    "task/takeover": task_takeover,
    "workspace/control": workspace_control,
    "files/revoke": files_revoke,
    "files/restore": files_restore,
    "history/handoff": handoff,
    "history/resume": history_resume,
    "settings/mode": settings_mode,
    "budget/request": budget_request,
    "project/open": project_open,
}


def run(name: str, payload: dict) -> dict:
    handler = ACTIONS.get(str(name or "").strip("/"))
    if handler is None:
        if str(name or "").strip("/") == "settings/grant":
            raise ActionConflict("直接授予接口已移除；请走预算申请与 owner 审批")
        raise ValueError("未知操作: %s" % name)
    return handler(payload)
