# -*- coding: utf-8 -*-
"""AA04 practical command line.

    python -m aa04_manual_collab tasks   --manifest REAL_BATCH.json
    python -m aa04_manual_collab pack    --manifest REAL_BATCH.json
    python -m aa04_manual_collab prompt  --manifest REAL_BATCH.json --task X
    python -m aa04_manual_collab import  --manifest REAL_BATCH.json --task X --file Y [--freeze]
    python -m aa04_manual_collab check   --manifest REAL_BATCH.json [--json]
    python -m aa04_manual_collab next    --manifest REAL_BATCH.json [--json]
    python -m aa04_manual_collab suggest --manifest REAL_BATCH.json [--json]
    python -m aa04_manual_collab snapshot --manifest REAL_BATCH.json --task X --file Y
    python -m aa04_manual_collab status  --manifest REAL_BATCH.json
    python -m aa04_manual_collab demo    [--keep]

Every command prints one JSON object; exit code 3 when ``ok=false``.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import (adapter, checks, demo as demo_mod, manifest, pack as pack_mod,
               prompt as prompt_mod, results, reuse, snapshot as snapshot_mod,
               store, suggest, util)


def _default_manifest(root: Path) -> Path:
    return root / "demo" / "manifest_batch1.json"


def _load(args):
    root = Path(args.root or reuse.WORKSPACE_ROOT).resolve()
    path = Path(args.manifest) if args.manifest else _default_manifest(root)
    batch = manifest.load(path, release_root=args.release or None,
                          project_root=str(reuse.PROJECT_ROOT))
    return root, batch, reuse.Reuse(args.release or None)


def _emit(payload: dict) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if payload.get("ok", True) else 3


def _packs_for(root, batch, reuse_facade, rebuild: bool = False):
    """Load saved packs, build the missing ones, never crash on one bad task."""
    existing = {} if rebuild else store.load_packs(root, batch["batch_id"])
    packs, errors = {}, {}
    for task in batch["tasks"]:
        tid = task["task_id"]
        pack = existing.get(tid)
        if pack and not rebuild:
            if (pack.get("pack_digest") and pack.get("mode") == task["mode"]
                    and pack.get("manifest_sha256") == batch["manifest_sha256"]):
                packs[tid] = pack
                continue
        try:
            packs[tid] = pack_mod.build(batch, task, reuse_facade)
        except Exception as exc:  # noqa: BLE001 - a broken task must not kill the batch
            errors[tid] = "%s: %s" % (type(exc).__name__, exc)
    return packs, errors


def cmd_init(args) -> int:
    root = Path(args.root or reuse.WORKSPACE_ROOT).resolve()
    for name in ("batches", "demo_workspaces", "evidence", "snapshots", "adapted"):
        (root / name).mkdir(parents=True, exist_ok=True)
    return _emit({"ok": True, "root": str(root), "layout": [
        "batches/<batch>/packs", "batches/<batch>/prompts",
        "batches/<batch>/imports/<task>", "batches/<batch>/receipts.jsonl",
        "batches/<batch>/index.json", "snapshots/<batch>/<task>/<run>",
        "adapted/<task>.RESULT.json", "evidence"],
        "authority": "projection-only"})


def cmd_tasks(args) -> int:
    root, batch, reuse_facade = _load(args)
    packs, errors = _packs_for(root, batch, reuse_facade)
    receipts = store.load_receipts(root, batch["batch_id"])
    index = checks.latest_receipts(receipts)
    rows = []
    for task in batch["tasks"]:
        receipt = index.get(task["task_id"])
        rows.append({
            "task_id": task["task_id"],
            "mode": task["mode"],
            "kind": task["kind"],
            "title": task["title"],
            "priority": task["priority"],
            "pack": "ok" if task["task_id"] in packs else "missing",
            "pack_error": errors.get(task["task_id"], ""),
            "scope": task["owned_files"] if task["mode"] == "dispatch"
                     else task["observed_scope"],
            "latest_receipt": None if not receipt else {
                "state": receipt["state"], "success": receipt.get("success"),
                "binding": (receipt.get("baseline") or {}).get("binding"),
                "run_id": receipt.get("run_id"),
                "imported_at": receipt.get("imported_at"),
            },
            "next_step": ("复制提示词派发" if task["mode"] == "dispatch"
                          and not receipt else
                          "导入结果 / 冻结证据" if not receipt else
                          "仅查询，无需动作"),
        })
    if not args.json:
        print("batch %s · %d tasks" % (batch["batch_id"], len(rows)))
        for row in rows:
            state = (row["latest_receipt"] or {}).get("state") or "-"
            print("  %-8s %-9s %-28s %s" % (row["task_id"], row["mode"], state,
                                            row["title"]))
            print("           scope: %s" % ", ".join(row["scope"]))
        print("> 回执不是批准；回填任务不会被重新派发。")
        return 0
    return _emit({"ok": True, "batch_id": batch["batch_id"], "tasks": rows,
                  "registered_only": batch.get("registered_only") or [],
                  "authority": "read-only projection"})


def cmd_pack(args) -> int:
    root, batch, reuse_facade = _load(args)
    packs_out, errors = {}, {}
    for task in batch["tasks"]:
        if args.task and task["task_id"] != args.task:
            continue
        try:
            pack = pack_mod.build(batch, task, reuse_facade)
            check = pack_mod.verify(pack, batch)
            saved = store.save_pack(root, pack, pack_mod.render_markdown(pack))
            packs_out[task["task_id"]] = {
                "mode": task["mode"],
                "pack_digest": pack["pack_digest"],
                "baseline": pack["baseline"]["digest"],
                "write_authority": pack["ownership"]["write_authority"]["mode"],
                "files": saved, "ok": check["ok"], "failed": check["failed"]}
        except Exception as exc:  # noqa: BLE001 - report per task
            errors[task["task_id"]] = "%s: %s" % (type(exc).__name__, exc)
    return _emit({"ok": all(p["ok"] for p in packs_out.values()) and not errors,
                  "batch_id": batch["batch_id"], "packs": packs_out,
                  "errors": errors,
                  "note": "pack 只是转交材料，不创建任务、不审批、不派发"})


def cmd_prompt(args) -> int:
    root, batch, reuse_facade = _load(args)
    packs, errors = _packs_for(root, batch, reuse_facade)
    out = {}
    for task in batch["tasks"]:
        if args.task and task["task_id"] != args.task:
            continue
        if task["mode"] == "backfill":
            out[task["task_id"]] = {
                "mode": "backfill", "not_required": True,
                "reason": "已完成任务只回填结果，不需要新提示词，也不会被重新派发"}
            continue
        pack = packs.get(task["task_id"])
        if not pack:
            out[task["task_id"]] = {"ok": False,
                                    "error": errors.get(task["task_id"], "no pack")}
            continue
        doc = prompt_mod.render(pack)
        check = prompt_mod.verify(doc)
        path = store.save_prompt(root, batch["batch_id"], doc)
        out[task["task_id"]] = {"chars": doc["chars"], "tokens": doc["tokens"],
                                "prompt_digest": doc["prompt_digest"],
                                "path": str(path), "ok": check["ok"],
                                "failed": check["failed"]}
    return _emit({"ok": all(v.get("ok", True) for v in out.values()),
                  "batch_id": batch["batch_id"], "prompts": out,
                  "note": "每份都是自包含提示词，可直接粘贴到新对话"})


def _resolve_source(path: Path, root: Path) -> Path:
    return path if path.is_absolute() else Path(root) / path


def cmd_snapshot(args) -> int:
    root, batch, reuse_facade = _load(args)
    packs, errors = _packs_for(root, batch, reuse_facade)
    task = manifest.by_id(batch, args.task)
    pack = packs.get(task["task_id"])
    if not pack:
        return _emit({"ok": False, "error": errors.get(task["task_id"], "no pack")})
    source = _resolve_source(Path(args.file), root)
    if not source.is_file():
        return _emit({"ok": False, "error": "file not found: %s" % source})

    spec = dict(pack.get("adapt") or {})
    spec["workspace"] = task["workspace"]
    if pack.get("adapt"):
        loaded = _adapt_if_needed(source, spec, batch, task, root)
        payload = loaded["payload"]
        rows = results._artifact_rows(payload)
    else:
        payload = results.load(source)["payload"] or {}
        rows = results._artifact_rows(payload)

    record = snapshot_mod.freeze(
        root, batch, task, source, rows,
        delivery_root=str(batch["project_root"]),
        run_id=args.run_id or (task["snapshot"] or {}).get("run_id") or "",
        result_schema=str(payload.get("schema") or ""),
        result_status=str(payload.get("status") or ""),
        label=(task["snapshot"] or {}).get("label") or "",
        baseline_paths=pack["baseline"]["paths"],
        baseline_root=pack["baseline"].get("root_kind") or "project")
    record["verify"] = snapshot_mod.verify_folder(record["folder"])
    return _emit({"ok": True, "batch_id": batch["batch_id"], "task_id": task["task_id"],
                  "snapshot": record,
                  "note": "冻结只复制证据，不改原目录；回执从此可独立复核"})


def _adapt_if_needed(source: Path, spec: dict, batch: dict, task: dict, root: Path) -> dict:
    spec = dict(spec or {})
    spec["workspace"] = task["workspace"]
    adapted = adapter.adapt(source, spec, batch["project_root"], task["task_id"])
    out_dir = Path(root) / "adapted"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / ("%s.RESULT.json" % task["task_id"])
    util.write_json(target, adapted["payload"])
    adapted["path"] = target
    return adapted


def cmd_import(args) -> int:
    root, batch, reuse_facade = _load(args)
    packs, errors = _packs_for(root, batch, reuse_facade)
    source = _resolve_source(Path(args.file), root)
    if not source.is_file():
        return _emit({"ok": False, "error": "file not found: %s" % source})
    if args.task:
        task_id = args.task
    else:
        loaded = results.load(source)
        payload = loaded["payload"] or {}
        task_id = str(payload.get("task_id") or "")
    if task_id not in packs:
        return _emit({"ok": False,
                      "error": "task %r has no pack in batch %s"
                               % (task_id, batch["batch_id"]),
                      "pack_errors": errors, "known_tasks": sorted(packs)})
    task = manifest.by_id(batch, task_id)
    pack = packs[task_id]

    adapt_trace = None
    if pack.get("adapt") and not args.no_adapt:
        adapted = _adapt_if_needed(source, pack["adapt"], batch, task, root)
        adapt_trace = adapted["trace"]
        if adapt_trace["rejections"]:
            blocked = [r for r in adapt_trace["rejections"]
                       if r["code"] in ("STATUS_UNMAPPED", "STATUS_ABSENT",
                                        "SOURCE_SCHEMA_MISMATCH",
                                        "ARTIFACT_FIELD_ABSENT")]
            if blocked:
                return _emit({"ok": False, "batch_id": batch["batch_id"],
                              "task_id": task_id,
                              "state": "REJECTED_BY_ADAPTER",
                              "fatal": [r["code"] for r in blocked],
                              "rejections": adapt_trace["rejections"],
                              "adapted_path": str(adapted["path"]),
                              "note": "适配器拒绝，不是导入失败；原文件未被修改"})
        source = adapted["path"]
        packed_source = adapted["trace"]["source"]["path"]
    else:
        packed_source = str(source)

    snapshot_record = None
    declared_snapshot = ((pack.get("snapshot") or {}).get("declared") or {})
    if args.snapshot_run or declared_snapshot:
        run_id = args.snapshot_run or declared_snapshot.get("run_id", "")
        snapshot_record = snapshot_mod.load(root, batch["batch_id"], task_id, run_id)
        if snapshot_record is None and args.freeze:
            rows = results._artifact_rows(results.load(source)["payload"] or {})
            rec = snapshot_mod.freeze(root, batch, task, source, rows,
                                      delivery_root=str(batch["project_root"]),
                                      run_id=run_id,
                                      label=(pack.get("snapshot") or {}).get("label") or "",
                                      baseline_paths=pack["baseline"]["paths"],
                                      baseline_root=pack["baseline"].get("root_kind")
                                      or "project")
            snapshot_record = snapshot_mod.load(root, batch["batch_id"], task_id,
                                                rec["run_id"])
            # the frozen copy is what gets imported, so the receipt binds to bytes
            source = Path(snapshot_record["folder"]) / "RESULT.source.json"
        elif snapshot_record is None and not args.allow_live:
            return _emit({
                "ok": False, "batch_id": batch["batch_id"], "task_id": task_id,
                "state": "SNAPSHOT_REQUIRED",
                "error": "本任务声明了证据快照，但没有归档；先运行 snapshot，"
                         "或加 --freeze 让导入自动冻结。",
                "hint": "python -m aa04_manual_collab snapshot --task %s --file <RESULT.json>"
                        % task_id})

    receipt = results.import_result(
        source, pack, batch,
        delivery_root=args.delivery_root or str(batch["project_root"]),
        known_baselines={tid: p["baseline"]["digest"] for tid, p in packs.items()},
        snapshot_record=snapshot_record)
    if adapt_trace:
        receipt["adaptation"] = adapt_trace
        receipt["original_source"] = {
            "path": adapt_trace["source"]["path"],
            "sha256": adapt_trace["source"]["sha256"],
            "bytes": adapt_trace["source"]["bytes"],
            "schema": adapt_trace["source"]["schema"],
            "status": adapt_trace["source"]["status"],
            "run_id": adapt_trace["source"]["run_id"],
        }
        receipt["open_items"] = receipt.get("open_items") or []
    receipt["imported_copy"] = store.save_import_source(root, receipt, source)
    store.append_receipt(root, receipt)
    index = store.rebuild_index(root, batch["batch_id"])
    return _emit({"ok": receipt["state"] != "REJECTED_BY_CHECK",
                  "batch_id": batch["batch_id"], "task_id": task_id,
                  "mode": receipt["mode"], "write_authority": receipt["write_authority"],
                  "receipt_id": receipt["receipt_id"], "state": receipt["state"],
                  "success": receipt["success"], "fatal": receipt["fatal"],
                  "warnings": receipt["warnings"],
                  "status_class": receipt["status_class"],
                  "product_acceptance": receipt["product_acceptance"],
                  "binding": receipt["baseline"]["binding"],
                  "facts": receipt["facts"]["counts"],
                  "checks_failed": [c for c in receipt["checks"]
                                    if not c["ok"] and c["severity"] != "info"],
                  "index_tasks": index["tasks"],
                  "adaptation_rejections": (adapt_trace or {}).get("rejections") or [],
                  "authority": receipt["authority"]})


def cmd_check(args) -> int:
    root, batch, reuse_facade = _load(args)
    packs, errors = _packs_for(root, batch, reuse_facade)
    receipts = store.load_receipts(root, batch["batch_id"])
    doc = checks.run(batch, packs, receipts, reuse_facade)
    for task in batch["tasks"]:
        if task["task_id"] in errors:
            for row in doc["readiness"]["tasks"]:
                if row["task_id"] == task["task_id"]:
                    row["reasons"].append("pack 失败: %s" % errors[task["task_id"]])
    ok = (doc["summary"]["ownership_errors"] == 0 and
          doc["summary"]["baseline_problems"] == 0)
    if not args.json:
        summary = dict(doc["summary"])
        rows = doc["readiness"]["tasks"]
        print("batch %s" % doc["batch_id"])
        print("summary: %s" % json.dumps(summary, ensure_ascii=False, sort_keys=True))
        for row in rows:
            print("  %-9s %-9s %-28s %s" % (row["task_id"], row["mode"], row["level"],
                                            "; ".join(row["reasons"]) or "-"))
        for conflict in doc["ownership"]["conflicts"]:
            print("  CONFLICT %s (%s): %s" % (conflict["kind"], conflict["severity"],
                                              ", ".join(conflict.get("tasks") or [])))
        for share in doc["ownership"]["read_sharing"]:
            print("  SHARED_READ %s (allowed)" % ", ".join(share["tasks"]))
        for task_id in doc["baseline"]["drift_or_mismatch"]:
            print("  BASELINE %s: drift / mismatch / tampered snapshot" % task_id)
        return 0 if ok else 3
    return _emit({"ok": ok, **doc})


def cmd_suggest(args) -> int:
    root, batch, reuse_facade = _load(args)
    packs, errors = _packs_for(root, batch, reuse_facade)
    receipts = store.load_receipts(root, batch["batch_id"])
    doc = suggest.run(batch, packs, receipts, reuse_facade)
    if not args.json:
        print("batch %s · parallel width %d · %s"
              % (doc["batch_id"], doc["parallel_width"], doc["decision"]))
        for row in doc["suggested_batch"]:
            print("  %-9s %-10s %-4s %s" % (row["task_id"], row["mode"],
                                            row["priority"], row["title"]))
        for row in doc["excluded"]:
            print("  skip %-9s %s" % (row["task_id"], row["reason"]))
        for item in doc["advisory"]["items"]:
            print("  TODO %-24s %s（来源 %s，需人工确认）"
                  % (item["id"], util.truncate(item["action"], 60),
                     item["source"]["task_id"]))
        print("> 仅建议：未创建、未批准、未执行、未合并。")
        return 0
    return _emit({"ok": True, **doc})


def cmd_status(args) -> int:
    root, batch, _ = _load(args)
    receipts = store.load_receipts(root, batch["batch_id"])
    index = store.rebuild_index(root, batch["batch_id"])
    return _emit({"ok": True, "batch_id": batch["batch_id"],
                  "receipts": len(receipts), "tasks": index["tasks"],
                  "authority": index["authority"]})


def cmd_demo(args) -> int:
    result = demo_mod.run(Path(args.root or reuse.WORKSPACE_ROOT),
                          reset=not args.keep)
    run = result["run"]
    bench = result["benchmark"]
    return _emit({
        "ok": True,
        "batch_id": run["batch_id"],
        "states": {r["task_id"]: r["state"] for r in result["receipts"]},
        "pre_dispatch": run["pre_dispatch"]["summary"],
        "post_import": run["post_import"]["summary"],
        "suggestion": [{"task": r["task_id"], "mode": r["mode"]}
                       for r in run["post_import"]["suggestion"]["suggested_batch"]],
        "negative_cases": run["negative_cases"],
        "benchmark": {"manual_steps": bench["manual_baseline"]["steps"],
                      "aa04_steps": bench["aa04"]["steps"],
                      "saved_steps": bench["saved"]["steps_saved"],
                      "saved_pct": bench["saved"]["steps_saved_pct"],
                      "chars": bench["saved"]["chars"]},
        "artifacts": ["DEMO_TASKBOOK.md", "DEMO_RESULT_IMPORT.json",
                      "WORKFLOW_BENCHMARK.json", "evidence/demo_run.log"]})


def cmd_selftest(args) -> int:
    root, batch, reuse_facade = _load(args)
    checks_out = []
    for task in batch["tasks"]:
        try:
            pack = pack_mod.build(batch, task, reuse_facade)
        except Exception as exc:  # noqa: BLE001
            checks_out.append({"id": "pack:%s" % task["task_id"], "ok": False,
                               "failed": ["%s: %s" % (type(exc).__name__, exc)]})
            continue
        checks_out.append({"id": "pack:%s" % task["task_id"],
                           **pack_mod.verify(pack, batch)})
        if task["mode"] == "dispatch":
            prompt = prompt_mod.render(pack)
            checks_out.append({"id": "prompt:%s" % task["task_id"],
                               **prompt_mod.verify(prompt)})
    bad = [c for c in checks_out if not c["ok"]]
    return _emit({"ok": not bad, "checks": checks_out,
                  "failed": [c["id"] for c in bad],
                  "reuse": reuse_facade.provenance()})


def build_parser() -> argparse.ArgumentParser:
    root_default = str(reuse.WORKSPACE_ROOT)
    parser = argparse.ArgumentParser(prog="aa04")
    parser.add_argument("--root", default=root_default)
    parser.add_argument("--release", default="")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init")

    for name, func in (("tasks", cmd_tasks), ("pack", cmd_pack),
                       ("prompt", cmd_prompt), ("import", cmd_import),
                       ("check", cmd_check), ("suggest", cmd_suggest),
                       ("next", cmd_suggest), ("status", cmd_status),
                       ("selftest", cmd_selftest), ("snapshot", cmd_snapshot)):
        item = sub.add_parser(name)
        item.add_argument("--manifest", default="")
        item.add_argument("--task", default="")
        if name == "import":
            item.add_argument("--file", required=True)
            item.add_argument("--delivery-root", default="")
            item.add_argument("--no-adapt", action="store_true")
            item.add_argument("--freeze", action="store_true")
            item.add_argument("--snapshot-run", default="")
            item.add_argument("--allow-live", action="store_true")
        if name == "snapshot":
            item.add_argument("--file", required=True)
            item.add_argument("--run-id", default="")
        if name in ("check", "suggest", "next", "tasks"):
            item.add_argument("--json", action="store_true")
        item.set_defaults(func=func)

    item = sub.add_parser("demo")
    item.add_argument("--keep", action="store_true")
    item.set_defaults(func=cmd_demo)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _emit({"ok": False, "error": {"type": type(exc).__name__,
                                     "message": str(exc)}})
        return 3


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
