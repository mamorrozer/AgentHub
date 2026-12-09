# -*- coding: utf-8 -*-
"""The two writes this console is allowed to make, both human-confirmed.

1. ``create_task`` appends one task declaration to the **existing** AA04
   manifest (not a new ledger).
2. ``import_result`` runs the **existing** AC05 importer, which appends a
   receipt to ``batches/<id>/receipts.jsonl``.

Plus two annotations (independent review / close / reopen) that are recorded
inside the same manifest file.  An annotation is not an approval: it carries the
words "local annotation only" in every response.

Nothing else writes.  There is no approve, no run, no merge, no publish.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from . import source

PRIORITY_RE = re.compile(r"^P[0-3]$")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")
TEMPLATES = ("A_quick_fix", "B_parallel_dev", "C_software_testing", "D_release")
RISKS = ("low", "medium", "high", "critical")


class Refused(Exception):
    def __init__(self, message: str, code: str = "COLLAB_REFUSED", status: int = 400,
                 detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.detail = detail or {}
        self.message = message


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _need(confirmed, action: str) -> None:
    if not confirmed:
        raise Refused("“%s”会改动文件，必须由人明确确认。" % action,
                      "CONFIRMATION_REQUIRED", 409,
                      {"confirm_field": "confirmed", "action": action})


def _project(project_id: str) -> dict:
    loaded = source.load_all()
    if not loaded.get("configured"):
        raise Refused("协作工作区未配置。%s" % loaded.get("hint"),
                      "COLLAB_ROOT_NOT_CONFIGURED", 409)
    for project in loaded["projects"]:
        if project["project_id"] == project_id:
            return project
    raise Refused("没有这个项目：%s" % project_id, "PROJECT_NOT_FOUND", 404)


def _rel(value: str) -> str:
    text = str(value or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.strip("/")


def _broad(pattern: str) -> bool:
    text = _rel(pattern)
    return text in ("", ".", "*", "**", "lab", "lab/**") or not text


def _next_id(raw: dict, title: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", str(title or "task")).strip("-")[:16] or "task"
    base = "M-%s-%s" % (stamp, slug)
    existing = {str(t.get("task_id")) for t in raw.get("tasks") or []}
    candidate, index = base, 2
    while candidate in existing:
        candidate = "%s-%d" % (base, index)
        index += 1
    return candidate


def create_task(payload: dict) -> dict:
    """Append a dispatch task to an existing manifest."""
    _need(payload.get("confirmed"), "创建任务")
    project = _project(str(payload.get("project_id") or ""))
    raw = json.loads(json.dumps(project["raw"]))  # deep copy, keeps unknown keys

    title = str(payload.get("title") or "").strip()
    goal = str(payload.get("goal") or "").strip()
    executor = str(payload.get("executor") or "").strip() or "未指定（人工选择）"
    priority = str(payload.get("priority") or "P2").upper()
    risk = str(payload.get("risk") or "medium").lower()
    template = str(payload.get("template") or "B_parallel_dev")
    kind = str(payload.get("kind") or "build").strip() or "build"
    capability = str(payload.get("capability") or "").strip()
    workspace = _rel(payload.get("workspace") or "")
    owned = [_rel(x) for x in (payload.get("owned_files") or []) if _rel(x)]
    baseline = [_rel(x) for x in (payload.get("baseline_paths") or []) if _rel(x)]
    depends = [str(x).strip() for x in (payload.get("depends_on") or []) if str(x).strip()]
    acceptance = [str(x).strip() for x in (payload.get("acceptance") or []) if str(x).strip()]
    delivery = [str(x).strip() for x in (payload.get("delivery") or []) if str(x).strip()]

    problems = []
    if not title:
        problems.append({"field": "title", "message": "标题不能为空"})
    if len(goal) < 10:
        problems.append({"field": "goal", "message": "目标至少写 10 个字，执行者才知道要做什么"})
    if priority not in ("P0", "P1", "P2", "P3"):
        problems.append({"field": "priority", "message": "优先级只能是 P0–P3"})
    if risk not in RISKS:
        problems.append({"field": "risk", "message": "风险只能是 low/medium/high/critical"})
    if template not in TEMPLATES:
        problems.append({"field": "template", "message": "模板不在允许集合里"})
    if not owned:
        problems.append({"field": "owned_files", "message": "手工派发任务必须声明可写范围"})
    for pattern in owned:
        if _broad(pattern) or pattern.startswith("release"):
            problems.append({"field": "owned_files",
                             "message": "可写范围过宽或落在发布树：%r" % pattern})
    if not baseline:
        problems.append({"field": "baseline_paths",
                         "message": "至少要声明一个只读基线/输入路径（开工前的状态）"})
    if not acceptance:
        problems.append({"field": "acceptance", "message": "至少写一条验收项"})
    existing_ids = {str(t.get("task_id")) for t in raw.get("tasks") or []}
    for dep in depends:
        if dep not in existing_ids:
            problems.append({"field": "depends_on", "message": "依赖 %s 不在本项目里" % dep})
    if problems:
        raise Refused("表单还有 %d 处需要修正。" % len(problems),
                      "VALIDATION_FAILED", 400, {"problems": problems})

    task_id = str(payload.get("task_id") or "").strip() or _next_id(raw, title)
    if not SAFE_ID_RE.match(task_id):
        raise Refused("任务编号只能用字母、数字、点、下划线、短横线（2–64 位）",
                      "BAD_TASK_ID", 400)
    if task_id in existing_ids:
        raise Refused("任务编号 %s 已存在" % task_id, "TASK_ID_EXISTS", 409)

    warnings = []
    root = Path(project["project_root"])
    for path in baseline:
        if not (root / path).exists():
            warnings.append("基线路径还不存在：%s（打包时会被标为缺失）" % path)

    constraints = ["capability: %s" % capability] if capability else []
    constraints.append("人工协作：由操作者选择执行者，本工具不派发、不发送")
    task = {
        "task_id": task_id,
        "title": title,
        "goal": goal,
        "template": template,
        "mode": "dispatch",
        "kind": kind,
        "risk": risk,
        "priority": priority,
        "executor": executor,
        "workspace": workspace,
        "owned_files": owned,
        "observed_scope": [],
        "depends_on": depends,
        "external_dependencies": [],
        "inputs": [{"path": p, "root": "project", "role": "只读输入"} for p in baseline],
        "baseline": {"root": "project", "paths": baseline,
                     "label": "开工前只读状态（人工声明）"},
        "constraints": constraints,
        "acceptance": acceptance,
        "delivery": delivery or ["RESULT.json", "REPORT.md", "证据文件（带 sha256）"],
        "annotations": [],
    }
    raw.setdefault("tasks", []).append(task)
    path = source.save_manifest(project, raw)
    return {"ok": True, "task_id": task_id, "project_id": project["project_id"],
            "manifest": str(path), "warnings": warnings,
            "authority": "declaration only：只写清单，不派发、不创建审批记录",
            "next": {"action": "copy_prompt", "label": "复制这个任务的提示词"}}


def _packs(project_id: str):
    project = _project(project_id)
    packs, errors = source.packs_of(project)
    return project, packs, errors


def prompt(project_id: str, task_id: str, *, save: bool = True,
           confirmed: bool = False) -> dict:
    if save:
        _need(confirmed, "生成并保存提示词")
    mod = source.modules()
    project, packs, errors = _packs(project_id)
    task = next((t for t in project["batch"]["tasks"] if t["task_id"] == task_id), None)
    if task is None:
        raise Refused("这个项目里没有任务 %s" % task_id, "TASK_NOT_FOUND", 404)
    if task["mode"] == "backfill":
        raise Refused("历史回填任务不需要新提示词，也不会被重新派发。",
                      "PROMPT_NOT_REQUIRED", 409)
    pack = packs.get(task_id)
    if pack is None:
        raise Refused("任务包生成失败：%s" % errors.get(task_id, "未知原因"),
                      "PACK_FAILED", 500)
    doc = mod["prompt"].render(pack)
    check = mod["prompt"].verify(doc)
    saved = ""
    if save:
        saved = str(mod["store"].save_prompt(source.paths_mod.require_root(),
                                              project["project_id"], doc))
    return {
        "ok": True, "task_id": task_id, "project_id": project_id,
        "text": doc["text"], "chars": doc["chars"], "tokens": "UNKNOWN",
        "token_note": "只有字符数；没有 tokenizer 回执，不能把字符数说成 Token 节省。",
        "within_budget": doc["within_budget"], "budget_chars": doc["budget_chars"],
        "prompt_digest": doc["prompt_digest"], "checks_ok": check["ok"],
        "failed_checks": check["failed"], "saved": saved,
        "authority": "prepared locally; 本工具不会替你发送到任何聊天窗口",
    }


# ------------------------------------------------------------------ import
def _adapt(project: dict, task: dict, pack: dict, path: Path) -> dict:
    mod = source.modules()
    root = source.paths_mod.require_root()
    spec = dict(pack.get("adapt") or {})
    spec["workspace"] = task["workspace"]
    adapted = mod["adapter"].adapt(path, spec, project["batch"]["project_root"],
                                   task["task_id"])
    out_dir = Path(root) / "adapted"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / ("%s.%s.RESULT.json" % (project["project_id"], task["task_id"]))
    mod["util"].write_json(target, adapted["payload"])
    adapted["path"] = target
    return adapted


def _materialise_source(project_id: str, task_id: str, payload: dict) -> Path:
    root = source.paths_mod.require_root()
    explicit = str(payload.get("source_path") or "").strip()
    if explicit:
        path = Path(explicit)
        if not path.is_absolute():
            path = root / explicit
        path = path.resolve()
        if not path.is_relative_to(root.resolve()):
            raise Refused("回传文件不在授权数据根内", "SOURCE_PATH_ESCAPE", 403)
        if not path.is_file():
            raise Refused("找不到回传文件：%s" % path, "SOURCE_NOT_FOUND", 404)
        return path
    content = payload.get("content")
    if content is None:
        raise Refused("请提供回传文件的路径，或把 RESULT.json 内容粘贴进来。",
                      "SOURCE_REQUIRED", 400)
    text = content if isinstance(content, str) else json.dumps(content,
                                                               ensure_ascii=False)
    try:
        json.loads(text)
    except ValueError as exc:
        raise Refused("粘贴的内容不是合法 JSON：%s" % exc, "BAD_JSON", 400)
    folder = root / "inbox" / project_id / task_id
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", str(payload.get("filename")
                                                or "RESULT.json")) or "RESULT.json"
    target = folder / ("%s-%s" % (stamp, name))
    target.write_text(text, encoding="utf-8")
    return target


def import_result(payload: dict) -> dict:
    """Run the AC05 importer; append a receipt; return the operator summary."""
    _need(payload.get("confirmed"), "导入回传")
    mod = source.modules()
    project_id = str(payload.get("project_id") or "")
    task_id = str(payload.get("task_id") or "")
    project, packs, errors = _packs(project_id)
    task = next((t for t in project["batch"]["tasks"] if t["task_id"] == task_id), None)
    if task is None:
        raise Refused("这个项目里没有任务 %s" % task_id, "TASK_NOT_FOUND", 404)
    pack = packs.get(task_id)
    if pack is None:
        raise Refused("任务包生成失败：%s" % errors.get(task_id, "未知原因"),
                      "PACK_FAILED", 500)
    src = _materialise_source(project_id, task_id, payload)

    adapt_trace = None
    if pack.get("adapt") and not payload.get("no_adapt"):
        adapted = _adapt(project, task, pack, src)
        adapt_trace = adapted["trace"]
        blocked = [r for r in adapt_trace.get("rejections") or []
                   if r.get("code") in ("STATUS_UNMAPPED", "STATUS_ABSENT",
                                        "SOURCE_SCHEMA_MISMATCH",
                                        "ARTIFACT_FIELD_ABSENT")]
        if blocked:
            return {"ok": False, "state": "REJECTED_BY_ADAPTER",
                    "fatal": [r["code"] for r in blocked],
                    "rejections": adapt_trace.get("rejections") or [],
                    "adapted_path": str(adapted["path"]),
                    "note": "适配器拒绝了这份回传；原文件没有被修改。",
                    "authority": "observation only"}
        src = adapted["path"]
    else:
        loaded = mod["results"].load(src)
        if loaded.get("confidence") == "LOW":
            raise Refused("这份 Markdown 只有散文，没有可校验的结构；请让执行者回传 JSON。",
                          "LOW_CONFIDENCE_MARKDOWN_REFUSED", 400)

    snapshot_record = None
    declared = ((pack.get("snapshot") or {}).get("declared") or {})
    run_id = str(payload.get("snapshot_run") or declared.get("run_id") or "")
    root = source.paths_mod.require_root()
    if run_id:
        snapshot_record = (mod["snapshot"].load(root, project_id, task_id, run_id)
                           if "snapshot" in mod else None)
        if snapshot_record is None and payload.get("freeze"):
            rows = mod["results"]._artifact_rows(mod["results"].load(src)["payload"] or {})
            rec = mod["snapshot"].freeze(root, project["batch"], task, src, rows,
                                         delivery_root=project["batch"]["project_root"],
                                         run_id=run_id,
                                         label=(pack.get("snapshot") or {}).get("label") or "",
                                         baseline_paths=pack["baseline"]["paths"],
                                         baseline_root=pack["baseline"].get("root_kind")
                                         or "project")
            snapshot_record = mod["snapshot"].load(root, project_id, task_id, rec["run_id"])
            src = Path(snapshot_record["folder"]) / "RESULT.source.json"
        elif snapshot_record is None and not payload.get("allow_live"):
            raise Refused("本任务声明了证据快照，但还没有归档；先冻结快照，或勾选“自动冻结”。",
                          "SNAPSHOT_REQUIRED", 409,
                          {"run_id": run_id, "freeze_available": True})

    known = {tid: p["baseline"]["digest"] for tid, p in packs.items()}
    receipt = mod["results"].import_result(
        src, pack, project["batch"],
        delivery_root=str(payload.get("delivery_root") or project["batch"]["project_root"]),
        known_baselines=known, snapshot_record=snapshot_record)
    if adapt_trace:
        receipt["adaptation"] = adapt_trace
        receipt["original_source"] = {
            "path": adapt_trace["source"]["path"],
            "sha256": adapt_trace["source"]["sha256"],
            "schema": adapt_trace["source"]["schema"],
            "status": adapt_trace["source"]["status"],
            "run_id": adapt_trace["source"]["run_id"],
        }
    receipt["imported_copy"] = mod["store"].save_import_source(root, receipt, src)
    report = str(payload.get("report_path") or "").strip()
    if report:
        rpath = Path(report)
        if not rpath.is_absolute():
            rpath = root / rpath
        if rpath.is_file():
            folder = Path(root) / "batches" / mod["util"].slug(project_id) / "imports" \
                / task_id
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / ("%s.REPORT%s" % (receipt["receipt_id"], rpath.suffix or ".md"))
            target.write_bytes(rpath.read_bytes())
            receipt["report_copy"] = {"path": str(target),
                                      "sha256": mod["util"].sha256_file(target)}
    mod["store"].append_receipt(root, receipt)
    index = mod["store"].rebuild_index(root, project_id)
    return {
        "ok": receipt["state"] != "REJECTED_BY_CHECK",
        "receipt_id": receipt["receipt_id"], "task_id": task_id,
        "project_id": project_id, "mode": receipt["mode"],
        "state": receipt["state"], "success": receipt["success"],
        "fatal": receipt["fatal"], "warnings": receipt["warnings"],
        "status_declared": receipt["status_declared"],
        "status_class": receipt["status_class"],
        "binding": receipt["baseline"]["binding"],
        "delivery_digest": receipt["delivery_digest"],
        "facts": receipt["facts"]["counts"],
        "warnings_detail": receipt["warnings"],
        "checks_failed": [c for c in receipt["checks"]
                          if not c["ok"] and c["severity"] != "info"],
        "product_acceptance": receipt["product_acceptance"],
        "index_tasks": index["tasks"],
        "report_copy": receipt.get("report_copy"),
        "snapshot": (receipt["baseline"] or {}).get("snapshot"),
        "authority": "receipt is an observation: 不批准、不合并、不等于产品验收",
    }


# --------------------------------------------------------------- annotations
def _current_task(project: dict, task_id: str, raw: dict) -> dict:
    for task in raw.get("tasks") or []:
        if str(task.get("task_id")) == task_id:
            return task
    raise Refused("这个项目里没有任务 %s" % task_id, "TASK_NOT_FOUND", 404)


def annotate(payload: dict) -> dict:
    kind = str(payload.get("kind") or "").strip().lower()
    _need(payload.get("confirmed"), "标注 %s" % (kind or "?"))
    if kind not in ("review", "close", "reopen"):
        raise Refused("未知标注类型：%r" % kind, "UNKNOWN_ANNOTATION", 400)
    project = _project(str(payload.get("project_id") or ""))
    raw = json.loads(json.dumps(project["raw"]))
    task = _current_task(project, str(payload.get("task_id") or ""), raw)
    notes = task.setdefault("annotations", [])

    if kind == "review":
        path_text = str(payload.get("path") or "").strip()
        if not path_text:
            raise Refused("请给出独立复审报告的路径。", "REVIEW_PATH_REQUIRED", 400)
        path = Path(path_text)
        if not path.is_absolute():
            path = Path(project["project_root"]) / path
        if not path.is_file():
            raise Refused("找不到复审报告：%s" % path, "REVIEW_NOT_FOUND", 404)
        record = {"kind": "review", "at": _now(),
                  "reviewer": str(payload.get("reviewer") or "未署名").strip(),
                  "verdict": str(payload.get("verdict") or "").strip(),
                  "independent": bool(payload.get("independent", True)),
                  "path": str(path),
                  "sha256": source.file_sha256(path),
                  "note": "本地标注：指向一份现存复审文件；不是审批记录"}
    elif kind == "close":
        reason = str(payload.get("reason") or "").strip()
        if len(reason) < 4:
            raise Refused("关闭任务必须写原因（至少 4 个字）。", "REASON_REQUIRED", 400)
        record = {"kind": "closed", "at": _now(), "reason": reason,
                  "by": str(payload.get("by") or "本机操作者"),
                  "note": "关闭是本地标注，不撤销回执，也不构成验收"}
    else:
        record = {"kind": "reopen", "at": _now(),
                  "reason": str(payload.get("reason") or "").strip() or "重新打开",
                  "by": str(payload.get("by") or "本机操作者"),
                  "note": "重新打开不改回执，只是把任务放回视野"}

    notes.append(record)
    path = source.save_manifest(project, raw)
    return {"ok": True, "task_id": task["task_id"], "kind": kind,
            "annotation": record, "manifest": str(path),
            "authority": "local annotation only：不是审批、不改变回执、不等于产品验收"}
