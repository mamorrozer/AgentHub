# -*- coding: utf-8 -*-
"""Isolated developer workspaces from one frozen baseline.

Two isolation modes are supported and both are checked, not assumed:

``copy``
    A full independent copy of the baseline scope.  Nothing is shared with the
    baseline or with another task; a developer cannot see another developer's
    edits.

``worktree``
    A ``git worktree`` created from a *mirror repository* that S09 builds under
    ``state/git_mirror/<goal_id>``.  The mirror is derived from the frozen
    baseline, so S09 never commits to, and never rewrites, the user's own
    repository.

Every workspace records the baseline digest it was created from.  A patch
whose base digest no longer matches that record is a baseline conflict and is
rejected before integration.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from agenthub_devops import compat, schema, util

META_DIR = ".devops"


class IsolationError(RuntimeError):
    pass


def workspace_path(root, task: dict) -> Path:
    return (Path(root) / task["workspace"]).resolve()


def _copy_baseline(source: Path, target: Path, items: list) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for item in items:
        src = source / item
        dst = target / item
        if src.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst,
                            ignore=shutil.ignore_patterns(*util.EXCLUDED_DIRS))
        elif src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)


def seed_tree(source, target, items) -> None:
    """Seed a directory tree with the frozen baseline scope (copy mode)."""
    _copy_baseline(Path(source), Path(target), list(items))


def _git(args, cwd) -> dict:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True)
    return {"exit_code": proc.returncode, "stdout": proc.stdout,
            "stderr": proc.stderr}


def git_available() -> bool:
    try:
        proc = subprocess.run(["git", "--version"], capture_output=True,
                              text=True, timeout=20)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def mirror_repo(root, draft: dict) -> Path:
    """Build (once) a local git mirror of the frozen baseline."""
    root = Path(root).resolve()
    mirror = root / "state" / "git_mirror" / draft["goal_id"]
    record = mirror / ".s09_mirror.json"
    if record.is_file():
        doc = util.read_json(record, {})
        if doc.get("baseline_digest") == draft["baseline_digest"]:
            return mirror
    if mirror.exists():
        shutil.rmtree(mirror)
    mirror.mkdir(parents=True)
    source = root / draft["source"]
    _copy_baseline(source, mirror, draft["baseline_items"])
    if not git_available():
        raise IsolationError("git is not available for worktree isolation")
    steps = [_git(["init", "-q"], mirror),
             _git(["config", "core.autocrlf", "false"], mirror),
             _git(["config", "core.eol", "lf"], mirror),
             _git(["config", "user.name", "S09 Devops"], mirror),
             _git(["config", "user.email", "s09@local.invalid"], mirror),
             _git(["add", "-A"], mirror),
             _git(["commit", "-q", "-m",
                   "baseline %s" % util.short(draft["baseline_digest"], 16)],
                  mirror)]
    for step in steps:
        if step["exit_code"] != 0:
            raise IsolationError("git mirror failed: %s" % step["stderr"].strip())
    util.write_json(record, {"schema": "s09.git-mirror/1",
                             "baseline_digest": draft["baseline_digest"],
                             "created_at": util.now(),
                             "commit": _git(["rev-parse", "HEAD"], mirror)["stdout"].strip()})
    return mirror


def _create_worktree(root, draft, task) -> dict:
    ws = workspace_path(root, task)
    if ws.exists():
        raise IsolationError("workspace already exists: %s" % ws)
    ws.parent.mkdir(parents=True, exist_ok=True)
    mirror = mirror_repo(root, draft)
    step = _git(["worktree", "add", "--detach", str(ws), "HEAD"], mirror)
    if step["exit_code"] != 0:
        raise IsolationError("git worktree failed: %s" % step["stderr"].strip())
    commit = _git(["rev-parse", "HEAD"], ws)
    return {"mode": "worktree", "repo": str(mirror),
            "commit": commit["stdout"].strip(),
            "detail": "git worktree from local baseline mirror; user repo untouched"}


def _create_copy(root, draft, task) -> dict:
    ws = workspace_path(root, task)
    if ws.exists():
        raise IsolationError("workspace already exists: %s" % ws)
    source = Path(root) / draft["source"]
    _copy_baseline(source, ws, draft["baseline_items"])
    return {"mode": "copy", "repo": "", "commit": "",
            "detail": "independent baseline copy"}


def _write_meta(ws: Path, record: dict) -> None:
    util.write_json(ws / META_DIR / "workspace.json", record)
    util.write_json(ws / META_DIR / "baseline.json",
                    {"schema": "s09.workspace-baseline/1",
                     "digest": record["baseline_digest"],
                     "files": record["baseline_files"]})


def prepare(root, draft: dict, task: dict, *, force: bool = False) -> dict:
    """Create (or reuse) one workspace and claim exactly one assignment."""
    root = Path(root).resolve()
    ws = workspace_path(root, task)
    meta_path = ws / META_DIR / "workspace.json"

    prior = compat.get_entry(root, task["assignment_key"]) or {}
    if prior.get("status") == "CANCELLED":
        return {"task_id": task["task_id"], "status": "SKIPPED_CANCELLED",
                "workspace": str(ws), "assignment": prior,
                "detail": "task was cancelled; no workspace is created or reused"}

    if ws.exists() and meta_path.is_file() and not force:
        record = util.read_json(meta_path, {})
        if record.get("baseline_digest") != draft["baseline_digest"]:
            raise IsolationError(
                "%s was created from baseline %s but the draft is %s; "
                "re-prepare with --force or split again"
                % (task["task_id"], util.short(record.get("baseline_digest"), 12),
                   util.short(draft["baseline_digest"], 12)))
        return {"task_id": task["task_id"], "status": "REUSED_WORKSPACE",
                "workspace": str(ws), "mode": record.get("mode"),
                "baseline_digest": record.get("baseline_digest"),
                "assignment": prior or {"status": "RUNNING"}}

    claim = compat.claim(root, task["assignment_key"], task_id=task["task_id"],
                         batch_id=draft["goal_id"], workspace=str(ws))
    if not claim.get("claimed"):
        return {"task_id": task["task_id"], "status": "ALREADY_ASSIGNED",
                "assignment": claim,
                "workspace": claim.get("workspace") or str(ws),
                "detail": "task key already dispatched; not assigned again"}

    if force and ws.exists():
        shutil.rmtree(ws)
    mode = task["isolation"]
    detail = (_create_worktree(root, draft, task) if mode == "worktree"
              else _create_copy(root, draft, task))

    baseline_doc = util.baseline(ws, draft["baseline_items"],
                                label=task["task_id"])
    if baseline_doc["digest"] != draft["baseline_digest"]:
        raise IsolationError("%s baseline digest drifted during creation"
                             % task["task_id"])

    record = {
        "schema": "s09.workspace/1",
        "task_id": task["task_id"],
        "module_id": task["module_id"],
        "goal_id": draft["goal_id"],
        "owner": task["owner"],
        "mode": mode,
        "repo": detail.get("repo", ""),
        "commit": detail.get("commit", ""),
        "source": draft["source"],
        "items": draft["baseline_items"],
        "baseline_digest": baseline_doc["digest"],
        "baseline_files": baseline_doc["files"],
        "created_at": util.now(),
        "detail": detail.get("detail", ""),
    }
    _write_meta(ws, record)
    util.write_text(ws / "inputs" / "TASK_BRIEF.md",
                    _brief_text(root, draft, task))
    util.write_text(ws / "inputs" / "INTERFACE.md",
                    _interface_text(draft, task))
    compat.mark(root, task["assignment_key"], "RUNNING", workspace=str(ws))
    return {"task_id": task["task_id"], "status": "PREPARED",
            "workspace": str(ws), "mode": mode,
            "baseline_digest": baseline_doc["digest"],
            "assignment": claim}


def _brief_text(root, draft, task) -> str:
    goal_doc = {"modules": [{
        "module_id": task["module_id"], "task_id": task["task_id"],
        "title": task["title"], "goal": task["goal"], "kind": task["kind"],
        "owner": task["owner"], "owned_files": task["owned_files"],
        "interfaces": task["interfaces"],
        "definition_of_done": task["definition_of_done"],
        "depends_on": task["depends_on"],
    }], "goal_id": draft["goal_id"], "baseline": {"items": draft["baseline_items"],
                                                  "source": draft["source"]},
        "isolation": {"default_mode": task["isolation"], "per_module": {}},
        "release": draft["release"], "test": draft["test"]}
    return schema.render_task_brief(goal_doc, goal_doc["modules"][0],
                                    workspace=task["workspace"],
                                    baseline_digest=draft["baseline_digest"],
                                    patch_id=task["patch_id"])


def _interface_text(draft, task) -> str:
    lines = ["# 接口 — %s" % task["task_id"], "",
             "基线摘要: `%s`" % draft["baseline_digest"], "",
             "## 提供", ""]
    lines += ["- `%s`" % item for item in task["interfaces"]["provides"]] or ["- 无"]
    lines += ["", "## 依赖", ""]
    lines += ["- `%s`" % item for item in task["interfaces"]["consumes"]] or ["- 无"]
    lines += ["", "## 拥有文件", ""]
    lines += ["- `%s`" % item for item in task["owned_files"]]
    lines += ["", "## 依赖模块", ""]
    lines += ["- `%s`" % item for item in task["depends_on"]] or ["- 无"]
    lines += ["", "只写拥有文件；其余路径只读。基线一旦变化即视为冲突。", ""]
    return "\n".join(lines)


def read_meta(root, task) -> dict:
    ws = workspace_path(root, task)
    return util.read_json(ws / META_DIR / "workspace.json", {})


def baseline_map(root, task) -> dict:
    meta = read_meta(root, task)
    return {row["path"]: row["sha256"] for row in meta.get("baseline_files") or []}


def current_map(root, task) -> dict:
    ws = workspace_path(root, task)
    meta = read_meta(root, task)
    items = meta.get("items") or util.DEFAULT_BASELINE_ITEMS
    return {row["path"]: row["sha256"] for row in util.manifest(ws, items)}


def changes(root, task) -> list:
    """Added / modified files in the workspace, compared to its baseline."""
    base = baseline_map(root, task)
    current = current_map(root, task)
    rows = []
    for path in sorted(current):
        if path not in base:
            rows.append({"path": path, "status": "added",
                         "before_sha256": "", "after_sha256": current[path],
                         "bytes": (workspace_path(root, task) / path).stat().st_size})
        elif base[path] != current[path]:
            rows.append({"path": path, "status": "modified",
                         "before_sha256": base[path],
                         "after_sha256": current[path],
                         "bytes": (workspace_path(root, task) / path).stat().st_size})
    for path in sorted(base):
        if path not in current:
            rows.append({"path": path, "status": "deleted",
                         "before_sha256": base[path], "after_sha256": "",
                         "bytes": 0})
    return rows


def verify_workspace(root, task) -> dict:
    """Confirm the workspace still sits on the draft's frozen baseline."""
    meta = read_meta(root, task)
    if not meta:
        return {"ok": False, "reason": "workspace has no metadata"}
    ws = workspace_path(root, task)
    current = util.baseline(ws, meta.get("items") or util.DEFAULT_BASELINE_ITEMS)
    dirty = [row["path"] for row in changes(root, task)]
    return {"ok": True, "workspace": str(ws),
            "baseline_digest": meta.get("baseline_digest"),
            "baseline_age": "frozen" if not dirty else "modified (%d files)" % len(dirty),
            "current_digest": current["digest"]}


def prepare_all(root, draft: dict) -> dict:
    outcomes = []
    for task_id in draft.get("order") or []:
        task = next(row for row in draft["tasks"] if row["task_id"] == task_id)
        try:
            outcomes.append(prepare(root, draft, task))
        except Exception as exc:  # noqa: BLE001 - reported per task
            outcomes.append({"task_id": task_id, "status": "FAILED",
                             "error": "%s: %s" % (type(exc).__name__, exc)})
    doc = {"schema": "s09.workspace-prepare/1", "goal_id": draft["goal_id"],
           "outcomes": outcomes, "created_at": util.now(),
           "prepared": sum(1 for row in outcomes
                           if row["status"] in ("PREPARED", "REUSED_WORKSPACE"))}
    util.write_json(Path(root) / "state" / ("prepare_%s.json" % draft["goal_id"]), doc)
    return doc
