"""AgentHub V1.4 · 自然语言 → 任务 DAG 的规划层（TASK40 集成位）。

这一层的职责只有一件：把用户的一句话目标，变成 ``personal.core.build_steps``
可以接受的任务规格列表。它**不执行**任何步骤，也不写 state。

上游接管
--------
TASK40 的成果打进发行包自己的 ``upstream/planner``（可用
``AGENTHUB_PLANNER_DIR`` 覆盖），只要目录里有
``v14_plan.py`` 并暴露 ``plan(goal, context) -> dict``，本模块就会自动改用上游结果；
否则使用下面的本地确定性规划器，并在返回值里标明 ``UPSTREAM_PENDING``。

无论哪种来源，规划结果都要过同一套校验（相对产物路径、依赖存在、无环、角色合法），
不合格就降级为本地计划，不会把半成品计划交给调度器。
"""

from __future__ import annotations

import importlib.util
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from personal import routing
from personal.v14 import DEFAULT_UPSTREAM_ROOT, modes

SCHEMA = "agenthub.v14.plan-draft/1"
VALID_ROLES = ("requirements", "implement", "tests", "verify", "review", "summarize",
               "repair", "asset_verify", "complex_coding", "test_authoring",
               "analyze", "import_audit")


# --------------------------------------------------------------------------
# 上游探测
# --------------------------------------------------------------------------
def upstream_dir() -> Path:
    env = os.environ.get("AGENTHUB_PLANNER_DIR", "").strip().strip('"')
    if env:
        return Path(env)
    return Path(DEFAULT_UPSTREAM_ROOT) / "planner"


def upstream_probe() -> dict:
    """只做只读探测：目录在不在、入口文件在不在、能不能导入。"""
    root = upstream_dir()
    result = {
        "component": "planner",
        "task": "TASK40",
        "dir": str(root),
        "exists": root.is_dir(),
        "status": "UPSTREAM_PENDING",
        "entry": "",
        "version": "",
        "detail": "未检测到 TASK40 成果，使用本地确定性规划器",
        "files": [],
    }
    if not root.is_dir():
        return result
    files = sorted(p.name for p in root.iterdir() if p.is_file())[:40]
    result["files"] = files
    entry = None
    for name in ("v14_plan.py", "planner.py", "plan.py"):
        if (root / name).is_file():
            entry = root / name
            break
    manifest = root / "manifest.json"
    if manifest.is_file():
        try:
            import json
            doc = json.loads(manifest.read_text(encoding="utf-8-sig"))
            result["version"] = str(doc.get("version") or doc.get("task") or "")
        except (OSError, ValueError):
            pass
    if entry is None:
        result["status"] = "UPSTREAM_PRESENT_NO_ENTRY"
        result["detail"] = "目录存在但缺少 v14_plan.py / planner.py 入口，仍用本地规划器"
        return result
    result["entry"] = str(entry)
    fn = _load_entry(entry)
    if fn is None:
        result["status"] = "UPSTREAM_ENTRY_INVALID"
        result["detail"] = "%s 无法导入或没有 plan(goal, context)" % entry.name
        return result
    result["status"] = "UPSTREAM_AVAILABLE"
    result["detail"] = "已发现 %s 的 plan(goal, context)" % entry.name
    return result


def _load_module(entry: Path):
    """导入上游入口模块本身（兼容调用需要它的内部函数）。"""
    try:
        spec = importlib.util.spec_from_file_location("agenthub_v14_upstream_planner", str(entry))
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # 只导入，不执行任何业务动作
        return module
    except Exception:  # noqa: BLE001 - 上游不可控，任何异常都视为不可用
        return None


def _load_entry(entry: Path):
    module = _load_module(entry)
    if module is None:
        return None
    fn = getattr(module, "plan", None)
    return fn if callable(fn) else None


