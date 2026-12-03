# -*- coding: utf-8 -*-
"""N04 command line.

    python -m n04_workflows.cli init
    python -m n04_workflows.cli templates
    python -m n04_workflows.cli draft --manifest batches\\demo_batch.json
    python -m n04_workflows.cli run --batch B_DEMO [--only T1,T2] [--dry-run]
    python -m n04_workflows.cli status --batch B_DEMO
    python -m n04_workflows.cli repair --batch B_DEMO --task T_A01 [--step F-W2]
    python -m n04_workflows.cli aggregate --batches B_DEMO B_FAULT
    python -m n04_workflows.cli release --task D01_release

One JSON object per command; exit code 3 on ``ok=false``.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

N04_ROOT = Path(__file__).resolve().parents[1]
if str(N04_ROOT) not in sys.path:
    sys.path.insert(0, str(N04_ROOT))
from agenthub_data_root import resolve as resolve_data_root  # noqa: E402


def default_root() -> Path:
    """Engineering state root: external by default in v0.3.0 deployments."""
    import os
    env = str(os.environ.get("AGENTHUB_ENGINEERING_ROOT") or "").strip().strip('"')
    if env:
        return Path(env).resolve()
    return (resolve_data_root("n04") / "engineering").resolve()


def _emit(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=None))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="n04-workflows")
    parser.add_argument("--root", default=str(default_root()))
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init")
    sub.add_parser("templates")

    p = sub.add_parser("draft")
    p.add_argument("--manifest", required=True)

    p = sub.add_parser("run")
    p.add_argument("--batch", required=True)
    p.add_argument("--only", default="")
    p.add_argument("--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("status")
    p.add_argument("--batch", required=True)

    p = sub.add_parser("repair")
    p.add_argument("--batch", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--step", default="")
    p.add_argument("--actions-json", default="")
    p.add_argument("--reason", default="")

    p = sub.add_parser("aggregate")
    p.add_argument("--batches", nargs="+", required=True)
    p.add_argument("--name", default="PROJECT_REPORT")

    p = sub.add_parser("release")
    p.add_argument("--task", required=True)

    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        if args.command == "init":
            from n04_workflows import catalog, hashing, payloads
            source = payloads.ensure_source(root / "source" / "snapshot_v0")
            digest = hashing.tree_digest(source)
            catalog.ensure_payloads(root)
            workflows = catalog.write_workflows(root / "workflows")
            hashing.write_json(root / "source" / "snapshot.json", digest)
            return _emit({"ok": True, "source": str(source),
                          "source_digest": digest["digest"],
                          "workflows": workflows})
        if args.command == "templates":
            from n04_workflows import catalog
            return _emit({"ok": True, "templates": {
                name: {"title": info["title"], "stages": info["stages"],
                       "summary": info["summary"]}
                for name, info in catalog.TEMPLATES.items()}})
        if args.command == "draft":
            from n04_workflows import batch
            doc = batch.draft(root, args.manifest)
            return _emit({"ok": True, "batch_id": doc["batch_id"],
                          "tasks": len(doc["tasks"]), "order": doc["order"],
                          "source_digest": doc["source_digest"],
                          "draft": str(root / "drafts" / (doc["batch_id"] + ".json"))})
        if args.command == "run":
            from n04_workflows import runner
            only = [item.strip() for item in args.only.split(",") if item.strip()]
            summary = runner.run_batch(root, args.batch, only=only or None,
                                       force=args.force, dry_run=args.dry_run)
            return _emit({"ok": True, **summary})
        if args.command == "status":
            from n04_workflows import batch, hashing, store
            draft_doc = batch.load(root, args.batch)
            rows = []
            for task_id in draft_doc.get("order") or []:
                ws = root / "tasks" / task_id
                result = hashing.read_json(ws / "RESULT.json", {})
                rows.append({"task_id": task_id, "template": batch.task_by_id(draft_doc, task_id)["template"],
                             "status": result.get("status") or "NOT_RUN",
                             "run_id": result.get("run_id"),
                             "level": result.get("verification_level")})
            return _emit({"ok": True, "batch_id": args.batch, "tasks": rows,
                          "assignments": len((store.load(root).get("tasks") or {}))})
        if args.command == "repair":
            from n04_workflows import batch, repair
            draft_doc = batch.load(root, args.batch)
            task = batch.task_by_id(draft_doc, args.task)
            actions = None
            if args.actions_json:
                actions = json.loads(Path(args.actions_json).read_text(encoding="utf-8-sig"))
            outcome = repair.repair_task(root, draft_doc, task,
                                         step_id=args.step, actions=actions,
                                         reason=args.reason)
            outcome.pop("result", None)
            return _emit({"ok": outcome["status"] == "COMPLETED", **outcome})
        if args.command == "aggregate":
            from n04_workflows import aggregate
            doc = aggregate.collect(root, args.batches)
            written = aggregate.write(root, doc, name=args.name)
            return _emit({"ok": True, **written,
                          "statuses": {row["task"]["task_id"]:
                                       row["result"].get("status")
                                       for row in doc["tasks"]}})
        if args.command == "release":
            from n04_workflows import release
            return _emit({"ok": True, **release.generate(root, args.task)})
        raise ValueError("unknown command %r" % args.command)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _emit({"ok": False, "error": {"type": type(exc).__name__,
                                      "message": str(exc)}})
        return 3


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
