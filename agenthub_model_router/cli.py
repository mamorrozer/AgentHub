# -*- coding: utf-8 -*-
"""Offline CLI.  Every command is a read or an owner-declared manual fact.

Examples::

    python -m agenthub_model_router.cli policy --project <project>
    python -m agenthub_model_router.cli services --project <project>
    python -m agenthub_model_router.cli preview --project <project> --task task.json
    python -m agenthub_model_router.cli preview --project <project> --kind fix --codex
    python -m agenthub_model_router.cli stats --project <project>
    python -m agenthub_model_router.cli panel --project <project> --out reports/panel
    python -m agenthub_model_router.cli intake-quota --project <project> \
        --service workbuddy-intl/deepseek-v4.1-flash --source FREE_TIER \
        --unit credit --remaining 100 --expires 2027-01-31 \
        --verified-by owner --evidence "pricing page"
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import (catalog, intake, integration, launch, panel, policy, preview,
               resources, stats)


def _json(document) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2) + "\n"


def _task_from_args(args) -> dict:
    if args.task:
        task = json.loads(Path(args.task).read_text(encoding="utf-8-sig"))
    else:
        task = {"kind": args.kind or "build"}
        if args.modules:
            task["modules"] = args.modules
        if args.risk:
            task["risk"] = args.risk
        if args.needs_review:
            task["needs_review"] = True
        if args.tokens:
            task["tokens_estimate"] = args.tokens
        if args.ack:
            task["acknowledge_unknowns"] = True
        if args.allow_over_budget:
            task["allow_over_budget"] = True
    if getattr(args, "task_id", None):
        task["task_id"] = args.task_id
    if args.model:
        task["explicit_model"] = args.model
    if args.channel:
        task["explicit_channel"] = args.channel
    if args.explicit_service:
        task["explicit_service"] = args.explicit_service
    if args.pinned_service:
        task["pinned_service"] = args.pinned_service
    if args.codex:
        task["explicit_codex"] = True
    return task


def preview_text(document: dict) -> str:
    lines = ["AgentHub model router preview",
             "task: %s (%s)" % (document.get("task", {}).get("task_id"),
                                document.get("task_class", {}).get("name")),
             "decision: %s  [%s]" % (document.get("decision"),
                                     document.get("code"))]
    selected = document.get("selected") or {}
    if selected:
        lines.append("selected: %s (%s, %s)"
                     % (selected.get("service_id"), selected.get("model_id"),
                        selected.get("resource_class")))
        lines.append("model calls: %s   workers: %s"
                     % (selected.get("launch", {}).get("model_calls"),
                        selected.get("launch", {}).get("workers")))
    for reason in document.get("reasons") or []:
        lines.append("reason: " + reason)
    lines.append("")
    lines.append("%-38s %-16s %-12s %s" % ("service", "role", "class", "codes"))
    for item in document.get("candidates") or []:
        lines.append("%-38s %-16s %-12s %s" % (
            item["service_id"][:38], item["role"], item["resource_class"],
            ", ".join(code.replace("MODEL_ROUTER_", "") for code in item["codes"])))
    budget = document.get("budget") or {}
    lines.append("")
    lines.append("budget remaining: %s" % (
        "UNKNOWN" if not budget.get("remaining_known")
        else "%.4f %s" % (budget["remaining"], budget["currency"])))
    lines.append("preview is a decision record, not a reservation; no model request was sent.")
    return "\n".join(lines) + "\n"


def _cmd_policy(args) -> int:
    print(_json(policy.describe(policy.load(args.project))), end="")
    return 0


def _cmd_services(args) -> int:
    doc = catalog.load(args.project)
    print(_json(catalog.describe(doc)), end="")
    return 0


def _cmd_groups(args) -> int:
    doc = catalog.load(args.project)
    print(_json({"schema": "agenthub.model_router.identity/1",
                 "groups": doc.get("groups"),
                 "cross_channel": doc.get("cross_channel")}), end="")
    return 0


def _cmd_preview(args) -> int:
    document = preview.decide(args.project, _task_from_args(args))
    if args.text:
        sys.stdout.write(preview_text(document))
    else:
        print(_json(document), end="")
    return 0


def _cmd_stats(args) -> int:
    pol = policy.load(args.project)
    cat = catalog.load(args.project)
    doc = stats.collect(args.project, policy=pol, catalog=cat)
    print(_json(doc), end="")
    return 0


def _cmd_panel(args) -> int:
    doc = panel.build(args.project)
    paths = panel.write(doc, args.out)
    print(_json({"schema": panel.SCHEMA, "written": paths, "headline": doc["headline"]}), end="")
    return 0


def _cmd_intake_quota(args) -> int:
    result = intake.record_quota(
        args.project, service_id=args.service, source=args.source, unit=args.unit,
        amount=args.amount, remaining=args.remaining, expires_at=args.expires,
        promo_end=args.promo_end, verified_by=args.verified_by,
        evidence=args.evidence, note=args.note,
        resource_class=args.resource_class)
    print(_json(result), end="")
    return 0


def _cmd_intake_auth(args) -> int:
    result = intake.record_auth(
        args.project, service_id=args.service, state=args.state,
        verified_by=args.verified_by, evidence=args.evidence, note=args.note)
    print(_json(result), end="")
    return 0


def _cmd_health(args) -> int:
    print(_json(integration.health(args.project)), end="")
    return 0


def _cmd_launch(args) -> int:
    pol = policy.load(args.project)
    print(_json(launch.check(args.project, task_id=args.task_id, client=args.client,
                             policy=pol)), end="")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agenthub_model_router",
                                     description="AgentHub model router (offline)")
    sub = parser.add_subparsers(dest="command", required=True)

    def project_arg(p):
        p.add_argument("--project", default=".", help="project directory")

    p_policy = sub.add_parser("policy", help="show effective routing policy")
    project_arg(p_policy)
    p_policy.set_defaults(func=_cmd_policy)

    p_services = sub.add_parser("services", help="show services and identities")
    project_arg(p_services)
    p_services.set_defaults(func=_cmd_services)

    p_groups = sub.add_parser("groups", help="same-model / cross-channel groups")
    project_arg(p_groups)
    p_groups.set_defaults(func=_cmd_groups)

    p_preview = sub.add_parser("preview", help="explain a routing decision")
    project_arg(p_preview)
    p_preview.add_argument("--task", help="task JSON file")
    p_preview.add_argument("--task-id")
    p_preview.add_argument("--kind", default="build")
    p_preview.add_argument("--modules", type=int)
    p_preview.add_argument("--risk")
    p_preview.add_argument("--needs-review", action="store_true")
    p_preview.add_argument("--tokens", type=float, help="token estimate for cost")
    p_preview.add_argument("--model", help="explicit model id")
    p_preview.add_argument("--channel", help="explicit channel when a model spans several")
    p_preview.add_argument("--explicit-service", help="explicit service id")
    p_preview.add_argument("--pinned-service", help="pinned service id (no substitution)")
    p_preview.add_argument("--codex", action="store_true", help="explicitly ask for Codex")
    p_preview.add_argument("--ack", action="store_true",
                           help="acknowledge unknown price/quota for an explicit choice")
    p_preview.add_argument("--allow-over-budget", action="store_true")
    p_preview.add_argument("--text", action="store_true")
    p_preview.set_defaults(func=_cmd_preview)

    p_stats = sub.add_parser("stats", help="usage, bill and estimate")
    project_arg(p_stats)
    p_stats.set_defaults(func=_cmd_stats)

    p_panel = sub.add_parser("panel", help="write JSON/text/HTML panel")
    project_arg(p_panel)
    p_panel.add_argument("--out", default="reports/panel")
    p_panel.set_defaults(func=_cmd_panel)

    p_mq = sub.add_parser("intake-quota", help="record a manually verified quota fact")
    project_arg(p_mq)
    p_mq.add_argument("--service", required=True)
    p_mq.add_argument("--source", required=True,
                      choices=["FREE_TIER", "SUBSCRIPTION", "PAYG"])
    p_mq.add_argument("--unit", required=True, choices=list(intake.UNITS))
    p_mq.add_argument("--amount", type=float)
    p_mq.add_argument("--remaining", type=float, required=True)
    p_mq.add_argument("--expires")
    p_mq.add_argument("--promo-end")
    p_mq.add_argument("--resource-class")
    p_mq.add_argument("--verified-by", required=True)
    p_mq.add_argument("--evidence", required=True)
    p_mq.add_argument("--note")
    p_mq.set_defaults(func=_cmd_intake_quota)

    p_ma = sub.add_parser("intake-auth", help="record a manually verified auth state")
    project_arg(p_ma)
    p_ma.add_argument("--service", required=True)
    p_ma.add_argument("--state", required=True, choices=["VERIFIED", "FAILED"])
    p_ma.add_argument("--verified-by", required=True)
    p_ma.add_argument("--evidence", required=True)
    p_ma.add_argument("--note")
    p_ma.set_defaults(func=_cmd_intake_auth)

    p_health = sub.add_parser("health", help="opt-in and policy status")
    project_arg(p_health)
    p_health.set_defaults(func=_cmd_health)

    p_launch = sub.add_parser("launch", help="launch-limit preflight")
    project_arg(p_launch)
    p_launch.add_argument("--task-id")
    p_launch.add_argument("--client")
    p_launch.set_defaults(func=_cmd_launch)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
