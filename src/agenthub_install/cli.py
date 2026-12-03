"""G06 CLI: select / build / doctor / wizard / deps / acceptance."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import clean_doctor, clients, first_run, policy, venv_build


def _print(doc, as_json=True):
    if as_json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        print(doc.get("status") or ("OK" if doc.get("ok") else "FAIL"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agenthub-install", description="AgentHub clean environment tools (G06)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("select", help="probe and choose a base interpreter")
    p.add_argument("--python", default="")
    p.add_argument("--allow-bundled-python", action="store_true")
    p.add_argument("--json", action="store_true", default=True)

    p = sub.add_parser("build", help="create/repair the venv from the chosen interpreter")
    p.add_argument("--root", default=".")
    p.add_argument("--python", default="")
    p.add_argument("--allow-bundled-python", action="store_true")
    p.add_argument("--recreate", action="store_true", default=True)
    p.add_argument("--reuse", action="store_true")

    p = sub.add_parser("doctor", help="clean-environment doctor")
    p.add_argument("--root", default=".")
    p.add_argument("--python", default="")

    p = sub.add_parser("wizard", help="write config.json (no UI, no credentials)")
    p.add_argument("--root", default=".")
    p.add_argument("--client", default="local", choices=sorted(first_run.CLIENT_AGENTS))
    p.add_argument("--mode", default="offline")
    p.add_argument("--workspace", default="demo/workspace")
    p.add_argument("--data-root", default=None,
                   help="absolute external data root; default is the per-user suggestion")
    p.add_argument("--force-data-root", action="store_true",
                   help="replace an existing data-root selection (never migrates data)")
    p.add_argument("--keep-data-root", action="store_true",
                   help="keep the existing data-root configuration untouched")
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("deps", help="dependency strategy / lock check")
    p.add_argument("--root", default=".")
    p.add_argument("--lock", default="")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("acceptance", help="run simulated clean-environment personas")
    p.add_argument("--source", default=str(Path(__file__).resolve().parents[2]))
    p.add_argument("--out", default="")
    p.add_argument("--python", default="")
    p.add_argument("--personas", default="")

    p = sub.add_parser("clients", help="probe which AI clients are available on this machine")
    p.add_argument("--root", default=".")

    args = parser.parse_args(argv)
    if args.cmd == "select":
        doc = policy.select(args.python or None, allow_bundled=args.allow_bundled_python)
        _print(doc)
        return 0 if doc["status"] == "OK" else 1
    if args.cmd == "build":
        chosen = policy.select(args.python or None, allow_bundled=args.allow_bundled_python)
        if chosen["status"] != "OK":
            _print(chosen)
            return 1
        doc = venv_build.build(args.root, chosen["chosen"], recreate=not args.reuse)
        _print(doc)
        return 0 if doc.get("ok") else 1
    if args.cmd == "doctor":
        doc = clean_doctor.doctor(args.root, python=args.python or None)
        _print(doc)
        return 0 if doc["status"] == "PASS" else 1
    if args.cmd == "wizard":
        doc = first_run.write_config(args.root, client=args.client, mode=args.mode,
                                     workspace=args.workspace, force=args.force,
                                     data_root=args.data_root,
                                     force_data_root=args.force_data_root,
                                     keep_data_root=args.keep_data_root)
        _print(doc)
        for line in (doc.get("receipt") or {}).get("warnings") or []:
            print("[WARN] %s" % line, file=sys.stderr)
        if (doc.get("receipt") or {}).get("degraded_to_local"):
            print("[WARN] 已降级为 Local 离线配置；不会调用任何在线模型。", file=sys.stderr)
        return 0 if doc.get("ok") else 1
    if args.cmd == "clients":
        doc = clients.probe_all(args.root)
        _print({"schema": "agenthub.client-probe/1", "root": args.root,
                "status": "OK" if doc["local"]["status"] == clients.AVAILABLE else "FAIL",
                "clients": doc})
        return 0
    if args.cmd == "deps":
        doc = venv_build.dependency_strategy(args.root, lock_path=args.lock or None)
        _print(doc)
        return 0 if doc["ok"] else 1
    if args.cmd == "acceptance":
        from . import acceptance
        doc = acceptance.run(source=args.source, base_python=args.python or None,
                             personas=args.personas.split(",") if args.personas else None)
        text = json.dumps(doc, ensure_ascii=False, indent=2)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
        print(text)
        return 0 if doc["status"].startswith("PASS") else 1
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
