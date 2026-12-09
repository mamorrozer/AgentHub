# -*- coding: utf-8 -*-
"""Verifiable snapshots built on the *existing* backup mechanism.

AA01 already backs a data root up with a stopped-service mirror copy and
restores with the same mirror.  AF05 does not invent a second backup system: it
runs that mirror (or the operator's ``AHMIG_BACKUP_CMD``), then adds the part
AA01 never had - a per-file sha256 manifest with one tree digest, verified
immediately and re-verified before every rollback.

AF05-R2 adds the two things the AF05 snapshot lacked:

1. **Quiesced database capture.**  A SQLite file plus its ``-wal``/``-shm`` is
   three files that must belong to the *same* instant.  Copying them one by one
   from a live root can tear the image, so every database is copied while this
   process holds ``BEGIN IMMEDIATE`` on it.  If the write lock cannot be taken
   the snapshot is refused (``E_DB_LOCKED``) instead of being produced broken.
2. **Byte-level rollback with a declared scope.**  ``restore`` puts the database
   triple, the metadata files and every other data file back, removes the audit
   state that encodes the *target* epoch, and returns a per-scope proof
   (``byte_level``) instead of a single tree digest.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

from . import fsutil
from .errors import Refusal

MANIFEST_NAME = "SNAPSHOT_MANIFEST.json"
TREE_DIR = "SNAPSHOT"
SCHEMA = "agenthub.af05.snapshot/1"
ROLLBACK_STATE_REL = ".ahmig/ROLLBACK_STATE.json"

DB_SUFFIXES = (".db", ".sqlite", ".sqlite3")
# ``-shm`` is *derived* shared memory: Windows denies reading it while SQLite
# holds it, and SQLite rebuilds it from the WAL.  It is therefore deliberately
# outside the snapshot and must be absent after a rollback.
SIDECARS = ("-wal", "-journal")
DERIVED_SIDECARS = ("-shm",)

# Files whose bytes are "metadata" for the byte-level proof.
METADATA_RELS = (
    "data_root.meta.json",
    "config/n02.json",
    "panel/state/projects.json",
    "integration/identity.json",
    "runtime/ACTIVE_BASELINE.json",
)

# Audit entries that may legitimately exist after a rollback.
AUDIT_ALLOWED = {
    ".ahmig/JOURNAL.jsonl",
    ".ahmig/STATE.json",
    ".ahmig/MIGRATION.lock",
    ".ahmig/ROLLBACK_STATE.json",
}

# Audit directories that encode the target epoch and must not survive it.
# The snapshot store is deliberately kept: it is the reuse source for a retry and
# asserts nothing about the current epoch.
AUDIT_TARGET_DIRS = (".ahmig/preimages", ".ahmig/ae04", ".ahmig/reports")
AUDIT_KEEP_DIRS = (".ahmig/snapshots",)
AUDIT_TARGET_FILES = (".ahmig/data_epoch.json", ".ahmig/authorization_epoch.json")


def snapshot_id(root: Path) -> str:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    key = fsutil.sha256_text(fsutil.norm_key(root))[:8]
    return "snap-%s-%s-%s" % (stamp, key, os.urandom(2).hex())


def is_db_rel(rel: str) -> bool:
    return rel.lower().endswith(DB_SUFFIXES)


def find_reusable(root: str | Path, tree_digest: str, dest_dir: str | Path) -> dict | None:
    """Return an already-verified snapshot of *exactly this tree state*, if any."""
    root = Path(root).resolve()
    base = Path(dest_dir)
    if not base.is_dir():
        return None
    for cand in sorted(base.iterdir(), reverse=True):
        manifest_path = cand / "SNAPSHOT_MANIFEST.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if manifest.get("schema") != SCHEMA:
            continue
        if fsutil.norm_key(manifest.get("root", "")) != fsutil.norm_key(root):
            continue
        if manifest.get("source_tree_digest") != tree_digest:
            continue
        try:
            verdict = verify(cand)
        except Refusal:
            continue
        if not verdict.get("ok"):
            continue
        return {"snapshot_dir": str(cand),
                "manifest_path": str(manifest_path),
                "manifest_sha256": fsutil.sha256_file(manifest_path),
                "tree_digest": manifest["tree_digest"],
                "file_count": manifest["file_count"],
                "total_bytes": manifest["total_bytes"],
                "method": manifest.get("method"),
                "tree_before": tree_digest, "note": "reused"}
    return None


def _db_triple(src: Path) -> list[Path]:
    return [Path(str(src) + suffix) for suffix in ("",) + SIDECARS
            if Path(str(src) + suffix).is_file()]


def _raw_copy(src: Path, dst: Path) -> None:
    """Byte copy that works while SQLite keeps the source open (no CopyFile2)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    temp = dst.with_name(dst.name + ".part")
    with open(str(src), "rb") as handle_in, open(str(temp), "wb") as handle_out:
        shutil.copyfileobj(handle_in, handle_out, 1024 * 1024)
        handle_out.flush()
        os.fsync(handle_out.fileno())
    os.replace(str(temp), str(dst))


