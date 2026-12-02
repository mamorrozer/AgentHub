"""Command line surface for the external-worker extension.

    python -m agenthub_ext.cli probe      # read-only client discovery
    python -m agenthub_ext.cli policy     # per-project gating
    python -m agenthub_ext.cli cu         # desktop plane: probe, verdicts, routing
    python -m agenthub_ext.cli matrix     # capability matrix (+ TASK45 export)
    python -m agenthub_ext.cli perf --cases 1
"""
from __future__ import annotations

import argparse
import json
import time
import sys
from pathlib import Path

from . import acp as acp_mod
from . import config as policy_config
from . import discovery, paths
from . import registry
from . import runner


def _load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None


def _evidence_acp():
    base = paths.DEV_ROOT / "evidence"
    return {
        "workbuddy": _load_json(base / "workbuddy" / "acp_initialize.json"),
        "doubao": _load_json(base / "doubao" / "acp_initialize.json"),
    }


def _evidence_cu():
    base = paths.DEV_ROOT / "evidence" / "computer_use"
    probe = _load_json(base / "local_api" / "probe.json") or {}
    shot = probe.get("screenshot") if isinstance(probe.get("screenshot"), dict) else {}
    verdicts = dict((_load_json(base / "client_verdicts.json") or {}).get("verdicts") or {})
    verdicts.setdefault("local_api", {"ok": bool(probe.get("ok")),
                                      "screenshot": bool(shot.get("width"))})
    return verdicts


def _rebuild_discovery(refresh: bool = False):
    """Rebuild discovery.json from the executable probes (no client is executed)."""
    doc = discovery.discover()
    discovery.save(doc)
    return doc


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agenthub_ext.cli")
    parser.add_argument("command", choices=["probe", "policy", "cu", "matrix", "perf", "task45"])
    parser.add_argument("--project", default="agenthub")
    parser.add_argument("--cases", type=int, default=1)
    parser.add_argument("--task-class", default="structured_text")
    parser.add_argument("--clients", default="")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "probe":
        doc = _rebuild_discovery(args.refresh)
        path = paths.DEV_ROOT / "evidence" / "probe" / "discovery.json"
        print(json.dumps({"saved": str(path), "clients": {
            k: {"available": v.get("installed") and (v.get("auth") or {}).get("status") == "LOGGED_IN",
                "version": v.get("version")}
            for k, v in doc["clients"].items()}}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "policy":
        doc = policy_config.load()
        out = {}
        for project in (doc.get("projects") or {}):
            out[project] = policy_config.resolve(doc, project)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.command == "cu":
        cu = _evidence_cu()
        print(json.dumps({"planes": "computer_use", "verdicts": cu}, ensure_ascii=False, indent=2))
        return 0

    if args.command in ("matrix", "task45"):
        disc = _load_json(paths.DEV_ROOT / "evidence" / "probe" / "discovery.json") or _rebuild_discovery()
        perf_summary = _load_json(paths.DEV_ROOT / "evidence" / "perf" / "perf_summary.json")
        matrix = registry.build(discovery=disc, acp=_evidence_acp(), cu=_evidence_cu(),
                                perf_summary=perf_summary, project=args.project)
        saved = registry.save(matrix)
        export = registry.to_task45(matrix)
        if args.command == "task45":
            target = saved.parent / "task45_capabilities.json"
            target.write_text(json.dumps(export, ensure_ascii=False, indent=2), encoding="utf-8")
        payload = {"matrix": str(saved)}
        if args.command == "matrix":
            payload["clients"] = {
                c["client_id"] + "/" + c["plane"]: c["availability"]
                for c in matrix["clients"]
            }
        else:
            payload["task45_export"] = str(saved.parent / "task45_capabilities.json")
            payload["capabilities"] = len(export["capabilities"])
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.command == "perf":
        from . import perf as perf_mod
        doc = policy_config.load()
        clients = [c.strip() for c in args.clients.split(",") if c.strip()]
        if not clients:
            decision = policy_config.resolve(doc, args.project)
            clients = [c["client"] for c in decision["candidates"]]
        counter = int(time.time()) % 9999
        for client in clients:
            for index in range(args.cases):
                counter += 1
                record = perf_mod.run_case(client, project=args.project,
                                           task_class=args.task_class, counter=counter)
                perf_mod.append(record)
                print(json.dumps({k: record.get(k) for k in (
                    "client_id", "status", "success", "queue_seconds", "exec_seconds",
                    "model_id", "quality_score")}, ensure_ascii=False))
        perf_mod.summarize()
        print("[perf] summary -> %s" % (paths.evidence_root() / "perf" / "perf_summary.json"))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())


