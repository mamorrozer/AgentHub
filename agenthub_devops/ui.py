# -*- coding: utf-8 -*-
"""Independent, read-only UI for S09.

The UI is a self-contained static page (no CDN, no build step, no framework).
``serve`` adds two read-only routes on top of the static files:

``GET /api/snapshot``   a fresh JSON snapshot built from the project state;
``GET /*``              the static page under ``agenthub_devops_ui/``.

There is no write endpoint: the UI can look, not touch.
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from agenthub_devops import (lifecycle, merge, patches, preflight, report,
                             util)

SCHEMA = "s09.ui-snapshot/1"
DEFAULT_UI_DIR = Path(__file__).resolve().parents[1] / "agenthub_devops_ui"


def build(root, draft: dict) -> dict:
    root = Path(root).resolve()
    status = lifecycle.status(root, draft)
    registry = patches.load_registry(root)
    pointer = util.read_json(root / "merge" / "current.json", {})
    plan = util.read_json(root / "merge" / ("%s.json" % pointer.get("plan_id")), {})
    conflict_doc = util.read_json(
        root / "checks" / ("%s.conflicts.json" % draft["goal_id"]), {})
    build_info = util.read_json(root / draft["release"]["dir"] / "BUILD_INFO.json", {})
    pre = util.read_json(root / "preflight" / "preflight_report.json", {})
    result = report.collect(root, draft)

    rows = []
    for task in status["tasks"]:
        rows.append(task)
    patch_rows = []
    for patch_id, entry in sorted(registry.get("patches", {}).items()):
        patch_rows.append({
            "patch_id": patch_id, "task_id": entry.get("task_id"),
            "module_id": entry.get("module_id"), "author": entry.get("author"),
            "status": entry.get("status"),
            "diff_sha256": entry.get("diff_sha256"),
            "diff_path": entry.get("diff_path"),
            "files": [row.get("path") for row in entry.get("files") or []],
            "test": (entry.get("test") or {}).get("status"),
            "test_ran": (entry.get("test") or {}).get("ran"),
            "created_at": entry.get("created_at"),
        })
    doc = {
        "schema": SCHEMA,
        "generated_at": util.now(),
        "project": {
            "root": str(root), "goal_id": draft["goal_id"],
            "title": draft["title"], "summary": draft.get("summary"),
            "status": result["status"],
            "baseline_digest": draft["baseline_digest"],
            "baseline_files": draft["baseline_file_count"],
            "modules": len(draft["tasks"]),
        },
        "tasks": rows,
        "patches": patch_rows,
        "conflicts": conflict_doc.get("conflicts") or [],
        "conflict_summary": {"ok": conflict_doc.get("ok"),
                             "errors": conflict_doc.get("errors", 0),
                             "warnings": conflict_doc.get("warnings", 0)},
        "merge_plan": {
            "plan_id": plan.get("plan_id"), "status": plan.get("status"),
            "integrator": plan.get("integrator"), "order": plan.get("order"),
            "gates": plan.get("gates"), "tests": plan.get("tests"),
            "excluded": plan.get("excluded"),
            "patches": [{"task_id": row["task_id"], "patch_id": row["patch_id"],
                         "apply": row["apply"], "diff_sha256": row["diff_sha256"]}
                        for row in plan.get("patches") or []],
        },
        "release": {
            "dir": draft["release"]["dir"],
            "writer": build_info.get("integrator") or status.get("release_writer"),
            "digest": build_info.get("release_digest"),
            "files": build_info.get("file_count"),
            "gate_executor": build_info.get("gate_executor"),
        },
        "preflight": {"ok": pre.get("ok"), "targets": len(pre.get("targets") or []),
                      "findings": sum(len(row.get("findings") or [])
                                      for row in pre.get("targets") or [])},
        "lifecycle": {"frozen": status.get("frozen") or [],
                      "writer": status.get("release_writer") or ""},
    }
    return doc


def export(root, draft: dict, *, target=None) -> dict:
    root = Path(root).resolve()
    doc = build(root, draft)
    path = Path(target) if target else root / "ui" / "data" / "snapshot.json"
    if not Path(path).is_absolute():
        path = root / path
    util.write_json(path, doc)
    return {"snapshot": str(path), "tasks": len(doc["tasks"]),
            "patches": len(doc["patches"]), "generated_at": doc["generated_at"]}


def serve(root, draft: dict, *, port: int = 8765, host: str = "127.0.0.1",
          ui_dir=None) -> None:
    root = Path(root).resolve()
    directory = Path(ui_dir) if ui_dir else DEFAULT_UI_DIR

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(directory), **kwargs)

        def do_GET(self):  # noqa: N802 - stdlib naming
            if urlparse(self.path).path == "/api/snapshot":
                doc = build(root, draft)
                body = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

        def do_POST(self):  # noqa: N802 - read-only by design
            self.send_error(405, "S09 UI is read-only")

        def log_message(self, fmt, *args):  # silence per-request noise
            return

    server = ThreadingHTTPServer((host, int(port)), Handler)
    print("S09 UI: http://%s:%d/  (root=%s)" % (host, int(port), root))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        while thread.is_alive():
            thread.join(1.0)
    except KeyboardInterrupt:
        server.shutdown()