def _copy_quiesced(src: Path, dst_for) -> list[str]:
    """Copy one database and its sidecars while holding the write lock.

    The *file set* is captured before opening the database, because a read-write
    open of a WAL database creates ``-wal``/``-shm`` that did not exist before.
    Only pre-existing files are snapshotted and any file this function created is
    removed again, so the snapshot describes the pre-migration tree exactly.
    """
    existing = {path.name: path.is_file() for path in _db_triple(src)}
    conn = sqlite3.connect(str(src), timeout=8.0, isolation_level=None)
    copied = []
    try:
        conn.execute("PRAGMA busy_timeout=8000")
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise Refusal("E_DB_LOCKED",
                          "数据库在快照期间持续被写入，拒绝生成不一致快照",
                          {"db": str(src), "error": str(exc)}, stage="backup")
        try:
            for path in _db_triple(src):
                if not existing.get(path.name):
                    continue
                _raw_copy(path, dst_for(path))
                copied.append(path.name)
        finally:
            conn.execute("ROLLBACK")
    except sqlite3.DatabaseError:
        # Not a SQLite file: plain copy, no lock.
        for path in _db_triple(src):
            if not existing.get(path.name):
                continue
            _raw_copy(path, dst_for(path))
            copied.append(path.name)
    finally:
        conn.close()
        for path in _db_triple(src):
            if not existing.get(path.name) and path.is_file():
                try:
                    path.unlink()
                except OSError:
                    pass
    return copied


def create(root: str | Path, dest_dir: str | Path, *, note: str = "",
           method: str = "auto", skip_dirs=None, snapshot_name: str | None = None) -> dict:
    root = Path(root).resolve()
    dest_dir = Path(dest_dir)
    sid = snapshot_name or snapshot_id(root)
    dest = dest_dir / sid
    if dest.exists() and any(dest.iterdir()):
        raise Refusal("E_BACKUP_INCOMPLETE", "快照目录已存在且非空",
                      {"dest": str(dest)}, stage="backup")
    tree = dest / TREE_DIR
    tree.mkdir(parents=True, exist_ok=True)
    source_manifest = fsutil.tree_manifest(root, skip_dirs=skip_dirs)
    command_result = None
    databases = []
    if method in ("auto", "external") and os.environ.get("AHMIG_BACKUP_CMD"):
        command_result = _run_external(root, tree)
        method_used = "external"
        consistency = "external"
    else:
        databases = _mirror_copy(root, tree, skip_dirs=skip_dirs,
                                 manifest=source_manifest)
        method_used = "mirror"
        consistency = "quiesced-copy"
    snapshot_manifest = fsutil.tree_manifest(tree)
    total = 0
    rows = []
    for row in snapshot_manifest["files"]:
        src_rel = row["rel"]
        src_path = root / src_rel
        mode = oct(src_path.stat().st_mode & 0o777) if src_path.exists() else None
        rows.append({"rel": src_rel, "size": row["size"], "sha256": row["sha256"],
                     "mode": mode})
        total += row["size"]
    manifest = {
        "schema": SCHEMA,
        "snapshot_id": sid,
        "created_at": fsutil.now_iso(),
        "root": str(root),
        "root_key": fsutil.norm_key(root),
        "method": method_used,
        "consistency": consistency,
        "databases": databases,
        "backup_command": os.environ.get("AHMIG_BACKUP_CMD") if method_used == "external" else None,
        "note": note,
        "source_tree_digest": snapshot_manifest["tree_digest"],
        "tree_digest": snapshot_manifest["tree_digest"],
        "file_count": len(rows),
        "total_bytes": total,
        "files": rows,
        "excludes": sorted(set(fsutil.EXCLUDE_DIRS) | set(),
                           ) if not skip_dirs else sorted(set(fsutil.EXCLUDE_DIRS) | set(skip_dirs)),
        "verified": False,
        "verify": None,
    }
    fsutil.atomic_write_json(dest / MANIFEST_NAME, manifest)
    verification = verify(dest)
    manifest["verified"] = verification["ok"]
    manifest["verify"] = verification
    fsutil.atomic_write_json(dest / MANIFEST_NAME, manifest)
    if not verification["ok"]:
        raise Refusal("E_BACKUP_TAMPERED", "快照创建后自检失败",
                      verification, stage="backup")
    return {"ok": True, "snapshot_dir": str(dest), "manifest_path": str(dest / MANIFEST_NAME),
            "manifest": manifest, "manifest_sha256": fsutil.sha256_file(dest / MANIFEST_NAME),
            "external": command_result}


