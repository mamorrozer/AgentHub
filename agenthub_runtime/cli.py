# -*- coding: utf-8 -*-
"""``python -m agenthub_runtime`` 命令行入口。

子命令：
    version              打印当前版本事实
    digest               打印源码摘要
    doctor               运行时体检（默认）
    bindings             MCP 绑定 / PYTHONPATH / 数据根扫描
    switch register|activate|status|list
    install audit|plan|apply
    storage report
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import bindings, doctor as doctor_mod, install_guard, storage, switch, version


def _print_json(doc) -> None:
    json.dump(doc, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
    sys.stdout.write("\n")


def cmd_version(args) -> int:
    doc = version.load_manifest(args.root)
    if args.json:
        _print_json(doc)
    else:
        print("version   : %s (%s)" % (doc.get("version"), doc.get("channel")))
        print("build_id  : %s" % doc.get("build_id"))
        print("baseline  : %s" % doc.get("baseline_id"))
        print("app_root  : %s" % version.APP_ROOT)
        print("digest    : %s" % (doc.get("source_digest") or "-"))
        print("components: %s" % ", ".join(sorted((doc.get("components") or {}).keys())))
    return 0


def cmd_digest(args) -> int:
    _print_json(version.source_digest(args.root, args.subdir))
    return 0


def cmd_doctor(args) -> int:
    doc = doctor_mod.doctor(args.root, scan_bindings=not args.no_bindings,
                            scan_selector=not args.no_selector)
    if args.text:
        print(doctor_mod.render_text(doc))
    else:
        _print_json(doc)
    if args.output:
        Path(args.output).write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                     encoding="utf-8")
    if doc["status"] == "FAIL" or (args.strict and doc["status"] == "WARN"):
        return 2
    return 0


def cmd_bindings(args) -> int:
    doc = {"bindings": bindings.scan(args.root), "env": bindings.env_report(args.root),
           "data_root": bindings.data_root_report(args.root)}
    _print_json(doc)
    return 0


SWITCH_ERROR_SCHEMA = "agenthub.runtime.switch-error/1"
# 非零且与 doctor FAIL / install 失败保持同一约定。
EXIT_SWITCH_REFUSED = 2


def _emit_switch_error(args, app_root, exc) -> None:
    """把 switch 的 ValueError 变成结构化输出，而不是 traceback。

    只做输出转换：调用方拿到非零退出码后立即中止，因此完整性校验失败时
    绝不会继续激活。原始异常类型与消息完整保留在 error 字段里供诊断。
    """
    doc = {
        "schema": SWITCH_ERROR_SCHEMA,
        "ok": False,
        "action": args.action,
        "profile": getattr(args, "profile", None),
        "app_root": app_root,
        "error": {
            "code": "SWITCH_REFUSED",
            "type": type(exc).__name__,
            "message": str(exc),
        },
        "hint": ("源码摘要与登记值不一致时不会激活。确认改动后加 --allow-drift "
                 "显式接受漂移，或先 register 重新登记当前摘要。"),
    }
    _print_json(doc)
    print("switch %s 被拒绝：%s" % (args.action, exc), file=sys.stderr)


def _switch_dispatch(args, app_root) -> int:
    if args.action == "register":
        record = switch.register(args.profile, app_root, args.data_root, args.interpreter,
                                 allow_weak=args.allow_weak_identity)
        _print_json(record)
        return 0
    if args.action == "activate":
        result = switch.activate(args.profile, app_root, allow_drift=args.allow_drift,
                                 activate_previous=args.previous)
        _print_json(result)
        print("已激活：%s (%s)" % (result["active_profile"], result["active"]["app_root"]),
              file=sys.stderr)
        return 0
    if args.action == "status":
        _print_json(switch.status(app_root))
        return 0
    if args.action == "list":
        doc = switch.status(app_root)
        for name, record in (doc.get("baselines") or {}).items():
            print("%-8s %s  %s" % (name, record.get("version"), record.get("app_root")))
        return 0
    raise SystemExit("unknown action")


def cmd_switch(args) -> int:
    app_root = args.app_root or str(version.APP_ROOT)
    try:
        return _switch_dispatch(args, app_root)
    except ValueError as exc:
        _emit_switch_error(args, app_root, exc)
        return EXIT_SWITCH_REFUSED


def cmd_install(args) -> int:
    if args.action == "audit":
        _print_json(install_guard.audit(args.target))
        return 0
    if args.action == "plan":
        _print_json(install_guard.plan(args.source, args.target,
                                       allow_overwrite_app=not args.refuse_conflicts))
        return 0
    report = install_guard.apply(args.source, args.target, dry_run=args.dry_run,
                                 force=args.force)
    _print_json(report)
    return 0 if report.get("ok") else 2


def cmd_storage(args) -> int:
    doc = storage.scan(args.root)
    if args.output:
        Path(args.output).write_text(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                     encoding="utf-8")
        Path(args.output).with_suffix(".md").write_text(storage.render_markdown(doc) + "\n",
                                                        encoding="utf-8")
    print(storage.render_markdown(doc))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agenthub_runtime",
                                     description="AgentHub 单一版本事实源 / runtime doctor")
    parser.add_argument("--root", default=None, help="程序根（默认按本文件位置解析）")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("version", help="打印版本事实")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_version)

    p = sub.add_parser("digest", help="打印源码摘要")
    p.add_argument("--subdir", default=None)
    p.set_defaults(func=cmd_digest)

    p = sub.add_parser("doctor", help="运行时体检")
    p.add_argument("--text", action="store_true", default=True)
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-bindings", action="store_true")
    p.add_argument("--no-selector", action="store_true")
    p.add_argument("--strict", action="store_true", help="WARN 也返回非零退出码")
    p.add_argument("--output", default=None)
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("bindings", help="MCP 绑定扫描")
    p.set_defaults(func=cmd_bindings)

    p = sub.add_parser("switch", help="开发版/发行版切换")
    p.add_argument("action", choices=["register", "activate", "status", "list"])
    p.add_argument("--profile", choices=["dev", "release"])
    p.add_argument("--app-root", default=None)
    p.add_argument("--data-root", default=None)
    p.add_argument("--interpreter", default=None)
    p.add_argument("--allow-drift", action="store_true")
    p.add_argument("--allow-weak-identity", action="store_true",
                   help="允许登记没有 VERSION.json 的旧发行目录（弱身份）")
    p.add_argument("--previous", action="store_true", help="回退到上一基线")
    p.set_defaults(func=cmd_switch)

    p = sub.add_parser("install", help="安装/更新保护")
    p.add_argument("action", choices=["audit", "plan", "apply"])
    p.add_argument("--source", default=None)
    p.add_argument("--target", default=None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--refuse-conflicts", action="store_true")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("storage", help="历史目录空间报告")
    p.add_argument("--root", default=str(storage.DEFAULT_ROOT))
    p.add_argument("--output", default=None)
    p.set_defaults(func=cmd_storage)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "doctor" and getattr(args, "json", False):
        args.text = False
    if not getattr(args, "func", None):
        args.command, args.text, args.json = "doctor", True, False
        args.no_bindings = args.no_selector = args.strict = False
        args.output = None
        return cmd_doctor(args)
    if args.command == "install" and args.action in {"plan", "apply"} and not args.source:
        parser.error("install %s 需要 --source" % args.action)
    if args.command == "install" and not args.target:
        parser.error("install 需要 --target")
    return args.func(args)