def _compat_upstream_plan(module, goal: str, context: dict):
    """按上游自己的函数重放它的规划流程（修正其关键字不一致）。

    TASK40 的 ``v14_plan.py`` 调用 ``analyze_requirements(goal, index=...)``，
    而 ``agenthub_planner.analyzer`` 的形参名是 ``project_index``，
    于是直接调用会 TypeError。这里不改上游仓库，只在适配层按正确签名复用
    它自己的 scanner / analyzer / heuristic planner，产出结构与它一致。
    """
    proj = str(context.get("project") or "").strip()
    if not proj or not Path(proj).is_dir():
        return None, "上游需要已存在的工程目录才能扫描，本次按本地规划器处理"
    index = module.scan_project(Path(proj).resolve())
    analysis = module.analyze_requirements(goal, project_index=index)
    constraints = list(context.get("constraints") or [])
    if constraints:
        analysis["constraints"] = list(dict.fromkeys(constraints + list(analysis.get("constraints") or [])))
    matched = module.match_workflow(goal, project_index=index, analysis=analysis)
    mode = str(context.get("mode") or "balanced")
    raw_tasks, delta = module._build_adaptive_heuristic_plan(
        project_dir=Path(proj).resolve(), goal=goal, index=index, analysis=analysis,
        matched=matched, prefer_executable_agents=(mode != "fast"))
    steps = []
    for task in raw_tasks:
        role = module._normalize_role(task.get("role", "implement"))
        agent = str(task.get("agent") or "local").strip()
        model = str(task.get("model") or "").strip()
        if mode == "fast":
            if agent == "antigravity":
                agent, model = "doubao", ""
            if model and ("neon" in model or "claude" in model or "opus" in model):
                model = ""
        elif mode == "balanced" and "opus" in model:
            model = "gemini-4-neon-high"
        artifacts = [module._safe_rel(a) for a in (task.get("expected_artifacts") or []) if str(a).strip()]
        if not artifacts:
            artifacts = ["results/%s_output.json" % str(task["step_id"]).lower()]
        step = {
            "step_id": str(task["step_id"]),
            "title": str(task.get("title") or task["step_id"]),
            "role": role,
            "agent": agent,
            "task_type": str(task.get("task_type") or "simple_implementation"),
            "expected_artifacts": artifacts,
            "depends_on": list(task.get("depends_on") or []),
            "prompt": str(task.get("prompt") or goal),
        }
        if model:
            step["model"] = model
        if task.get("routing_profile"):
            step["routing_profile"] = task["routing_profile"]
        steps.append(step)
    notes = ["TASK40 兼容调用：matched=%s(score=%s)，delta=+%d/-%d" % (
        (matched or {}).get("template_id"), (matched or {}).get("score"),
        len((delta or {}).get("added") or []), len((delta or {}).get("removed") or []))]
    return {"steps": steps, "notes": notes, "analysis": analysis, "matched": matched}, ""


# --------------------------------------------------------------------------
# 目标解析（本地确定性）
# --------------------------------------------------------------------------
_PY_FILE = re.compile(r"([A-Za-z_][A-Za-z0-9_\-]*)\s*\.py")
_CONSTRAINT_HINTS = ("约束", "必须", "不要", "禁止", "限制", "只能", "不得", "要求")


def parse_goal(text: str) -> dict:
    """把一句话目标拆成：目标、约束、期望产物、工程类型。

    规则（保持确定性，不做语义猜测）：
      1. 出现「约束：」「要求：」就把后半段整段当约束，按逗号/分号/句号切分；
      2. 没有显式段落时，以「不要/禁止/必须/只能/不得」开头的短句记为约束；
      3. 其余内容合并为目标。
    """
    raw = str(text or "").strip()
    constraints: list[str] = []
    goal_part = raw
    marker = re.search(r"[；;。\n]?\s*(约束|要求|限制)[:：]", raw)
    if marker:
        goal_part = raw[:marker.start()].strip("；;。 ，,")
        tail = raw[marker.end():]
        constraints = [c.strip(" －-") for c in re.split(r"[，,；;。\n]+", tail) if c.strip()]

    lines = [ln.strip() for ln in goal_part.splitlines() if ln.strip()]
    goal_lines = []
    for line in lines:
        body = line.lstrip("-*# ").strip()
        if not body:
            continue
        if not marker and len(body) <= 120 and body.startswith(("不要", "禁止", "必须", "只能", "不得")):
            constraints.append(body)
        else:
            goal_lines.append(body)
    goal = " ".join(goal_lines).strip() or (raw if not constraints else "")
    constraints = list(dict.fromkeys(constraints))
    if not goal:
        goal = re.split(r"[；;。\n]?\s*(约束|要求|限制)[:：]", raw)[0].strip() or raw

    kind = "python"
    lowered = (goal + " " + " ".join(constraints)).lower()
    if any(k in lowered for k in ("html", "网页", "页面", "前端", "css")):
        kind = "web"
    elif any(k in lowered for k in ("文档", "报告", "手册", "readme", "markdown", "说明书")):
        kind = "doc"

    module = ""
    match = _PY_FILE.search(goal)
    if match:
        module = match.group(1)
    if kind == "web":
        module = module or "index"
    elif kind == "doc":
        module = module or "delivery"
    else:
        module = module or "app"
    module = module.replace("-", "_")

    complex_task = any(marker_word in lowered for marker_word in
                       ("重构", "多文件", "架构", "算法", "并发", "协议", "状态机",
                        "性能", "嵌入式", "迁移", "refactor", "architecture"))
    return {"goal": goal, "constraints": constraints, "kind": kind,
            "module": module, "complex": complex_task, "raw_lines": lines}