def _mirror_copy(root: Path, tree: Path, skip_dirs=None, manifest: dict | None = None) -> list:
    manifest = manifest or fsutil.tree_manifest(root, skip_dirs=skip_dirs)
    handled = set()
    databases = []
    for rel in (row["rel"] for row in manifest["files"]):
        if rel in handled:
            continue
        src = root / rel
        if is_db_rel(rel):
            try:
                conn = sqlite3.connect("file:%s?mode=ro" % src, uri=True, timeout=2.0)
                try:
                    conn.execute("SELECT 1 FROM sqlite_master LIMIT 1")
                    is_db = True
                finally:
                    conn.close()
            except sqlite3.DatabaseError:
                is_db = False
            if is_db:
                copied = _copy_quiesced(
                    src, lambda p: tree / os.path.relpath(str(p), str(root)))
                for name in copied:
                    handled.add((Path(rel).parent / name).as_posix())
                databases.append({"rel": rel, "copied": sorted(copied)})
                continue
        dst = tree / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not src.is_file():
            # A sidecar may vanish when the database probe recovers it; the
            # authoritative manifest is built from the copied tree afterwards.
            continue
        temp = dst.with_name(dst.name + ".part")
        shutil.copy2(src, temp)
        os.replace(temp, dst)
    return databases


def _run_external(root: Path, tree: Path) -> dict:
    command = os.environ["AHMIG_BACKUP_CMD"]
    formatted = command.format(src=str(root), dst=str(tree))
    started = time.time()
    proc = subprocess.run(shlex.split(formatted), capture_output=True, text=True)
    return {"command": formatted, "returncode": proc.returncode,
            "stdout_tail": (proc.stdout or "")[-2000:], "stderr_tail": (proc.stderr or "")[-2000:],
            "seconds": round(time.time() - started, 2),
            "ok": proc.returncode in (0, 1, 2, 3)}  # robocopy: <8 means success


def manifest_path(snapshot_dir: str | Path) -> Path:
    return Path(snapshot_dir) / MANIFEST_NAME


def load(snapshot_dir: str | Path) -> dict:
    path = manifest_path(snapshot_dir)
    if not path.is_file():
        raise Refusal("E_BACKUP_MISSING", "快照清单不存在", {"path": str(path)},
                      stage="rollback")
    doc = fsutil.read_json(path)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        raise Refusal("E_BACKUP_INCOMPLETE", "快照清单结构不符", {"path": str(path)},
                      stage="rollback")
    for row in doc.get("files", []):
        rel = str(row.get("rel") or "")
        if (not rel or "\\" in rel or ":" in rel or Path(rel).is_absolute()
                or ".." in Path(rel).parts
                or not (Path(snapshot_dir) / TREE_DIR / rel).resolve().is_relative_to((Path(snapshot_dir) / TREE_DIR).resolve())):
            raise Refusal("E_BACKUP_TAMPERED", "快照路径无效", {"rel": rel}, stage="rollback")
    return doc


