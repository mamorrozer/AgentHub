#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Render the shipped client templates into absolute paths for this machine.

The package ships *templates*, never a config that points at the author's
machine.  A template uses three placeholders:

    <AGENTHUB_ROOT>   the install root of this copy      (W06 app_root)
    <DATA_ROOT>       the one writable data root         (W06 resolve)
    <NODE_EXE>        the node executable found on PATH

Rendered files are written under ``<DATA_ROOT>/rendered`` so the install
directory stays read-only and an upgrade never deletes a client config.

    python scripts/render_client_configs.py                 # dry run, prints the plan
    python scripts/render_client_configs.py --write         # writes the files
    python scripts/render_client_configs.py --target browser

Fail-closed: with no data root (no ``AGENTHUB_DATA_DIR`` and no
``config/data_root.json``) nothing is rendered and the W06 refusal code is
reported instead of guessing a directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TOKENS = ("<AGENTHUB_ROOT>", "<DATA_ROOT>", "<NODE_EXE>")

BROWSER_TEMPLATE = "tools/browser/mcp/agenthub-browser.config.json"
L03_TEMPLATE = "tools/l03/config/l03.config.headed.json"
CLIENT_TEMPLATES = (
    "tools/local_bridge/clients/claude-desktop.json",
    "tools/local_bridge/clients/cursor.json",
    "tools/local_bridge/clients/vscode.json",
    "tools/local_bridge/clients/generic-stdio.json",
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def node_exe() -> str:
    found = shutil.which("node")
    if found:
        return found
    # A PATH-based name is still usable by most MCP clients; say so out loud.
    return "node"


def substitute(value, table: dict):
    if isinstance(value, str):
        for token, replacement in table.items():
            value = value.replace(token, replacement)
        return value
    if isinstance(value, list):
        return [substitute(item, table) for item in value]
    if isinstance(value, dict):
        return {key: substitute(item, table) for key, item in value.items()}
    return value


def leftovers(value, path: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(value, str):
        for token in TOKENS:
            if token in value:
                found.append("%s=%s" % (path or "<root>", token))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(leftovers(item, "%s[%d]" % (path, index)))
    elif isinstance(value, dict):
        for key, item in value.items():
            found.extend(leftovers(item, "%s.%s" % (path, key)))
    return found


def plan(target: str) -> list[dict]:
    rows = []
    if target in ("all", "browser"):
        rows.append({"template": BROWSER_TEMPLATE,
                     "output": "rendered/agenthub-browser.config.json"})
    if target in ("all", "l03"):
        rows.append({"template": L03_TEMPLATE,
                     "output": "rendered/l03.config.headed.json"})
    if target in ("all", "clients"):
        for rel in CLIENT_TEMPLATES:
            rows.append({"template": rel,
                         "output": "rendered/clients/" + Path(rel).name})
    return rows


def build_report(args) -> dict:
    from agenthub_data_root import DataRootRefusal
    import agenthub_roots

    report: dict = {"schema": "agenthub.render-client-configs/1",
                    "target": args.target, "written": False, "rendered": [],
                    "skipped": [], "refusals": []}
    try:
        install = agenthub_roots.install_root()
        data = agenthub_roots.data_root("render")
    except DataRootRefusal as exc:
        report["ok"] = False
        report["refusals"].append(exc.payload())
        return report

    table = {"<AGENTHUB_ROOT>": str(install).replace("\\", "/"),
             "<DATA_ROOT>": str(data).replace("\\", "/"),
             "<NODE_EXE>": node_exe().replace("\\", "/")}
    report["install_root"] = str(install)
    report["data_root"] = str(data)
    report["node"] = table["<NODE_EXE>"]

    out_root = data / "rendered"
    for row in plan(args.target):
        template = install / row["template"]
        if not template.is_file():
            report["skipped"].append({"template": row["template"],
                                      "reason": "TEMPLATE_MISSING"})
            continue
        try:
            document = json.loads(template.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            report["skipped"].append({"template": row["template"],
                                      "reason": "TEMPLATE_INVALID: %s" % exc})
            continue
        rendered = substitute(document, table)
        left = leftovers(rendered)
        if left:
            report["skipped"].append({"template": row["template"],
                                      "reason": "UNRESOLVED_PLACEHOLDER",
                                      "detail": left})
            continue
        output = out_root / Path(row["output"]).relative_to("rendered")
        entry = {"template": row["template"], "output": str(output),
                 "sha256": hashlib.sha256(
                     (json.dumps(rendered, ensure_ascii=False, indent=2) + "\n")
                     .encode("utf-8")).hexdigest()}
        report["rendered"].append(entry)
        if args.write:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(rendered, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8", newline="\n")
            entry["exists"] = True
    report["written"] = bool(args.write and report["rendered"])
    report["ok"] = not report["refusals"] and not report["skipped"]
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", default="all",
                        choices=["all", "browser", "clients", "l03"])
    parser.add_argument("--write", action="store_true",
                        help="write rendered files under <DATA_ROOT>/rendered")
    args = parser.parse_args(argv)
    report = build_report(args)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report.get("ok"):
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
