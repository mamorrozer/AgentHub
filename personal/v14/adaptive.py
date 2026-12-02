"""AgentHub V1.4 · 自适应执行（TASK42 集成位）。

做的事只有三件：跑、看失败、按模式允许的次数修。

  * 跑：调用唯一的调度器 ``personal.core.dispatch``。
  * 看：从 state.json 读取 FAILED / BLOCKED / UNCERTAIN。
  * 修：只对 FAILED / BLOCKED 打开新 attempt（UNCERTAIN 永不自动重放，
    预算耗尽与桥接异常也不自动重试），修复提示会带上真实失败证据与项目记忆。

上游接管：TASK42 成果打进发行包自己的 ``upstream/adaptive_execution``
（可用 ``AGENTHUB_ADAPTIVE_DIR`` 覆盖），若存在
``v14_adaptive.py`` 且暴露 ``plan_repairs(context)``，则由上游给出修复建议；
建议仍需通过本地校验（step 存在、提示非空、Agent 合法），不合格就回落本地策略。
"""

from __future__ import annotations

import importlib.util
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from personal import core
from personal.v14 import DEFAULT_UPSTREAM_ROOT, memory, modes, sessions

SCHEMA = "agenthub.v14.execution/1"
STATE_NAME = ".agenthub_personal"
REPAIRABLE = ("FAILED", "BLOCKED")
NO_AUTO_REPLAY_REASONS = ("LAUNCH_BUDGET_EXHAUSTED", "BRIDGE_ERROR", "CLIENT_BLOCKED")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def execution_path(project) -> Path:
    return Path(project).resolve() / "results" / "v14_execution.json"


# --------------------------------------------------------------------------
# 上游探测
# --------------------------------------------------------------------------
def upstream_dir() -> Path:
    env = os.environ.get("AGENTHUB_ADAPTIVE_DIR", "").strip().strip('"')
    if env:
        return Path(env)
    return Path(DEFAULT_UPSTREAM_ROOT) / "adaptive_execution"


def _load_upstream():
    root = upstream_dir()
    for name in ("v14_adaptive.py", "adaptive.py"):
        entry = root / name
        if entry.is_file():
            try:
                spec = importlib.util.spec_from_file_location("agenthub_v14_upstream_adaptive", str(entry))
                if spec and spec.loader:
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    if callable(getattr(module, "plan_repairs", None)):
                        return module
            except Exception:  # noqa: BLE001
                return None
    return None


def upstream_probe() -> dict:
    root = upstream_dir()
    module = _load_upstream()
    status = "UPSTREAM_PENDING"
    detail = "未检测到 TASK42 成果，使用本地自适应修复策略"
    if root.is_dir() and any(root.iterdir()):
        status = "UPSTREAM_PRESENT_NO_ENTRY" if module is None else "UPSTREAM_IN_USE"
        detail = "自适应目录存在但没有 plan_repairs 入口" if module is None else "已接管 %s" % root
    return {"component": "adaptive_execution", "task": "TASK42", "dir": str(root),
            "exists": root.is_dir(), "status": status, "detail": detail}


# --------------------------------------------------------------------------
# 失败识别与修复提示
# --------------------------------------------------------------------------
def failures(state: dict) -> list[dict]:
    items = []
    for step in state.get("steps") or []:
        if step.get("status") in REPAIRABLE:
            items.append(step)
    return items


def uncertain_steps(state: dict) -> list[dict]:
    return [s for s in state.get("steps") or [] if s.get("status") == "UNCERTAIN"]


def _step_log_tail(project: Path, step: dict, limit: int = 18) -> str:
    log = project / "runs" / str(step.get("step_id")) / "bridge.log"
    if log.is_file():
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-limit:])
    events = project / STATE_NAME / "events.jsonl"
    if not events.is_file():
        return ""
    keep = []
    for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
        if step.get("step_id") in line:
            try:
                doc = json.loads(line)
            except ValueError:
                continue
            keep.append("%s %s %s" % (doc.get("kind"), doc.get("status", ""), doc.get("reason_code", "")))
    return "\n".join(keep[-limit:])


