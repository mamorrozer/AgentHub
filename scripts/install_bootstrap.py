"""G06 install bootstrap: probe the chosen base interpreter, record venv provenance, print JSON.

Called by install_clean.cmd after the venv exists. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agenthub_install import policy, venv_build  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AgentHub clean install bootstrap")
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--base", required=True)
    parser.add_argument("--allow-bundled-python", action="store_true")
    parser.add_argument("--with-deps", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    info = policy.probe(args.base)
    if not info.get("ok"):
        print(json.dumps({"ok": False, "error": "BASE_UNUSABLE", "probe": info}, ensure_ascii=False))
        return 3
    info["source"] = "install_clean.cmd"
    family = info.get("family")
    if family in ("WORKBUDDY_BUNDLED", "DEVELOPER_WORKSPACE", "AGENT_RUNTIME_BUNDLED") and not args.allow_bundled_python:
        print(json.dumps({"ok": False, "error": "%s_REJECTED" % family,
                          "hint": "请安装官方 Python 3.13 并加入 PATH，或显式 --allow-bundled-python",
                          "probe": info}, ensure_ascii=False))
        return 4
    info["simulated"] = family in ("AGENT_RUNTIME_BUNDLED", "DEVELOPER_WORKSPACE", "WORKBUDDY_BUNDLED")
    recorded = venv_build.record(root, info)
    deps = venv_build.dependency_strategy(root)
    doc = {"ok": bool(recorded.get("ok")), "base": info, "venv": recorded, "dependencies": deps,
           "with_deps": args.with_deps}
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return 0 if recorded.get("ok") else 5


if __name__ == "__main__":
    raise SystemExit(main())
