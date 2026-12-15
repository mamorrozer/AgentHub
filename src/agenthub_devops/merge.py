# -*- coding: utf-8 -*-
"""One merge plan for one integrator, plus a dry run that actually applies.

The plan is built from evidence, not intention:

* conflicting candidates are excluded with the conflict that excluded them;
* every remaining diff is applied to a fresh baseline tree;
* the resulting file hashes must equal the hashes recorded at registration;
* the merged tree is tested through the L04 gate;
* interface contracts are re-checked against the merged sources.

``commit`` repeats the same steps into a staging tree and only then writes the
release directory, guarded by the single-writer claim.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from agenthub_devops import (compat, conflicts, gate, interfaces, isolation,
                             lifecycle, patches, util)

SCHEMA = "s09.merge-plan/1"


class MergeError(RuntimeError):
    pass


def _new_plan_id(goal_id: str) -> str:
    return "MP_%s_%s" % (goal_id, util.stamp())


def _latest(entries: list) -> dict:
    return sorted(entries, key=lambda row: row.get("created_at") or "")[-1]


def select(draft: dict, candidates: list, conflict_doc: dict,
           cancelled=None) -> tuple:
    """Resolve which candidate survives per task; return (selected, excluded)."""
    cancelled = set(cancelled or [])
    order_index = {task_id: index
                   for index, task_id in enumerate(draft.get("order") or [])}
    by_patch = {row["patch_id"]: row for row in candidates}
    by_task = {}
    for row in candidates:
        by_task.setdefault(row["task_id"], []).append(row)
    blocked = {}

    def _block(patch_id: str, kind: str, detail: str) -> None:
        blocked.setdefault(patch_id, []).append({"kind": kind, "detail": detail})

    for row in conflict_doc.get("conflicts") or []:
        if row.get("severity") != "error":
            continue
        kind = row["kind"]
        if kind == "FILE_OVERLAP":
            group = [pid for pid in row.get("patch_ids") or [] if pid in by_patch]
            if not group:
                continue
            winner = min(group, key=lambda pid: (
                order_index.get(by_patch[pid]["task_id"], 10 ** 6), pid))
            for pid in group:
                if pid != winner:
                    _block(pid, kind, "overlaps %s on %s" % (winner, row.get("path")))
        elif kind == "INTERFACE_DUPLICATE_PROVIDER":
            tasks = [task for task in row.get("task_ids") or []
                     if task in order_index]
            if len(tasks) < 2:
                continue
            winner_task = min(tasks, key=lambda task: order_index[task])
            for task in tasks:
                if task == winner_task:
                    continue
                rows = by_task.get(task) or []
                if rows:
                    _block(_latest(rows)["patch_id"], kind,
                           "duplicate provider %s (kept %s)"
                           % (row.get("ref"), winner_task))
        elif row.get("patch_id"):
            _block(row["patch_id"], kind, row.get("detail") or kind)

    for entry in candidates:
        if entry.get("status") in ("TEST_FAILED", "REJECTED"):
            _block(entry["patch_id"], "TEST_FAILED",
                   "patch %s did not pass its module test" % entry["patch_id"])

    selected = []
    excluded = []
    included_tasks = set()
    for task_id in draft.get("order") or []:
        task = next(row for row in draft["tasks"] if row["task_id"] == task_id)
        if task_id in cancelled:
            excluded.append({"task_id": task_id, "patch_id": "", "status": "CANCELLED",
                             "reason": "task cancelled before integration",
                             "conflicts": []})
            continue
        rows = by_task.get(task_id) or []
        if not rows:
            excluded.append({"task_id": task_id, "patch_id": "", "status": "NO_PATCH",
                             "reason": "no candidate patch registered",
                             "conflicts": []})
            continue
        entry = _latest(rows)
        reasons = blocked.get(entry["patch_id"]) or []
        if reasons:
            status = ("TEST_FAILED"
                      if all(row["kind"] == "TEST_FAILED" for row in reasons)
                      else "BLOCKED_CONFLICT")
            excluded.append({"task_id": task_id, "patch_id": entry["patch_id"],
                             "status": status,
                             "reason": "; ".join(row["detail"] for row in reasons),
                             "conflicts": reasons})
            continue
        missing = [dep for dep in task.get("depends_on") or []
                   if dep not in included_tasks]
        if missing:
            excluded.append({"task_id": task_id, "patch_id": entry["patch_id"],
                             "status": "BLOCKED_DEPENDENCY",
                             "reason": "dependency not merged: %s" % ", ".join(missing),
                             "conflicts": []})
            continue
        selected.append({"task": task, "patch": entry})
        included_tasks.add(task_id)
    return selected, excluded


def build(root, draft: dict, *, integrator: str = "", dry_run: bool = True) -> dict:
    root = Path(root).resolve()
    lifecycle.assert_not_frozen(root, "merge", "merge-plan")
    conflict_doc = conflicts.analyse(root, draft)
    candidates = patches.live(root)
    cancelled = []
    for task in draft["tasks"]:
        entry = compat.get_entry(root, task["assignment_key"]) or {}
        if entry.get("status") == "CANCELLED":
            cancelled.append(task["task_id"])
    selected, excluded = select(draft, candidates, conflict_doc, cancelled)

    plan_id = _new_plan_id(draft["goal_id"])
    plan = {
        "schema": SCHEMA,
        "plan_id": plan_id,
        "goal_id": draft["goal_id"],
        "integrator": integrator or draft["release"]["integrator"],
        "baseline_digest": draft["baseline_digest"],
        "source": draft["source"],
        "created_at": util.now(),
        "dry_run": bool(dry_run),
        "release": {"dir": draft["release"]["dir"],
                    "single_writer": bool(draft["release"]["single_writer"])},
        "order": [row["task"]["task_id"] for row in selected],
        "patches": [],
        "excluded": excluded,
        "conflict_report": "checks/%s.conflicts.json" % draft["goal_id"],
    }

    tree = root / "merge" / "dryrun" / plan_id
    if tree.exists():
        shutil.rmtree(tree)
    isolation.seed_tree(root / draft["source"], tree, draft["baseline_items"])

    applied_all = True
    for row in selected:
        task = row["task"]
        entry = row["patch"]
        diff_path = root / entry["diff_path"]
        text = diff_path.read_text(encoding="utf-8")
        git_check = patches.git_apply_check(tree, text)
        outcome = patches.apply_unified(text, tree)
        hash_rows = []
        hashes_ok = True
        for file_row in entry.get("files") or []:
            target = tree / file_row["path"]
            actual = util.sha256_file(target) if target.is_file() else ""
            ok = bool(actual) and actual == file_row.get("after_sha256")
            hashes_ok = hashes_ok and ok
            hash_rows.append({"path": file_row["path"], "expected": file_row.get("after_sha256"),
                              "actual": actual, "ok": ok})
        patch_result = {
            "task_id": task["task_id"], "patch_id": entry["patch_id"],
            "diff_sha256": entry["diff_sha256"],
            "base_digest": entry.get("base_digest"),
            "apply": "OK" if outcome["ok"] and hashes_ok else "FAILED",
            "errors": list(outcome["errors"]),
            "hashes": hash_rows,
            "git_check": git_check,
            "files": [row["path"] for row in entry.get("files") or []],
        }
        if patch_result["apply"] != "OK":
            applied_all = False
            plan["patches"].append(patch_result)
            break
        plan["patches"].append(patch_result)

    tests = {"status": "NOT_RUN", "ran": 0, "passed": 0, "failed": 0}
    interface_doc = {"ok": False, "findings": [], "errors": 1}
    if applied_all:
        tests = gate.run(tree, draft["goal_id"], list(draft["test"]["command"]),
                         draft["test"]["timeout"]).get("tests") or tests
        interface_doc = interfaces.check(
            {"modules": draft["tasks"]}, tree,
            merged_task_ids=[row["task"]["task_id"] for row in selected],
            module_patch_map={row["task"]["task_id"]: row["patch"]["patch_id"]
                              for row in selected})

    plan["tests"] = tests
    plan["interfaces"] = {"ok": interface_doc["ok"], "errors": interface_doc["errors"],
                          "findings": interface_doc["findings"]}
    plan["tree"] = util.to_posix(tree.relative_to(root))
    included_tasks = {row["task_id"] for row in plan["patches"]}
    excluded_tasks = {row["task_id"] for row in excluded}
    accounted = True
    for row in conflict_doc.get("conflicts") or []:
        if row.get("severity") != "error":
            continue
        tasks = row.get("task_ids") or ([row["task_id"]] if row.get("task_id") else [])
        if not all(task in included_tasks or task in excluded_tasks for task in tasks):
            accounted = False
    plan["gates"] = {
        "patches_present": bool(plan["patches"]),
        "apply_ok": applied_all,
        "tests_green": tests.get("status") == "PASS",
        "interfaces_ok": bool(interface_doc["ok"]),
        "hashes_ok": applied_all and all(row["apply"] == "OK"
                                          for row in plan["patches"]),
        "conflicts_accounted": accounted,
    }
    plan["status"] = "READY" if all(plan["gates"].values()) else "BLOCKED"
    plan["conflict_summary"] = {
        "errors": conflict_doc["errors"], "warnings": conflict_doc["warnings"],
        "blocked_patches": conflict_doc["blocked_patches"],
        "committed": plan["status"] == "READY",
    }
    util.write_json(root / "merge" / ("%s.json" % plan_id), plan)
    util.write_json(root / "merge" / "current.json",
                    {"schema": "s09.merge-pointer/1", "plan_id": plan_id,
                     "status": plan["status"], "at": util.now(),
                     "path": "merge/%s.json" % plan_id})
    util.write_text(root / "merge" / "MERGE_PLAN.md", render_markdown(plan))
    return plan


def load(root, plan_id: str) -> dict:
    return util.read_json(Path(root) / "merge" / ("%s.json" % plan_id), {})


def commit(root, draft: dict, plan_doc: dict, *, integrator: str = "") -> dict:
    root = Path(root).resolve()
    plan = plan_doc or {}
    if not plan:
        raise MergeError("merge plan is required")
    if plan.get("status") != "READY":
        raise MergeError("plan %s is %s; refusing to write the release dir"
                         % (plan.get("plan_id"), plan.get("status")))
    writer = integrator or plan.get("integrator") or draft["release"]["integrator"]
    lifecycle.assert_not_frozen(root, "merge", "merge-commit")
    lifecycle.assert_not_frozen(root, "release", "release-write")
    claim = lifecycle.claim_release_writer(root, draft["release"]["dir"], writer,
                                          plan["plan_id"])
    if draft["release"].get("single_writer"):
        lifecycle.assert_writer(root, draft["release"]["dir"], writer)

    staging = root / "merge" / "staging" / plan["plan_id"]
    if staging.exists():
        shutil.rmtree(staging)
    isolation.seed_tree(root / draft["source"], staging, draft["baseline_items"])
    applied = []
    for row in plan["patches"]:
        entry = patches.get(root, row["patch_id"])
        if not entry:
            raise MergeError("patch %s disappeared between plan and commit"
                             % row["patch_id"])
        probe = patches.verify(root, row["patch_id"])
        if not probe.get("ok"):
            raise MergeError("patch %s failed hash verification at commit time"
                             % row["patch_id"])
        text = (root / entry["diff_path"]).read_text(encoding="utf-8")
        outcome = patches.apply_unified(text, staging)
        if not outcome["ok"]:
            raise MergeError("patch %s failed to apply: %s"
                             % (row["patch_id"], "; ".join(outcome["errors"])))
        for file_row in entry.get("files") or []:
            target = staging / file_row["path"]
            if util.sha256_file(target) != file_row.get("after_sha256"):
                raise MergeError("hash mismatch after applying %s (%s)"
                                 % (row["patch_id"], file_row["path"]))
        applied.append(row["patch_id"])

    tests = gate.run(staging, draft["goal_id"], list(draft["test"]["command"]),
                     draft["test"]["timeout"])
    if (tests.get("tests") or {}).get("status") != "PASS":
        raise MergeError("final gate failed on the staging tree; release not written")

    release_dir = root / draft["release"]["dir"]
    _archive_current(release_dir)
    _replace_tree(staging, release_dir, keep={".writer.json", ".history"})
    payload = _release_sums(release_dir, exclude={"BUILD_INFO.json",
                                                 "MERGE_PLAN.md", ".writer.json"})
    digest = util.digest_of([{"path": row["path"], "sha256": row["sha256"]}
                             for row in payload])
    build_info = {
        "schema": "s09.release-build/1",
        "plan_id": plan["plan_id"],
        "goal_id": draft["goal_id"],
        "integrator": writer,
        "writer_claim": claim.get("claim_id"),
        "baseline_digest": draft["baseline_digest"],
        "release_digest": digest,
        "patches": [{"task_id": row["task_id"], "patch_id": row["patch_id"],
                     "diff_sha256": row["diff_sha256"]} for row in plan["patches"]],
        "excluded": [{"task_id": row["task_id"], "patch_id": row["patch_id"],
                      "status": row["status"], "reason": row["reason"]}
                     for row in plan["excluded"]],
        "tests": tests.get("tests"),
        "gate_executor": tests.get("executor"),
        "file_count": len(payload),
        "created_at": util.now(),
        "single_writer": {"release_dir": draft["release"]["dir"], "writer": writer,
                          "enforced": bool(draft["release"]["single_writer"])},
    }
    util.write_json(release_dir / "BUILD_INFO.json", build_info)
    util.write_text(release_dir / "MERGE_PLAN.md", render_markdown(plan))
    all_files = _release_sums(release_dir)
    util.write_text(release_dir / "SHA256SUMS",
                    "".join("%s  %s\n" % (row["sha256"], row["path"])
                            for row in all_files))
    lifecycle.record_write(root, draft["release"]["dir"], writer, plan["plan_id"],
                           digest)

    for row in plan["patches"]:
        task = next((item for item in draft["tasks"]
                     if item["task_id"] == row["task_id"]), {})
        patches.set_status(root, row["patch_id"], "MERGED",
                           merged_plan=plan["plan_id"], merged_at=util.now())
        if task:
            compat.mark(root, task["assignment_key"], "COMPLETED",
                        merged=True, plan_id=plan["plan_id"],
                        patch_id=row["patch_id"])

    return {"schema": "s09.merge-commit/1", "plan_id": plan["plan_id"],
            "integrator": writer, "release_dir": util.to_posix(
                release_dir.relative_to(root)),
            "release_digest": digest, "files": len(all_files),
            "applied": applied,
            "tests": tests.get("tests"), "gate_executor": tests.get("executor"),
            "build_info": "release/BUILD_INFO.json",
            "committed_at": util.now()}


def _archive_current(release_dir: Path) -> None:
    if not release_dir.is_dir():
        return
    entries = [row for row in release_dir.iterdir()
               if row.name not in (".writer.json", ".history")]
    if not entries:
        return
    history = release_dir / ".history" / util.stamp()
    history.mkdir(parents=True, exist_ok=True)
    for row in entries:
        shutil.move(str(row), str(history / row.name))


def _replace_tree(source: Path, target: Path, *, keep=()) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for row in target.iterdir():
        if row.name in keep:
            continue
        if row.is_dir():
            shutil.rmtree(row)
        else:
            row.unlink()
    for row in source.iterdir():
        if row.name in (".agenthub_personal", "results", "__pycache__"):
            continue
        dst = target / row.name
        if row.is_dir():
            shutil.copytree(row, dst,
                            ignore=shutil.ignore_patterns(*util.EXCLUDED_DIRS))
        else:
            shutil.copyfile(row, dst)


def _release_sums(release_dir: Path, *, exclude=frozenset()) -> list:
    rows = []
    for path in sorted(release_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(release_dir).as_posix()
        if rel in ("SHA256SUMS",) or rel.startswith(".history/") or rel in exclude:
            continue
        rows.append({"path": rel, "sha256": util.sha256_file(path),
                     "bytes": path.stat().st_size})
    return rows


def render_markdown(plan: dict) -> str:
    lines = ["# 合并计划 — %s" % plan["plan_id"], "",
             "| 项 | 值 |", "| --- | --- |",
             "| 状态 | **%s** |" % plan["status"],
             "| 集成者 | `%s` |" % plan["integrator"],
             "| 冻结基线 | `%s` |" % util.short(plan["baseline_digest"], 16),
             "| 发行目录 | `%s`（单一写入者: %s） |" % (
                 plan["release"]["dir"],
                 "是" if plan["release"]["single_writer"] else "否"),
             "| 干跑树 | `%s` |" % plan.get("tree"), ""]
    lines += ["## 合并顺序", ""]
    for index, row in enumerate(plan["patches"], 1):
        lines.append("%d. `%s` ← %s（apply=%s，diff=%s）" % (
            index, row["patch_id"], row["task_id"], row["apply"],
            util.short(row["diff_sha256"], 12)))
    if not plan["patches"]:
        lines.append("- 无可合并补丁")
    lines += ["", "## 被排除", ""]
    if not plan["excluded"]:
        lines.append("- 无")
    for row in plan["excluded"]:
        lines.append("- `%s` / %s：%s（%s）" % (
            row["task_id"], row["patch_id"] or "—", row["status"], row["reason"]))
    lines += ["", "## 门控", "",
              "| 门 | 结果 |", "| --- | --- |"]
    for key, value in plan["gates"].items():
        lines.append("| %s | %s |" % (key, "通过" if value else "**未通过**"))
    tests = plan.get("tests") or {}
    lines += ["", "## 合成测试", "",
              "- 执行 %s，通过 %s，失败 %s，退出码 %s" % (
                  tests.get("ran"), tests.get("passed"), tests.get("failed"),
                  tests.get("exit_code")),
              "- 接口检查: %s，错误 %d" % (
                  "通过" if (plan.get("interfaces") or {}).get("ok") else "未通过",
                  (plan.get("interfaces") or {}).get("errors", 0)), ""]
    return "\n".join(lines)
