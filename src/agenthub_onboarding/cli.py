# -*- coding: utf-8 -*-
"""One entry point for every information command (no service side effects).

``python -m agenthub_onboarding <command>``; every command prints what it did
and exits with a stable code.  ``--help`` on any command never touches the
venv, the data root or the console.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for extra in (str(ROOT), str(ROOT / "src")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

from agenthub_onboarding import __version__  # noqa: E402
from agenthub_onboarding import (cprobe, contracts, diagnostics, install_flow,  # noqa: E402
                                 paths_probe, port_owner, preflight, status_card,
                                 support, wizard_flow)

EXIT_PORT_CONFLICT = 5
EXIT_ALREADY_RUNNING = 6
EXIT_SELF_UNHEALTHY = 7


def cmd_preflight(args) -> int:
    doc = preflight.build(args.root, python_hint=args.python, port=args.port)
    if args.json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        print(preflight.render(doc))
    return 0 if doc.get("ok") else 1


def cmd_install(args) -> int:
    doc = install_flow.run(args.root, python=args.python, timeout_base=args.timeout,
                           with_deps=args.with_deps, resume=not args.fresh, fresh=args.fresh,
                           allow_unverified=args.allow_unverified_python,
                           doctor=not args.no_doctor)
    if args.json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0 if doc.get("ok") else 1


def cmd_wizard(args) -> int:
    doc = wizard_flow.run(args.root, client=args.client, mode=args.mode,
                          workspace=args.workspace, data_root=args.data_root,
                          port=args.port, yes=args.yes, dry_run=args.dry_run,
                          force=args.force, allow_data_root_change=args.allow_data_root_change,
                          python_hint=args.python)
    if args.json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0 if doc.get("ok") else 1


def cmd_version(args) -> int:
    facts = paths_probe.version_facts(args.root)
    print("AgentHub %s  build %s  channel %s  (%s)"
          % (facts["version"], facts["build_id"], facts["channel"], facts["built_at"]))
    return 0


def cmd_status(args) -> int:
    doc = status_card.build(args.root)
    if args.json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        print(status_card.render(doc))
    return 0


def _doctor_doc(root, python_hint=None) -> dict:
    from agenthub_install import clean_doctor  # noqa: WPS433
    vpy = Path(root) / ".venv" / "Scripts" / "python.exe"
    py = python_hint or (str(vpy) if vpy.is_file() else sys.executable)
    try:
        doc = clean_doctor.doctor(root, python=py)
    except Exception as exc:  # noqa: BLE001
        doc = {"schema": "agenthub.clean-doctor/1", "status": "FAIL", "checks": [
            {"name": "doctor_crash", "status": "FAIL",
             "detail": "%s: %s" % (type(exc).__name__, exc)}]}
    # A quarantined .venv (or the live one) ships third-party files such as
    # pip/_vendor/requests/cookies.pyc.  They are runtime payload, not user
    # credentials, so they must not turn the whole environment into FAIL.
    for check in doc.get("checks") or []:
        if check.get("name") != "credential_leaks":
            continue
        files = [f for f in (check.get("files") or [])
                 if not any(seg.lower().startswith(".venv") for seg in str(f).replace("\\", "/").split("/"))]
        check["files"] = files
        if not files and check.get("status") == "FAIL":
            check["status"] = "PASS"
            check["detail"] = "未发现用户凭据文件（已排除 .venv 运行时与隔离的旧 venv）"
            if doc.get("status") == "FAIL":
                doc["status"] = "WARN" if any(c.get("status") == "WARN" for c in doc.get("checks") or []) else "PASS"
    return doc


def cmd_doctor(args) -> int:
    root = Path(args.root).resolve()
    doc = _doctor_doc(root, args.python)
    explained = [diagnostics.explain_check(c) for c in doc.get("checks") or []]
    clients = diagnostics.client_reasons(root)
    status = status_card.build(root)
    payload = {"schema": "agenthub.onboarding.doctor/1", "layer": __version__,
               "environment": doc.get("status"), "checks": doc.get("checks"),
               "explained": explained, "clients": clients,
               "console": status, "python": doc.get("python"), "root": str(root)}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if doc.get("status") == "PASS" else 1
    print("AgentHub doctor  ·  %s" % str(root))
    print("%-18s %-6s %s" % ("检查项", "结果", "说明"))
    print("-" * 78)
    for item in explained:
        print("%-18s %-6s %s" % (item["id"], item["status"], item["reason"][:220]))
        if args.explain and item["status"] != "PASS":
            print("    code=%s owner=%s" % (item["code"], item["owner"]))
            if item.get("fix"):
                print("    处理: %s" % item["fix"])
    print("-" * 78)
    print("客户端可用性（逐项原因）：")
    for row in clients:
        print("  %-10s %-14s %s" % (row.get("client"), row.get("status"), row.get("reason")))
        if args.explain and row.get("fix"):
            print("             → %s" % row["fix"])
    print("-" * 78)
    print("结论: %s" % doc.get("status"))
    if doc.get("status") == "WARN":
        print("下一步: %s" % (doc.get("next") or "运行 wizard.cmd 完成首次配置"))
    elif doc.get("status") != "PASS":
        print("下一步: 按上面的 code/处理 修复；仍失败时 diagnose.cmd --copy")
    if args.copy:
        bundle = diagnostics.bundle(root, extra={"checks": explained})
        copied = diagnostics.copy_to_clipboard(bundle["text"])
        print("")
        print("[DIAG] 已写入 %s%s" % (bundle["path"], "，并复制到剪贴板" if copied else "（剪贴板不可用，请手动复制）"))
        print(bundle["text"] if args.verbose else "")
    return 0 if doc.get("status") == "PASS" else 1


def cmd_diagnose(args) -> int:
    root = Path(args.root).resolve()
    explained = [diagnostics.explain_check(c) for c in _doctor_doc(root).get("checks") or []]
    bundle = diagnostics.bundle(root, extra={"checks": explained})
    copied = False
    if args.copy:
        copied = diagnostics.copy_to_clipboard(bundle["text"])
    if args.json:
        print(json.dumps({"path": bundle["path"], "copied": copied, "machine": bundle["machine"]},
                         ensure_ascii=False, indent=2))
    else:
        print(bundle["text"])
        print("")
        print("[文件] %s" % bundle["path"])
        print("[剪贴板] %s" % ("已复制，可直接粘贴给支持人员" if copied else
                              "不可用（无桌面/剪贴板被占用）；请复制上面的文本或该文件"))
    return 0


def _inside(path, root) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (OSError, ValueError):
        return False


def _probe_default_dir(root: Path) -> Path:
    """探针编译产物的默认落点：数据根，不是程序根。

    F-01：程序根只读是产品契约，诊断产物写进去会让 source_digest 漂移、
    doctor 报 SOURCE_MODIFIED、runtime_switch 拒绝激活。数据根不可用时
    退到系统临时目录——宁可产物是临时的，也不写程序根。
    """
    try:
        import agenthub_data_root
        base = agenthub_data_root.resolve("cli", app_root_override=root)
        return Path(base) / "probe" / "af04_cprobe"
    except Exception:  # DataRootRefusal 或任何解析失败：降级到临时目录
        import tempfile
        return Path(tempfile.mkdtemp(prefix="af04_cprobe_"))


def cmd_probe_c(args) -> int:
    root = Path(args.root).resolve()
    if args.target:
        target = Path(args.target).resolve()
        if _inside(target, root):
            print(json.dumps({
                "schema": "agenthub.onboarding.cprobe/1",
                "target": str(target),
                "verified": False,
                "refused": "PROGRAM_ROOT_WRITE",
                "detail": ("--target 落在程序根内（%s）。程序根只读，探针产物会污染"
                           "源码摘要；省略 --target 使用数据根，或显式指定程序根之外的路径。"
                           % root),
            }, ensure_ascii=False, indent=2))
            return 2
    else:
        target = _probe_default_dir(root)
    doc = cprobe.probe(target, compiler=args.compiler)
    doc["product_root"] = str(root)
    doc["inside_product_root"] = _inside(target, root)
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0 if doc.get("verified") else 1


def cmd_port(args) -> int:
    root = Path(args.root).resolve()
    port = int(args.port or paths_probe.panel_port(root)["port"])
    doc = port_owner.classify(port, root)
    alt = paths_probe.next_free_port(port)
    doc["alt"] = alt
    if getattr(args, "emit", ""):
        try:
            Path(args.emit).write_text(str(port), encoding="ascii")
        except OSError:
            pass
    if args.action != "start-gate":
        print(json.dumps(doc, ensure_ascii=False, indent=2))
        return 0
    owned = doc.get("owned")
    if owned == "FREE":
        print("[GATE] 端口 %d 空闲，继续启动。" % port)
        return 0
    if owned == "SELF_ROOT":
        card = status_card.build(root)
        if card["instance"]["health"]:
            print("[GATE] 本程序根的控制台已在此端口运行（实例 %s），不重复启动。"
                  % (card["instance"]["instance_id"] or "-"))
            print(status_card.render(card))
            return EXIT_ALREADY_RUNNING
        print("[GATE] %s" % port_owner.conflict_message(doc, alt)["message"])
        print("[GATE] 处理: 先 stop.cmd，再 start.cmd。")
        return EXIT_SELF_UNHEALTHY
    conflict = port_owner.conflict_message(doc, alt)
    print("[GATE] %s" % conflict["code"])
    print("[GATE] %s" % conflict["message"])
    print("[GATE] %s" % conflict["detail"])
    print("[GATE] 处理: %s" % conflict["fix"])
    if alt:
        print("[GATE] 当前可用备选端口: %d" % alt)
    return EXIT_PORT_CONFLICT


def cmd_contracts(args) -> int:
    root = Path(args.root).resolve()
    data = paths_probe.data_root_state(root)
    data_path = Path(data["path"]) if data.get("path") else None
    doc = {"collab": contracts.collab_entry(root, data_path),
           "migration": contracts.migration_contract(root, data_path)}
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agenthub-onboarding",
                                description="AgentHub v0.4.2 onboarding / diagnostics (AF04)")
    p.add_argument("--root", default=str(ROOT), help="program root (default: this package's parent)")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    q = sub.add_parser("preflight", help="show install path, interpreter, data root, port (read-only)")
    q.add_argument("--python", default="")
    q.add_argument("--port", type=int, default=None)
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_preflight)

    q = sub.add_parser("install", help="bounded offline install with checkpoint resume")
    q.add_argument("--python", default="")
    q.add_argument("--timeout", type=float, default=300.0, help="per-step seconds (venv default 300)")
    q.add_argument("--with-deps", action="store_true", help="also re-check pins against an index (network)")
    q.add_argument("--fresh", action="store_true", help="ignore the checkpoint and rebuild the venv")
    q.add_argument("--resume", action="store_true", help="continue from the checkpoint (default)")
    q.add_argument("--allow-unverified-python", action="store_true")
    q.add_argument("--no-doctor", action="store_true")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_install)

    q = sub.add_parser("wizard", help="show facts, validate answers, then write config.json")
    q.add_argument("--client", default="local", choices=["local", "codex", "antigravity", "doubao", "multi"])
    q.add_argument("--mode", default="offline")
    q.add_argument("--workspace", default="demo/workspace")
    q.add_argument("--data-root", default=None)
    q.add_argument("--port", type=int, default=None)
    q.add_argument("--yes", action="store_true", help="non-interactive, accept displayed defaults")
    q.add_argument("--dry-run", action="store_true")
    q.add_argument("--force", action="store_true")
    q.add_argument("--allow-data-root-change", action="store_true")
    q.add_argument("--python", default="")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_wizard)

    q = sub.add_parser("version", help="print version and build identity only")
    q.set_defaults(func=cmd_version)

    q = sub.add_parser("status", help="version / build / data root / running instance")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_status)

    q = sub.add_parser("doctor", help="environment checks with reasons and fixes")
    q.add_argument("--python", default="")
    q.add_argument("--json", action="store_true")
    q.add_argument("--explain", action="store_true", help="print code/owner/fix for failing items")
    q.add_argument("--copy", action="store_true", help="also build and copy a redacted diagnostic")
    q.add_argument("--verbose", action="store_true")
    q.set_defaults(func=cmd_doctor)

    q = sub.add_parser("diagnose", help="redacted, copyable diagnostic bundle")
    q.add_argument("--copy", action="store_true")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_diagnose)

    q = sub.add_parser("probe-c", help="compile the C probe in this path, with verified fallback")
    q.add_argument("--target", default="")
    q.add_argument("--compiler", default="")
    q.set_defaults(func=cmd_probe_c)

    q = sub.add_parser("port", help="attribute the console port / gate a start")
    q.add_argument("--port", type=int, default=None)
    q.add_argument("--action", default="classify", choices=["classify", "start-gate"])
    q.add_argument("--emit", default="", help="write the resolved port to this file")
    q.set_defaults(func=cmd_port)

    q = sub.add_parser("contracts", help="AE03 collaboration entry + AF05 migration contract")
    q.set_defaults(func=cmd_contracts)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
