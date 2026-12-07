#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Recompute the digests recorded in ``VERSION.json`` for a source tree.

``python scripts/build_release.py`` refreshes the identity of the *staged*
package.  A checkout that was patched by hand needs the same refresh, otherwise
``agenthub_runtime`` drift protection reports "源码已漂移" for a tree that
nobody changed.  This helper is the maintainer-side equivalent: it keeps the
existing version/channel/build_id and only rewrites the digests.

Usage::

    python scripts/refresh_identity.py --dry-run     # show what would change
    python scripts/refresh_identity.py --write       # rewrite VERSION.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh VERSION.json digests")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--write", action="store_true", help="rewrite VERSION.json")
    parser.add_argument("--dry-run", action="store_true", help="report only")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    manifest = root / "VERSION.json"
    if not manifest.is_file():
        print("[ERROR] no VERSION.json under %s" % root)
        return 2

    doc = json.loads(manifest.read_text(encoding="utf-8-sig"))
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import build_release  # noqa: E402  (same package, same identity code)

    sys.dont_write_bytecode = True
    if not args.write:
        print(json.dumps({"root": str(root), "version": doc.get("version"),
                          "build_id": doc.get("build_id"),
                          "channel": doc.get("channel"),
                          "recorded_source_digest": doc.get("source_digest"),
                          "mode": "dry-run"}, ensure_ascii=False, indent=2))
        return 0

    build_release.refresh_identity(root, doc.get("version") or "UNKNOWN",
                                   doc.get("build_id") or "UNKNOWN",
                                   doc.get("channel") or "unknown")
    updated = json.loads(manifest.read_text(encoding="utf-8-sig"))
    print(json.dumps({"root": str(root), "version": updated.get("version"),
                      "source_digest": updated.get("source_digest"),
                      "source_file_count": updated.get("source_file_count"),
                      "components": {k: v.get("digest") for k, v in
                                     (updated.get("components") or {}).items()},
                      "mode": "written"}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