def verify(snapshot_dir: str | Path, *, expected_manifest_sha256: str | None = None,
           expected_tree_digest: str | None = None) -> dict:
    snapshot_dir = Path(snapshot_dir)
    manifest = load(snapshot_dir)
    path = manifest_path(snapshot_dir)
    actual_manifest_sha = fsutil.sha256_file(path)
    tree = snapshot_dir / TREE_DIR
    missing, size_bad, hash_bad = [], [], []
    for row in manifest["files"]:
        target = tree / row["rel"]
        if not target.is_file():
            missing.append(row["rel"])
            continue
        size = target.stat().st_size
        actual_sha = fsutil.sha256_file(target)
        if size != row["size"]:
            size_bad.append({"rel": row["rel"], "expected": row["size"], "actual": size})
        if actual_sha != row["sha256"]:
            hash_bad.append({"rel": row["rel"], "expected": row["sha256"],
                             "actual": actual_sha})
    present = fsutil.tree_manifest(tree)
    known = {row["rel"] for row in manifest["files"]}
    extra = sorted(rel for rel in (row["rel"] for row in present["files"]) if rel not in known)
    recomputed_digest = present["tree_digest"]
    ok = not (missing or size_bad or hash_bad or extra)
    result = {
        "ok": ok,
        "snapshot_dir": str(snapshot_dir),
        "snapshot_id": manifest.get("snapshot_id"),
        "files_expected": len(manifest["files"]),
        "missing": missing[:50], "missing_count": len(missing),
        "size_mismatch": size_bad[:50], "size_mismatch_count": len(size_bad),
        "hash_mismatch": hash_bad[:50], "hash_mismatch_count": len(hash_bad),
        "extra": extra[:50], "extra_count": len(extra),
        "manifest_tree_digest": manifest.get("tree_digest"),
        "recomputed_tree_digest": recomputed_digest,
        "tree_digest_matches": recomputed_digest == manifest.get("tree_digest"),
        "manifest_sha256": actual_manifest_sha,
        "expected_manifest_sha256": expected_manifest_sha256,
        "manifest_sha256_matches": (expected_manifest_sha256 is None
                                    or actual_manifest_sha == expected_manifest_sha256),
        "expected_tree_digest": expected_tree_digest,
        "tree_digest_expected_matches": (expected_tree_digest is None
                                         or recomputed_digest == expected_tree_digest),
        "verified_at": fsutil.now_iso(),
    }
    if not ok:
        # Same-size edits are caught by the hash; a size drift is equally a
        # content change, so it must not be reported as a mere "incomplete" copy.
        result["code"] = ("E_BACKUP_TAMPERED" if (hash_bad or extra or size_bad)
                          else "E_BACKUP_INCOMPLETE")
    return result


def verify_or_refuse(snapshot_dir, *, expected_manifest_sha256=None, expected_tree_digest=None) -> dict:
    result = verify(snapshot_dir, expected_manifest_sha256=expected_manifest_sha256,
                    expected_tree_digest=expected_tree_digest)
    if not result["ok"]:
        raise Refusal(result.get("code", "E_BACKUP_TAMPERED"), "快照校验失败",
                      result, stage="rollback")
    if expected_manifest_sha256 and not result["manifest_sha256_matches"]:
        raise Refusal("E_BACKUP_HASH_MISMATCH", "快照清单摘要与期望不符",
                      result, stage="rollback")
    if expected_tree_digest and not result["tree_digest_expected_matches"]:
        raise Refusal("E_BACKUP_HASH_MISMATCH", "快照树摘要与期望不符",
                      result, stage="rollback")
    return result


def _reset_target_epoch(root: Path) -> dict:
    """Remove audit state that asserts the *target* epoch.

    The journal is kept (it is the record of what happened); the markers that the
    product gate reads are removed so a rolled-back root cannot look migrated.
    """
    removed = []
    for rel in AUDIT_TARGET_FILES:
        path = root / rel
        if path.is_file():
            path.unlink()
            removed.append(rel)
    for rel in AUDIT_TARGET_DIRS:
        path = root / rel
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
            removed.append(rel + "/")
    return {"removed": removed}