def _artifacts_for(parsed: dict) -> dict:
    kind = parsed["kind"]
    module = parsed["module"]
    if kind == "web":
        return {"impl": "src/index.html", "test": "tests/test_%s.py" % module,
                "doc": "docs/%s.md" % module}
    if kind == "doc":
        return {"impl": "docs/%s.md" % module, "test": "tests/test_%s.py" % module,
                "doc": "docs/%s.md" % module}
    return {"impl": "src/%s.py" % module, "test": "tests/test_%s.py" % module,
            "doc": "docs/%s.md" % module}


def _walk_step(parsed: dict, artifacts: dict) -> dict:
    module = parsed["module"]
    if parsed["kind"] == "web":
        body = ("请打开并检查 src/index.html：包含页面骨架、语义化标签与至少一个可交互元素；"
                "不引入外部网络依赖（不得引用 http/https 资源）。")
    elif parsed["kind"] == "doc":
        body = ("请检查 docs/%s.md：包含目标、使用说明、验收命令与限制说明；"
                "不得编造未发生的运行结果。" % module)
    else:
        body = ("请检查 src/%s.py：可被 `import %s` 导入，对外接口与目标一致，"
                "无副作用、无网络访问、标准库优先。" % (module, module))
    return body


def _constraints_block(constraints) -> str:
    if not constraints:
        return ""
    return "约束（必须满足）：\n" + "\n".join("- " + c for c in constraints) + "\n"


