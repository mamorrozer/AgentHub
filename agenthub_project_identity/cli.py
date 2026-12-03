# -*- coding: utf-8 -*-
"""CLI for the identity layer: ``python -m agenthub_project_identity <command>``.

The CLI is the reference consumer of the resolver contract: it passes its own
cwd explicitly, prints project_id + state_root + workspace_root together, and
never guesses between two matches.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import errors, paths
from .migration import Migrator
from .resolver import Resolver, default_data_root


def _emit(payload) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return 0 if payload.get("ok", True) else 2


def _fail(exc: Exception) -> int:
    if isinstance(exc, errors.IdentityError):
        return _emit(exc.payload())
    return _emit({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc),
                  "code": "E_UNEXPECTED"})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agenthub_project_identity",
                                     description="AgentHub project identity / path resolution")
    parser.add_argument("--data-root", default=None, help="AGENTHUB_DATA_DIR override")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("list", help="list registered projects")
    p.add_argument("--all", action="store_true", help="include unregistered discoveries")
    p.add_argument("--register", action="store_true", help="register discovered default-root projects")

    p = sub.add_parser("resolve", help="resolve a short name / alias / path / project id")
    p.add_argument("query")
    p.add_argument("--cwd", default=None, help="explicit base directory for relative paths")

    p = sub.add_parser("register", help="register an existing project in place")
    p.add_argument("state_root")
    p.add_argument("--workspace", default=None)
    p.add_argument("--name", default=None, help="display name")
    p.add_argument("--short", default=None, help="short name used for lookup")
    p.add_argument("--authorize", action="store_true", help="explicit authorization for external projects")
    p.add_argument("--origin", default="manual_register")
    p.add_argument("--note", default=None)

    p = sub.add_parser("init", help="initialize a project (workspace != state_root)")
    p.add_argument("--project", default=None, help="short name -> <data>/projects/<name>")
    p.add_argument("--workspace", default=None, help="code project directory")
    p.add_argument("--state-root", default=None, help="explicit state directory")
    p.add_argument("--name", default=None)
    p.add_argument("--goal", default="")
    p.add_argument("--authorize", action="store_true")

    p = sub.add_parser("migrate-preview", help="preview a state-root move")
    p.add_argument("project")
    p = sub.add_parser("migrate-apply", help="apply a previewed move")
    p.add_argument("project")
    p.add_argument("--token", required=True)
    p.add_argument("--approve", action="store_true")
    p = sub.add_parser("migrate-rollback", help="roll a move back")
    p.add_argument("project")
    p.add_argument("--delete-copy", action="store_true")

    p = sub.add_parser("doctor", help="show resolver configuration")
    return parser


def main(argv: list | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass
    args = build_parser().parse_args(argv)
    resolver = Resolver(args.data_root or default_data_root())
    try:
        if args.command == "list":
            rows = resolver.list_projects(include_unregistered=args.all,
                                          register_discovered=args.register)
            return _emit({"ok": True, "count": len(rows), "projects": rows,
                          "data_root": str(resolver.data_root),
                          "registry": str(resolver.registry.path)})
        if args.command == "resolve":
            record = resolver.resolve(args.query, cwd=args.cwd or None)
            return _emit({"ok": True, "project": record})
        if args.command == "register":
            record = resolver.register(state_root=args.state_root,
                                       workspace_root=args.workspace,
                                       display_name=args.name, short_name=args.short,
                                       authorize=args.authorize, origin=args.origin,
                                       note=args.note)
            return _emit({"ok": True, "project": record})
        if args.command == "init":
            result = resolver.init_project(goal=args.goal, project=args.project,
                                           workspace=args.workspace,
                                           display_name=args.name,
                                           state_root=args.state_root,
                                           authorize_external=args.authorize)
            return _emit(result)
        if args.command == "migrate-preview":
            return _emit(Migrator(resolver).preview(args.project))
        if args.command == "migrate-apply":
            return _emit(Migrator(resolver).apply(args.project, approval_token=args.token,
                                                  approve=args.approve))
        if args.command == "migrate-rollback":
            return _emit(Migrator(resolver).rollback(args.project, delete_copy=args.delete_copy))
        if args.command == "doctor":
            return _emit({"ok": True, "data_root": str(resolver.data_root),
                          "projects_root": str(resolver.projects_root),
                          "registry": str(resolver.registry.path),
                          "registry_exists": resolver.registry.path.is_file(),
                          "registered": len(resolver.registry.entries()),
                          "cwd_is_ignored": True,
                          "python": sys.executable})
    except Exception as exc:  # noqa: BLE001
        return _fail(exc)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
