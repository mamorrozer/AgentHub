# -*- coding: utf-8 -*-
"""Local CLI.  This is the only place where an S03 grant can be approved."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys


def _print(payload, as_json: bool) -> int:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(_human(payload))
    return 0 if payload.get("ok") is not False else 2


def _human(payload: dict) -> str:
    if "project" in payload and payload.get("ok"):
        profile = payload["project"]
        return ("项目 %s · %s\n目标：%s\n路径：%s\n导入方式：%s\n"
                "只读授权：%s\nK07：%s" % (
                    profile.get("project_id"), profile.get("display_name"),
                    profile.get("goal"), (profile.get("target") or {}).get("path"),
                    profile.get("import_mode"),
                    (profile.get("grant") or {}).get("active_id"),
                    (profile.get("k07") or {}).get("revision")))
    if payload.get("projects") is not None:
        lines = ["项目数：%s" % payload.get("count")]
        for row in payload.get("projects") or []:
            lines.append("- %s  %s  %s  授权=%s  K07=%s" % (
                row.get("project_id"), row.get("display_name") or "",
                row.get("stack") or "", (row.get("grant") or {}).get("mode") or "无",
                "in" if (row.get("k07") or {}).get("present") else "out"))
        return "\n".join(lines)
    if payload.get("token") and payload.get("scan"):
        scan = payload["scan"]
        return ("扫描完成（只读，未执行）\n项目 ID：%s\n主栈：%s（%s）\n"
                "目标：%s\n冲突：%s\n下一步：%s" % (
                    payload.get("project_id"),
                    (scan.get("stack") or {}).get("primary_label"),
                    (scan.get("stack") or {}).get("confidence"),
                    payload.get("target"),
                    payload.get("blocking_conflicts") or "无",
                    payload.get("next")))
    if payload.get("ticket"):
        return ("授权预览已生成（尚未生效）\n模式：%s\n票据：%s\n"
                "本地审批：%s" % (payload["grant"].get("mode"), payload["ticket"],
                                 (payload.get("approval") or {}).get("command")))
    if payload.get("grant") and payload.get("k07"):
        return ("授权已更新：%s\nK07 revision：%s，工程数：%s" % (
            payload["grant"].get("status"),
            (payload.get("k07") or {}).get("revision"),
            (payload.get("k07") or {}).get("projects")))
    if payload.get("preservation"):
        p = payload["preservation"]
        return ("已退出登记；删除文件数=%s\n保留复核：%s/%s（missing=%s, changed=%s）" % (
            payload.get("deleted_files", 0), p.get("preserved_files"),
            p.get("checked_files"), len(p.get("missing") or []),
            len(p.get("changed") or [])))
    if payload.get("k07") and "project_count" in payload.get("k07", {}):
        k = payload["k07"]
        return "K07: ok=%s project_count=%s revision=%s fail_closed=%s" % (
            k.get("ok"), k.get("project_count"), k.get("revision"), k.get("fail_closed"))
    return json.dumps(payload, ensure_ascii=False, indent=2)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agenthub-projects",
                                     description="S03 项目接入与权限工作台（本机）")
    parser.add_argument("--data-dir", default="", help="覆盖 S03 数据根（默认 AGENTHUB_DATA_DIR）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    sub = parser.add_subparsers(dest="command")

    scan = sub.add_parser("scan", help="只读扫描一个目录")
    scan.add_argument("source")

    imp = sub.add_parser("import", help="扫描并导入（默认复制到 data/projects）")
    imp.add_argument("source")
    imp.add_argument("--name", default="")
    imp.add_argument("--goal", default="")
    imp.add_argument("--mode", choices=("copy", "attach"), default="copy")

    plan = sub.add_parser("import-plan", help="只生成导入预览与票据")
    plan.add_argument("source")
    plan.add_argument("--name", default="")
    plan.add_argument("--goal", default="")
    plan.add_argument("--mode", choices=("copy", "attach"), default="copy")

    apply = sub.add_parser("import-apply", help="使用票据执行导入")
    apply.add_argument("token")

    approve = sub.add_parser("approve", help="本地审批一条待生效授权")
    approve.add_argument("ticket")

    revoke = sub.add_parser("revoke", help="撤销一条授权")
    revoke.add_argument("grant_id")
    revoke.add_argument("--reason", default="local revoke")

    detail = sub.add_parser("show", help="项目详情与时间线")
    detail.add_argument("project_id")

    grants_cmd = sub.add_parser("grants", help="授权列表")
    grants_cmd.add_argument("project_id", nargs="?", default="")

    exit_cmd = sub.add_parser("exit", help="安全退出（只解除登记，不删除文件）")
    exit_cmd.add_argument("project_id")

    sub.add_parser("list", help="项目列表")
    sub.add_parser("refresh", help="清理过期授权并重新投影 K07")
    sub.add_parser("health", help="组件健康")
    sub.add_parser("policy", help="K07 策略状态")
    serve = sub.add_parser("serve", help="启动独立 UI（loopback）")
    serve.add_argument("--port", type=int, default=8931)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "data_dir", ""):
        # v0.4.2: one import must point *every* projection at the same root.
        # Only S03 used to be redirected, so the N02 allowlist sync aborted with
        # DATA_ROOT_UNSET and the four views could never agree (AH05 residual).
        resolved = os.path.abspath(os.path.expanduser(args.data_dir))
        os.environ["AGENTHUB_S03_DATA"] = resolved
        os.environ["AGENTHUB_DATA_DIR"] = resolved
        os.environ.setdefault("AGENTHUB_N02_CONFIG",
                              os.path.join(resolved, "config", "n02.json"))
    if not getattr(args, "command", None):
        parser.print_help()
        return 1
    try:
        from . import k07, service, grants
    except Exception as exc:  # noqa: BLE001
        print("[ERROR] 模块不可用: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2
    try:
        if args.command == "scan":
            return _print(service.scan_project(args.source), args.json)
        if args.command == "import":
            result = service.import_now(args.source, name=args.name, goal=args.goal,
                                       import_mode=args.mode)
            if result.get("already_registered"):
                return _print({"ok": True, "project": result["profile"],
                               "already_registered": True,
                               "message": result["message"]}, args.json)
            return _print({"ok": bool(result.get("ok")),
                           "status": result.get("status"),
                           "code": result.get("code"),
                           "project_id": result.get("project_id"),
                           "project": result["profile"],
                           "n02_sync": result.get("n02_sync"),
                           "consistency": result.get("consistency"),
                           "task_ready": result.get("task_ready"),
                           "message": result.get("message"),
                           "grant": result.get("grant"), "warning": result.get("warning")},
                          args.json)
        if args.command == "import-plan":
            return _print(service.import_preview(args.source, name=args.name,
                                                goal=args.goal,
                                                import_mode=args.mode), args.json)
        if args.command == "import-apply":
            return _print(service.import_apply(args.token), args.json)
        if args.command == "approve":
            if not sys.stdin.isatty():
                raise PermissionError("S03 approval requires a real local TTY")
            phrase = "APPROVE " + args.ticket
            if input("输入 %s 确认授权: " % phrase).strip() != phrase:
                raise PermissionError("approval confirmation does not match")
            from src.n02.approval import approver_identity
            return _print(service.grant_approve(args.ticket, approver_identity()), args.json)
        if args.command == "revoke":
            if not sys.stdin.isatty():
                raise PermissionError("S03 revocation requires a real local TTY")
            from src.n02.approval import approver_identity
            return _print(service.grant_revoke(args.grant_id, approver_identity(), args.reason), args.json)
        if args.command == "show":
            return _print(service.project_detail(args.project_id), args.json)
        if args.command == "grants":
            return _print(grants.list_grants(args.project_id or None), args.json)
        if args.command == "exit":
            return _print(service.exit_project(args.project_id), args.json)
        if args.command == "list":
            return _print(service.list_projects(), args.json)
        if args.command == "refresh":
            return _print(service.refresh(), args.json)
        if args.command == "health":
            return _print(service.health(), args.json)
        if args.command == "policy":
            return _print(k07.status(), args.json)
        if args.command == "serve":
            from . import ui_server
            return ui_server.main(["--port", str(args.port)])
    except Exception as exc:
        code = getattr(exc, "code", "CLI_ERROR")
        payload = {"ok": False, "code": code, "error": str(exc)}
        detail = getattr(exc, "detail", None)
        if detail:
            payload["detail"] = detail
        return _print(payload, args.json)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