def build_repair_prompt(project, step: dict, mode: str) -> str:
    query = step.get("reason_code") or step.get("error") or ""
    lessons = memory.recall(project, query, kinds=["lesson", "error"], limit=5).get("records") or []
    if not lessons:
        # 没有命中词时补上该项目最新的一般性教训，避免修复提示丢掉历史经验。
        lessons = memory.recall(project, "", kinds=["lesson", "error"], limit=5).get("records") or []
    lines = [
        "这是 AgentHub 自动修复的第 %d 次尝试，针对步骤 %s（%s）。" % (
            int(step.get("attempt") or 0) + 1, step.get("step_id"), step.get("title")),
        "上一次失败原因：%s" % (step.get("reason_code") or "UNKNOWN"),
        "错误信息：%s" % (str(step.get("error") or "")[:600] or "（无）"),
        "产物要求：%s" % ", ".join(step.get("expected_artifacts") or []),
        "修复要求：",
        "- 只修正确实导致失败的问题，产物仍然只能写到上面列出的路径。",
        "- 不允许通过删除、跳过或弱化测试来让结果变绿。",
        "- 如果失败是因为产物缺失，必须真正生成补齐。",
    ]
    tail = _step_log_tail(Path(project).resolve(), step)
    if tail:
        lines += ["失败证据（最近事件/日志）：", tail]
    if lessons:
        lines += ["项目记忆中的相关教训："] + ["- " + str(r.get("text"))[:220] for r in lessons]
    lines += ["目标：%s" % core.load_state(Path(project)).get("goal", ""),
              "执行模式：%s" % modes.get(mode)["label"]]
    return "\n".join(lines)


def _repair_target(step: dict, mode: str) -> dict:
    """同一个 Agent 优先；只有当失败来自模型能力不足时才在允许范围内升级模型。"""
    agent = str(step.get("agent") or "local")
    model = str(step.get("model") or "")
    reason = str(step.get("reason_code") or "")
    if agent == "antigravity" and mode != "fast" and reason in (
            "ARTIFACT_MISSING", "TESTS_FAILED", "IMPORT_CHECK_FAILED", "REVIEW_REJECTED"):
        model = "gemini-4-hydrogen-high" if mode == "balanced" else "gemini-4-neon-high"
    if agent == "antigravity" and mode == "fast":
        agent, model = "doubao", ""
    return {"agent": agent, "model": model or ""}


