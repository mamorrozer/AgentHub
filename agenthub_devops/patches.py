# -*- coding: utf-8 -*-
"""Candidate patch registry, hash verification and unified-diff tooling.

A patch is always derived from a workspace, never hand-typed as a "claim":

1. the workspace must sit on the draft's frozen baseline;
2. every changed path must be in the task's ``owned_files``;
3. the unified diff is generated deterministically from before/after content;
4. the diff file hash and every file's before/after SHA-256 are recorded;
5. a newer candidate for the same task supersedes the older one.

Application is pure Python (no ``patch.exe`` dependency) and additionally
checked with ``git apply --check`` when git is present.
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path

from agenthub_devops import isolation, schema, util

SCHEMA = "s09.patch/1"
REGISTRY = "s09.patch-registry/1"
MERGEABLE = ("CANDIDATE", "APPROVED", "TESTED_PASS")
RETIRED = ("SUPERSEDED", "CANCELLED", "MERGED", "REJECTED")


class PatchError(ValueError):
    pass


# --------------------------------------------------------------------------- diff


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PatchError("cannot read %s as utf-8: %s" % (path, exc))


def _diff_added(rel: str, text: str) -> str:
    body = list(difflib.unified_diff([], text.splitlines(),
                                     fromfile="/dev/null", tofile="b/" + rel,
                                     lineterm=""))
    header = ["diff --git a/%s b/%s" % (rel, rel), "new file mode 100644"]
    return "\n".join(header + body) + "\n"


def _diff_modified(rel: str, before: str, after: str) -> str:
    body = list(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                     fromfile="a/" + rel, tofile="b/" + rel,
                                     lineterm=""))
    header = ["diff --git a/%s b/%s" % (rel, rel)]
    return "\n".join(header + body) + "\n"


def capture_before(workspace: Path, task: dict) -> dict:
    """Snapshot the baseline bytes of owned files so a diff can be rebuilt later."""
    workspace = Path(workspace)
    saved = []
    for rel in task.get("owned_files") or []:
        source = workspace / rel
        if source.is_file():
            target = workspace / ".devops" / "before" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
            saved.append(rel)
    util.write_json(workspace / ".devops" / "before.json",
                    {"schema": "s09.before-snapshot/1", "files": saved,
                     "created_at": util.now()})
    return {"schema": "s09.before-snapshot/1", "files": saved,
            "created_at": util.now()}


def build_diff(workspace: Path, changes: list) -> dict:
    """Build one unified diff plus per-file hashes for a change list."""
    workspace = Path(workspace)
    chunks = []
    files = []
    for row in changes:
        rel = row["path"]
        if row["status"] == "deleted":
            raise PatchError("deletion is not supported by S09 v1: %s" % rel)
        target = workspace / rel
        after = _read_text(target)
        if row["status"] == "added":
            chunks.append(_diff_added(rel, after))
            before_sha = ""
        else:
            before_path = workspace / ".devops" / "before" / rel
            if not before_path.is_file():
                raise PatchError(
                    "missing before-image for %s; call 'snapshot' before editing"
                    % rel)
            before = _read_text(before_path)
            before_sha = util.sha256_file(before_path)
            if row.get("before_sha256") and before_sha != row["before_sha256"]:
                raise PatchError("before-image hash mismatch for %s" % rel)
            chunks.append(_diff_modified(rel, before, after))
        files.append({"path": rel, "status": row["status"],
                      "before_sha256": before_sha,
                      "after_sha256": util.sha256_file(target),
                      "bytes": target.stat().st_size})
    return {"diff": "".join(chunks), "files": files}


# ------------------------------------------------------------------ application


HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _split_sections(diff_text: str) -> list:
    lines = diff_text.splitlines()
    sections = []
    current = None
    if any(line.startswith("diff --git ") for line in lines):
        for line in lines:
            if line.startswith("diff --git "):
                if current:
                    sections.append(current)
                current = {"header": line, "lines": []}
            elif current is not None:
                current["lines"].append(line)
    else:
        for line in lines:
            if line.startswith("--- "):
                if current:
                    sections.append(current)
                current = {"header": "", "lines": [line]}
            elif current is not None:
                current["lines"].append(line)
    if current:
        sections.append(current)
    return [row for row in sections
            if any(line.startswith("+++ ") for line in row["lines"])]


def _parse_section(section: dict) -> dict:
    fromfile = ""
    tofile = ""
    hunks = []
    hunk = None
    for line in section["lines"]:
        if line.startswith("--- ") and not hunk:
            fromfile = line[4:].strip()
        elif line.startswith("+++ ") and hunk is None:
            tofile = line[4:].strip()
        elif HUNK_RE.match(line):
            if hunk:
                hunks.append(hunk)
            match = HUNK_RE.match(line)
            hunk = {"old_start": int(match.group(1)),
                    "old_len": int(match.group(2) or 1),
                    "new_start": int(match.group(3)),
                    "new_len": int(match.group(4) or 1),
                    "lines": []}
        elif hunk is not None and line[:1] in (" ", "-", "+", "\\"):
            hunk["lines"].append(line)
    if hunk:
        hunks.append(hunk)
    if fromfile.startswith("a/"):
        fromfile = fromfile[2:]
    if tofile.startswith("b/"):
        tofile = tofile[2:]
    return {"from": fromfile, "to": tofile, "hunks": hunks,
            "is_new": fromfile in ("", "/dev/null")}


def _blocks(hunk: dict) -> tuple:
    old_block = [row[1:] for row in hunk["lines"] if row[:1] in (" ", "-")]
    new_block = [row[1:] for row in hunk["lines"] if row[:1] in (" ", "+")]
    return old_block, new_block


def _find(lines: list, block: list, start: int) -> int | None:
    candidates = [start]
    for delta in range(1, 40):
        candidates.extend([start - delta, start + delta])
    for index in candidates:
        if index < 0 or index > len(lines) - len(block):
            continue
        if lines[index:index + len(block)] == block:
            return index
    return None


def apply_unified(diff_text: str, tree_root) -> dict:
    """Apply a unified diff to a directory tree; strict on context."""
    root = Path(tree_root)
    sections = [_parse_section(row) for row in _split_sections(diff_text)]
    applied = []
    errors = []
    for section in sections:
        rel = section["to"]
        if not rel:
            errors.append("section without target path")
            continue
        try:
            target = util.safe_join(root, rel)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if section["is_new"]:
            if target.exists():
                errors.append("refusing to overwrite existing file %s" % rel)
                continue
            lines = []
        else:
            if not target.is_file():
                errors.append("target missing: %s" % rel)
                continue
            lines = target.read_text(encoding="utf-8").splitlines()
        failed = False
        for hunk in section["hunks"]:
            old_block, new_block = _blocks(hunk)
            index = _find(lines, old_block, max(0, hunk["old_start"] - 1))
            if index is None:
                errors.append("hunk context mismatch in %s at line %d"
                              % (rel, hunk["old_start"]))
                failed = True
                break
            lines[index:index + len(old_block)] = new_block
        if failed:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        applied.append({"path": rel, "sha256": util.sha256_file(target),
                        "bytes": target.stat().st_size})
    return {"ok": not errors, "applied": applied, "errors": errors,
            "files": len(sections)}


def git_apply_check(tree_root, diff_text: str) -> dict:
    """Independent check through git when available; never modifies the tree."""
    if not isolation.git_available():
        return {"available": False, "ok": None, "detail": "git not installed"}
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".diff", encoding="utf-8",
                                     delete=False) as handle:
        handle.write(diff_text)
        temp_path = handle.name
    try:
        step = isolation._git(["apply", "--check", "--whitespace=nowarn",
                               temp_path], tree_root)
    finally:
        try:
            Path(temp_path).unlink()
        except OSError:
            pass
    return {"available": True, "ok": step["exit_code"] == 0,
            "detail": (step["stderr"] or step["stdout"]).strip()[:400]}


# --------------------------------------------------------------------- registry


def registry_path(root) -> Path:
    return Path(root) / "patches" / "registry.json"


def load_registry(root) -> dict:
    doc = util.read_json(registry_path(root), {})
    if not doc:
        return {"schema": REGISTRY, "patches": {}}
    doc.setdefault("patches", {})
    return doc


def save_registry(root, doc: dict) -> None:
    doc["schema"] = REGISTRY
    doc["updated_at"] = util.now()
    util.write_json(registry_path(root), doc)


def get(root, patch_id: str) -> dict:
    return (load_registry(root)["patches"] or {}).get(patch_id) or {}


def list_patches(root, *, status=None, task_id=None) -> list:
    rows = []
    for _patch_id, entry in sorted(load_registry(root)["patches"].items()):
        if status and entry.get("status") != status:
            continue
        if task_id and entry.get("task_id") != task_id:
            continue
        rows.append(entry)
    return rows


def mergeable(root) -> list:
    return [entry for entry in list_patches(root)
            if entry.get("status") in MERGEABLE]


def live(root) -> list:
    """Every candidate that is still on the table (including failed ones)."""
    return [entry for entry in list_patches(root)
            if entry.get("status") not in RETIRED]


def latest_for_task(root, task_id: str) -> dict:
    rows = [entry for entry in list_patches(root, task_id=task_id)
            if entry.get("status") not in ("SUPERSEDED", "CANCELLED", "REJECTED")]
    if not rows:
        return {}
    return sorted(rows, key=lambda row: row.get("created_at") or "")[-1]


def set_status(root, patch_id: str, status: str, **fields) -> dict:
    doc = load_registry(root)
    entry = doc["patches"].get(patch_id)
    if not entry:
        raise PatchError("unknown patch %r" % patch_id)
    entry["status"] = status
    entry.update(fields)
    entry["updated_at"] = util.now()
    save_registry(root, doc)
    return entry


def create(root, draft: dict, task: dict, *, patch_id: str = "",
           author: str = "", message: str = "") -> dict:
    root = Path(root).resolve()
    from agenthub_devops import lifecycle  # local import: lifecycle imports patches
    lifecycle.assert_not_frozen(root, "development", "patch-create")
    ws = isolation.workspace_path(root, task)
    meta = isolation.read_meta(root, task)
    if not meta:
        raise PatchError("%s has no prepared workspace" % task["task_id"])
    if meta.get("baseline_digest") != draft["baseline_digest"]:
        raise PatchError(
            "%s: baseline drift — workspace was seeded from %s but the frozen "
            "baseline is %s" % (task["task_id"],
                                util.short(meta.get("baseline_digest"), 12),
                                util.short(draft["baseline_digest"], 12)))
    changes = isolation.changes(root, task)
    if not changes:
        raise PatchError("%s has no changes to register" % task["task_id"])
    illegal = [row["path"] for row in changes if not schema.owns(task, row["path"])]
    if illegal:
        raise PatchError("%s wrote outside owned_files: %s"
                         % (task["task_id"], ", ".join(illegal)))
    if any(row["status"] == "deleted" for row in changes):
        raise PatchError("%s deletes a baseline file; S09 v1 only supports "
                         "additions and in-place edits" % task["task_id"])

    built = build_diff(ws, changes)
    if not built["diff"].strip():
        raise PatchError("%s produced an empty diff" % task["task_id"])

    patch_id = patch_id or util.bump_patch_id(task["patch_id"])
    diff_rel = "patches/%s.diff" % patch_id
    diff_path = root / diff_rel
    util.write_text(diff_path, built["diff"])
    diff_sha = util.sha256_file(diff_path)

    doc = load_registry(root)
    for other_id, other in list(doc["patches"].items()):
        if (other.get("task_id") == task["task_id"]
                and other.get("status") in ("CANDIDATE", "APPROVED", "TESTING",
                                             "TESTED_PASS", "TEST_FAILED")):
            other["status"] = "SUPERSEDED"
            other["superseded_by"] = patch_id
            other["updated_at"] = util.now()

    entry = {
        "schema": SCHEMA,
        "patch_id": patch_id,
        "task_id": task["task_id"],
        "module_id": task["module_id"],
        "goal_id": draft["goal_id"],
        "author": author or task["owner"],
        "message": message,
        "base_digest": meta["baseline_digest"],
        "workspace": task["workspace"],
        "diff_path": diff_rel,
        "diff_sha256": diff_sha,
        "diff_bytes": diff_path.stat().st_size,
        "files": built["files"],
        "declared": dict(task["interfaces"]),
        "status": "CANDIDATE",
        "test": None,
        "created_at": util.now(),
    }
    doc["patches"][patch_id] = entry
    save_registry(root, doc)
    return entry


def verify(root, patch_id: str) -> dict:
    """Recompute the diff hash and per-file after-hashes from disk."""
    root = Path(root).resolve()
    entry = get(root, patch_id)
    if not entry:
        return {"ok": False, "patch_id": patch_id, "error": "unknown patch"}
    path = root / entry["diff_path"]
    if not path.is_file():
        return {"ok": False, "patch_id": patch_id, "error": "diff file missing"}
    actual = util.sha256_file(path)
    checks = [{"check": "diff_sha256", "expected": entry["diff_sha256"],
               "actual": actual, "ok": actual == entry["diff_sha256"]}]
    ok = actual == entry["diff_sha256"]
    ws = root / entry["workspace"]
    for row in entry.get("files") or []:
        current = ws / row["path"]
        actual_file = util.sha256_file(current) if current.is_file() else ""
        row_ok = bool(actual_file) and actual_file == row.get("after_sha256")
        checks.append({"check": "file_sha256", "path": row["path"],
                       "expected": row.get("after_sha256"),
                       "actual": actual_file, "ok": row_ok})
        ok = ok and row_ok
    return {"schema": "s09.patch-verify/1", "patch_id": patch_id, "ok": ok,
            "checks": checks, "verified_at": util.now()}


def record_test(root, patch_id: str, outcome: dict) -> dict:
    doc = load_registry(root)
    entry = doc["patches"].get(patch_id)
    if not entry:
        raise PatchError("unknown patch %r" % patch_id)
    entry["test"] = outcome
    entry["status"] = "TESTED_PASS" if outcome.get("status") == "PASS" else "TEST_FAILED"
    entry["updated_at"] = util.now()
    save_registry(root, doc)
    return entry