def byte_level_proof(root: Path, manifest: dict) -> dict:
    """Per-scope byte comparison of the root against the snapshot manifest."""
    rows = {row["rel"]: row for row in manifest["files"]}
    tree = fsutil.tree_manifest(root)

    db_reports = []
    for rel, row in sorted(rows.items()):
        if not is_db_rel(rel):
            continue
        actual = root / rel
        sha = fsutil.sha256_file(actual) if actual.is_file() else None
        sidecars = {}
        for suffix in SIDECARS + DERIVED_SIDECARS:
            rel_side = rel + suffix
            path = root / rel_side
            if rel_side in rows:
                sidecars[suffix] = {
                    "expected": rows[rel_side]["sha256"],
                    "actual": fsutil.sha256_file(path) if path.is_file() else None}
            else:
                sidecars[suffix] = {"expected": None,
                                    "actual": fsutil.sha256_file(path) if path.is_file() else None,
                                    "rule": ("derived; must be absent and is rebuilt by SQLite"
                                             if suffix in DERIVED_SIDECARS else "must be absent")}
        side_ok = all(item["expected"] == item["actual"] for item in sidecars.values())
        db_reports.append({"rel": rel, "expected": row["sha256"], "actual": sha,
                           "main_matches": sha == row["sha256"], "sidecars": sidecars,
                           "sidecars_match": side_ok,
                           "identical": sha == row["sha256"] and side_ok})

    metadata = []
    for rel in METADATA_RELS:
        if rel not in rows:
            continue
        path = root / rel
        actual = fsutil.sha256_file(path) if path.is_file() else None
        metadata.append({"rel": rel, "expected": rows[rel]["sha256"], "actual": actual,
                         "identical": actual == rows[rel]["sha256"]})

    audit_root = root / ".ahmig"
    unexpected_audit = []
    if audit_root.is_dir():
        for path in sorted(audit_root.rglob("*")):
            if not path.is_file():
                continue
            rel = fsutil.rel_posix(root, path)
            if rel not in AUDIT_ALLOWED and not any(
                    rel.startswith(keep) for keep in AUDIT_KEEP_DIRS):
                unexpected_audit.append(rel)

    tree_ok = tree["tree_digest"] == manifest.get("tree_digest")
    dbs_ok = all(item["identical"] for item in db_reports)
    meta_ok = all(item["identical"] for item in metadata)
    return {
        "scope": {
            "included": ["所有数据文件（排除 .ahmig 审计区）",
                         "SQLite 主库 + -wal/-journal（quiesced 快照取得）",
                         "data_root.meta.json / config/n02.json / projects.json / "
                         "project state / identity / selector"],
            "excluded": [".ahmig 审计区（迁移日志、快照、回滚墓碑）",
                         "-shm：SQLite 派生共享内存，连接持有时不可读，回滚后允许缺失并由 WAL 重建",
                         "0 字节 -wal：不含任何帧，等价于不存在，不参与摘要"],
            "rule": "回滚后数据文件与快照逐字节一致；审计区不含目标纪元标记",
        },
        "tree_excluding_audit": {"expected": manifest.get("tree_digest"),
                                 "actual": tree["tree_digest"], "identical": tree_ok,
                                 "files": tree["file_count"]},
        "databases": db_reports,
        "metadata": metadata,
        "audit": {"unexpected": unexpected_audit[:50],
                  "unexpected_count": len(unexpected_audit),
                  "epoch_markers_present": sorted(
                      rel for rel in AUDIT_TARGET_FILES if (root / rel).is_file())},
        "byte_identical": tree_ok and dbs_ok and meta_ok,
        "byte_identical_excluding_audit": tree_ok and dbs_ok and meta_ok,
    }


