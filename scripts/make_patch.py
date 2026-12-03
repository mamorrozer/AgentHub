# -*- coding: utf-8 -*-
"""生成 N01 主线接入补丁（unified diff + 校验清单）。

用法::

    python scripts/make_patch.py --baseline <AGENTHUB_LAB>\\v020_integration\\tree ^
        --candidate <AGENTHUB_LAB>\\n030_parallel\\N01_runtime\\tree ^
        --out patches/N01_runtime_mainline.patch --manifest patches/N01_runtime_edits.json

只处理 N01 自己新增/修改的文件，不把 data、evidence、测试输出带进补丁。
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import sys
from pathlib import Path

ADDED = [
    "VERSION.json",
    "agenthub_runtime/__init__.py",
    "agenthub_runtime/__main__.py",
    "agenthub_runtime/bindings.py",
    "agenthub_runtime/cli.py",
    "agenthub_runtime/doctor.py",
    "agenthub_runtime/handshake.py",
    "agenthub_runtime/install_guard.py",
    "agenthub_runtime/profile.py",
    "agenthub_runtime/storage.py",
    "agenthub_runtime/switch.py",
    "agenthub_runtime/version.py",
    "scripts/build_version_manifest.py",
    "scripts/runtime_doctor.py",
    "scripts/make_patch.py",
    "scripts/apply_to_mainline.py",
    "scripts/make_release_matrix.py",
    "runtime_doctor.cmd",
    "runtime_switch.cmd",
    "tests/test_n01_runtime.py",
]

MODIFIED = [
    "personal/panel/server.py",
    "personal/controller/controller.py",
    "personal/controller/mcp_server.py",
    "personal/mcp/gateway.py",
]


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def file_diff(rel: str, baseline: Path, candidate: Path) -> str:
    old = baseline / rel
    new = candidate / rel
    old_text = old.read_text(encoding="utf-8").splitlines(keepends=True) if old.is_file() else []
    new_text = new.read_text(encoding="utf-8").splitlines(keepends=True)
    from_name = "a/%s" % rel if old.is_file() else "/dev/null"
    to_name = "b/%s" % rel
    diff = list(difflib.unified_diff(old_text, new_text, fromfile=from_name,
                                     tofile=to_name, n=3))
    header = "diff --git a/%s b/%s\n" % (rel, rel)
    if not old.is_file():
        header += "new file mode 100644\n"
    body = "".join(diff)
    if body and not body.endswith("\n"):
        body += "\n"
    return header + body


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--manifest", default=None)
    args = parser.parse_args(argv)
    baseline = Path(args.baseline).resolve()
    candidate = Path(args.candidate).resolve()

    parts, manifest = [], {"schema": "agenthub.n01.patch/1", "baseline": str(baseline),
                           "candidate": str(candidate), "added": [], "modified": []}
    for rel in ADDED:
        target = candidate / rel
        if not target.is_file():
            raise SystemExit("缺少新增文件：%s" % target)
        parts.append(file_diff(rel, baseline, candidate))
        manifest["added"].append({"path": rel, "sha256": sha(target),
                                  "bytes": target.stat().st_size})
    for rel in MODIFIED:
        target = candidate / rel
        if not (baseline / rel).is_file():
            raise SystemExit("基线缺少被修改文件：%s" % (baseline / rel))
        parts.append(file_diff(rel, baseline, candidate))
        manifest["modified"].append({"path": rel, "baseline_sha256": sha(baseline / rel),
                                     "candidate_sha256": sha(target),
                                     "baseline_lines": len((baseline / rel).read_text(
                                         encoding="utf-8").splitlines()),
                                     "candidate_lines": len(target.read_text(
                                         encoding="utf-8").splitlines())})
    patch = "".join(parts)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(patch)
    print("%s  %d bytes  %d files" % (out, len(patch.encode("utf-8")),
                                     len(ADDED) + len(MODIFIED)))
    if args.manifest:
        mpath = Path(args.manifest)
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                         encoding="utf-8")
        print("manifest: %s" % mpath)
    return 0


if __name__ == "__main__":
    sys.exit(main())
