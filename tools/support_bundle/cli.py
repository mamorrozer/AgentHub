# -*- coding: utf-8 -*-
"""CLI: preview or export a redacted support bundle. No network access."""

from __future__ import annotations

import argparse
import json
import sys

from .bundle import build_bundle, build_documents, preview_manifest


def main(argv=None):
    parser = argparse.ArgumentParser(prog="support-bundle")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("preview", "export"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--app-version")
        cmd.add_argument("--config", action="append", default=[])
        cmd.add_argument("--log", action="append", default=[])
        cmd.add_argument("--error", action="append", default=[])
        cmd.add_argument("--repro", action="append", default=[])
        cmd.add_argument("--out")
    args = parser.parse_args(argv)
    documents = build_documents(app_version=args.app_version,
                                config_paths=args.config,
                                log_paths=args.log,
                                error_codes=args.error,
                                repro=args.repro)
    if args.command == "preview":
        print(json.dumps(preview_manifest(documents), ensure_ascii=False,
                         indent=2, sort_keys=True))
        return 0
    if not args.out:
        parser.error("export requires --out")
    manifest = build_bundle(args.out, documents)
    print(json.dumps({"written_to": manifest["written_to"],
                      "files": len(manifest["files"]),
                      "zip_bytes": manifest["zip_bytes"],
                      "redactions": manifest["redactions"],
                      "upload": False}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