def _steps_for(parsed: dict, mode: str, attachments) -> list[dict]:
    """按模式生成 5~7 个步骤；step_id 沿用 STEP-0x 约定以兼容 V1.3 审查门。"""
    spec = modes.get(mode)
    art = _artifacts_for(parsed)
    constraints = parsed["constraints"]
    goal = parsed["goal"]
    task_type = "complex_implementation" if parsed["complex"] else "simple_implementation"
    model = ""
    if spec["default_implement_agent"] == "antigravity":
        model = "gemini-4-neon-high" if (parsed["complex"] or mode == "deep") else "gemini-4-hydrogen-medium"

    attachment_note = ""
    if attachments:
        attachment_note = ("项目已附带材料：%s。先读取 inputs/attachments/ 下的文件，"
                           "不要凭空假设材料内容。" % ", ".join(str(a.get("name") or a.get("path")) for a in attachments))

    steps: list[dict] = [
        {
            "step_id": "STEP-01",
            "title": "需求与验收契约",
            "role": "requirements",
            "agent": "local",
            "task_type": "requirements",
            "expected_artifacts": ["inputs/requirements.json"],
            "depends_on": [],
            "prompt": "读取 inputs/goal.md、inputs/constraints.md 与 inputs/attachments/ 下的材料，"
                      "输出结构化需求与可执行验收条件。" + (attachment_note or ""),
        },
        {
            "step_id": "STEP-02",
            "title": "实现 %s" % art["impl"],
            "role": "implement",
            "agent": spec["default_implement_agent"],
            "task_type": task_type,
            "model": model,
            "expected_artifacts": [art["impl"]],
            "depends_on": ["STEP-01"],
            "prompt": ("总体目标：%s\n%s产物：%s\n"
                       "只写这一个文件，不要写测试、不要修改其他文件。\n"
                       "完成后必须能在项目根目录被真实测试验证。\n%s" % (
                           goal, _constraints_block(constraints), art["impl"],
                           _walk_step(parsed, art))),
        },
        {
            "step_id": "STEP-03",
            "title": "编写 %s" % art["test"],
            "role": "tests",
            "agent": spec["default_test_agent"],
            "task_type": "test_authoring",
            "expected_artifacts": [art["test"]],
            "depends_on": ["STEP-01"],
            "prompt": ("总体目标：%s\n被验证产物：%s（由其他步骤生成，可能尚不存在）\n%s"
                       "写出 %s：使用标准库 unittest，覆盖正常、边界、异常三类路径；"
                       "只写这一个文件，不要实现被测功能本身。\n" % (
                           goal, art["impl"], _constraints_block(constraints), art["test"])),
        },
        {
            "step_id": "STEP-04",
            "title": "本地真实执行测试",
            "role": "verify",
            "agent": "local",
            "task_type": "deterministic",
            "expected_artifacts": ["results/test_results.json", "results/test_stdout.log",
                                   "results/test_stderr.log"],
            "depends_on": ["STEP-02", "STEP-03"],
            "prompt": "在项目目录真实执行 `python -m unittest discover -s tests -v`，"
                      "记录退出码、Ran 行与日志 SHA-256；失败时如实返回 REJECTED。",
        },
    ]

    if mode == "fast":
        steps.append({
            "step_id": "STEP-05",
            "title": "本地确定性复核",
            "role": "review",
            "agent": "local",
            "task_type": "deterministic",
            "expected_artifacts": ["results/review.json", "results/review_evidence.json"],
            "depends_on": ["STEP-02", "STEP-04"],
            "prompt": "校验产物存在性、SHA-256 绑定与真实测试退出码，给出 ACCEPTED/REJECTED。",
        })
        review_ids = ["STEP-05"]
    else:
        steps.append({
            "step_id": "STEP-05",
            "title": "本地确定性复核",
            "role": "review",
            "agent": "local",
            "task_type": "deterministic",
            "expected_artifacts": ["results/review.json", "results/review_evidence.json"],
            "depends_on": ["STEP-02", "STEP-04"],
            "prompt": "校验产物存在性、SHA-256 绑定与真实测试退出码，给出 ACCEPTED/REJECTED。",
        })
        steps.append({
            "step_id": "STEP-05B",
            "title": "跨模型独立审查",
            "role": "review",
            "agent": "antigravity",
            "task_type": "code_review",
            "model": "claude-sonnet-5-5-medium",
            "routing_profile": "independent_review",
            "expected_artifacts": ["results/independent_review.md"],
            "depends_on": ["STEP-02", "STEP-04"],
            "prompt": ("读取 %s、%s 与 results/test_results.json，按严重级别列出真实缺陷与证据；"
                       "结论只能是 PASS 或 FAIL，并注明你实际读到/没读到的内容。\n目标：%s\n%s" % (
                           art["impl"], art["test"], goal, _constraints_block(constraints))),
        })
        review_ids = ["STEP-05", "STEP-05B"]

    steps.append({
        "step_id": "STEP-06",
        "title": "汇总最终交付",
        "role": "summarize",
        "agent": "local",
        "task_type": "deterministic",
        "expected_artifacts": ["results/FINAL_DELIVERY.md"],
        "depends_on": review_ids,
        "prompt": "汇总实际产物、真实测试结果、复核与独立审查结论、未完成项；不把 UNKNOWN 写成成功。",
    })
    return steps


