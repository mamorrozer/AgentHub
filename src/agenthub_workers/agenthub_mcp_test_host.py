#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E03 isolated TEST_ONLY stdio MCP host.

This is a separate, explicitly test-only entry point.  It refuses to start
unless *all* of the following hold:

* ``AGENTHUB_DATA_ROOT_MODE=test`` and the product data-root resolver accepts
  ``AGENTHUB_TEST_DATA_ROOT`` (external, non-overlapping, marked as a test root);
* ``AGENTHUB_E03_TEST_PROFILE`` names a sealed manifest inside that disposable
  case workspace;
* every manifest service is a ``synthetic.*`` Python stub whose hash matches.

The product entry point (``agenthub_workers.agenthub_mcp``) never reads these
variables and always serves with ``ProductHostProfile``.  There is no stdio
argument or JSON-RPC field that can turn TEST_ONLY on.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (
    str(ROOT),
    str(ROOT / "src"),
    str(ROOT / "adapters" / "client_integration" / "src"),
    str(ROOT / "adapters" / "antigravity" / "src"),
    str(ROOT / "client_integration" / "src"),
    str(ROOT / "antigravity" / "src"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def load_profile(*, environ=None):
    """Resolve the isolated test root and load the sealed synthetic manifest."""
    import agenthub_data_root
    from agenthub_orchestration.host_profile import HostProfileError, SyntheticHostProfile

    env = os.environ if environ is None else environ
    if str(env.get("AGENTHUB_DATA_ROOT_MODE") or "").strip().lower() != "test":
        raise HostProfileError(
            "E03_TEST_MODE_REQUIRED",
            "the isolated host only runs with AGENTHUB_DATA_ROOT_MODE=test")
    try:
        root = agenthub_data_root.resolve("e03-test-host")
    except agenthub_data_root.DataRootRefusal as exc:
        raise HostProfileError("E03_TEST_ROOT_REFUSED",
                               "%s: %s" % (exc.code, exc.message))
    raw = str(env.get("AGENTHUB_E03_TEST_PROFILE") or "").strip().strip('"')
    if not raw:
        raise HostProfileError("E03_PROFILE_UNSET",
                               "AGENTHUB_E03_TEST_PROFILE must name the sealed manifest")
    return SyntheticHostProfile.load(Path(raw), data_root=root)


def _refuse(exc) -> int:
    payload = {"schema": "agenthub.e03.test-host/1", "event": "E03_HOST_REFUSED",
               "tier": "TEST_ONLY", **exc.payload()}
    sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stderr.flush()
    return 2


def main(argv: list[str] | None = None) -> int:
    from agenthub_orchestration.host_profile import HostProfileError

    parser = argparse.ArgumentParser(description="AgentHub E03 isolated TEST_ONLY MCP host")
    parser.add_argument("--check", action="store_true",
                        help="validate the test root and manifest, print one JSON line, exit")
    args = parser.parse_args(argv)
    try:
        profile = load_profile()
    except HostProfileError as exc:
        return _refuse(exc)

    if args.check:
        sys.stdout.write(json.dumps(
            {"schema": "agenthub.e03.test-host/1", "ok": True, "event": "E03_HOST_CHECK",
             **profile.describe()}, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 0

    sys.stderr.write(json.dumps(
        {"schema": "agenthub.e03.test-host/1", "event": "E03_HOST_READY",
         "tier": "TEST_ONLY", "data_root": str(profile.data_root),
         "project": str(profile.project),
         "services": [item.service_id for item in profile.services]},
        ensure_ascii=False) + "\n")
    sys.stderr.flush()

    from agenthub_workers import agenthub_mcp

    return agenthub_mcp.serve(profile)


if __name__ == "__main__":
    raise SystemExit(main())