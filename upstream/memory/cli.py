"""Command line interface.

    python -X utf8 -m memory.cli --store <dir> <command> ...

Commands operate on one project selected by --root or --project (registry key or
name).  `--json` prints the machine-readable payload instead of the human view.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config as C
from .api import ProjectMemory
from .registry import Registry
from .util import pretty_json, read_json


def _emit(payload, as_json: bool, text: str | None = None) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(text if text is not None else pretty_json(payload))


def _select(args) -> ProjectMemory:
    registry = Registry(args.store)
    if args.root:
        return ProjectMemory.open(args.root, name=args.name, store_root=args.store)
    if args.project:
        return ProjectMemory(registry.get(args.project))
    projects = registry.list_projects()
    if len(projects) == 1:
        return ProjectMemory(registry.get(projects[0]["key"]))
    raise SystemExit("please pass --root or --project (multiple projects registered)")


def cmd_init(args) -> int:
    pm = ProjectMemory.open(args.root, name=args.name, store_root=args.store, goal=args.goal)
    _emit({"key": pm.key, "root": str(pm.root), "revision": pm.memory.get("revision")}, args.json,
          f"initialised {pm.name} key={pm.key} rev={pm.memory.get('revision')}")
    return 0


def cmd_index(args) -> int:
    pm = _select(args)
    result = pm.refresh_index(force=args.force)
    totals = result.get("totals") or {}
    counters = result.get("counters") or {}
    text = (f"index rev={result.get('revision')} files={totals.get('files')} "
            f"added={len(result.get('added') or [])} changed={len(result.get('changed') or [])} "
            f"removed={len(result.get('removed') or [])} | hashed={counters.get('hashed')} "
            f"reused={counters.get('fingerprint_reuse')} summarised={counters.get('summarized')} "
            f"summary_cache_hits={counters.get('summary_cache_hits')}")
    _emit(result, args.json, text)
    return 0


def cmd_show(args) -> int:
    pm = _select(args)
    pm.ensure_index()
    stats = pm.stats()
    _emit(stats, args.json)
    return 0


def cmd_metrics(args) -> int:
    pm = _select(args)
    _emit({"metrics": pm.metrics_summary(), "stats": pm.stats()}, args.json)
    return 0


def cmd_task(args) -> int:
    pm = _select(args)
    record = read_json(args.json) if args.json_file else None
    if not record:
        record = {"title": args.title, "kind": args.kind, "model": args.model,
                  "summary": args.summary or "", "files_changed": args.file or []}
        if args.requirement:
            record["requirement"] = {"text": args.requirement, "summary": "requirement change"}
    else:
        record.setdefault("title", args.title or "task")
        record.setdefault("kind", args.kind)
        record.setdefault("model", args.model)
    result = pm.record_task(record)
    _emit(result, args.json, f"task {result['task_id']} rev={result['memory_revision']} "
                             f"files={len(result['files_changed'])}")
    return 0


def cmd_context(args) -> int:
    pm = _select(args)
    pack = pm.context(kind=args.kind, question=args.question or "", task_text=args.task or "",
                      budget_chars=args.budget, include_file_snippets=args.snippets,
                      focus_paths=args.focus or [])
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(pack["text"], encoding="utf-8", newline="\n")
    if args.json:
        print(json.dumps({k: v for k, v in pack.items() if k != "text"}, ensure_ascii=False, indent=2))
    else:
        print(pack["text"])
        print(f"\n--- pack {pack['pack_id']} | {pack['sizes']['packed_chars']} / {pack['sizes']['raw_chars']} chars "
              f"ratio={pack['sizes']['ratio']} tokens={pack['tokens']}" , file=sys.stderr)
    return 0


def cmd_handoff(args) -> int:
    pm = _select(args)
    pack = pm.handoff(to_model=args.to, from_model=args.from_model, budget_chars=args.budget,
                      write_dir=args.out)
    _emit({k: v for k, v in pack.items() if k != "text"}, args.json, pack["text"])
    return 0


def cmd_resume(args) -> int:
    pm = _select(args)
    pack = pm.resume(model_name=args.model, budget_chars=args.budget)
    if args.out:
        Path(args.out).mkdir(parents=True, exist_ok=True)
        (Path(args.out) / "RESUME.md").write_text(pack["text"], encoding="utf-8", newline="\n")
        (Path(args.out) / "RESUME.json").write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
    _emit({k: v for k, v in pack.items() if k != "text"}, args.json, pack["text"])
    return 0


def cmd_verify(args) -> int:
    pm = _select(args)
    pack = read_json(args.pack)
    if not pack:
        raise SystemExit(f"cannot read pack: {args.pack}")
    result = pm.verify(pack)
    _emit(result, args.json, f"verify {result['passed']}/{result['total']} ok={result['ok']}")
    return 0 if result["ok"] else 1


def cmd_search(args) -> int:
    pm = _select(args)
    hits = pm.search(args.query, limit=args.limit)
    if args.json:
        print(json.dumps(hits, ensure_ascii=False, indent=2))
    else:
        from .search import format_hits

        print(format_hits(hits))
    return 0


def cmd_edit(args) -> int:
    pm = _select(args)
    ops = read_json(args.json_file) if args.json_file else json.loads(args.ops or "[]")
    if isinstance(ops, dict):
        ops = [ops]
    result = pm.edit(ops, author=args.author, reason=args.reason)
    _emit(result, args.json, f"edit rev={result['revision']}: " + ", ".join(result["applied"]))
    return 0


def cmd_history(args) -> int:
    pm = _select(args)
    rows = pm.history()
    _emit(rows, args.json, "\n".join(f"rev {r['rev']:>4} {r['at']} {r.get('author')} — {r.get('reason')}" for r in rows))
    return 0


def cmd_rollback(args) -> int:
    pm = _select(args)
    result = pm.rollback(args.rev, author=args.author)
    _emit(result, args.json, f"rolled back to rev {args.rev}; new rev {result['revision']}")
    return 0


def cmd_backup(args) -> int:
    pm = _select(args)
    result = pm.backup(label=args.label or "")
    _emit(result, args.json, f"backup {result['file']} ({result['bytes']} bytes)")
    return 0


def cmd_backups(args) -> int:
    pm = _select(args)
    _emit(pm.backups(), args.json)
    return 0


def cmd_restore(args) -> int:
    pm = _select(args)
    result = pm.restore(args.file, author=args.author)
    _emit(result, args.json, f"restored; new rev {result['revision']}")
    return 0


def cmd_rebuild(args) -> int:
    pm = _select(args)
    result = pm.rebuild()
    _emit(result, args.json, f"rebuilt rev={result['revision']} from {result['tasks']} tasks")
    return 0


def cmd_list(args) -> int:
    rows = Registry(args.store).list_projects()
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for row in rows:
            print(f"{row['key']:<34} {row['name']:<20} files={row['files']:<6} tasks={row['tasks']:<4} rev={row['revision']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--store", default=argparse.SUPPRESS, help="store root")
    common.add_argument("--root", default=argparse.SUPPRESS, help="project root")
    common.add_argument("--project", default=argparse.SUPPRESS, help="registry key or project name")
    common.add_argument("--name", default=argparse.SUPPRESS, help="display name when using --root")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output")

    parser = argparse.ArgumentParser(prog="memory", description="AgentHub V1.4 project memory",
                                     parents=[common])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create the project store and memory", parents=[common])
    p.add_argument("--goal", default=None)
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("index", help="refresh the deterministic index", parents=[common])
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("show", help="show memory status", parents=[common])
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("metrics", help="context size accounting", parents=[common])
    p.set_defaults(func=cmd_metrics)

    p = sub.add_parser("task", help="record a completed task", parents=[common])
    p.add_argument("--title", default="")
    p.add_argument("--kind", default="develop")
    p.add_argument("--model", default="UNKNOWN")
    p.add_argument("--summary", default="")
    p.add_argument("--file", action="append", default=[])
    p.add_argument("--requirement", default="")
    p.add_argument("--json-file", default=None)
    p.set_defaults(func=cmd_task)

    p = sub.add_parser("context", help="build a minimal context pack", parents=[common])
    p.add_argument("--kind", default="plan")
    p.add_argument("--question", default="")
    p.add_argument("--task", default="")
    p.add_argument("--budget", type=int, default=C.DEFAULT_BUDGET_CHARS)
    p.add_argument("--snippets", type=int, default=0)
    p.add_argument("--focus", action="append", default=[])
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_context)

    p = sub.add_parser("handoff", help="build a model-switch handoff pack", parents=[common])
    p.add_argument("--to", required=True)
    p.add_argument("--from-model", default="UNKNOWN")
    p.add_argument("--budget", type=int, default=C.DEFAULT_BUDGET_CHARS)
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_handoff)

    p = sub.add_parser("resume", help="build a session-resume pack", parents=[common])
    p.add_argument("--model", default="UNKNOWN")
    p.add_argument("--budget", type=int, default=C.DEFAULT_BUDGET_CHARS)
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_resume)

    p = sub.add_parser("verify", help="verify a handoff/resume pack against the project", parents=[common])
    p.add_argument("--pack", required=True)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("search", help="search memory and index", parents=[common])
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("edit", help="apply versioned manual edits", parents=[common])
    p.add_argument("--ops", default="")
    p.add_argument("--json-file", default=None)
    p.add_argument("--author", default="operator")
    p.add_argument("--reason", default="manual edit")
    p.set_defaults(func=cmd_edit)

    p = sub.add_parser("history", help="memory revision history", parents=[common])
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("rollback", help="restore a previous revision as a new revision", parents=[common])
    p.add_argument("--rev", type=int, required=True)
    p.add_argument("--author", default="operator")
    p.set_defaults(func=cmd_rollback)

    p = sub.add_parser("backup", help="zip a project store snapshot", parents=[common])
    p.add_argument("--label", default="")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("backups", help="list backups", parents=[common])
    p.set_defaults(func=cmd_backups)

    p = sub.add_parser("restore", help="restore a backup", parents=[common])
    p.add_argument("--file", required=True)
    p.add_argument("--author", default="operator")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("rebuild", help="rebuild memory from the task log", parents=[common])
    p.set_defaults(func=cmd_rebuild)

    p = sub.add_parser("list", help="list registered projects", parents=[common])
    p.set_defaults(func=cmd_list)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    args = build_parser().parse_args(argv)
    for attr, default in (("store", None), ("root", None), ("project", None), ("name", None), ("json", False)):
        if not hasattr(args, attr):
            setattr(args, attr, default)
    if not args.store:
        args.store = str(C.DEFAULT_STORE_ROOT)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