# --------------------------------------------------------------------------
# 已有工程（导入）的审计型计划
# --------------------------------------------------------------------------
def _steps_for_existing(parsed: dict, mode: str, existing: dict) -> list[dict]:
    """导入外部工程时不假装"从零实现"，而是先做事实清点与可运行性核验。"""
    has_tests = bool(existing.get("has_tests"))
    has_manifest = bool(existing.get("has_manifest"))
    steps = [
        {
            "step_id": "STEP-01",
            "title": "需求与验收契约",
            "role": "requirements",
            "agent": "local",
            "task_type": "requirements",
            "expected_artifacts": ["inputs/requirements.json"],
            "depends_on": [],
            "prompt": "读取 inputs/goal.md 与 inputs/constraints.md，把「导入既有工程」的验收标准写清："
                      "哪些是必须清点的事实、哪些是要真实执行的测试。",
        },
        {
            "step_id": "STEP-02",
            "title": "既有工程事实清点",
            "role": "analyze",
            "agent": "local",
            "task_type": "deterministic",
            "expected_artifacts": ["results/project_analysis.json"],
            "depends_on": ["STEP-01"],
            "prompt": "确定性清点目录、扩展名、入口候选、测试文件与 TODO；不生成任何业务代码。",
        },
    ]
    if has_manifest:
        steps.append({
            "step_id": "STEP-03",
            "title": "导入一致性核验",
            "role": "import_audit",
            "agent": "local",
            "task_type": "deterministic",
            "expected_artifacts": ["results/import_audit.json"],
            "depends_on": ["STEP-02"],
            "prompt": "按 inputs/import_manifest.json 复核每个文件的 SHA-256，确认导入没有丢文件、没有改内容。",
        })
    if has_tests:
        steps.append({
            "step_id": "STEP-04",
            "title": "既有测试真实执行",
            "role": "verify",
            "agent": "local",
            "task_type": "deterministic",
            "expected_artifacts": ["results/test_results.json", "results/test_stdout.log",
                                   "results/test_stderr.log"],
            "depends_on": ["STEP-02"],
            "prompt": "在导入工程里真实执行 `python -m unittest discover -s tests -v`，记录退出码与日志。",
        })
        steps.append({
            "step_id": "STEP-05",
            "title": "本地确定性复核",
            "role": "review",
            "agent": "local",
            "task_type": "deterministic",
            "expected_artifacts": ["results/review.json", "results/review_evidence.json"],
            "depends_on": ["STEP-04"],
            "prompt": "校验产物与真实测试退出码，给出 ACCEPTED/REJECTED；不把未执行的检查写成通过。",
        })
        review_ids = ["STEP-05"]
    else:
        review_ids = ["STEP-02"] if not has_manifest else ["STEP-03"]
    steps.append({
        "step_id": "STEP-06",
        "title": "导入结论与交付",
        "role": "summarize",
        "agent": "local",
        "task_type": "deterministic",
        "expected_artifacts": ["results/FINAL_DELIVERY.md"],
        "depends_on": review_ids,
        "prompt": "汇总导入事实、清点结果、测试结论与未验证项；没有测试就明确写「未执行测试」。",
    })
    return steps


# --------------------------------------------------------------------------
# 校验
# --------------------------------------------------------------------------
def _safe_rel(value) -> bool:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        return False
    parts = Path(value).parts
    return not any(part in {"..", ""} for part in parts) and not value.startswith("/")


