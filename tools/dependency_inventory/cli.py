# -*- coding: utf-8 -*-
"""CLI: write JSON + Markdown inventory for publisher review. Offline only."""

from __future__ import annotations

import argparse
import json
import sys

from .inventory import build_inventory, render_markdown


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dependency-inventory")
    parser.add_argument("--root", required=True)
    parser.add_argument("--requirements")
    parser.add_argument("--python")
    parser.add_argument("--venv-cfg")
    parser.add_argument("--out")
    parser.add_argument("--markdown")
    args = parser.parse_args(argv)
    manifest = build_inventory(args.root, args.requirements, args.python,
                               venv_cfg=args.venv_cfg)
    text = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.out:
        from pathlib import Path
        Path(args.out).write_text(text, encoding="utf-8")
    if args.markdown:
        from pathlib import Path
        Path(args.markdown).write_text(render_markdown(manifest), encoding="utf-8")
    if not args.out and not args.markdown:
        print(text)
    else:
        print(json.dumps({"issues": len(manifest["issues"]),
                          "dependencies": len(manifest["dependencies"]),
                          "components": len(manifest["components"]),
                          "upload": False}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
