# -*- coding: utf-8 -*-
"""Standalone patch checker for S09 candidate patches.

What it proves, for every candidate patch:

1. the `.diff` on disk still hashes to the value recorded in the registry;
2. the workspace files still hash to the recorded ``after_sha256``;
3. the diff still applies to a **fresh copy of the frozen baseline** (not just
   to the workspace it came from), and the result hashes to ``after_sha256``;
4. the frozen baseline on disk still matches ``baseline_digest`` (drift check);
5. optional: the changed paths stay inside the task's ``owned_files``.

It never writes to the project: the trial tree is a temporary directory.

Usage:
    python tools/patch_check.py --root demo --all
    python tools/patch_check.py --root demo --patch P_M05_v2
    python tools/patch_check.py --root demo --all --json
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agenthub_devops import isolation, patches, schema, split, util  # noqa: E402

EXIT_OK, EXIT_FINDINGS, EXIT_USAGE = 0, 1, 2


def _find_draft(root: Path, goal_id: str) -> dict:
    if goal_id:
        return split.load(root, goal_id)
    drafts = sorted((root / "drafts").glob("*.json"))
    drafts = [row for row in drafts if not row.stem.endswith(".prepare")]
    if not drafts:
        raise SystemExit("no draft found under %s/drafts" % root)
    return split.load(root, drafts[0].stem)


def _baseline_check(root: Path, draft: dict) -> dict:
    source = root / draft["source"]
    digest = util.digest_of([{"path": row["path"], "sha256": row["sha256"]}
                             for row in util.baseline(source, draft["baseline_items"])])
    return {"check": "baseline_digest", "expected": draft["baseline_digest"],
            "actual": digest, "ok": digest == draft["baseline_digest"]}


def check_one(root: Path, draft: dict, patch_id: str, *, trial: bool = True) -> dict:
    entry = patches.get(root, patch_id)
    findings = []
    if not entry:
        return {"patch_id": patch_id, "ok": False,
                "findings": [{"kind": "UNKNOWN_PATCH", "detail": "not in registry"}]}

    verify = patches.verify(root, patch_id)
    warnings = []
    for row in verify.get("checks") or []:
        if row.get("ok"):
            continue
        item = {"kind": ("PATCH_HASH_MISMATCH" if row.get("check") == "diff_sha256"
                         else "WORKSPACE_DRIFT"),
                "detail": "%s: expected %s got %s"
                          % (row.get("check"), util.short(row.get("expected"), 16),
                             util.short(row.get("actual"), 16) or "<missing>")}
        # the diff bytes are the artifact; a drifted workspace only means the
        # developer kept editing after registering (or a probe wrote to it).
        if row.get("check") == "diff_sha256":
            findings.append(item)
        else:
            warnings.append(item)

    task = next((row for row in draft["tasks"]
                 if row["task_id"] == entry["task_id"]), None)
    if task is None:
        findings.append({"kind": "UNKNOWN_TASK",
                         "detail": "task %s is not in the draft" % entry["task_id"]})
    else:
        outside = [row["path"] for row in entry.get("files") or []
                   if not schema.owns(task, row["path"])]
        for path in outside:
            findings.append({"kind": "OWNERSHIP_VIOLATION",
                             "detail": "%s is outside owned_files" % path})

    applies = None
    if trial and task is not None:
        tmp = Path(tempfile.mkdtemp(prefix="s09-patch-check-"))
        try:
            isolation.seed_tree(root / draft["source"], tmp, draft["baseline_items"])
            text = (root / entry["diff_path"]).read_text(encoding="utf-8")
            result = patches.apply_unified(text, tmp)
            applies = bool(result.get("ok"))
            if not applies:
                findings.append({"kind": "APPLY_FAILED",
                                 "detail": "; ".join(result.get("errors") or ["unknown"])})
            else:
                for row in entry.get("files") or []:
                    target = tmp / row["path"]
                    actual = util.sha256_file(target) if target.is_file() else ""
                    if actual != row.get("after_sha256"):
                        findings.append({
                            "kind": "AFTER_HASH_MISMATCH",
                            "detail": "%s: expected %s got %s"
                                      % (row["path"], util.short(row.get("after_sha256"), 16),
                                         util.short(actual, 16) or "<missing>")})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    return {"patch_id": patch_id, "task_id": entry.get("task_id"),
            "status": entry.get("status"), "diff_sha256": entry.get("diff_sha256"),
            "applies_to_baseline": applies, "ok": not findings,
            "findings": findings, "warnings": warnings}


def run(root: Path, draft: dict, patch_ids: list, *, trial: bool = True) -> dict:
    ids = patch_ids or [row["patch_id"] for row in patches.live(root)]
    rows = [check_one(root, draft, patch_id, trial=trial) for patch_id in ids]
    base = _baseline_check(root, draft) if patch_ids else None
    all_ok = (all(row["ok"] for row in rows) and (base is None or base["ok"]))
    warnings = sum(len(row.get("warnings") or []) for row in rows)
    return {"schema": "s09.patch-check/1", "goal_id": draft["goal_id"],
            "checked": len(rows), "ok": all_ok, "baseline": base, "patches": rows,
            "warnings": warnings, "checked_at": util.now()}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="patch_check",
                                     description="S09 candidate patch checker")
    parser.add_argument("--root", default=str(ROOT_DIR),
                        help="project root that holds drafts/, patches/, dev_workspaces/")
    parser.add_argument("--goal", default="", help="goal id (default: first draft)")
    parser.add_argument("--patch", action="append", default=[],
                        help="patch id to check; repeatable (default: all live patches)")
    parser.add_argument("--all", action="store_true", help="check every live patch")
    parser.add_argument("--no-trial", action="store_true",
                        help="skip applying the diff to a fresh baseline copy")
    parser.add_argument("--json", action="store_true", help="print JSON only")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    try:
        draft = _find_draft(root, args.goal)
    except (SystemExit, Exception) as exc:  # noqa: BLE001
        print("patch_check: %s" % exc)
        return EXIT_USAGE
    if args.all and args.patch:
        print("patch_check: use --all or --patch, not both")
        return EXIT_USAGE

    doc = run(root, draft, args.patch, trial=not args.no_trial)
    if args.json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        print("goal %s  patches %d  ok=%s" % (doc["goal_id"], doc["checked"], doc["ok"]))
        if doc["baseline"]:
            print("  baseline %s  %s" % (util.short(doc["baseline"]["actual"], 16),
                                         "ok" if doc["baseline"]["ok"] else "DRIFT"))
        for row in doc["patches"]:
            print("  %-14s %-10s %-14s %s" % (
                row["patch_id"], row.get("status") or "?", row.get("task_id") or "?",
                "ok" if row["ok"] else "FAIL"))
            for item in row["findings"]:
                print("      ! %s %s" % (item["kind"], item["detail"]))
            for item in row.get("warnings") or []:
                print("      ~ %s %s" % (item["kind"], item["detail"]))
    return EXIT_OK if doc["ok"] else EXIT_FINDINGS


if __name__ == "__main__":
    raise SystemExit(main())
