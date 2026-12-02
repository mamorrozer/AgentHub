# -*- coding: utf-8 -*-
"""Run one real parser against one corpus file, in an isolated process.

The release implementation and the TASK46 adapter tree both use the package
name ``agenthub_workers``; importing both in one interpreter would collide.
Each invocation therefore puts exactly one root on ``sys.path``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

DEFAULT_RELEASE = Path(os.environ.get(
    "AGENTHUB_RELEASE", str(Path(__file__).resolve().parents[2])))
DEFAULT_EXT = Path(os.environ.get(
    "AGENTHUB_EXT", str(Path(__file__).resolve().parents[2])))


def _pick(spec, *names):
    return {name: spec[name] for name in names if name in spec}


def run_doubao(text, spec):
    sys.path.insert(0, str(DEFAULT_RELEASE))
    from agenthub_workers.parsers import parse_doubao_stdout
    return parse_doubao_stdout(text, **_pick(spec, "expected_session", "expected_model",
                                             "expected_task_id"))


def run_opencode(text, spec):
    sys.path.insert(0, str(DEFAULT_RELEASE))
    from agenthub_workers.parsers import parse_opencode_stream
    return parse_opencode_stream(text, **_pick(spec, "expected_session", "expected_model"))


def run_agy(text, spec):
    sys.path.insert(0, str(DEFAULT_RELEASE / "antigravity" / "src"))
    from antigravity_worker.parsers import parse_agy_stream_json
    return parse_agy_stream_json(text, **_pick(
        spec, "expected_session", "expected_model", "requested_model",
        "expected_task_id", "allow_file_tools", "allow_mcp_tools",
        "expected_cwd", "allow_tier_fallback", "require_reported_model",
        "stderr_text"))


def run_codex(text, spec):
    sys.path.insert(0, str(DEFAULT_EXT / "src"))
    from agenthub_workers.adapters.codex import CodexExecAdapter
    with tempfile.TemporaryDirectory() as state_root:
        adapter = CodexExecAdapter({"model": spec.get("model"),
                                    "test_only": True}, None, state_root)
        return adapter._parse_stdout(text, spec.get("stderr_text") or "", 0, {})


def run_workbuddy(text, spec):
    sys.path.insert(0, str(DEFAULT_EXT / "src"))
    from agenthub_workers.adapters.workbuddy_headless import parse_workbuddy_stream
    return parse_workbuddy_stream(text, **_pick(spec, "expected_model"))


CLIENTS = {
    "doubao": run_doubao,
    "opencode": run_opencode,
    "agy": run_agy,
    "codex": run_codex,
    "workbuddy": run_workbuddy,
}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", required=True, choices=sorted(CLIENTS))
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--args-json", default="{}")
    args = parser.parse_args(argv)
    text = Path(args.fixture).read_text(encoding="utf-8")
    spec = json.loads(args.args_json or "{}")
    try:
        result = CLIENTS[args.client](text, spec)
    except Exception as exc:  # noqa: BLE001 - the harness records crashes
        result = {"ok": False, "reason_code": "PARSER_EXCEPTION",
                  "detail": "%s: %s" % (type(exc).__name__, exc)}
    keep = ("ok", "reason_code", "detail", "session_id", "model_id",
            "event_count", "event_types", "stop_reason")
    print(json.dumps({key: result.get(key) for key in keep}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
