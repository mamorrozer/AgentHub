# -*- coding: utf-8 -*-
"""Command line for the engineering context service.

Every command is offline and deterministic.  Nothing here starts a worker,
edits the project tree or pushes a repository.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config as C
from . import packer, taskbook as taskbook_mod
from .store import ContextStore


def _svc(args):
    from . import ContextService
    return ContextService.open(
        args.root, name=args.name or "", store_root=args.store,
        memory_store=args.memory_store, session_index=args.session_index,
        extra_paths=args.extra_path or None,
    )


def _print(payload, as_text: bool = False, text_field: str = "text") -> None:
    if as_text and isinstance(payload, dict) and payload.get(text_field):
        sys.stdout.write(payload[text_field])
        if not payload[text_field].endswith("\n"):
            sys.stdout.write("\n")
        return
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _write(path: str | Path | None, text: str) -> None:
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")


def cmd_refresh(args) -> int:
    svc = _svc(args)
    snapshot = svc.refresh(force=args.force)
    if args.write:
        out = Path(args.write)
        out.mkdir(parents=True, exist_ok=True)
        (out / "snapshot.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n",
                                           encoding="utf-8")
        for filename in ("CURRENT_STATUS.md", "DECISIONS.md", "KNOWN_ISSUES.md",
                         "NEXT_ACTIONS.md", "EVIDENCE_INDEX.md"):
            source = svc.store.summaries_dir / filename
            if source.is_file():
                (out / filename).write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    _print({k: snapshot[k] for k in ("project", "current_version", "input_digest", "counts", "scan")}
           | {"conflicts": snapshot["conflicts"]["counts"],
              "conflicts_detail": [
                  {"code": c["code"], "severity": c["severity"], "subject": c["subject"]}
                  for c in snapshot["conflicts"]["conflicts"]
              ]})
    return 0


def cmd_status(args) -> int:
    svc = _svc(args)
    _print(svc.summary()["CURRENT_STATUS"])
    return 0


def cmd_summary(args) -> int:
    svc = _svc(args)
    summary = svc.summary()
    if args.file:
        text = (svc.store.summaries_dir / args.file).read_text(encoding="utf-8")
        _write(args.out, text)
        if not args.out:
            sys.stdout.write(text)
        return 0
    _print(summary)
    return 0


def cmd_pack(args) -> int:
    svc = _svc(args)
    pack = svc.pack(kind=args.kind, mode=args.mode, task_text=args.task or "",
                    question=args.question or "", budget_chars=args.budget,
                    focus_paths=args.focus or None, save=not args.no_save)
    if args.out:
        _write(args.out, pack["text"])
    if args.explain:
        _print(packer.explain(pack))
    elif not args.out:
        _print(pack)
    return 0


def cmd_taskbook(args) -> int:
    svc = _svc(args)
    book = svc.taskbook(mode=args.mode)
    if args.out:
        _write(args.out, book["text"])
        _print({"out": args.out, "chars": book["chars"], "verification": book["verification"]})
    else:
        _print(book, as_text=args.text)
    return 0


def cmd_handoff(args) -> int:
    svc = _svc(args)
    handoff = svc.handoff(mode=args.mode)
    if args.out:
        _write(args.out, handoff["text"])
        _print({"out": args.out, "chars": handoff["chars"],
                "verification": handoff["verification"]})
    else:
        _print(handoff, as_text=args.text)
    return 0


def cmd_panel(args) -> int:
    svc = _svc(args)
    result = svc.panel(write=bool(args.write), out_dir=args.write)
    _print({"out_dir": result.get("out_dir"), "files": result.get("files"),
            "size_view": result["payload"]["size_view"] if "payload" in result else result["size_view"]})
    return 0


def cmd_retrieve(args) -> int:
    svc = _svc(args)
    _print(svc.retrieve(args.query, paths=args.paths or [], max_hits=args.max_hits))
    return 0


def cmd_lines(args) -> int:
    svc = _svc(args)
    _print(svc.read_lines(args.path, args.start, args.end))
    return 0


def cmd_history(args) -> int:
    svc = _svc(args)
    _print({"history": svc.history()})
    return 0


def cmd_verify(args) -> int:
    svc = _svc(args)
    book = svc.taskbook()
    _print({"verification": book["verification"],
            "chars": book["chars"], "refs": book["refs"]})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agenthub_context",
                                     description="AgentHub 工程上下文服务（确定性、离线）")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", required=True, help="项目根目录（只读）")
    common.add_argument("--name", default="", help="项目名")
    common.add_argument("--store", default=None, help="上下文存储目录（唯一可写位置）")
    common.add_argument("--memory-store", default=None, help="既有 memory store 根（只读）")
    common.add_argument("--session-index", default=None, help="既有 Session Index 文件（只读）")
    common.add_argument("--extra-path", action="append", default=[], help="显式允许的额外证据路径")

    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("refresh", parents=[common], help="增量刷新并生成五份摘要")
    p.add_argument("--force", action="store_true", help="忽略缓存重新解析全部源")
    p.add_argument("--write", default=None, help="额外导出一份快照与摘要的目录")
    p.set_defaults(func=cmd_refresh)

    p = sub.add_parser("status", parents=[common], help="打印 CURRENT_STATUS")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("summary", parents=[common], help="打印或导出摘要")
    p.add_argument("--file", default=None, choices=["CURRENT_STATUS.md", "DECISIONS.md",
                                                    "KNOWN_ISSUES.md", "NEXT_ACTIONS.md",
                                                    "EVIDENCE_INDEX.md"])
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_summary)

    p = sub.add_parser("pack", parents=[common], help="生成最小上下文包")
    p.add_argument("--kind", default="plan")
    p.add_argument("--mode", default="compact", choices=list(C.MODES))
    p.add_argument("--task", default="")
    p.add_argument("--question", default="")
    p.add_argument("--budget", type=int, default=None)
    p.add_argument("--focus", action="append", default=[])
    p.add_argument("--out", default=None)
    p.add_argument("--explain", action="store_true")
    p.add_argument("--no-save", action="store_true")
    p.set_defaults(func=cmd_pack)

    p = sub.add_parser("taskbook", parents=[common], help="生成新对话任务书")
    p.add_argument("--mode", default="full", choices=list(C.MODES))
    p.add_argument("--out", default=None)
    p.add_argument("--text", action="store_true", help="直接输出 markdown")
    p.set_defaults(func=cmd_taskbook)

    p = sub.add_parser("handoff", parents=[common], help="生成交接包")
    p.add_argument("--mode", default="full", choices=list(C.MODES))
    p.add_argument("--out", default=None)
    p.add_argument("--text", action="store_true")
    p.set_defaults(func=cmd_handoff)

    p = sub.add_parser("panel", parents=[common], help="生成控制台 JSON/HTML/TXT")
    p.add_argument("--write", default=None, help="输出目录")
    p.set_defaults(func=cmd_panel)

    p = sub.add_parser("retrieve", parents=[common], help="按关键词检索指定文件的命中行")
    p.add_argument("--query", required=True)
    p.add_argument("--paths", action="append", default=[])
    p.add_argument("--max-hits", type=int, default=12)
    p.set_defaults(func=cmd_retrieve)

    p = sub.add_parser("lines", parents=[common], help="按行号读取原文片段")
    p.add_argument("--path", required=True)
    p.add_argument("--start", type=int, required=True)
    p.add_argument("--end", type=int, default=None)
    p.set_defaults(func=cmd_lines)

    p = sub.add_parser("history", parents=[common], help="版本历史")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("verify", parents=[common], help="校验任务书引用")
    p.set_defaults(func=cmd_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # noqa: BLE001 - CLI surface keeps a stable JSON error
        sys.stderr.write(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                                    ensure_ascii=False) + "\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
