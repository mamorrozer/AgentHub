#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""v0.4.0 first-run bootstrap: one program root, one external data root.

Refuses to run without an explicit data root.  Never copies a lab ledger,
never writes into the program tree, never creates a second scheduler.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "scripts", ROOT / "src", ROOT / "app"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _data_root(arg: str | None, test: bool) -> Path:
    if test:
        value = arg or os.environ.get("AGENTHUB_TEST_DATA_ROOT", "")
        if not value:
            raise SystemExit("REFUSE: 测试模式必须传 --data-root 或 AGENTHUB_TEST_DATA_ROOT")
        root = Path(value).expanduser()
        if not root.is_absolute():
            raise SystemExit("REFUSE: 测试数据根必须是绝对路径")
        production = os.environ.get("AGENTHUB_DATA_DIR", "")
        if production:
            try:
                root.resolve().relative_to(Path(production).resolve())
            except ValueError:
                pass
            else:
                raise SystemExit("REFUSE: 测试数据根不能位于生产数据根之内")
        return root.resolve()
    value = arg or os.environ.get("AGENTHUB_DATA_DIR", "")
    if not value:
        raise SystemExit("REFUSE: 未设置 AGENTHUB_DATA_DIR；v0.4.0 不猜测数据根")
    root = Path(value).expanduser()
    if not root.is_absolute():
        raise SystemExit("REFUSE: AGENTHUB_DATA_DIR 必须是绝对路径")
    return root.resolve()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="AgentHub v0.4.0 bootstrap")
    ap.add_argument("--data-root", default=None)
    ap.add_argument("--test", action="store_true",
                    help="bind an independent test data root (AGENTHUB_DATA_ROOT_MODE=test)")
    args = ap.parse_args(argv)
    data = _data_root(args.data_root, args.test)

    if args.test:
        os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
        os.environ["AGENTHUB_TEST_DATA_ROOT"] = str(data)
        os.environ.pop("AGENTHUB_DATA_DIR", None)
    else:
        os.environ["AGENTHUB_DATA_DIR"] = str(data)

    for rel in ("taskcenter/config", "taskcenter/reports", "taskcenter/plans",
                "taskcenter/requests", "taskcenter/staged_drafts",
                "devops", "integration", "s05", "s08", "context",
                "writeback/plans", "writeback/backups",
                "testing_studio/runs", "testing_studio/evidence",
                "testing_studio/specs"):
        (data / rel).mkdir(parents=True, exist_ok=True)

    taskcenter_config = data / "taskcenter" / "config" / "task_center.json"
    if not taskcenter_config.is_file():
        source = ROOT / "config" / "task_center.template.json"
        shutil.copyfile(source, taskcenter_config)

    from agenthub_integration import data_root, identity
    identity_doc = identity.build()
    identity_doc["bootstrapped_at"] = _now()
    identity_doc["data_root_mode"] = data_root.mode()
    target = data / "integration" / "identity.json"
    target.write_text(json.dumps(identity_doc, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")

    # Reuse the v0.3.0 first-run script only for the external data layout it
    # already owns (N02 config, demo project, workflow payloads).  It never
    # copies a historical ledger.
    import v030_bootstrap
    rc = v030_bootstrap.main(["--root", str(ROOT), "--data-root", str(data)])
    try:
        from agenthub_projects import service as s03_service
        demo_res = s03_service.ensure_demo_project(data / "projects" / "v030-demo")
        print("DEMO   %s" % demo_res.get("state", "ok"))
    except Exception as exc:  # noqa: BLE001
        print("DEMO   WARN: %s: %s" % (type(exc).__name__, exc))
    print("DATA   %s" % data)
    print("IDENT  %s" % target)
    print("S10-RC %s" % rc)
    return int(rc or 0)


if __name__ == "__main__":
    raise SystemExit(main())
