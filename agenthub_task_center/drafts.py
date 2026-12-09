# -*- coding: utf-8 -*-
"""Draft generation for the four fixed templates.

The forms do not invent a protocol.  A draft is assembled in exactly the
``agenthub.n02.task-draft/1|2`` shape and then validated with N02's own
``protocol.normalize_draft`` — the same function ``task-scan`` uses.  If the
validator refuses it here, ``task-scan`` would refuse it there, so the page can
explain the refusal before a file reaches the inbox.

Priority, dependency and worker preference have no field in the N02 draft
schema (it accepts exactly eleven keys plus ``workflow``).  They are therefore
carried as explicit constraint lines (``priority: P1`` / ``depends_on: N02-…``)
and as a task-centre plan file; they are never smuggled into unknown keys.
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import n02_ledger, paths, templates

DEFAULT_HOURS = 6
MAX_HOURS = 168
MAX_PRIORITY = "P3"

FILES_LIMIT = 40
DEFAULT_MAX_MODEL_LAUNCHES = 0


class DraftRefused(RuntimeError):
    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message
        self.detail = detail or {}


def _default_constraints(spec: dict) -> list[str]:
    """Describe the permissions implied by a workflow template."""
    capabilities = {str(item).strip().lower() for item in
                    (spec.get("required_capabilities") or [])}
    lines = []
    if "file_write" in capabilities:
        lines.append("Only workflow-owned files and declared artifacts may be written")
    else:
        lines.append("Project inputs are read-only; no project files may be changed")
    if capabilities.intersection({"run", "test_run"}):
        lines.append("Run only declared workflow verification commands; project code may execute during verification")
    else:
        lines.append("No project code is executed")
    lines.append("No model launches (max_model_launches=%d)" % DEFAULT_MAX_MODEL_LAUNCHES)
    return lines


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _import_protocol(source):
    code_root = Path(source.code_root or source.workspace or "")
    src = code_root / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    n04_root = ""
    try:
        body = json.loads(Path(source.config_path).read_text(encoding="utf-8-sig"))
        n04_root = str((body.get("workflow_bridge") or {}).get("n04_root") or "")
    except (OSError, ValueError):
        n04_root = ""
    for extra in (n04_root, str(Path(n04_root).parent) if n04_root else ""):
        if extra and str(extra) not in sys.path:
            sys.path.insert(0, str(extra))
    try:
        from n02 import protocol  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001
        raise DraftRefused("PROTOCOL_UNAVAILABLE",
                           "无法载入 N02 协议校验器：%s" % exc)
    return protocol


def project_marker(source, project_id: str) -> dict:
    root = source.projects.get(project_id)
    if not root:
        raise DraftRefused("PROJECT_NOT_REGISTERED", "来源未登记工程：%s" % project_id)
    marker_path = Path(root) / "project.json"
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        try:  # v0.4.0: S03 catalog is the authority; this is a projected view
            from agenthub_integration import project_bridge

            marker = project_bridge.marker_for(project_id)
        except Exception:  # noqa: BLE001
            marker = {}
        if not marker:
            raise DraftRefused("PROJECT_MARKER_MISSING",
                               "project.json 不可读：%s" % marker_path)
    return marker


def _n02_registration(project_id: str) -> dict:
    """B3: a project absent from the N02 allowlist cannot become a task.

    ``options()`` and ``validate()`` used to trust the in-memory, augmented
    project map, so the form said "ok" and the draft was accepted while
    ``task-scan`` (another process, the real allowlist) rejected it.  Asking the
    allowlist itself keeps the two answers the same.
    """
    try:
        from agenthub_integration import project_bridge
        return project_bridge.is_registered(project_id)
    except Exception as exc:  # noqa: BLE001 - never block a form render
        return {"registered": False, "code": "N02_REGISTRY_UNAVAILABLE",
                "project_id": project_id, "error": "%s: %s" % (type(exc).__name__, exc)}


def _check_s03_grant(project_id: str) -> None:
    try:
        from agenthub_integration import project_bridge
        from agenthub_projects import grants
        s03_id = project_bridge.from_n02_id(project_id)
        if project_bridge.find_project(s03_id):
            access = grants.check_access(s03_id, need="read")
            if not access.get("allowed"):
                raise DraftRefused(access.get("code", "S03_GRANT_REVOKED"),
                                   access.get("reason", "S03 项目授权已撤销或无效"))
    except DraftRefused:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DraftRefused("S03_GRANT_CHECK_FAILED", str(exc)) from exc


def _ensure_s03_view(project_id: str) -> None:
    try:
        from agenthub_integration import project_bridge
        s03_id = project_bridge.from_n02_id(project_id)
        if project_bridge.find_project(s03_id):
            project_bridge.ensure_view_fresh(s03_id)
    except Exception:  # noqa: BLE001
        pass


def project_files(source, project_id: str, *, limit: int | None = FILES_LIMIT) -> list:
    root = Path(source.projects.get(project_id) or "")
    files_root = root / "files"
    out = []
    if not files_root.is_dir():
        files_root = root
    try:
        from agenthub_projects import scanner
        excluded_dirs = set(scanner.EXCLUDED_DIR_CATEGORY.keys()) | {".agenthub"}
        is_secret = scanner._is_secret
    except Exception:  # noqa: BLE001
        excluded_dirs = {".git", "node_modules", ".venv", "venv", "__pycache__",
                         ".agenthub_personal", ".agenthub"}
        is_secret = lambda n: n.lower().startswith(".env")
    for path in sorted(files_root.rglob("*")):
        if not path.is_file():
            continue
        if limit is not None and len(out) >= limit:
            break
        rel = path.relative_to(files_root).as_posix()
        parts = rel.split("/")
        if rel == "project.json" or any(p.lower() in excluded_dirs for p in parts[:-1]):
            continue
        if is_secret(path.name):
            continue
        out.append({"path": rel, "bytes": path.stat().st_size})
    return out


def options(config) -> dict:
    """Everything a form needs to be filled without guessing."""
    out = {"schema": "agenthub.taskcenter.form/1", "sources": [],
           "templates": templates.form_spec(templates.load(config.templates_dir)),
           "defaults": {"hours": DEFAULT_HOURS, "max_hours": MAX_HOURS,
                        "priority": "P2", "priorities": ["P0", "P1", "P2", "P3"],
                        "worker": "local",
                        "worker_note": "本阶段 N02 只接受 preferred_worker=local；"
                                       "虚拟 Worker 由模板在工程层生成，不是在线 Worker。"}}
    for source in config.sources:
        if source.state not in ("ok", "no-ledger"):
            out["sources"].append({"id": source.id, "label": source.label,
                                   "state": source.state, "detail": source.detail,
                                   "projects": []})
            continue
        projects = []
        for project_id, root in sorted(source.projects.items()):
            try:
                marker = project_marker(source, project_id)
            except DraftRefused as exc:
                projects.append({"id": project_id, "state": "invalid", "detail": exc.message,
                                 "templates": []})
                continue
            registration = _n02_registration(project_id)
            if not registration.get("registered"):
                # Honest state: visible, but not offered as task-ready.
                projects.append({
                    "id": project_id,
                    "name": marker.get("name") or project_id,
                    "state": "unregistered",
                    "detail": ("N02 允许列表未包含 %s（%s）；运行 python -m "
                               "agenthub_projects refresh 重新投影后再建草稿"
                               % (registration.get("project_id") or project_id,
                                  registration.get("code") or "N02_NOT_REGISTERED")),
                    "templates": [],
                })
                continue
            workflow = marker.get("workflow") or {}
            projects.append({
                "id": project_id,
                "name": marker.get("name") or project_id,
                "state": "ok",
                "templates": [t for t in (workflow.get("templates") or [])
                              if t in templates.SELECTABLE],
                "workflow_enabled": bool(workflow.get("enabled")),
                "synthetic": bool(workflow.get("synthetic")),
                "fake_workers_only": bool(workflow.get("fake_workers_only")),
                "files": project_files(source, project_id),
            })
        out["sources"].append({"id": source.id, "label": source.label, "state": "ok",
                               "inbox": paths.as_posix(source.inbox),
                               "projects": projects})
    return out


def _next_task_id(source, template: str, index: int = 0) -> str:
    stamp = now().strftime("%Y%m%d-%H%M%S")
    sample = templates.STATIC.get(template, {}).get("kind") or "tk"
    return "N02-TC-%s-%s%d" % (stamp, str(sample)[:3].upper(), index)


def _pick_inputs(files: list, want: int = 8) -> list:
    """Select only paths that the workflow protocol can freeze and check."""
    from n041_bridge.contract import is_source_path

    candidates = [entry["path"] for entry in files if is_source_path(entry["path"])]
    # Keep documentation first so a long source listing cannot displace it.
    candidates.sort(key=lambda path: not path.lower().endswith((".md", ".txt")))
    return candidates[:want]


def compose(config, *, source_id: str, template: str, project_id: str,
            goal: str = "", priority: str = "P2", depends_on: list | None = None,
            runtime_seconds: int | None = None, hours: int = DEFAULT_HOURS,
            task_id: str = "", allowed_files: list | None = None,
            owned_files: list | None = None, constraints: list | None = None,
            requirement_id: str = "", interface: str = "", risk: str = "",
            index: int = 0) -> dict:
    """Assemble one raw draft (not yet validated, not yet written)."""
    source = config.source(source_id)
    if source is None:
        raise DraftRefused("SOURCE_UNKNOWN", "未知来源：%s" % source_id)
    if template not in templates.SELECTABLE:
        raise DraftRefused("TEMPLATE_NOT_SELECTABLE", "只能生成 A/B/C/D 四类草稿：%s" % template)
    _check_s03_grant(project_id)
    _ensure_s03_view(project_id)
    project_marker(source, project_id)
    files = project_files(source, project_id, limit=None)
    spec = templates.form_spec(templates.load(config.templates_dir))[template]

    task_id = (task_id or "").strip() or _next_task_id(source, template, index)
    goal = (goal or "").strip() or spec["goal_hint"]
    runtime_seconds = int(runtime_seconds or spec["min_runtime_seconds"])
    hours = max(1, min(int(hours or DEFAULT_HOURS), MAX_HOURS))

    inputs = [str(x) for x in (allowed_files or []) if str(x).strip()] \
        or _pick_inputs(files)
    if not inputs:
        raise DraftRefused("NO_INPUT_FILES", "工程没有可用于任务的 src/、tests/、docs/、README.md 或 VERSION 文件")

    lines = [str(x).strip() for x in (constraints or []) if str(x).strip()]
    lines = lines or _default_constraints(spec)
    lines.append("priority: %s" % (priority or "P2"))
    for dep in depends_on or []:
        lines.append("depends_on: %s" % dep)
    if spec["kind"]:
        lines.append("form: %s" % template)
    lines = lines[:10]

    draft = {
        "schema": "agenthub.n02.task-draft/2",
        "task_id": task_id,
        "project_id": project_id,
        "goal": goal,
        "constraints": lines,
        "allowed_files": inputs,
        "expected_artifacts": list(spec["outbox_artifacts"]),
        "required_capabilities": list(spec["required_capabilities"]),
        "preferred_worker": "local",
        "budget": {"max_model_launches": DEFAULT_MAX_MODEL_LAUNCHES,
                   "max_runtime_seconds": runtime_seconds},
        "expires_at": iso(now() + timedelta(hours=hours)),
        "idempotency_key": "taskcenter-%s-%s" % (task_id, uuid.uuid4().hex[:12]),
        "workflow": {
            "template": template,
            "owned_files": [str(x) for x in (owned_files or spec["default_owned_files"])
                            if str(x).strip()],
            "requirement_id": requirement_id or "",
            "interface": interface or "",
            "risk": risk or ("high" if template == "D_release" else "low"),
            "kind": spec["kind"],
        },
    }
    return draft


def validate(config, draft: dict, source_id: str) -> dict:
    """Normalise/validate with N02's own protocol; collect duplicate warnings."""
    source = config.source(source_id)
    if source is None:
        raise DraftRefused("SOURCE_UNKNOWN", "未知来源：%s" % source_id)
    protocol = _import_protocol(source)
    project_id = str(draft.get("project_id") or "")
    _check_s03_grant(project_id)
    root = source.projects.get(project_id)
    if not root:
        return {"ok": False, "errors": [{"code": "PROJECT_NOT_REGISTERED",
                                         "message": "来源未登记工程：%s" % project_id}],
                "warnings": [], "normalized": None}
    registration = _n02_registration(project_id)
    if not registration.get("registered"):
        return {"ok": False,
                "errors": [{"code": "PROJECT_NOT_REGISTERED",
                            "message": ("N02 允许列表未包含 %s（%s）；运行 python -m "
                                        "agenthub_projects refresh 重新投影后再建草稿"
                                        % (registration.get("project_id") or project_id,
                                           registration.get("code") or "N02_NOT_REGISTERED"))}],
                "warnings": [], "normalized": None}
    try:
        marker = protocol.project_marker(Path(root))
        normalized = protocol.normalize_draft(dict(draft), project_root=Path(root),
                                              project=marker)
    except Exception as exc:  # DraftError carries .code/.message
        return {"ok": False,
                "errors": [{"code": getattr(exc, "code", type(exc).__name__),
                            "message": getattr(exc, "message", str(exc))}],
                "warnings": [], "normalized": None}
    warnings = []
    dup = n02_ledger.lookup(source, task_id=normalized["task_id"],
                            task_key=normalized["task_key"],
                            content=normalized["content_sha256"])
    if dup:
        warnings.append({"code": "DUPLICATE_WILL_DEDUPE",
                         "message": "账本已有同 task_id / task_key / 内容哈希的任务 %s（%s）；"
                                    "task-scan 会判为重复提交，不会创建新任务"
                                    % (dup.get("task_id"), dup.get("state"))})
    return {"ok": True, "errors": [], "warnings": warnings,
            "normalized": {"task_id": normalized["task_id"],
                           "mode": normalized["mode"],
                           "template": normalized["template"],
                           "task_key": normalized["task_key"],
                           "content_sha256": normalized["content_sha256"],
                           "engineering_id": normalized["engineering_id"],
                           "policy_digest": normalized["policy_digest"],
                           "budget": normalized["budget"],
                           "expires_at": normalized["expires_at"],
                           "allowed_files": normalized["allowed_files"]}}