def validate_steps(steps) -> dict:
    """规划结果必须能直接交给 core.build_steps；这里先做一次同规则的预检。"""
    problems = []
    if not isinstance(steps, list) or not steps:
        return {"ok": False, "problems": ["steps 必须是非空数组"]}
    ids = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            problems.append("第 %d 步不是对象" % (index + 1))
            continue
        sid = str(step.get("step_id") or "").strip()
        if not sid:
            problems.append("第 %d 步缺少 step_id" % (index + 1))
        elif sid in ids:
            problems.append("step_id 重复: %s" % sid)
        else:
            ids.append(sid)
        if str(step.get("role") or "") not in VALID_ROLES:
            problems.append("%s: 角色 %s 不受支持" % (sid, step.get("role")))
        artifacts = step.get("expected_artifacts") or []
        if not artifacts:
            problems.append("%s: expected_artifacts 必须是非空相对 POSIX 路径" % sid)
        else:
            for raw in artifacts:
                if not _safe_rel(raw):
                    problems.append("%s: expected_artifacts 必须是非空相对 POSIX 路径" % sid)
                    break
                text = str(raw).replace("\\", "/")
                if text.startswith("/") or ":" in text or ".." in text.split("/"):
                    problems.append("%s: 产物必须是项目内相对路径，拒绝绝对/越界路径 %s" % (sid, raw))
        deps = step.get("depends_on") or []
        if not isinstance(deps, list) or any(not isinstance(d, str) for d in deps):
            problems.append("%s: depends_on 必须是字符串数组" % sid)
        if "budget" in step and not isinstance(step.get("budget"), dict):
            problems.append("%s: budget 必须是对象" % sid)
        if "timeout_seconds" in step:
            try:
                timeout = int(step.get("timeout_seconds") or 0)
            except (TypeError, ValueError):
                timeout = 0
            if step.get("timeout_seconds") and timeout < 5:
                problems.append("%s: timeout_seconds 必须 >= 5" % sid)
        for field in ("inputs", "acceptance_criteria"):
            if field in step and not isinstance(step.get(field), list):
                problems.append("%s: %s 必须是字符串数组" % (sid, field))
    known = set(ids)
    for step in steps:
        if not isinstance(step, dict):
            continue
        for dep in step.get("depends_on") or []:
            if dep not in known:
                problems.append("%s: 未知依赖 %s" % (step.get("step_id"), dep))
            if dep == step.get("step_id"):
                problems.append("%s: 自依赖" % step.get("step_id"))
    # 环检测
    if not problems:
        indeg = {sid: 0 for sid in ids}
        for step in steps:
            for _ in step.get("depends_on") or []:
                indeg[step["step_id"]] += 1
        queue = [sid for sid, n in indeg.items() if n == 0]
        visited = 0
        while queue:
            sid = queue.pop()
            visited += 1
            for step in steps:
                if sid in (step.get("depends_on") or []):
                    indeg[step["step_id"]] -= 1
                    if indeg[step["step_id"]] == 0:
                        queue.append(step["step_id"])
        if visited != len(ids):
            problems.append("依赖存在环")
    return {"ok": not problems, "problems": problems, "step_count": len(steps)}


# --------------------------------------------------------------------------
# 对外：生成计划（上游优先，本地兜底）
# --------------------------------------------------------------------------
_CODE_EXTS = (".py", ".c", ".h", ".cc", ".cpp", ".js", ".ts", ".tsx", ".jsx",
              ".rs", ".go", ".java", ".cs", ".rb", ".php", ".sh")


def _has_codebase(project) -> bool:
    """判断工程里是否已有真实代码，决定是否值得交给 TASK40 扫描。

    纯新建的空工程（只有 .agenthub_personal 与 inputs）交给本地确定性规划器，
    这样目标里点名的产物路径（如 ``src/journal_stats.py``）不会被模板化的
    上游启发式计划改写；已有代码或已导入工程才让 TASK40 接管扫描与匹配。
    """
    if not project:
        return False
    root = Path(project)
    if not root.is_dir():
        return False
    count = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        parts = set(path.parts)
        if ".agenthub_personal" in parts or ".git" in parts or "__pycache__" in parts:
            continue
        if path.suffix.lower() in _CODE_EXTS:
            count += 1
            if count >= 2:
                return True
    return False


def _required_artifacts(parsed: dict) -> list[str]:
    """目标里点名了具体文件（如 src/journal.py）时，把它作为硬产物契约。"""
    found = re.findall(r"([A-Za-z0-9_\-./]+\.(?:py|html|htm|md|js|ts|c|h|cpp|json|txt))", parsed.get("goal") or "")
    clean = []
    for item in found:
        rel = item.replace("\\", "/").lstrip("./")
        if rel and rel not in clean:
            clean.append(rel)
    return clean


_ACCEPTANCE_BY_ROLE = {
    "requirements": "输出结构化需求与可执行验收条件，覆盖目标中写明的产物路径",
    "implement": "声明的实现产物存在、可导入/可打开，且满足目标与约束",
    "complex_coding": "声明的实现产物存在，关键路径有真实实现，无网络/外部依赖",
    "tests": "测试文件存在，覆盖正常、边界、异常三类路径，可被 unittest 发现",
    "verify": "真实执行测试，记录退出码；退出码非 0 时不得声称通过",
    "review": "给出 ACCEPTED/REJECTED 结论并绑定产物 SHA-256 与测试退出码",
    "summarize": "汇总真实产物、测试结论与未完成项，不把 UNKNOWN 写成成功",
}


