#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Prove that every entry resolves the same data root as the authority."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_data_root import DataRootRefusal, check_entries, resolve  # noqa: E402

ENTRIES = [
    # The eight product surfaces named by the W06 contract.
    ("mcp", ROOT / "scripts" / "gen_project_mcp.py", "default_data_dir"),
    ("cli", ROOT / "personal" / "runtime.py", "data_root"),
    ("panel", ROOT / "app" / "l05" / "l05_paths.py", "data_dir"),
    ("controller", ROOT / "personal" / "controller" / "controller.py", "data_root"),
    ("n02", ROOT / "src" / "n02" / "config.py", "data_root"),
    ("n04", ROOT / "n04_workflows" / "cli.py", "default_root"),
    ("quota", ROOT / "personal" / "quota.py", "data_root"),
    ("service", ROOT / "scripts" / "l05_ctl.py", "STATE"),
]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location("w06_%s" % name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _under(base: str, path: str) -> bool:
    """A surface may resolve a sub-directory of the root, never a sibling."""
    import os
    base = os.path.normcase(os.path.normpath(base))
    path = os.path.normcase(os.path.normpath(path))
    return path == base or path.startswith(base + os.sep)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Audit data-root consistency")
    parser.add_argument("--json-out", default="")
    parser.add_argument("--entry", default="audit")
    args = parser.parse_args(argv)
    authority = None
    try:
        authority = str(resolve(args.entry))
        authority_error = ""
    except DataRootRefusal as exc:
        authority_error = "%s: %s" % (exc.code, exc.message)
    rows = []
    for entry, path, attr in ENTRIES:
        row = {"entry": entry, "module": str(path.relative_to(ROOT)), "function": attr}
        try:
            module = _load(entry, path)
            value = getattr(module, attr)
            row["root"] = str(value() if callable(value) else value)
            row["ok"] = bool(authority) and _under(authority, row["root"])
        except DataRootRefusal as exc:
            row.update({"root": "", "ok": False, "code": exc.code,
                        "error": exc.message})
        except Exception as exc:  # noqa: BLE001 - audit reports, never hides
            row.update({"root": "", "ok": False,
                        "code": type(exc).__name__, "error": str(exc)[:300]})
        rows.append(row)
    doc = {"schema": "agenthub.w06.data-root-audit/1", "authority": authority,
           "authority_error": authority_error, "entries": rows,
           "ok": bool(authority) and not authority_error and all(r["ok"] for r in rows)}
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8", newline="\n")
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0 if doc["ok"] else 9


if __name__ == "__main__":
    raise SystemExit(main())
