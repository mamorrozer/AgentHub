"""Offline CLI for the K02 package.

Every subcommand is deterministic and needs no network, no Codex login and no
real launch.  The only command that would touch a client is ``probe``, and it
refuses to send a turn.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import auth, backend, recursion, result as result_mod, usage
from .errors import CodexError


def _print(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def cmd_matrix(args):
    _print(backend.matrix())


def cmd_policy(args):
    config = {"backend": "auto"}

    def decide(task, extra=None):
        decision = backend.select({**config, **(extra or {})}, task=task)
        return decision

    _print({
        "schema": "agenthub.codex.backend-policy/1",
        "cases": [
            {"task": "fresh_one_shot", **decide({"task_id": "t1"})},
            {"task": "resume_native_thread",
             **decide({"task_id": "t2", "session_id": "01a2-thread"})},
            {"task": "parallel_sessions",
             **decide({"task_id": "t3"}, {"parallel_sessions": 4})},
        ],
        "appserver_probe_failed": decide(
            {"task_id": "t4", "session_id": "01a2-thread"},
            {"require_interrupt": False},
        ),
    })


def cmd_doctor(args):
    config = {
        "auth_mode": "chatgpt_oauth",
        "subscription_status": "available",
        "credential_owner": "client",
        "login_verified": True,
    }
    decision = auth.classify(config, env={})
    _print({
        "schema": "agenthub.codex.doctor/1",
        "package_version": __import__("agenthub_codex").__version__,
        "auth": decision.to_dict(),
        "recursion": recursion.check({}, "codex").to_dict(),
        "isolation_overrides": recursion.isolation_overrides(),
        "backends": list(backend.PROFILES),
        "usage_fields": [
            "input_tokens", "cached_input_tokens", "cache_write_input_tokens",
            "output_tokens", "reasoning_output_tokens",
        ],
    })


def cmd_verify(args):
    path = Path(args.fixture)
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    parsed = result_mod.parse_cli_events(
        events, model=args.model, effort=args.effort, schema=None
    )
    _print({
        "schema": "agenthub.codex.verify/1",
        "fixture": str(path),
        "ok": parsed["ok"],
        "reason_code": parsed["reason_code"],
        "thread_id": parsed.get("session_id"),
        "event_types": parsed.get("event_types"),
        "usage": parsed.get("usage_detail"),
        "usage_merge": usage.merge([parsed.get("usage_detail")]),
    })


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agenthub_codex")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("matrix", help="backend capability matrix")
    sub.add_parser("policy", help="backend decisions for sample tasks")
    sub.add_parser("doctor", help="offline capability summary")
    verify = sub.add_parser("verify", help="parse a recorded JSONL fixture")
    verify.add_argument("--fixture", required=True)
    verify.add_argument("--model", default="fixture-model")
    verify.add_argument("--effort", default="low")
    args = parser.parse_args(argv)
    handler = {
        "matrix": cmd_matrix, "policy": cmd_policy,
        "doctor": cmd_doctor, "verify": cmd_verify,
    }[args.command]
    try:
        return handler(args)
    except CodexError as exc:
        _print(exc.as_dict())
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
