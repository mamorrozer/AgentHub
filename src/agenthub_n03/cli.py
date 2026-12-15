# -*- coding: utf-8 -*-
"""CLI for the N03 onboarding wizard.

Every command is safe by default: no prompt, no credential value, no global
config write.  ``verify run`` is the only real-request entry and requires both
an approval file and an explicit token-spend acknowledgement.

AE05 adds the paired project-config verbs under ``mcp``:
    mcp generate | verify | diagnose | remove | clients | template
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import (__version__, acceptance, credentials, diagnostics, inventory, mcp,
               mcp_verify, panel_api, policy)
from .util import redact_path, utc_now, write_json_atomic

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_GENERATED = ROOT / "generated"
DEFAULT_PANEL = ROOT / "config" / "panel" / "n03_panel_config.json"

CLIENT_CHOICES = list(mcp.CLIENTS)


def _emit(document: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(document, ensure_ascii=False, indent=2))
        return
    print(document if isinstance(document, str) else json.dumps(document, ensure_ascii=False, indent=2))


def _status(value: bool) -> str:
    return "是" if value else "否"


def _print_scan(document: dict) -> None:
    print("N03 客户端扫描（model_requests=0）")
    print("%-12s %-4s %-5s %-10s %-18s %-16s %s" % (
        "客户端", "安装", "CLI", "版本", "认证", "就绪度", "警告"))
    for item in document.get("clients") or []:
        warnings = ",".join(w.get("code", "") for w in item.get("warnings") or [])
        print("%-12s %-4s %-5s %-10s %-18s %-16s %s" % (
            item.get("key"), _status(item.get("installed")),
            _status(bool(item.get("selected")) or item.get("kind") == "local"), (item.get("version") or "-")[:10],
            item.get("auth_state"), item.get("readiness_level"), warnings))
    print("\n提示：安装 ≠ 已认证 ≠ 能力已声明 ≠ 实际执行已验证。")
    print("本扫描只读取可执行入口并可选执行 --version，从未发送模型请求。")


def _print_diagnosis(document: dict) -> None:
    stat = document.get("summary") or {}
    print("N03 配置诊断：%s（错误 %s / 警告 %s）" % (
        stat.get("verdict"), stat.get("errors"), stat.get("warnings")))
    for item in document.get("findings") or []:
        print("[%s] %-30s %-8s %s" % (item["severity"], item["code"],
                                      item["client"], item["message"]))
        if item.get("fix"):
            print("    修复：%s" % item["fix"])


def _print_plan(result: dict) -> None:
    print("N03 真实校验计划：%s / %s" % (result.get("client"), result.get("status")))
    if result.get("blocked_reason"):
        print("阻塞：%s — %s" % (result["blocked_reason"], result.get("detail")))
        if result.get("fix"):
            print("修复：%s" % result["fix"])
        return
    print("参数：%s" % json.dumps(result.get("argv"), ensure_ascii=False))
    print("模型：%s（%s），推理档：%s" % (
        result.get("model_choice", {}).get("model") or "客户端默认",
        result.get("model_choice", {}).get("model_source"),
        result.get("model_choice", {}).get("reasoning")))
    print("批准令牌：%s" % result.get("approval_token"))
    print("argv 已验证：%s" % result.get("argv_verified"))
    for line in result.get("instructions") or []:
        print(line)
    print("批准模板：")
    print(json.dumps(result.get("approval_template"), ensure_ascii=False, indent=2))


def cmd_scan(args) -> int:
    document = inventory.scan(probe=args.probe)
    if args.out:
        write_json_atomic(Path(args.out), document)
    _emit(document, args.json) if args.json else _print_scan(document)
    if not args.json and args.out:
        print("已写入：%s" % args.out)
    return 0


def cmd_diagnose(args) -> int:
    if args.mcp_ping and not args.allow_process:
        print("MCP_PING_REQUIRES_PROCESS_APPROVAL: add --allow-process", file=sys.stderr)
        return 2
    document = diagnostics.run(probe=args.probe, mcp_check=args.mcp_ping,
                               agenthub_root=Path(args.agenthub_root) if args.agenthub_root else None)
    if args.out:
        write_json_atomic(Path(args.out), document)
    _emit(document, args.json) if args.json else _print_diagnosis(document)
    if not args.json and args.out:
        print("已写入：%s" % args.out)
    return 0 if document["summary"]["verdict"] != "BLOCKED" else 1


def cmd_plan(args) -> int:
    document = inventory.scan(probe=args.probe)
    result = inventory.select_client(document, policy.normalize_mode(args.mode), task=args.task)
    _emit(result, args.json)
    return 0 if result.get("selected") else 1


def _mcp_generate(args) -> int:
    project = Path(args.project_dir) if args.project_dir else DEFAULT_GENERATED / args.client
    result = mcp.generate(args.client, project, agenthub_root=Path(args.agenthub_root)
                          if args.agenthub_root else None,
                          merge=args.merge, dry_run=args.dry_run,
                          allow_codex=getattr(args, "allow_codex", False),
                          opencode_legacy=getattr(args, "opencode_legacy", False))
    _emit(result, args.json)
    return 0 if result.get("status") in {"WRITTEN", "DRY_RUN", "ALREADY_PRESENT"} else 1


def _mcp_verify(args) -> int:
    record = mcp.CLIENTS.get(args.client) or {}
    if record.get("format") not in mcp.JSON_FORMATS:
        document = {"schema": "agenthub.n03.mcp-probe/1", "client": args.client,
                    "status": "NOT_APPLICABLE",
                    "reason": "NO_EXECUTABLE_PROJECT_CONFIG_FOR_THIS_CLIENT",
                    "generator": record.get("generator")}
        if args.out:
            write_json_atomic(Path(args.out), document)
        _emit(document, args.json)
        return 0
    path = mcp.config_path_for(args.client, Path(args.project_dir))
    if not path.is_file():
        document = {"schema": "agenthub.n03.mcp-probe/1", "client": args.client,
                    "status": "ERROR", "failure": "CONFIG_MISSING", "config_path": str(path)}
        if args.out:
            write_json_atomic(Path(args.out), document)
        _emit(document, args.json)
        return 1
    document = mcp.read_jsonc(path)
    entry = mcp.extract_server(document, args.client)
    if not entry:
        document = {"schema": "agenthub.n03.mcp-probe/1", "client": args.client,
                    "status": "ERROR", "failure": "SERVER_ENTRY_MISSING", "config_path": str(path)}
        if args.out:
            write_json_atomic(Path(args.out), document)
        _emit(document, args.json)
        return 1
    config = {"path": str(path), "server": entry, "spec": mcp.normalize_spec(entry, args.client)}
    result = mcp_verify.run(config, client=args.client, project_hint=args.project_hint or "",
                            timeout=float(args.timeout),
                            include_negative=not args.no_negative,
                            cwd=str(Path(args.project_dir)))
    if args.out:
        write_json_atomic(Path(args.out), result)
    if args.json:
        _emit(result, True)
    else:
        print("MCP 独立测试 Host：%s / %s" % (args.client, result.get("status")))
        info = result.get("initialize", {}).get("serverInfo", {})
        print("服务端：%s %s（产品 %s）" % (info.get("name"), info.get("version"),
                                            info.get("productVersion")))
        print("协议：%s；工具 %s 个" % (result.get("initialize", {}).get("protocolVersion"),
                                       (result.get("tools") or {}).get("count")))
        for call in result.get("calls") or []:
            print("  %-32s %-5s %s%s" % (call["name"],
                                          "OK" if call.get("ok") else "FAIL",
                                          "isError" if call.get("isError") else "ok",
                                          (" code=" + call["error_code"]) if call.get("error_code") else ""))
        if result.get("failed_calls"):
            print("失败调用：%s" % ", ".join(result["failed_calls"]))
    return 0 if result.get("status") == "PASS" else 1


def _mcp_diagnose(args) -> int:
    document = mcp.diagnose(args.client, Path(args.project_dir),
                            agenthub_root=Path(args.agenthub_root) if args.agenthub_root else None)
    if args.out:
        write_json_atomic(Path(args.out), document)
    if args.json:
        _emit(document, True)
    else:
        print("项目级 MCP 配置诊断：%s / %s" % (args.client, document.get("verdict")))
        for item in document.get("findings") or []:
            print("[%s] %-28s %s" % (item["severity"], item["code"], item["message"]))
    return 0 if document.get("verdict") == "OK" else 1


def _mcp_remove(args) -> int:
    document = mcp.remove(args.client, Path(args.project_dir), dry_run=args.dry_run)
    if args.out:
        write_json_atomic(Path(args.out), document)
    _emit(document, args.json)
    return 0 if document.get("status") in {"REMOVED", "NOT_PRESENT", "DRY_RUN"} else 1


def _mcp_template(args) -> int:
    document = mcp.template_document(args.client)
    if args.out:
        target = Path(args.out)
        if isinstance(document, str):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(document, encoding="utf-8", newline="\n")
        else:
            write_json_atomic(target, document)
        print("模板已写入：%s" % target)
        return 0
    if isinstance(document, str):
        print(document)
    else:
        print(json.dumps(document, ensure_ascii=False, indent=2))
    return 0


def cmd_mcp(args) -> int:
    handlers = {
        "generate": _mcp_generate,
        "verify": _mcp_verify,
        "diagnose": _mcp_diagnose,
        "remove": _mcp_remove,
        "template": _mcp_template,
        "clients": lambda a: _emit(mcp.registry_document(), True) or 0,
    }
    return handlers[args.action](args)


def cmd_credentials(args) -> int:
    if args.action == "check":
        document = credentials.diagnose(args.client)
        _emit(document, args.json)
        return 0 if document.get("state") in {"PRESENT_UNVERIFIED", "NOT_REQUIRED"} else 1
    document = credentials.guidance(args.client)
    if args.json:
        _emit(document, True)
    else:
        print(document["title"])
        print("本机变量：")
        for item in document.get("required_env") or []:
            print("  %s%s — %s" % (item["name"], "（秘密）" if item.get("secret") else "",
                                   item["value_hint"]))
        print("\n步骤：")
        for step in document.get("steps") or []:
            print("  " + step)
        print("\n禁止：")
        for line in document.get("never") or []:
            print("  - " + line)
    return 0


def cmd_models(args) -> int:
    document = inventory.scan(probe=False)
    index = inventory.record_index(document)
    item = index.get(args.client)
    if not item:
        print("未知客户端：%s" % args.client, file=sys.stderr)
        return 2
    _emit({
        "client": args.client,
        "catalog": item.get("model_catalog"),
        "policy": "模型默认为空=不改客户端默认；昂贵模型与 high 推理档需显式确认。",
    }, args.json)
    return 0


def cmd_panel(args) -> int:
    path = Path(args.out) if args.out else DEFAULT_PANEL
    panel_api.write(path, probe=args.probe)
    print("Panel 配置已写入：%s（无凭据、无模型请求）" % path)
    return 0


def cmd_verify(args) -> int:
    scan_document = inventory.scan(probe=False)
    result = acceptance.plan(args.client, task=args.task, model=args.model,
                             reasoning=args.reasoning,
                             confirm_expensive=args.confirm_expensive_model,
                             confirm_high=args.confirm_high_effort,
                             scan_document=scan_document,
                             probe_help=args.probe_help)
    if args.action == "plan":
        _emit(result, args.json) if args.json else _print_plan(result)
        return 0 if result.get("status") == "PLAN_ONLY" else 1
    if not args.execute:
        print("仅生成计划；实际执行需显式 --execute 与独立批准文件。")
        _emit(result, args.json) if args.json else _print_plan(result)
        return 0
    if not args.i_understand_this_spends_tokens:
        print("REFUSED: add --i-understand-this-spends-tokens", file=sys.stderr)
        return 2
    if not args.approval_file:
        print("APPROVAL_REQUIRED: --approval-file is required", file=sys.stderr)
        return 2
    if result.get("status") != "PLAN_ONLY":
        _emit(result, args.json) if args.json else _print_plan(result)
        return 1
    try:
        approval = json.loads(Path(args.approval_file).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        print("APPROVAL_UNREADABLE: %s" % exc, file=sys.stderr)
        return 2
    outcome = acceptance.execute(result, approval)
    _emit(outcome, args.json)
    return 0 if outcome.get("ok") else 1


def cmd_wizard(args) -> int:
    print("N03 AgentHub 客户端接入向导 %s" % __version__)
    document = inventory.scan(probe=False)
    _print_scan(document)
    print("\n选择协同模式：1) 仅 Leader  2) 仅 Worker  3) 两者兼容  4) 人工交接")
    choice = input("模式 [1-4]：").strip() or "3"
    mode = {"1": "leader", "2": "worker", "3": "both", "4": "manual"}.get(choice, "both")
    print("任务类型：1) 纯文本  2) 需要写文件  3) 代码审阅")
    task_choice = input("任务 [1-3]：").strip() or "1"
    task = {"1": "text", "2": "file_write", "3": "review"}.get(task_choice, "text")
    recommendation = inventory.select_client(document, mode, task=task)
    print("\n推荐：%s" % (recommendation.get("selected") or "无可用客户端"))
    if recommendation.get("rejected"):
        for item in recommendation["rejected"]:
            print("  跳过 %s：%s" % (item["client"], item["reason"]))
    if not recommendation.get("selected"):
        print("下一步：%s" % recommendation.get("manual_action"))
        return 1
    if not args.json and input("\n生成项目级 MCP 配置？[y/N] ").strip().lower() == "y":
        project = input("项目目录：").strip()
        if project:
            result = mcp.generate(recommendation["selected"], Path(project))
            print("MCP：%s %s" % (result.get("status"), result.get("path") or ""))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agenthub-n03",
                                     description="AgentHub AI client onboarding wizard")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="discover local clients")
    scan.add_argument("--probe", action="store_true", help="run --version only")
    scan.add_argument("--json", action="store_true")
    scan.add_argument("--out")
    scan.set_defaults(func=cmd_scan)

    diag = sub.add_parser("diagnose", help="no-model configuration diagnosis")
    diag.add_argument("--probe", action="store_true")
    diag.add_argument("--mcp-ping", action="store_true")
    diag.add_argument("--allow-process", action="store_true")
    diag.add_argument("--agenthub-root")
    diag.add_argument("--json", action="store_true")
    diag.add_argument("--out")
    diag.set_defaults(func=cmd_diagnose)

    plan = sub.add_parser("plan", help="recommend a client for a mode")
    plan.add_argument("--mode", required=True, choices=["leader", "worker", "both", "manual"])
    plan.add_argument("--task", default="text", choices=["text", "file_write", "review"])
    plan.add_argument("--probe", action="store_true")
    plan.add_argument("--json", action="store_true")
    plan.set_defaults(func=cmd_plan)

    mcp_parser = sub.add_parser("mcp", help="project-level MCP config lifecycle")
    mcp_sub = mcp_parser.add_subparsers(dest="action", required=True)

    mcp_gen = mcp_sub.add_parser("generate")
    mcp_gen.add_argument("--client", required=True, choices=CLIENT_CHOICES)
    mcp_gen.add_argument("--project-dir")
    mcp_gen.add_argument("--agenthub-root")
    mcp_gen.add_argument("--merge", action="store_true")
    mcp_gen.add_argument("--dry-run", action="store_true")
    mcp_gen.add_argument("--allow-codex", action="store_true",
                         help="AE05 policy: Codex stays disabled unless this is passed")
    mcp_gen.add_argument("--opencode-legacy", action="store_true",
                         help="emit the V1 shape (name directly under mcp) for old OpenCode")
    mcp_gen.add_argument("--json", action="store_true")
    mcp_gen.set_defaults(func=cmd_mcp)

    mcp_ver = mcp_sub.add_parser("verify", help="start the server exactly as the config declares")
    mcp_ver.add_argument("--client", required=True, choices=CLIENT_CHOICES)
    mcp_ver.add_argument("--project-dir", required=True)
    mcp_ver.add_argument("--project-hint", default="")
    mcp_ver.add_argument("--timeout", type=float, default=60.0)
    mcp_ver.add_argument("--no-negative", action="store_true")
    mcp_ver.add_argument("--json", action="store_true")
    mcp_ver.add_argument("--out")
    mcp_ver.set_defaults(func=cmd_mcp)

    mcp_diag = mcp_sub.add_parser("diagnose", help="static checks, no process started")
    mcp_diag.add_argument("--client", required=True, choices=CLIENT_CHOICES)
    mcp_diag.add_argument("--project-dir", required=True)
    mcp_diag.add_argument("--agenthub-root")
    mcp_diag.add_argument("--json", action="store_true")
    mcp_diag.add_argument("--out")
    mcp_diag.set_defaults(func=cmd_mcp)

    mcp_rm = mcp_sub.add_parser("remove", help="remove only the AgentHub entry, with a backup")
    mcp_rm.add_argument("--client", required=True, choices=CLIENT_CHOICES)
    mcp_rm.add_argument("--project-dir", required=True)
    mcp_rm.add_argument("--dry-run", action="store_true")
    mcp_rm.add_argument("--json", action="store_true")
    mcp_rm.add_argument("--out")
    mcp_rm.set_defaults(func=cmd_mcp)

    mcp_tpl = mcp_sub.add_parser("template", help="print a placeholder template")
    mcp_tpl.add_argument("--client", required=True, choices=CLIENT_CHOICES)
    mcp_tpl.add_argument("--out")
    mcp_tpl.set_defaults(func=cmd_mcp)

    mcp_cli = mcp_sub.add_parser("clients", help="print the client registry")
    mcp_cli.set_defaults(func=cmd_mcp)

    cred = sub.add_parser("credentials", help="local credential guidance / presence check")
    cred_sub = cred.add_subparsers(dest="action", required=True)
    for name in ("show", "check"):
        item = cred_sub.add_parser(name)
        item.add_argument("--client", required=True,
                          choices=["claude-code", "deepseek", "codex", "doubao", "workbuddy", "opencode"])
        item.add_argument("--json", action="store_true")
        item.set_defaults(func=cmd_credentials)

    models = sub.add_parser("models", help="show explicit model choices")
    models.add_argument("--client", required=True)
    models.add_argument("--json", action="store_true")
    models.set_defaults(func=cmd_models)

    panel = sub.add_parser("panel", help="export the Panel configuration")
    panel_sub = panel.add_subparsers(dest="action", required=True)
    panel_export = panel_sub.add_parser("export")
    panel_export.add_argument("--out")
    panel_export.add_argument("--probe", action="store_true")
    panel_export.set_defaults(func=cmd_panel)

    verify = sub.add_parser("verify", help="approved real acceptance entry")
    verify_sub = verify.add_subparsers(dest="action", required=True)
    for name in ("plan", "run"):
        item = verify_sub.add_parser(name)
        item.add_argument("--client", required=True,
                          choices=["claude-code", "deepseek", "codex", "doubao", "opencode", "workbuddy", "local"])
        item.add_argument("--task", default="text", choices=["text", "file_write", "review"])
        item.add_argument("--model")
        item.add_argument("--reasoning", default="unspecified",
                          choices=list(policy.EFFORT_LEVELS))
        item.add_argument("--confirm-expensive-model", action="store_true")
        item.add_argument("--confirm-high-effort", action="store_true")
        item.add_argument("--probe-help", action="store_true")
        item.add_argument("--approval-file")
        item.add_argument("--execute", action="store_true")
        item.add_argument("--i-understand-this-spends-tokens", action="store_true")
        item.add_argument("--json", action="store_true")
        item.set_defaults(func=cmd_verify)

    wizard = sub.add_parser("wizard", help="guided onboarding")
    wizard.add_argument("--json", action="store_true")
    wizard.set_defaults(func=cmd_wizard)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print("N03_ERROR: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