def restore(snapshot_dir: str | Path, root: str | Path, *, created: list | None = None,
            keep_audit: bool = True, reset_epoch: bool = True,
            expected_manifest_sha256=None, expected_tree_digest=None) -> dict:
    """Put the snapshot bytes back; remove only files migration recorded as created.

    ``reset_epoch`` (default) also removes the audit markers that assert the
    target epoch, so a rolled-back root is fail-closed rather than "migrated".
    """
    snapshot_dir, root = Path(snapshot_dir), Path(root).resolve()
    verification = verify_or_refuse(snapshot_dir,
        expected_manifest_sha256=expected_manifest_sha256, expected_tree_digest=expected_tree_digest)
    manifest = load(snapshot_dir)
    if fsutil.norm_key(manifest["root"]) != fsutil.norm_key(root):
        raise Refusal("E_ROLLBACK_REFUSED", "快照属于另一个数据根",
                      {"snapshot_root": manifest["root"], "rollback_root": str(root)},
                      stage="rollback")
    tree = snapshot_dir / TREE_DIR
    listed = {row["rel"] for row in manifest["files"]}
    for rel in listed:
        if not (root / rel).resolve().is_relative_to(root):
            raise Refusal("E_ROLLBACK_REFUSED", "恢复目标路径越界", {"rel": rel}, stage="rollback")

    # 1. Drop every sidecar that the snapshot will supply (or that the migrated
    #    build left behind): a restored main DB must never replay foreign pages.
    dropped_sidecars = []
    for rel in sorted(listed):
        if not is_db_rel(rel):
            continue
        for suffix in SIDECARS + DERIVED_SIDECARS:
            side = root / (rel + suffix)
            if side.is_file():
                side.unlink()
                dropped_sidecars.append(rel + suffix)
    for pattern in ("*-wal", "*-journal", "*-shm"):
        for path in sorted(root.rglob(pattern)):
            rel = fsutil.rel_posix(root, path)
            if rel.startswith(".ahmig/"):
                continue          # never touch the snapshot store
            if rel not in listed and path.is_file():
                path.unlink()
                dropped_sidecars.append(rel)

    # 2. Restore every file the snapshot holds.
    restored, unchanged, failed = [], [], []
    for row in manifest["files"]:
        src = tree / row["rel"]
        dst = root / row["rel"]
        try:
            if dst.is_file() and fsutil.sha256_file(dst) == row["sha256"]:
                unchanged.append(row["rel"])
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            _raw_copy(src, dst)
            got = fsutil.sha256_file(dst)
            if got != row["sha256"]:
                failed.append({"rel": row["rel"], "expected": row["sha256"], "actual": got})
            else:
                restored.append(row["rel"])
        except OSError as exc:
            failed.append({"rel": row["rel"], "error": str(exc)})

    # 3. Remove only files this migration recorded as created.
    removed, kept = [], []
    for entry in created or []:
        rel = entry.get("rel") if isinstance(entry, dict) else str(entry)
        path = root / rel
        if not path.resolve().is_relative_to(root):
            raise Refusal("E_ROLLBACK_REFUSED", "恢复路径越界", {"rel": rel}, stage="rollback")
        if not path.is_file():
            continue
        digest = fsutil.sha256_file(path) if path.is_file() else None
        expected = entry.get("sha256") if isinstance(entry, dict) else None
        if expected and digest != expected:
            kept.append({"rel": rel, "reason": "内容在迁移后被改动，保留现场"})
            continue
        try:
            path.unlink()
            removed.append(rel)
        except OSError as exc:
            kept.append({"rel": rel, "reason": str(exc)})

    # 4. Audit: drop target-epoch assertions, keep the journal, write the tombstone.
    reset = _reset_target_epoch(root) if reset_epoch else {"removed": []}
    tombstone = root / ROLLBACK_STATE_REL
    tombstone.parent.mkdir(parents=True, exist_ok=True)
    fsutil.atomic_write_json(tombstone, {
        "schema": "agenthub.af05.rollback_state/1",
        "state": "ROLLED_BACK",
        "at": fsutil.now_iso(),
        "snapshot_id": manifest.get("snapshot_id"),
        "snapshot_tree_digest": manifest.get("tree_digest"),
        "restored_tree_digest": fsutil.tree_manifest(root)["tree_digest"],
        "data_epoch": None,
        "authorization_epoch": "ABSENT",
        "reason": "回滚后的根不再处于迁移纪元；旧审批不得因此恢复执行资格",
    })

    proof = byte_level_proof(root, manifest)
    result = {
        "ok": not failed and not kept and proof["byte_identical"],
        "restored_count": len(restored), "unchanged_count": len(unchanged),
        "failed": failed[:50], "failed_count": len(failed),
        "removed_created": removed[:50], "removed_count": len(removed),
        "removed_sidecars": dropped_sidecars[:50], "sidecar_count": len(dropped_sidecars),
        "reset_audit": reset,
        "kept": kept[:50], "kept_count": len(kept),
        "verification": verification,
        "byte_level": proof,
        "tree_digest_after": proof["tree_excluding_audit"]["actual"],
        "tree_digest_expected": manifest["tree_digest"],
        "tree_matches_snapshot": proof["tree_excluding_audit"]["identical"],
        "files_after": proof["tree_excluding_audit"]["files"],
    }
    if failed:
        raise Refusal("E_ROLLBACK_FAILED", "回滚未能恢复全部字节", result, stage="rollback")
    if kept:
        raise Refusal("E_ROLLBACK_FAILED", "回滚留下迁移后被改动的文件，需人工判断",
                      result, stage="rollback")
    if not proof["byte_identical"]:
        raise Refusal("E_ROLLBACK_VERIFY_FAILED", "回滚后字节级校验不一致", result,
                      stage="rollback")
    return result
