# -*- coding: utf-8 -*-
"""Build and self-check the incremental patch for the release candidate tree.

The patch is **add-only**: every target path must be absent from the candidate
tree, so it can never clobber another AI's work.  The generator refuses to emit
a patch that would modify or replace an existing file.

Self-check (written to ``evidence/patch_selfcheck.json``):

1. ``git apply --check`` in a throwaway repo;
2. real ``git apply``;
3. per-file sha256 of the applied tree vs the source tree.

Usage:
    python scripts/build_patch.py --target "<candidate tree>" \
        --out patches/agenthub_devops.patch
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_devops import util  # noqa: E402

# source (relative to this workspace) -> destination (relative to the target tree)
MAPPING = [
    ("agenthub_devops", "agenthub_devops"),
    ("agenthub_devops_ui", "agenthub_devops_ui"),
    ("tools/patch_check.py", "tools/patch_check.py"),
    ("scripts/build_patch.py", "tools/build_patch.py"),
    ("templates/goal.template.json", "templates/s09_goal.template.json"),
    ("templates/module_task.template.md", "templates/s09_module_task.template.md"),
    ("templates/task_book.template.md", "templates/s09_task_book.template.md"),
    ("docs/S09_DESIGN.md", "docs/S09_DESIGN.md"),
    ("docs/S09_OPERATIONS.md", "docs/S09_OPERATIONS.md"),
    ("docs/S09_INTEGRATION.md", "docs/S09_INTEGRATION.md"),
]
SKIP_NAMES = {"__pycache__", ".pytest_cache"}
SKIP_SUFFIXES = {".pyc", ".pyo"}
# runtime snapshot produced by ui-export; not part of the shipped module
SKIP_REL_PREFIXES = {"agenthub_devops_ui/data"}


def _iter_source(src: Path):
    if src.is_file():
        yield src
        return
    for path in sorted(src.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_NAMES for part in path.relative_to(src).parts):
            continue
        if path.suffix in SKIP_SUFFIXES:
            continue
        yield path


def collect(root: Path, target: Path) -> tuple:
    """Return (entries, collisions).  An entry is (source file, dest rel path)."""
    entries, collisions = [], []
    for src_rel, dest_rel in MAPPING:
        src = root / src_rel
        if not src.exists():
            collisions.append("%s: source missing" % src_rel)
            continue
        for path in _iter_source(src):
            rel = path.relative_to(src).as_posix()
            if src.is_dir():
                dest = (Path(dest_rel) / rel).as_posix()
            else:
                dest = dest_rel
            if any(dest.startswith(prefix + "/") for prefix in SKIP_REL_PREFIXES):
                continue
            if (target / dest).exists():
                collisions.append("%s already exists in the target tree" % dest)
                continue
            entries.append((path, dest))
    return entries, collisions


def _added_diff(dest: str, text: str) -> str:
    lines = text.splitlines()
    body = "".join("+%s\n" % line for line in lines)
    header = ("diff --git a/{0} b/{0}\nnew file mode 100644\n--- /dev/null\n"
              "+++ b/{0}\n@@ -0,0 +1,{1} @@\n").format(dest, len(lines))
    return header + body


def build(root: Path, target: Path) -> dict:
    entries, collisions = collect(root, target)
    if collisions:
        return {"ok": False, "errors": collisions, "files": 0, "patch": ""}
    chunks = []
    manifest = []
    for source, dest in entries:
        text = source.read_text(encoding="utf-8")
        if not text.endswith("\n"):
            text += "\n"
        chunks.append(_added_diff(dest, text))
        manifest.append({"path": dest, "sha256": util.sha256_file(source),
                         "bytes": source.stat().st_size})
    return {"ok": True, "errors": [], "files": len(entries),
            "patch": "".join(chunks), "manifest": manifest}


def _git(args, cwd) -> dict:
    proc = subprocess.run(["git"] + list(args), cwd=str(cwd), text=True,
                          capture_output=True, timeout=180)
    return {"cmd": "git " + " ".join(args), "exit_code": proc.returncode,
            "stdout": (proc.stdout or "").strip(), "stderr": (proc.stderr or "").strip()}


def selfcheck(patch_text: str, manifest: list, work_root: Path) -> dict:
    preview = work_root / "var" / "preview"
    if preview.exists():
        shutil.rmtree(preview, ignore_errors=True)
    preview.mkdir(parents=True, exist_ok=True)
    steps = [_git(["init", "-q"], preview),
             _git(["config", "core.autocrlf", "false"], preview),
             _git(["config", "core.eol", "lf"], preview)]
    diff_file = work_root / "var" / "agenthub_devops.patch"
    util.write_text(diff_file, patch_text)
    check = _git(["apply", "--check", "--whitespace=nowarn", str(diff_file)], preview)
    steps.append(check)
    applied = None
    mismatches = []
    if check["exit_code"] == 0:
        applied = _git(["apply", "--whitespace=nowarn", str(diff_file)], preview)
        steps.append(applied)
        for row in manifest:
            path = preview / row["path"]
            actual = util.sha256_file(path) if path.is_file() else ""
            if actual != row["sha256"]:
                mismatches.append({"path": row["path"], "expected": row["sha256"],
                                   "actual": actual})
    ok = check["exit_code"] == 0 and (applied or {}).get("exit_code") == 0 \
        and not mismatches
    return {"schema": "s09.patch-selfcheck/1", "ok": ok,
            "git_apply_check": check["exit_code"] == 0,
            "git_apply": (applied or {}).get("exit_code") == 0,
            "files": len(manifest), "mismatches": mismatches,
            "preview": util.to_posix(preview.relative_to(work_root)),
            "patch_bytes": len(patch_text.encode("utf-8")),
            "patch_sha256": hashlib.sha256(patch_text.encode("utf-8")).hexdigest(),
            "steps": steps, "checked_at": util.now()}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="build_patch")
    parser.add_argument("--target", required=True,
                        help="release candidate tree (read-only)")
    parser.add_argument("--out", default=str(ROOT / "patches" / "agenthub_devops.patch"))
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--no-check", action="store_true")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    target = Path(args.target).resolve()
    if not target.is_dir():
        print("build_patch: target is not a directory: %s" % target)
        return 2
    built = build(root, target)
    if not built["ok"]:
        print("build_patch: refusing to build\n  " + "\n  ".join(built["errors"]))
        return 1

    out = Path(args.out)
    if not out.is_absolute():
        out = root / out
    util.write_text(out, built["patch"])
    print("patch %s  files=%d  bytes=%d" % (util.to_posix(out), built["files"],
                                            out.stat().st_size))

    if args.no_check:
        return 0
    doc = selfcheck(built["patch"], built["manifest"], root)
    doc["patch"] = util.to_posix(out.relative_to(root)) if out.is_relative_to(root) else str(out)
    doc["manifest"] = built["manifest"]
    util.write_json(root / "evidence" / "patch_selfcheck.json", doc)
    print("selfcheck ok=%s  git_apply_check=%s  git_apply=%s  mismatches=%d"
          % (doc["ok"], doc["git_apply_check"], doc["git_apply"], len(doc["mismatches"])))
    return 0 if doc["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