def write(config, draft: dict, source_id: str, *, staged_only: bool = False) -> dict:
    """Validate then drop the draft into the N02 write-only inbox."""
    source = config.source(source_id)
    if source is None:
        raise DraftRefused("SOURCE_UNKNOWN", "未知来源：%s" % source_id)
    check = validate(config, draft, source_id)
    if not check["ok"]:
        raise DraftRefused("DRAFT_INVALID", "草稿未通过 N02 协议校验", detail=check)
    task_id = check["normalized"]["task_id"]
    paths.ensure_dir(config.staged_dir)
    staged = Path(config.staged_dir) / ("%s.task.json" % task_id)
    _atomic_json(staged, draft)
    if staged_only:
        return {"staged": paths.as_posix(staged), "written": False, "check": check}
    paths.ensure_dir(Path(source.inbox))
    target = Path(source.inbox) / ("%s.task.json" % task_id)
    if target.exists():
        existing = n02_ledger.sha256_file(target)
        new_hash = n02_ledger.sha256_file(staged)
        if existing == new_hash:
            return {"staged": paths.as_posix(staged), "written": False,
                    "duplicate": True, "path": paths.as_posix(target), "check": check}
        raise DraftRefused("FILE_EXISTS", "草稿箱已有同名文件且内容不同：%s" % target)
    _atomic_json(target, draft)
    return {"staged": paths.as_posix(staged), "written": True,
            "path": paths.as_posix(target), "check": check}


