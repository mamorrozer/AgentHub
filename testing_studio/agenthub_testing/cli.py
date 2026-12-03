# -*- coding: utf-8 -*-
"""Command line entry points for the S07 testing studio."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

from . import blackbox, defects, design, execute, report, spec, util


def _root() -> Path:
    return Path(__file__).resolve().parents[1]


def cmd_design(args) -> int:
    root = _root()
    doc = design.build_case_document()
    util.write_json(root / "specs" / "cases_v1.json", doc)
    print(json.dumps({"cases": doc["case_count"], "ok": doc["validation"]["ok"],
                      "errors": doc["validation"]["errors"]}, ensure_ascii=False))
    return 0 if doc["validation"]["ok"] else 1


def cmd_validate(args) -> int:
    root = _root()
    protocol = spec.load_protocol()
    doc = spec.validate_protocol(protocol)
    cases_doc = util.read_json(root / "specs" / "cases_v1.json") or {}
    req_ids = [r["id"] for r in spec.requirements(protocol)]
    errors = list(doc["errors"])
    for case in cases_doc.get("cases") or []:
        errors.extend(spec.validate_case(case, req_ids))
    ok = not errors
    util.write_json(util.evidence_dir(root) / "validation.json", {
        "schema": "agenthub.testing.validation/1", "ok": ok, "errors": errors,
        "protocol": doc, "case_count": cases_doc.get("case_count"),
    })
    print(json.dumps({"ok": ok, "errors": errors, "cases": cases_doc.get("case_count")},
                     ensure_ascii=False))
    return 0 if ok else 1


def cmd_run(args) -> int:
    root = _root()
    cases_doc = util.read_json(root / "specs" / "cases_v1.json")
    if not cases_doc:
        raise SystemExit("先运行 design 生成用例")
    channels = [c.strip() for c in args.channels.split(",") if c.strip()] or None
    blackbox.install()
    try:
        summary = execute.run_suite(args.target, cases_doc["cases"], label=args.label,
                                    channels=channels, tool_checks=not args.no_tools,
                                    root=root, timeout_budget_s=args.budget)
        out = defects.analyze_run(summary["run_id"], root, do_repro=not args.no_repro)
        rep = report.generate(summary["run_id"], root)
        if args.export:
            bundle = report.export_bundle(summary["run_id"], root)
            rep["bundle"] = bundle
    finally:
        blackbox.deactivate()
    print(json.dumps({"run_id": summary["run_id"], "target": summary["target"],
                      "tri_state": out["summary"]["tri_state"],
                      "defects": out["stats"]["total"], "report": rep["report"]},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_run_all(args) -> int:
    root = _root()
    cases_doc = util.read_json(root / "specs" / "cases_v1.json")
    if not cases_doc:
        raise SystemExit("先运行 design 生成用例")
    catalog = util.read_json(root / "targets" / "targets.json") or {}
    targets = [t["id"] for t in catalog.get("targets") or []]
    if args.targets:
        wanted = {t.strip() for t in args.targets.split(",") if t.strip()}
        targets = [t for t in targets if t in wanted]
    channels = [c.strip() for c in args.channels.split(",") if c.strip()] or None
    run_ids: List[str] = []
    rows: List[Dict[str, Any]] = []
    blackbox.install()
    try:
        for index, target in enumerate(targets):
            print("== target %s (%d/%d)" % (target, index + 1, len(targets)), flush=True)
            summary = execute.run_suite(
                target, cases_doc["cases"], label=args.label_prefix + target,
                channels=channels, tool_checks=(index == 0 or args.tools_each),
                root=root, timeout_budget_s=args.budget)
            out = defects.analyze_run(summary["run_id"], root, do_repro=not args.no_repro)
            rep = report.generate(summary["run_id"], root)
            if args.export:
                report.export_bundle(summary["run_id"], root)
            run_ids.append(summary["run_id"])
            rows.append({"target": target, "run_id": summary["run_id"],
                         "tri_state": out["summary"]["tri_state"],
                         "defect_count": out["stats"]["total"],
                         "report": rep["report"]})
    finally:
        blackbox.deactivate()
    agg = report.aggregate(run_ids, root)
    util.write_json(util.evidence_dir(root) / "run_all.json", {
        "schema": "agenthub.testing.run-all/1", "runs": rows, "aggregate": agg,
    })
    print(json.dumps({"runs": len(rows), "aggregate": "runs/aggregate.json"},
                     ensure_ascii=False))
    return 0


def cmd_analyze(args) -> int:
    root = _root()
    out = defects.analyze_run(args.run, root, do_repro=not args.no_repro)
    print(json.dumps({"run_id": args.run, "defects": out["stats"]},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_report(args) -> int:
    root = _root()
    out = report.generate(args.run, root)
    if args.export:
        out["bundle"] = report.export_bundle(args.run, root)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_replay(args) -> int:
    root = _root()
    out = defects.replay(args.run, args.defect, root)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("status") == "FAIL" and out.get("matches_area") else 1


def cmd_ui(args) -> int:
    from . import ui_server
    return ui_server.main(["--port", str(args.port), "--no-browser"] if args.no_browser
                          else ["--port", str(args.port)])


def cmd_blackbox(args) -> int:
    doc = blackbox.check(_root())
    print(json.dumps({"ok": doc["ok"], "checks": [c["name"] for c in doc["checks"]
                                                  if not c["ok"]]}, ensure_ascii=False))
    return 0 if doc["ok"] else 1


def cmd_facts(args) -> int:
    root = _root()
    protocol = spec.load_protocol()
    cases_doc = util.read_json(root / "specs" / "cases_v1.json") or {}
    facts = {
        "protocol": protocol.get("protocol_id"),
        "requirements": len(protocol.get("requirements") or []),
        "messages": len(protocol.get("messages") or []),
        "cases": cases_doc.get("case_count"),
        "case_categories": sorted({c.get("category") for c in cases_doc.get("cases") or []}),
        "targets": len((util.read_json(root / "targets" / "targets.json") or {}).get("targets") or []),
        "runs": len([p for p in (util.runs_dir(root)).glob("*") if p.is_dir()]),
    }
    print(json.dumps(facts, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agenthub_testing",
                                     description="S07 软件测试工作台（合成靶标）")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("design", help="从公开协议规范生成用例")
    p.set_defaults(func=cmd_design)

    p = sub.add_parser("validate", help="校验协议规范与用例结构")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("run", help="对单个合成靶标执行测试计划")
    p.add_argument("--target", required=True)
    p.add_argument("--label", default=None)
    p.add_argument("--channels", default="loopback,tcp,udp,serial,serial_com")
    p.add_argument("--no-tools", action="store_true")
    p.add_argument("--no-repro", action="store_true")
    p.add_argument("--budget", type=int, default=300)
    p.add_argument("--export", action="store_true")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("run-all", help="对全部合成靶标执行并汇总")
    p.add_argument("--targets", default=None)
    p.add_argument("--label-prefix", default="s07_")
    p.add_argument("--channels", default="loopback,tcp,udp,serial,serial_com")
    p.add_argument("--no-repro", action="store_true")
    p.add_argument("--tools-each", action="store_true")
    p.add_argument("--budget", type=int, default=300)
    p.add_argument("--export", action="store_true")
    p.set_defaults(func=cmd_run_all)

    p = sub.add_parser("analyze", help="从运行结果提取缺陷与最小复现")
    p.add_argument("--run", required=True)
    p.add_argument("--no-repro", action="store_true")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("report", help="生成覆盖矩阵、报告与证据索引")
    p.add_argument("--run", required=True)
    p.add_argument("--export", action="store_true")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("replay", help="按最小复现重放缺陷")
    p.add_argument("--run", required=True)
    p.add_argument("--defect", required=True)
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("ui", help="启动本地测试工作台")
    p.add_argument("--port", type=int, default=8921)
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(func=cmd_ui)

    p = sub.add_parser("blackbox", help="检查黑盒守卫")
    p.set_defaults(func=cmd_blackbox)

    p = sub.add_parser("facts", help="输出工作台概况")
    p.set_defaults(func=cmd_facts)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
