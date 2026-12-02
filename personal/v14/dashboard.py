"""AgentHub V1.4 · 首页聚合视图。

首页要回答七个问题，且每个答案都能追到真实来源：

  1. 当前项目目标          ← state.goal / inputs/goal.md
  2. 正在运行的任务        ← state.steps(RUNNING) + 面板进程记录
  3. Agent 与模型分工      ← 每个 step 的 agent/model/role
  4. 待处理的错误          ← FAILED/BLOCKED/UNCERTAIN + reason_code
  5. 实际成果              ← state 里登记并校验过的产物
  6. 下一步计划            ← 由草稿/状态推导出的动作
  7. 额度与运行统计        ← telemetry（不可得时保持 UNKNOWN）

本模块只读，不写 state、不启动进程。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from personal import core, runtime as _runtime, telemetry
from personal.v14 import adaptive, conversation, memory, modes, planner, projects, sessions

STATE_NAME = ".agenthub_personal"
WORKSPACE = Path(__file__).resolve().parents[2]


def _tail(path: Path, limit: int) -> list[dict]:
    if not path.is_file():
        return []
    items = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]:
        try:
            items.append(__import__("json").loads(line))
        except ValueError:
            items.append({"raw": line})
    return items


def _artifact_items(project: Path, state: dict) -> list[dict]:
    items = []
    for step in state.get("steps") or []:
        for art in step.get("artifacts") or []:
            path = project / str(art.get("path") or "")
            exists = path.is_file()
            actual = core.sha256_file(path) if exists else ""
            recorded = str(art.get("sha256") or "")
            items.append({
                "step_id": step.get("step_id"),
                "path": art.get("path"),
                "bytes": art.get("bytes"),
                "verified": bool(exists and recorded and actual == recorded),
                "exists": exists,
                "sha256": recorded[:16] if recorded else "UNKNOWN",
            })
    return items


def home(project) -> dict:
    # Same resolution rule as conversation: relative project ids live under the
    # data root, not under whatever CWD the caller happened to have.
    project = conversation._project_dir(project)
    if not (project / STATE_NAME / "state.json").is_file():
        raise FileNotFoundError("项目未初始化或不存在: %s" % project)
    state = core.load_state(project)
    steps = state.get("steps") or []
    mode_key = modes.state_mode(state)
    spec = modes.get(mode_key)

    wb = projects._workbench()
    process = wb.process_status(project)
    draft = None
    try:
        draft = conversation.load_draft(project)
    except FileNotFoundError:
        draft = None

    running = [s for s in steps if s.get("status") == "RUNNING"]
    errors = []
    for step in steps:
        if step.get("status") in ("FAILED", "BLOCKED", "BLOCKED_BY_DEP", "UNCERTAIN"):
            errors.append({
                "step_id": step.get("step_id"),
                "title": step.get("title"),
                "status": step.get("status"),
                "reason_code": step.get("reason_code") or "UNKNOWN",
                "error": str(step.get("error") or "")[:300],
                "attempt": step.get("attempt"),
                "agent": step.get("agent"),
                "repairable": step.get("status") in adaptive.REPAIRABLE and
                              str(step.get("reason_code")) not in adaptive.NO_AUTO_REPLAY_REASONS,
            })

    division = []
    for s in steps:
        agent = s.get("agent")
        if agent == "local":
            model_label = "Local 确定性"
        elif s.get("model"):
            model_label = s.get("model")
        elif agent == "doubao":
            model_label = "豆包客户端默认"
        else:
            model_label = (s.get("metrics") or {}).get("model_observed") or "UNKNOWN"
        division.append({
            "step_id": s.get("step_id"),
            "title": s.get("title"),
            "role": s.get("role"),
            "agent": agent,
            "model": model_label,
            "model_observed": (s.get("metrics") or {}).get("model_observed", "UNKNOWN"),
            "status": s.get("status"),
            "counts_as_model_call": (agent in ("antigravity", "doubao", "opencode", "workbuddy")),
        })

    counts = {}
    for step in steps:
        counts[step.get("status")] = counts.get(step.get("status"), 0) + 1
    artifacts = _artifact_items(project, state)
    verified = [a for a in artifacts if a["verified"]]
    missing = [a for a in artifacts if not a["exists"]]

    telemetry_doc = telemetry.project_snapshot(state)
    execution = adaptive.collect(project)
    mem = memory.summary(project)
    resume = sessions.resume(project)

    next_actions = _next_actions(state, draft, process, errors, artifacts)
    elapsed = _elapsed(state)

    return {
        "schema": "agenthub.v14.home/1",
        "project": projects._rel(project),
        "abs_project": str(project),
        "display_name": (wb._registry_entry(projects._rel(project)) or {}).get("display_name") or project.name,
        "goal": state.get("goal", ""),
        "mode": {"id": mode_key, "label": spec["label"], "tagline": spec["tagline"],
                 "limits": modes.limits(mode_key)},
        "counts": {**counts, "total": len(steps)},
        "progress": _progress(counts, len(steps)),
        "running": {
            "steps": [{"step_id": s.get("step_id"), "title": s.get("title"),
                       "agent": s.get("agent"), "started_at": s.get("started_at"),
                       "attempt": s.get("attempt")} for s in running],
            "process": process,
            "active": bool(running) or bool(process.get("running")),
        },
        "division": division,
        "errors": errors,
        "artifacts": {"count": len(artifacts), "verified": len(verified),
                      "missing": len(missing), "items": artifacts[:20],
                      "tests": _test_summary(project)},
        "next": next_actions,
        "quota": {
            "budget": state.get("budget", {}),
            "quota": "UNKNOWN",
            "price": "UNKNOWN",
            "paid_overage_enabled": False,
            "telemetry": telemetry_doc,
            "note": "剩余额度与价格没有可验证来源时保持 UNKNOWN；预算只是本项目的启动次数上限。",
        },
        "stats": {
            "elapsed_seconds": elapsed,
            "repairs": (execution.get("latest") or {}).get("repairs_total", 0) if execution.get("exists") else 0,
            "execution_runs": len(execution.get("history") or []),
            "model_requests": telemetry_doc.get("model_requests"),
            "local_launches": telemetry_doc.get("local_launches"),
            "memory_records": mem.get("count"),
            "sessions": len(sessions.list_sessions(project, limit=50)["sessions"]),
            "updated_at": state.get("updated_at"),
        },
        "plan": ({
            "exists": True, "id": draft.get("id"), "mode": draft.get("mode"),
            "source": draft.get("source"), "revision": draft.get("revision"),
            "applied": draft.get("applied", False), "step_count": len(draft.get("steps") or []),
            "upstream_status": (draft.get("upstream") or {}).get("status"),
        } if draft else {"exists": False}),
        "memory": mem,
        "sessions": resume,
        "adapters": {
            "planner": planner.upstream_probe(),
            "memory": memory.upstream_probe(),
            "adaptive": adaptive.upstream_probe(),
        },
        "events": _tail(project / STATE_NAME / "events.jsonl", 12),
        "note": "首页所有数字都来自 state.json / 进程记录 / telemetry；没有第二套任务状态。",
    }


def _progress(counts: dict, total: int) -> dict:
    completed = counts.get("COMPLETED", 0)
    return {"completed": completed, "total": total,
            "percent": round(100.0 * completed / total, 1) if total else 0.0}


def _test_summary(project: Path) -> dict:
    path = project / "results" / "test_results.json"
    if not path.is_file():
        return {"exists": False, "status": "UNKNOWN"}
    try:
        doc = __import__("json").loads(path.read_text(encoding="utf-8-sig"))
    except ValueError:
        return {"exists": False, "status": "UNREADABLE"}
    return {"exists": True, "status": doc.get("status", "UNKNOWN"),
            "exit_code": doc.get("exit_code"), "ran_line": doc.get("ran_line", "")}


def _elapsed(state: dict):
    started = state.get("created_at")
    if not started:
        return "UNKNOWN"
    try:
        return round((datetime.now(timezone.utc) -
                      datetime.fromisoformat(started)).total_seconds(), 1)
    except ValueError:
        return "UNKNOWN"


def _next_actions(state, draft, process, errors, artifacts) -> list[dict]:
    actions = []
    steps = state.get("steps") or []
    running = [s for s in steps if s.get("status") == "RUNNING"]
    if draft and not draft.get("applied"):
        actions.append({"kind": "APPLY_PLAN", "label": "应用计划",
                        "detail": "已有一份未应用的计划草稿（%d 步），确认后写入任务 DAG。" % len(draft.get("steps") or [])})
    if running or process.get("running"):
        actions.append({"kind": "WAIT_RUN", "label": "等待运行结束",
                        "detail": "%d 个步骤正在执行；可在运行页查看实时日志。" % max(len(running), 1)})
        return actions
    repairable = [e for e in errors if e["repairable"]]
    if repairable:
        actions.append({"kind": "AUTO_REPAIR", "label": "自动修复",
                        "detail": "有 %d 个失败步骤可在 %s 模式下自动重试（最多 %d 轮）。" % (
                            len(repairable), modes.state_mode(state),
                            modes.limits(modes.state_mode(state))["max_repair_rounds"])})
    manual = [e for e in errors if not e["repairable"]]
    if manual:
        actions.append({"kind": "MANUAL_FIX", "label": "需要人工处理",
                        "detail": "%s 等失败原因不自动重试，需要人工确认或显式修复。" % ", ".join(
                            sorted({e["reason_code"] for e in manual})[:3])})
    pending = [s for s in steps if s.get("status") == "PENDING"]
    if pending and not errors:
        actions.append({"kind": "RUN", "label": "开始执行",
                        "detail": "还有 %d 个待执行步骤。" % len(pending)})
    review = state.get("review", {}).get("status")
    if review == "REVIEW_REQUIRED":
        actions.append({"kind": "REVIEW", "label": "等待审查结论",
                        "detail": "所有步骤已完成，审查门待绑定真实 evidence。"})
    if review in ("ACCEPTED", "REJECTED"):
        actions.append({"kind": "DELIVER", "label": "查看交付",
                        "detail": "审查结论为 %s；可查看 results/FINAL_DELIVERY.md 与产物清单。" % review})
    if not actions and artifacts:
        actions.append({"kind": "DONE", "label": "已完成",
                        "detail": "没有待执行动作；可以开始下一个项目。"})
    if not actions:
        actions.append({"kind": "PLAN", "label": "描述目标",
                        "detail": "还没有可执行计划；在对话区描述目标即可生成计划。"})
    return actions


def overview() -> dict:
    wb = projects._workbench()
    listed = wb.list_projects()
    items = []
    for item in listed.get("projects") or []:
        entry = dict(item)
        try:
            state = core.load_state(_runtime.resolve(item["path"]))
            entry["mode"] = modes.state_mode(state)
            entry["mode_label"] = modes.get(entry["mode"])["label"]
        except (OSError, FileNotFoundError, ValueError):
            entry["mode"] = "UNKNOWN"
            entry["mode_label"] = "UNKNOWN"
        items.append(entry)
    parallel = projects.parallel_state()
    return {"schema": "agenthub.v14.overview/1", "projects": items,
            "total": len(items), "parallel": parallel,
            "adapters": {"planner": planner.upstream_probe(),
                         "memory": memory.upstream_probe(),
                         "adaptive": adaptive.upstream_probe()},
            "note": "项目状态来自各自 state.json；超过并行上限时面板会拒绝再启动。"}