def _upstream_repairs(project, state: dict, mode: str, failed: list[dict]):
    module = _load_upstream()
    if module is None:
        return None
    try:
        raw = module.plan_repairs({
            "mode": mode,
            "goal": state.get("goal", ""),
            "steps": [{k: s.get(k) for k in ("step_id", "title", "status", "reason_code",
                                             "error", "attempt", "agent", "model",
                                             "expected_artifacts")} for s in state.get("steps") or []],
            "failed": [s.get("step_id") for s in failed],
            "limits": modes.limits(mode),
        })
        if not isinstance(raw, dict) or not isinstance(raw.get("repairs"), list):
            return None
        known = {s.get("step_id") for s in state.get("steps") or []}
        valid = []
        for item in raw["repairs"]:
            if not isinstance(item, dict):
                continue
            if item.get("step_id") not in known:
                continue
            if not str(item.get("prompt") or "").strip():
                continue
            agent = str(item.get("agent") or "").strip()
            if agent and not modes.agent_allowed(mode, agent):
                continue
            valid.append(item)
        return valid or None
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------
# 运行
# --------------------------------------------------------------------------
def run(project, mode: str = "", max_rounds: int | None = None, session_id: str = "",
        wait: bool = True) -> dict:
    project = Path(project).resolve()
    state = core.load_state(project)
    mode_key = modes.normalize(mode or modes.state_mode(state))
    limits = modes.limits(mode_key)
    rounds_allowed = limits["max_repair_rounds"] if max_rounds is None else max(0, int(max_rounds))

    started = _now()
    rounds = []
    dispatch_result = core.dispatch(project)
    rounds.append({"round": 0, "kind": "DISPATCH", "outcome": dispatch_result})
    core.append_event(project, {"kind": "V14_EXECUTION_START", "mode": mode_key,
                                "max_repair_rounds": rounds_allowed})

    manual = []
    repairs_total = 0
    memhook = memory.hook_for(project)
    for index in range(1, rounds_allowed + 1):
        state = core.load_state(project)
        failed = failures(state)
        if not failed:
            break
        repairable, skipped = [], []
        for step in failed:
            if str(step.get("reason_code")) in NO_AUTO_REPLAY_REASONS:
                skipped.append({"step_id": step.get("step_id"),
                                "reason_code": step.get("reason_code"),
                                "note": "该失败原因不自动重试"})
            else:
                repairable.append(step)
        if not repairable:
            manual.extend(skipped)
            break

        proposals = _upstream_repairs(project, state, mode_key, repairable) or []
        source = "TASK42_ADAPTIVE" if proposals else "LOCAL_ADAPTIVE"
        applied = []
        for step in repairable:
            proposal = next((p for p in proposals if p.get("step_id") == step.get("step_id")), None)
            prompt = (proposal or {}).get("prompt") or build_repair_prompt(project, step, mode_key)
            target = _repair_target(step, mode_key)
            if proposal and proposal.get("agent"):
                target["agent"] = proposal["agent"]
            if proposal and proposal.get("model") is not None:
                target["model"] = proposal.get("model") or ""
            try:
                result = core.repair_step(project, step["step_id"], prompt=prompt,
                                          agent=target["agent"], model=target["model"] or None,
                                          note="V1.4 自动修复第 %d 轮（%s）" % (index, source))
                applied.append({"step_id": step["step_id"], "reason_code": step.get("reason_code"),
                                "agent": target["agent"], "model": target["model"],
                                "prompt_head": prompt[:200], **result})
                repairs_total += 1
                # 并行 Worker 的记忆条目只入队；主线在本轮结束后统一加锁落盘。
                memhook.enqueue("lesson",
                                "%s 失败（%s）后自动修复：%s" % (
                                    step.get("step_id"), step.get("reason_code"),
                                    str(step.get("error") or "")[:160]),
                                meta={"round": index, "agent": target["agent"]})
            except Exception as exc:  # noqa: BLE001
                applied.append({"step_id": step.get("step_id"), "error": str(exc)})
        core.append_event(project, {"kind": "V14_AUTO_REPAIR_ROUND", "round": index,
                                    "source": source, "steps": [a.get("step_id") for a in applied]})
        outcome = core.dispatch(project)
        rounds.append({"round": index, "kind": "REPAIR", "source": source,
                       "repairs": applied, "skipped": skipped, "outcome": outcome})
        if outcome.get("status") in ("COMPLETED",):
            break

    state = core.load_state(project)
    manual.extend({"step_id": s.get("step_id"), "status": s.get("status"),
                   "reason_code": s.get("reason_code"), "error": str(s.get("error") or "")[:200]}
                  for s in uncertain_steps(state))
    pending = [{"step_id": s.get("step_id"), "status": s.get("status"),
                "reason_code": s.get("reason_code"), "error": str(s.get("error") or "")[:200]}
               for s in failures(state)]
    review_bound = _bind_review(project)
    try:
        memhook.flush()  # 主线统一写入：一次加锁，避免多 Worker 后写覆盖先写
    except Exception:  # noqa: BLE001 - 记忆写入失败不改变执行结论
        pass
    state = core.load_state(project)  # 绑定审查后会写回 state，这里重新读取再算结论

    finished = _now()
    counts = _counts(state)
    review_status = state.get("review", {}).get("status")
    if counts.get("COMPLETED") == counts.get("total"):
        run_status = ("COMPLETED" if review_status in ("ACCEPTED", "REJECTED", "NOT_REQUIRED")
                      else "COMPLETED_REVIEW_REQUIRED")
    else:
        run_status = "PARTIAL"
    record = {
        "schema": SCHEMA,
        "mode": mode_key,
        "mode_label": modes.get(mode_key)["label"],
        "limits": limits,
        "max_repair_rounds": rounds_allowed,
        "started_at": started,
        "finished_at": finished,
        "rounds": rounds,
        "repairs_total": repairs_total,
        "pending_failures": pending,
        "needs_manual": manual,
        "review_binding": review_bound,
        "status": run_status,
        "review_status": review_status,
        "step_counts": counts,
        "upstream": upstream_probe(),
    }
    _save(project, record)
    core.append_event(project, {"kind": "V14_EXECUTION_SUMMARY", "mode": mode_key,
                                "repairs": repairs_total, "pending": len(pending),
                                "review": record["status"]})

    if session_id:
        try:
            sessions.append(project, session_id, "system",
                            "执行结束：%s 模式，修复 %d 轮，剩余失败 %d 个。" % (
                                modes.get(mode_key)["label"], repairs_total, len(pending)),
                            kind="run", meta={"run_id": record.get("finished_at", "")})
        except FileNotFoundError:
            pass
    return record