def _atomic_json(path: Path, payload: dict) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with open(temp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    os.replace(temp, path)
    return path


def create_batch(config, source_id: str, items: list, *, name: str = "",
                 priority: str = "P2", staged_only: bool = False) -> dict:
    """Compose, validate and write a batch of drafts plus its plan file.

    ``items[i].depends_on_index`` refers to another item in the same batch and is
    resolved to the real task id in the draft's constraints and in the plan.
    """
    if not isinstance(items, list) or not items:
        raise DraftRefused("BATCH_EMPTY", "批量计划至少需要一项")
    if len(items) > 12:
        raise DraftRefused("BATCH_TOO_LARGE", "一次批量最多 12 项（N02 单任务边界很小）")
    drafts = []
    for position, item in enumerate(items):
        if not isinstance(item, dict):
            raise DraftRefused("BATCH_ITEM", "批量项必须是对象")
        item = dict(item)
        dep_index = item.pop("depends_on_index", None)
        deps = list(item.get("depends_on") or [])
        spec = templates.form_spec(templates.load(config.templates_dir)).get(
            str(item.get("template") or ""))
        if spec is None:
            raise DraftRefused("TEMPLATE_NOT_SELECTABLE",
                               "批量第 %d 项模板不可选：%s" % (position + 1, item.get("template")))
        draft = compose(config, source_id=source_id,
                        template=str(item["template"]),
                        project_id=str(item.get("project_id") or ""),
                        goal=str(item.get("goal") or ""),
                        priority=str(item.get("priority") or priority),
                        depends_on=deps,
                        runtime_seconds=item.get("runtime_seconds"),
                        hours=int(item.get("hours") or DEFAULT_HOURS),
                        index=position,
                        requirement_id=str(item.get("requirement_id") or ""))
        drafts.append({"draft": draft, "dep_index": dep_index,
                       "item": item, "position": position})
    # Resolve intra-batch dependencies after every task id exists.
    for entry in drafts:
        if entry["dep_index"] is None:
            continue
        index = int(entry["dep_index"])
        if not 0 <= index < len(drafts):
            raise DraftRefused("BATCH_DEPENDENCY", "依赖指向不存在的批量项 %d" % index)
        target = drafts[index]["draft"]["task_id"]
        if target == entry["draft"]["task_id"]:
            raise DraftRefused("BATCH_DEPENDENCY", "批量项不能依赖自身")
        entry["draft"]["constraints"] = [c for c in entry["draft"]["constraints"]
                                         if not str(c).startswith("depends_on:")]
        entry["draft"]["constraints"].insert(
            0, "depends_on: %s" % target)
        entry["depends_on"] = [target]
    checks = []
    for entry in drafts:
        checks.append(validate(config, entry["draft"], source_id))
    if not all(item["ok"] for item in checks):
        raise DraftRefused("BATCH_INVALID", "批量中有草稿未通过 N02 协议校验",
                           detail={"items": checks})
    written = []
    for entry, check in zip(drafts, checks):
        result = write(config, entry["draft"], source_id, staged_only=staged_only)
        written.append({"task_id": entry["draft"]["task_id"],
                        "template": entry["draft"]["workflow"]["template"],
                        "project_id": entry["draft"]["project_id"],
                        "priority": entry["item"].get("priority") or priority,
                        "depends_on": entry.get("depends_on") or [],
                        "worker_pref": "local",
                        "path": result.get("path") or result.get("staged"),
                        "written": bool(result.get("written")),
                        "check": check["normalized"]})
    plan_id = "TCB-%s" % now().strftime("%Y%m%d-%H%M%S")
    plan = {
        "schema": "agenthub.taskcenter.plan/1",
        "plan_id": plan_id,
        "name": name or plan_id,
        "created_at": iso(now()),
        "source": source_id,
        "priority": priority,
        "staged_only": bool(staged_only),
        "rule": "优先级/依赖/Worker 偏好是任务中心的计划属性；N02 草案里以约束行镜像，不新增字段",
        "tasks": [{"task_id": item["task_id"], "template": item["template"],
                   "project_id": item["project_id"], "priority": item["priority"],
                   "depends_on": item["depends_on"], "worker_pref": "local",
                   "form": item["template"]} for item in written],
    }
    paths.ensure_dir(config.plans_dir)
    plan_path = _atomic_json(Path(config.plans_dir) / ("%s.json" % plan_id), plan)
    return {"plan_id": plan_id, "plan_file": paths.as_posix(plan_path),
            "tasks": written, "written": sum(1 for item in written if item["written"])}


def copy_requirement(config, source_id: str, task_id: str, *,
                     goal_suffix: str = "", hours: int = DEFAULT_HOURS,
                     new_task_id: str = "") -> dict:
    """Reuse a finished task's requirement as a *new* draft (never its approval)."""
    source = config.source(source_id)
    if source is None:
        raise DraftRefused("SOURCE_UNKNOWN", "未知来源：%s" % source_id)
    record = n02_ledger.lookup(source, task_id=task_id)
    if record is None:
        raise DraftRefused("TASK_NOT_FOUND", "账本中没有该任务：%s" % task_id)
    workflow = record.get("workflow") or {}
    template = record.get("template") or ""
    if template not in templates.SELECTABLE:
        raise DraftRefused("TEMPLATE_NOT_COPYABLE",
                           "只有 A/B/C/D 模板草稿可以从旧任务复制（当前：%s）" % template)
    suffix = (goal_suffix or "").strip() or ("· 复本轮次 %s"
                                            % now().strftime("%H%M"))
    draft = {
        "schema": "agenthub.n02.task-draft/2",
        "task_id": (new_task_id or "").strip() or "%s-R%s" % (
            task_id, now().strftime("%M%S")),
        "project_id": record.get("project_id"),
        "goal": "%s %s" % (record.get("goal") or "", suffix),
        "constraints": [str(x) for x in (record.get("constraints") or []) if
                        not str(x).startswith("depends_on:")][:9] + ["copied_from: %s" % task_id],
        "allowed_files": [str(x.get("path") if isinstance(x, dict) else x)
                          for x in (record.get("allowed_files") or [])],
        "expected_artifacts": list(record.get("expected_artifacts") or []),
        "required_capabilities": list(record.get("required_capabilities") or []),
        "preferred_worker": "local",
        "budget": dict(record.get("budget") or {"max_model_launches": 0,
                                                "max_runtime_seconds": 90}),
        "expires_at": iso(now() + timedelta(hours=max(1, min(hours, MAX_HOURS)))),
        "idempotency_key": "taskcenter-copy-%s-%s" % (task_id, uuid.uuid4().hex[:12]),
        "workflow": {
            "template": template,
            "owned_files": list(workflow.get("owned_files") or []),
            "requirement_id": str(workflow.get("requirement_id") or ""),
            "interface": str(workflow.get("interface") or ""),
            "risk": str(workflow.get("risk") or "low"),
            "kind": str(workflow.get("kind") or ""),
        },
    }
    check = validate(config, draft, source_id)
    note = ("旧任务的审批不会被复用：新 task_id、新有效期、新内容哈希，"
            "必须重新 task-scan + 本地 task-approve。")
    if check["ok"]:
        warnings = list(check["warnings"])
        if (check["normalized"]["task_key"] == (record.get("task_key") or "")):
            warnings.append({"code": "TASK_KEY_UNCHANGED",
                             "message": "goal/owned 未改变导致 task_key 与旧任务相同，"
                                        "task-scan 会判重复；请改 goal 或 owned_files 后再提交"})
        return {"ok": True, "draft": draft, "check": check, "note": note,
                "warnings": warnings}
    return {"ok": False, "draft": draft, "check": check, "note": note}
