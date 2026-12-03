"""Command line entry for K01.

Usage (from the K01 workspace):

    python -m k01.cli init-config --executable <abs exe> --model <model> --project <dir> --out config/local.json
    python -m k01.cli discover --config config/local.json
    python -m k01.cli doctor   --config config/local.json
    python -m k01.cli run      --config config/local.json --task task.json
    python -m k01.cli run      --config config/local.json --task task.json --resume
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from k01 import bootstrap, config as config_module  # noqa: E402


def _load(path):
    raw_path = Path(path).resolve()
    raw = json.loads(raw_path.read_text(encoding="utf-8-sig"))
    core = raw.get("core_root") or None
    bootstrap.install(core)
    config = config_module.load_config(raw_path)
    return config


def _adapter(config, args):
    from k01.adapter import DeepSeekWorkerAdapter
    from k01.broker import build_broker
    state_root = Path(args.state_root or config.get("state_root")
                      or (HERE / "runtime" / "state")).resolve()
    broker = build_broker(config, state_root, kind=args.broker)
    return DeepSeekWorkerAdapter(config, broker, state_root)


def _print(document):
    print(json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True))


def cmd_discover(args):
    config = _load(args.config)
    from k01 import discovery
    state_root = Path(args.state_root or (HERE / "runtime" / "state")).resolve()
    document = discovery.discover(config, state_root=state_root, force=args.force)
    _print(document)
    return 0 if document.get("ok") else 2


def cmd_doctor(args):
    config = _load(args.config)
    adapter = _adapter(config, args)
    document = adapter.doctor()
    _print(document)
    return 0 if document.get("status") in {"SUPPORTED", "SUPPORTED_TEST_ONLY"} else 2


def cmd_run(args):
    config = _load(args.config)
    task = json.loads(Path(args.task).read_text(encoding="utf-8-sig"))
    if args.resume:
        if not args.session:
            print("--resume requires --session <uuid>", file=sys.stderr)
            return 2
        task["session_id"] = args.session
    adapter = _adapter(config, args)
    deadline = time.monotonic() + int(config.get("timeout_seconds", 300)) + 60

    prepared = adapter.prepare(task)
    _print({"stage": "prepare", "status": prepared.get("status"),
            "reason_code": prepared.get("reason_code"),
            "reason_detail": prepared.get("reason_detail"),
            "session_id": prepared.get("session_id")})
    if prepared.get("status") != "PREPARED":
        return 2 if prepared.get("status") != "RESULT_READY" else 0

    started = adapter.start(task)
    _print({"stage": "start", "status": started.get("status"),
            "reason_code": started.get("reason_code")})
    if started.get("status") not in {"RUNNING", "RESULT_READY", "CANCELLED", "TIMEOUT",
                                     "FAILED", "UNCERTAIN", "REJECTED", "BLOCKED"}:
        return 2

    document = started
    while document.get("status") == "RUNNING" and time.monotonic() < deadline:
        time.sleep(0.2)
        document = adapter.poll(task)
    if document.get("status") == "RUNNING":
        document = adapter.reconcile(task, actor="k01-cli", note="wall clock exceeded")
    if document.get("status") == "RESULT_READY":
        document = adapter.collect_artifacts(task)
    _print({"stage": "final", "status": document.get("status"),
            "reason_code": document.get("reason_code"),
            "reason_detail": document.get("reason_detail"),
            "session_id": document.get("session_id"),
            "usage": (document.get("data") or {}).get("client_report", {}).get("usage"),
            "artifacts": (document.get("data") or {}).get("artifacts"),
            "budget": document.get("budget")})
    status = document.get("status")
    return 0 if status == "RESULT_READY" else (3 if status in {"TIMEOUT", "UNCERTAIN"} else 2)


def cmd_init_config(args):
    executable = Path(args.executable).resolve()
    project = Path(args.project).resolve()
    if not executable.is_file():
        print("executable is not a file: %s" % executable, file=sys.stderr)
        return 2
    if not project.is_dir():
        print("project is not a directory: %s" % project, file=sys.stderr)
        return 2
    pin = config_module.compute_file_sha256(executable)
    document = {
        "schema": config_module.SCHEMA,
        "enabled": False,
        "profile": "PERSONAL_LOCAL",
        "test_only": False,
        "real_preflight_approved": False,
        "preflight_approved": False,
        "client_id": "deepseek",
        "project": str(project),
        "executable": str(executable),
        "executable_sha256": pin,
        "argv_prefix": [],
        "model": args.model,
        "vendor": {
            "name": "deepseek",
            "model_provider": "DeepSeek (Anthropic-compatible endpoint)",
            "base_url": args.base_url,
        },
        "permission_mode": "acceptEdits",
        "allowed_tools": ["Read", "Glob", "Grep", "Edit", "Write"],
        "timeout_seconds": args.timeout,
        "credential_env": {"names": ["ANTHROPIC_AUTH_TOKEN"],
                           "require_host_injection": True},
        "env": {"extras": {"ANTHROPIC_BASE_URL": args.base_url}},
        "billing": {"source": "unknown", "confirmed": False,
                    "confirmed_by": None, "confirmed_at": None,
                    "note": "owner must confirm the DeepSeek billing source"},
        "authorization": {"mode": "bridge", "verified": False, "grant_id": None,
                          "verified_by": None, "verified_at": None,
                          "allow_project_without_declaration": False},
        "budget": {"max_model_requests": 0, "max_model_requests_per_day": 0,
                   "max_launches": 1},
        "core_root": str(bootstrap.resolve_core_root()),
        "output_schema": None,
        "require_structured_output": False,
    }
    out = Path(args.out).resolve()
    if out.exists() and not args.force:
        print("refusing to overwrite %s (use --force)" % out, file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _print({"written": str(out), "executable_sha256": pin, "enabled": False,
            "next": "confirm billing/authorization, grant budget, then enable"})
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="k01")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(item):
        item.add_argument("--config", required=True)
        item.add_argument("--state-root", default=None)
        item.add_argument("--broker", default="personal-local",
                          choices=["personal-local", "none"])

    discover = sub.add_parser("discover")
    add_common(discover)
    discover.add_argument("--force", action="store_true")
    discover.set_defaults(func=cmd_discover)

    doctor = sub.add_parser("doctor")
    add_common(doctor)
    doctor.set_defaults(func=cmd_doctor)

    run = sub.add_parser("run")
    add_common(run)
    run.add_argument("--task", required=True)
    run.add_argument("--resume", action="store_true")
    run.add_argument("--session", default=None)
    run.set_defaults(func=cmd_run)

    init = sub.add_parser("init-config")
    init.add_argument("--executable", required=True)
    init.add_argument("--model", required=True)
    init.add_argument("--project", required=True)
    init.add_argument("--out", required=True)
    init.add_argument("--base-url", default="https://api.deepseek.com/anthropic")
    init.add_argument("--timeout", type=int, default=300)
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=cmd_init_config)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