def _counts(state: dict) -> dict:
    counts = {}
    for step in state.get("steps") or []:
        key = str(step.get("status") or "UNKNOWN")
        counts[key] = counts.get(key, 0) + 1
    counts["total"] = len(state.get("steps") or [])
    return counts


def _bind_review(project) -> dict:
    """所有步骤完成后，把真实 review.json 的结论绑定到审查门（证据哈希由 core 校验）。"""
    state = core.load_state(project)
    if any(s.get("status") != "COMPLETED" for s in state.get("steps") or []):
        return {"bound": False, "reason": "仍有未完成步骤"}
    if state.get("review", {}).get("status") not in ("REVIEW_REQUIRED", "PENDING"):
        return {"bound": False, "reason": "review=%s" % state.get("review", {}).get("status")}
    evidence = Path(project).resolve() / "results" / "review.json"
    if not evidence.is_file():
        return {"bound": False, "reason": "缺少 results/review.json"}
    try:
        doc = json.loads(evidence.read_text(encoding="utf-8-sig"))
        conclusion = (doc.get("review") or {}).get("conclusion")
        if conclusion not in ("ACCEPTED", "REJECTED"):
            return {"bound": False, "reason": "结论不是 ACCEPTED/REJECTED"}
        result = core.apply_review(Path(project), conclusion, evidence)
        core.append_event(Path(project), {"kind": "V14_AUTO_REVIEW_BIND", "conclusion": conclusion,
                                          "evidence": "results/review.json"})
        return {"bound": True, "conclusion": conclusion, "result": result}
    except Exception as exc:  # noqa: BLE001
        return {"bound": False, "reason": "%s: %s" % (type(exc).__name__, exc)}


def _save(project, record: dict) -> None:
    path = execution_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    history = []
    if path.is_file():
        try:
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
            history = doc.get("history") or []
        except (OSError, ValueError):
            history = []
    history.append({k: record[k] for k in ("mode", "started_at", "finished_at", "repairs_total",
                                           "status", "step_counts")})
    doc = dict(record)
    doc["history"] = history[-20:]
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(path))


def collect(project) -> dict:
    path = execution_path(Path(project).resolve())
    if not path.is_file():
        return {"exists": False, "latest": None, "history": []}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"exists": False, "latest": None, "history": []}
    doc["exists"] = True
    doc["history"] = doc.get("history") or []
    doc["latest"] = {k: v for k, v in doc.items()
                     if k not in ("history", "rounds", "exists", "latest")}
    return doc
