# -*- coding: utf-8 -*-
"""Command line: ``agenthub.cmd <command>``.

Designed for people who do not want to remember folders or env vars.  Every
command prints the fact it used (root, port, data dir) so the output can be
copied into a bug report.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import clients, cost, doctor, identity, lifecycle, paths, projects, report, update, views, vm, workflows


def _out(doc) -> None:
    print(json.dumps(doc, ensure_ascii=False, indent=2))


def _header() -> str:
    ident = identity.identity()
    return ("AgentHub %s · build %s · %s\n程序根 %s\n数据根 %s\n端口 %s"
            % (ident["version"], ident["build_id"], ident["channel"],
               ident["app_root"], ident["data_root"], paths.panel_port()))


def cmd_status(args) -> int:
    run = lifecycle.status()
    if args.json:
        _out(run)
        return 0
    state_text = {"RUNNING": "运行中", "STOPPED": "未运行",
                  "STARTING_OR_STALE": "进程在但端口无响应"}[run["state"]]
    print(_header())
    print("控制台 %s · pid %s · %s" % (state_text, run["pid"] or "-", run["url"]))
    if run["running"]:
        print("使用首页 %s" % run["start_page"])
    print("日志 %s" % run["log"])
    last = run.get("last_action") or {}
    if last:
        print("上次操作 %s %s %s" % (last.get("action"), "成功" if last.get("ok") else "失败",
                                  last.get("at") or ""))
    return 0 if run["running"] else 1


def cmd_start(args) -> int:
    result = lifecycle.start(open_browser=not args.no_open, port=args.port)
    if result.get("ok"):
        print(result.get("message") or "已启动")
        print(result.get("url") or paths.panel_url())
        return 0
    print("启动失败：%s" % result.get("error"))
    if result.get("detail"):
        print(result["detail"])
    if result.get("fix"):
        print("修复：%s" % result["fix"])
    return 1


def cmd_stop(args) -> int:
    result = lifecycle.stop()
    print(result.get("message") or result.get("error"))
    if result.get("fix"):
        print("修复：%s" % result["fix"])
    return 0 if result.get("ok") else 1


def cmd_restart(args) -> int:
    result = lifecycle.restart(open_browser=not args.no_open, port=args.port)
    print(result.get("message") or result.get("error"))
    if not result.get("ok"):
        print("修复：%s" % result.get("fix"))
    return 0 if result.get("ok") else 1


def cmd_doctor(args) -> int:
    doc = doctor.run()
    if args.json:
        _out(doc)
    else:
        print(doctor.render_text(doc))
    return 0 if doc["status"] == "OK" else (2 if doc["status"] == "WARN" else 1)


def cmd_open(args) -> int:
    if getattr(args, "workspace", False):
        result = lifecycle.open_workspace_window()
        print(result.get("message") or result.get("error") or "已打开")
        return 0 if result.get("ok") else 1
    ok = lifecycle.open_page(args.view)
    print("已打开 %s" % (paths.panel_url() + ("/start.html" if args.view == "start"
                                            else "/?view=" + args.view)) if ok
          else "无法自动打开，请手动访问 %s/start.html" % paths.panel_url())
    return 0 if ok else 1


def cmd_where(args) -> int:
    ident = identity.identity()
    doc = {
        "version": ident["version"], "build": ident["build_id"],
        "channel": ident["channel"], "identity_state": ident["identity_state"],
        "app_root": ident["app_root"], "data_root": ident["data_root"],
        "l05_data_root": ident["l05_data_root"],
        "projects_root": str(paths.projects_root()),
        "logs": str(paths.panel_log()), "config": str(paths.APP_ROOT / "config"),
        "ux_state": str(paths.state_dir()),
    }
    if args.json:
        _out(doc)
    else:
        print(_header())
        print("项目        %s" % doc["projects_root"])
        print("控制台数据  %s" % doc["l05_data_root"])
        print("日志        %s" % doc["logs"])
        print("配置        %s" % doc["config"])
        print("本层状态    %s" % doc["ux_state"])
    return 0


def cmd_overview(args) -> int:
    view = views.overview(args.project)
    if args.doctor:
        view["doctor"] = lifecycle.doctor_summary()
    if args.json:
        _out(view)
        return 0
    print(_header())
    print("控制台 %s" % ("运行中" if view["runtime"]["running"] else "未运行"))
    print("项目 %d 个" % view["projects"]["count"])
    print("客户端 已安装 %s · 已验证 %s" % (
        view["clients"].get("installed"), view["clients"].get("execution_verified")))
    if view["remote"].get("pending"):
        print("远程草稿待审批 %d 条（%s）" % (view["remote"]["pending"],
                                      view["remote"]["approve_command"]))
    print("低成本模式 %s" % (view["cost"].get("enabled") if view["cost"].get("available")
                          else "未集成"))
    print("工作流 %s" % ", ".join("%s/%s" % (i["title"], i["status"])
                               for i in view["workflows"]["items"]))
    print("VM %s" % ("就绪" if view["workspace"]["vm"]["ready"] else "未就绪 → %s"
                     % view["workspace"]["browser"]["url"]))
    return 0


def cmd_projects(args) -> int:
    doc = projects.summary()
    if args.json:
        _out(doc)
        return 0
    print("项目根 %s · %d 个" % (doc["root"], doc["count"]))
    for item in doc["items"]:
        steps = item["steps"]
        print("  %-28s %d/%d 完成 · %s" % (item["name"], steps["done"], steps["total"],
                                        (item["goal"] or "")[:60]))
    return 0


def cmd_new(args) -> int:
    result = projects.create(args.goal, name=args.name or "", folder=args.folder or "")
    if not result.get("ok"):
        print(result.get("error"))
        if result.get("fix"):
            print("修复：%s" % result["fix"])
        return 1
    info = result["project"]
    print("已创建：%s" % (info.get("path") or info))
    for step in result.get("next") or []:
        print("- %s" % step)
    return 0


def cmd_import(args) -> int:
    result = projects.import_folder(args.path, name=args.name or "", goal=args.goal or "",
                                    mode=args.mode)
    if not result.get("ok"):
        print(result.get("error"))
        if result.get("fix"):
            print("修复：%s" % result["fix"])
        return 1
    print("%s · %s" % (result.get("message"), result.get("project")))
    return 0


def cmd_report(args) -> int:
    if not args.project:
        doc = projects.summary()
        current = doc.get("current") or (doc["items"][0] if doc["items"] else None)
        if not current:
            print("没有项目；先 agenthub.cmd new \"目标一句话\"")
            return 1
        project = current["path"]
    else:
        project = args.project
    try:
        doc = report.write(project) if args.save else report.build(project)
    except FileNotFoundError as exc:
        print(str(exc))
        return 1
    print(doc["report_md"])
    if doc.get("path"):
        print("已保存：%s" % doc["path"])
    return 0 if doc.get("complete") else 2


def cmd_workflows(args) -> int:
    doc = workflows.summary()
    if args.json:
        _out(doc)
    else:
        print("来源 %s · %d 个入口\n" % (doc["source"], doc["count"]))
        print(workflows.describe())
    return 0


def cmd_cost(args) -> int:
    if args.value in (None, "status"):
        doc = cost.summary()
        print("低成本模式 %s · %s · %s" % (
            "已集成" if doc["available"] else "未集成",
            doc["enabled"], doc["config"]))
        return 0
    want = args.value in ("on", "1", "true", "enable")
    result = cost.set_enabled(want)
    print(result.get("message") or result.get("error"))
    return 0 if result.get("ok") else 1


def cmd_update_check(args) -> int:
    if args.snapshot:
        doc = update.snapshot(args.label)
        print("已记录保护清单：%s" % doc["path"])
        return 0
    if args.compare:
        doc = update.compare(args.label)
        print(doc.get("message") or doc.get("error"))
        for change in doc.get("changes") or []:
            print("  %s %s" % (change["name"], change["change"]))
        return 0 if doc.get("ok") else 2
    doc = update.state()
    print(update.state()["note"])
    for item in doc["items"]:
        print("  %-16s %-6s %s" % (item["name"], "存在" if item["exists"] else "缺失",
                                  item["path"]))
    return 0


def cmd_vm(args) -> int:
    doc = vm.summary()
    if args.json:
        _out(doc)
    else:
        print(doc["detail"])
        print("兜底：%s" % doc["fallback"])
        print("浏览器工作空间：%s" % doc["browser"]["url"])
    return 0 if doc["ready"] else 2


def cmd_clients(args) -> int:
    doc = clients.summary()
    if args.json:
        _out(doc)
        return 0
    print("来源 %s · 已安装 %s · 已验证 %s" % (
        doc.get("source"), doc.get("installed"), doc.get("execution_verified")))
    for item in doc.get("items") or []:
        print("  %-14s %-10s %s" % (item["name"], item["readiness"],
                                   "已验证" if item["verified"] else "未验证"))
    print("向导：")
    for step in doc["wizard"]:
        print("  %s %s" % (step["title"], step.get("command") or ""))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agenthub",
                                     description="AgentHub 日常使用入口")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("start", help="启动控制台并打开使用首页")
    p.add_argument("--no-open", action="store_true")
    p.add_argument("--port", type=int, default=None)
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("stop", help="停止控制台")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("restart", help="重启控制台")
    p.add_argument("--no-open", action="store_true")
    p.add_argument("--port", type=int, default=None)
    p.set_defaults(func=cmd_restart)

    p = sub.add_parser("status", help="版本 / 数据目录 / 运行状态")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("doctor", help="一条命令体检")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("open", help="打开控制台页面")
    p.add_argument("--view", default="start")
    p.add_argument("--workspace", action="store_true", help="独立窗口打开工作空间")
    p.set_defaults(func=cmd_open)

    p = sub.add_parser("where", help="打印程序根、数据根、日志、配置位置")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_where)

    p = sub.add_parser("overview", help="面板首页的完整数据（JSON）")
    p.add_argument("--project", default=None)
    p.add_argument("--doctor", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_overview)

    p = sub.add_parser("projects", help="列出项目")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_projects)

    p = sub.add_parser("new", help="新建项目")
    p.add_argument("goal")
    p.add_argument("--name", default="")
    p.add_argument("--folder", default="")
    p.set_defaults(func=cmd_new)

    p = sub.add_parser("import", help="导入已有目录")
    p.add_argument("path")
    p.add_argument("--name", default="")
    p.add_argument("--goal", default="")
    p.add_argument("--mode", default="copy", choices=["copy", "link", "register"])
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("report", help="精简交付报告")
    p.add_argument("--project", default=None)
    p.add_argument("--save", action="store_true")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("workflows", help="四个工作流入口")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_workflows)

    p = sub.add_parser("cost", help="低成本模式 status/on/off")
    p.add_argument("value", nargs="?", default=None)
    p.set_defaults(func=cmd_cost)

    p = sub.add_parser("update-check", help="更新前后保护清单")
    p.add_argument("--snapshot", action="store_true")
    p.add_argument("--compare", action="store_true")
    p.add_argument("--label", default="before")
    p.set_defaults(func=cmd_update_check)

    p = sub.add_parser("vm", help="VMware 就绪度与浏览器兜底")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_vm)

    p = sub.add_parser("clients", help="AI 客户端状态与向导")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_clients)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        # Double-click / no args: the friendliest default is start.
        return cmd_start(argparse.Namespace(no_open=False, port=None))
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
