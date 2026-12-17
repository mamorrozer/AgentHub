# -*- coding: utf-8 -*-
"""Generate a **project-level** ``.mcp.json`` for AgentHub v0.3.0-dev.

Scope rules (deliberate):

* default is a dry run that only prints the document;
* ``--write`` writes exactly one file: ``<project-dir>\\.mcp.json``;
* user-level configs (``%USERPROFILE%\\.claude.json``, ``~/.claude/settings.json``)
  and global/codex/deepseek configs are refused, never touched;
* existing servers in the project file are preserved unless ``--replace``.

The program root and the external data root are resolved from the running
installation, not from a hard-coded lab path.

Usage::

    python scripts/gen_project_mcp.py --project-dir D:\\work\\myproject
    python scripts/gen_project_mcp.py --project-dir D:\\work\\myproject --write
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "src" / "personal" / "controller" / "mcp_server.py"


def default_data_dir() -> Path:
    """Single authority (W06): no historical fallback, no implicit directory."""
    import sys as _sys
    _root = Path(__file__).resolve().parents[1]
    if str(_root) not in _sys.path:
        _sys.path.insert(0, str(_root))
    from agenthub_data_root import resolve
    return resolve("mcp", app_root_override=_root)


def build(app_root: Path, data_dir: Path, python_exe: Path, profile: str = "dev") -> dict:
    return {
        "mcpServers": {
            "agenthub-controller": {
                "type": "stdio",
                "command": str(python_exe),
                "args": ["-B", "-X", "utf8", "-u", str(app_root / "src" / "personal"
                                                       / "controller" / "mcp_server.py")],
                "env": {
                    "AGENTHUB_APP_ROOT": str(app_root),
                    "AGENTHUB_DATA_DIR": str(data_dir),
                    "AGENTHUB_RUNTIME_PROFILE": profile,
                    "PYTHONPATH": os.pathsep.join((str(app_root / "src"), str(app_root))),
                    "PYTHONUTF8": "1",
                    "PYTHONIOENCODING": "utf-8",
                    "PYTHONUNBUFFERED": "1",
                },
            }
        }
    }


def forbidden(project: Path) -> str | None:
    home = Path(os.environ.get("USERPROFILE") or str(Path.home()))
    targets = {home.resolve(), (home / ".claude").resolve()}
    resolved = project.resolve()
    if resolved in targets:
        return "refusing to write a user-level/global MCP config: %s" % resolved
    if (resolved / ".mcp.json").exists() and resolved == home:
        return "refusing to write a user-level/global MCP config: %s" % resolved
    return None


def write_project(project: Path, document: dict, replace: bool) -> Path:
    reason = forbidden(project)
    if reason:
        raise SystemExit(reason)
    target = project / ".mcp.json"
    existing: dict = {}
    if target.is_file() and not replace:
        try:
            existing = json.loads(target.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            existing = {}
    servers = existing.setdefault("mcpServers", {})
    servers["agenthub-controller"] = document["mcpServers"]["agenthub-controller"]
    target.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return target


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Generate a project-level AgentHub .mcp.json")
    parser.add_argument("--project-dir", required=True)
    parser.add_argument("--app-root", default=str(ROOT))
    parser.add_argument("--data-dir", default=str(default_data_dir()))
    parser.add_argument("--python", dest="python_exe",
                        default=str(ROOT / ".venv" / "Scripts" / "python.exe"))
    parser.add_argument("--profile", default="dev", choices=["dev", "preview", "release"])
    parser.add_argument("--replace", action="store_true")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    app_root = Path(args.app_root).resolve()
    python_exe = Path(args.python_exe)
    if not python_exe.is_file():
        python_exe = Path(sys.executable)
    document = build(app_root, Path(args.data_dir).resolve(), python_exe, args.profile)
    payload = {"schema": "agenthub.project-mcp/1", "profile": args.profile,
               "version": "0.3.0-dev", "project_dir": str(Path(args.project_dir).resolve()),
               "app_root": str(app_root), "data_dir": str(Path(args.data_dir).resolve()),
               "document": document, "written": False}
    if args.write:
        payload["path"] = str(write_project(Path(args.project_dir), document, args.replace))
        payload["written"] = True
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(document, ensure_ascii=False, indent=2))
        print("\nwritten=%s path=%s" % (payload["written"], payload.get("path", "-")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