def _with_contract(steps, mode_key: str, constraints) -> list[dict]:
    """给本地计划补齐与 AI 计划一致的规划契约字段。"""
    limits = modes.limits(mode_key)
    for step in steps:
        step.setdefault("budget", {"unit": "launches", "max_launches": 2})
        step.setdefault("timeout_seconds", int(limits.get("timeout_seconds") or 150))
        step.setdefault("inputs", [])
        step.setdefault("acceptance_criteria", [])
        if not step["acceptance_criteria"]:
            base = _ACCEPTANCE_BY_ROLE.get(str(step.get("role")), "产物满足目标与约束")
            extra = ["必须满足约束：%s" % c for c in (constraints or [])]
            step["acceptance_criteria"] = [base] + extra
    return steps


def plan(goal: str, *, mode: str = "balanced", constraints=None, attachments=None,
         project=None, existing: dict | None = None) -> dict:
    mode_key = modes.normalize(mode)
    parsed = parse_goal(goal)
    if constraints:
        parsed["constraints"] = list(dict.fromkeys(list(constraints) + parsed["constraints"]))
    probe = upstream_probe()
    notes = []

    upstream_steps = None
    # 有既有代码 / 已导入的工程交给 TASK40（AI Planner 优先，启发式兜底）；
    # 全新空工程走本地确定性规划器，保证目标里点名的产物路径不被改写。
    use_upstream = probe["status"] == "UPSTREAM_AVAILABLE" and (
        bool((existing or {}).get("imported")) or _has_codebase(project))
    # 离线运行档禁止任何模型规划：只用磁盘上的确定性计划，避免离线仍偷偷发在线请求。
    if os.environ.get("AGENTHUB_PLANNER_BRIDGE", "on").strip().lower() in {"off", "0", "false"}:
        use_upstream = False
    if probe["status"] == "UPSTREAM_AVAILABLE" and not use_upstream:
        if _has_codebase(project) or (existing or {}).get("imported"):
            notes.append("运行档禁止在线规划：既有工程改走本地确定性审计计划，仍不伪造模型结论")
        else:
            notes.append("工程尚无既有代码，按目标声明走本地确定性规划器（不改写目标里的产物路径）")
    if use_upstream:
        module = _load_module(Path(probe["entry"]))
        fn = getattr(module, "plan", None) if module is not None else None
        if callable(fn):
            context = {
                "mode": mode_key,
                "constraints": parsed["constraints"],
                "attachments": attachments or [],
                "kind": parsed["kind"],
                "module": parsed["module"],
                "project": str(project) if project else "",
                "limits": modes.limits(mode_key),
                "existing": existing or {},
                "required_artifacts": _required_artifacts(parsed),
            }
            try:
                raw = fn(parsed["goal"], context)
                if isinstance(raw, dict) and raw.get("steps"):
                    upstream_steps = raw["steps"]
                    notes.extend(raw.get("notes") or [])
                    source = str(raw.get("source") or "TASK40_PLANNER")
                    probe["status"] = "UPSTREAM_IN_USE"
                    probe["detail"] = "%s（%s）" % (source, raw.get("validation", {}).get("valid", "UNKNOWN"))
                    probe["source"] = source
                    probe["telemetry"] = raw.get("telemetry") or {}
                else:
                    notes.append("上游规划器返回结构非法（缺少 steps），已降级为本地规划器")
            except Exception as exc:  # noqa: BLE001
                notes.append("上游规划器调用异常（%s: %s），尝试按上游函数兼容调用" % (
                    type(exc).__name__, exc))
                try:
                    raw, reason = _compat_upstream_plan(module, parsed["goal"], context)
                except Exception as exc2:  # noqa: BLE001
                    notes.append("上游兼容调用也失败（%s: %s），降级为本地规划器" % (
                        type(exc2).__name__, exc2))
                    raw, reason = None, ""
                if isinstance(raw, dict) and raw.get("steps"):
                    upstream_steps = raw["steps"]
                    notes.extend(raw.get("notes") or [])
                    source = "HEURISTIC_FALLBACK"
                    probe["status"] = "UPSTREAM_IN_USE"
                    probe["detail"] = "已用兼容签名调用 %s 的启发式规划流程" % Path(probe["entry"]).name
                    probe["source"] = source
                elif reason:
                    notes.append(reason)
    if upstream_steps is None:
        source = "LOCAL_PLANNER"
        if existing and existing.get("imported"):
            upstream_steps = _steps_for_existing(parsed, mode_key, existing)
            notes.append("识别为导入工程：采用「先清点、再真实执行」的审计型计划，不假装从零实现")
        else:
            upstream_steps = _steps_for(parsed, mode_key, attachments or [])
        notes.append("使用本地确定性规划器（%s）" % (
            "TASK40 未回传" if probe["status"] == "UPSTREAM_PENDING" else probe["detail"]))

    upstream_steps = _with_contract(upstream_steps, mode_key, parsed["constraints"])
    check = validate_steps(upstream_steps)
    if not check["ok"] and source in {"AI_PLANNER", "HEURISTIC_FALLBACK", "TASK40_PLANNER",
                                      "TASK40_PLANNER_COMPAT"}:
        notes.append("上游计划校验失败（%s），已降级为本地规划器" % "; ".join(check["problems"][:3]))
        source = "LOCAL_PLANNER_FALLBACK"
        upstream_steps = _with_contract(_steps_for(parsed, mode_key, attachments or []), mode_key, parsed["constraints"])
        check = validate_steps(upstream_steps)
    if not check["ok"]:
        raise ValueError("规划结果不合法: %s" % "; ".join(check["problems"][:5]))

    violations = modes.check_steps(mode_key, upstream_steps)
    if not violations["ok"]:
        notes.append("计划中存在与 %s 模式不符的显式模型/Agent，请在应用前确认" % mode_key)
        parsed["needs_confirmation"] = True

    questions = []
    if parsed["kind"] != "python":
        questions.append("该项目不是纯 Python 模块（识别为 %s）；默认计划仍用 unittest 验证产物，"
                         "如需端到端/浏览器验证请补充说明。" % parsed["kind"])

    return {
        "schema": SCHEMA,
        "source": source,
        "upstream": probe,
        "telemetry": probe.get("telemetry") or {},
        "mode": mode_key,
        "goal": parsed["goal"],
        "constraints": parsed["constraints"],
        "attachments": attachments or [],
        "steps": upstream_steps,
        "step_count": len(upstream_steps),
        "notes": notes,
        "questions": questions,
        "needs_confirmation": bool(parsed.get("needs_confirmation") or questions),
        "limits": modes.limits(mode_key),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def summarize_for_user(plan_doc: dict) -> dict:
    """给面板/终端用的简版：每条步骤一行，含 Agent、模型、产物。"""
    rows = []
    for step in plan_doc.get("steps") or []:
        rec = routing.recommend(step, plan_doc.get("goal", ""))
        agent = step.get("agent") or rec["agent"]
        if agent == "local":
            model_label = "Local 确定性"
        elif step.get("model"):
            model_label = step["model"]
        elif agent == "doubao":
            model_label = "豆包客户端默认"
        else:
            model_label = rec.get("model") or "UNKNOWN"
        rows.append({
            "step_id": step.get("step_id"),
            "title": step.get("title"),
            "role": step.get("role"),
            "agent": agent,
            "model": model_label,
            "artifacts": step.get("expected_artifacts") or [],
            "depends_on": step.get("depends_on") or [],
            "cost_tier": rec.get("cost_tier", "UNKNOWN"),
        })
    return {
        "source": plan_doc.get("source"),
        "upstream_status": (plan_doc.get("upstream") or {}).get("status"),
        "mode": plan_doc.get("mode"),
        "goal": plan_doc.get("goal"),
        "constraints": plan_doc.get("constraints") or [],
        "steps": rows,
        "notes": plan_doc.get("notes") or [],
        "questions": plan_doc.get("questions") or [],
    }
