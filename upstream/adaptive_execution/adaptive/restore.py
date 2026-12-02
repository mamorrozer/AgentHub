"""Project-level restore points and per-round file diffs.

A restore point is taken BEFORE any repair may touch the source tree.  It
copies the project into ``.adaptive/restore/<label>/`` with a per-file SHA-256
manifest, so a failed round can be rolled back to the exact pre-repair bytes
and a later audit can still read the round diff.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

IGNORED_DIRS = {"__pycache__", ".adaptive", ".git", ".venv", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
IGNORED_SUFFIXES = {".pyc", ".pyo", ".log.tmp"}
TEXT_SUFFIXES = {".py", ".txt", ".md", ".json", ".cfg", ".ini", ".toml", ".yaml", ".yml"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ignored(rel_parts) -> bool:
    return any(part in IGNORED_DIRS for part in rel_parts)


def _walk(project: Path):
    for path in sorted(project.rglob("*")):
        if path.is_dir() or path.is_symlink():
            continue
        rel = path.relative_to(project)
        if _ignored(rel.parts):
            continue
        if path.suffix in IGNORED_SUFFIXES:
            continue
        yield rel, path


@dataclass
class RestorePoint:
    project: Path
    root: Path
    label: str
    manifest: dict = field(default_factory=dict)

    @property
    def files_dir(self) -> Path:
        return self.root / self.label / "files"

    @property
    def manifest_path(self) -> Path:
        return self.root / self.label / "manifest.json"

    @classmethod
    def create(cls, project: Path, root: Path, label: str) -> "RestorePoint":
        project = Path(project).resolve()
        root = Path(root).resolve()
        point = cls(project=project, root=root, label=label)
        if point.files_dir.exists():
            shutil.rmtree(point.files_dir)
        point.files_dir.mkdir(parents=True)
        records = {}
        for rel, path in _walk(project):
            target = point.files_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            records[rel.as_posix()] = {
                "sha256": _sha256(path),
                "size": path.stat().st_size,
            }
        point.manifest = {
            "schema": "ah-adaptive-restore-point/1",
            "label": label,
            "project": str(project),
            "created_at": _now(),
            "file_count": len(records),
            "files": records,
        }
        point.manifest_path.write_text(
            json.dumps(point.manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        return point

    # ------------------------------------------------------------- compare
    def _ensure_manifest(self) -> None:
        if not self.manifest:
            payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            self.manifest = payload

    def changes(self) -> list:
        self._ensure_manifest()
        current = {}
        for rel, path in _walk(self.project):
            current[rel.as_posix()] = {"sha256": _sha256(path), "size": path.stat().st_size}
        out = []
        for rel, record in self.manifest["files"].items():
            now = current.get(rel)
            if now is None:
                out.append({"path": rel, "change": "DELETED",
                            "before_sha256": record["sha256"], "after_sha256": None})
            elif now["sha256"] != record["sha256"]:
                out.append({"path": rel, "change": "MODIFIED",
                            "before_sha256": record["sha256"], "after_sha256": now["sha256"]})
        for rel, record in current.items():
            if rel not in self.manifest["files"]:
                out.append({"path": rel, "change": "ADDED",
                            "before_sha256": None, "after_sha256": record["sha256"]})
        return sorted(out, key=lambda item: item["path"])

    def diff_text(self) -> str:
        chunks = []
        for change in self.changes():
            rel = change["path"]
            before_path = self.files_dir / rel
            after_path = self.project / rel
            if Path(rel).suffix not in TEXT_SUFFIXES:
                chunks.append("Binary or unsupported file changed: %s (%s)\n" %
                              (rel, change["change"]))
                continue
            before = before_path.read_text(encoding="utf-8", errors="replace").splitlines(True) \
                if before_path.is_file() else []
            after = after_path.read_text(encoding="utf-8", errors="replace").splitlines(True) \
                if after_path.is_file() else []
            chunks.append("".join(difflib.unified_diff(
                before, after,
                fromfile="a/%s" % rel, tofile="b/%s" % rel)))
        return "".join(chunks)

    def cleanup(self) -> None:
        if (self.root / self.label).exists():
            shutil.rmtree(self.root / self.label, ignore_errors=True)

    # ------------------------------------------------------------- restore
    def restore(self) -> dict:
        """Put the project back to the manifest bytes; drop files added since."""
        self._ensure_manifest()
        restored, deleted, errors = [], [], []
        current = {rel.as_posix() for rel, _ in _walk(self.project)}
        for rel in sorted(current - set(self.manifest["files"])):
            try:
                (self.project / rel).unlink()
                deleted.append(rel)
            except OSError as exc:
                errors.append({"path": rel, "error": str(exc)})
        for rel, record in sorted(self.manifest["files"].items()):
            source = self.files_dir / rel
            target = self.project / rel
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                restored.append(rel)
            except OSError as exc:
                errors.append({"path": rel, "error": str(exc)})
        mismatched = []
        for rel, record in self.manifest["files"].items():
            target = self.project / rel
            if not target.is_file() or _sha256(target) != record["sha256"]:
                mismatched.append(rel)
        for root, dirs, _files in os_walk(self.project):
            for name in list(dirs):
                if name == "__pycache__":
                    shutil.rmtree(Path(root) / name, ignore_errors=True)
        return {
            "restored_files": len(restored),
            "deleted_added_files": len(deleted),
            "deleted": deleted,
            "errors": errors,
            "mismatched_after_restore": mismatched,
            "verified": not errors and not mismatched,
        }


def os_walk(root: Path):
    import os
    return os.walk(root)


def snapshot_hashes(project: Path) -> dict:
    """Cheap per-file hash view used for node-level diffs."""
    project = Path(project).resolve()
    return {rel.as_posix(): _sha256(path) for rel, path in _walk(project)}


def diff_hashes(before: dict, after: dict) -> list:
    changes = []
    for rel, digest in (before or {}).items():
        if rel not in after:
            changes.append({"path": rel, "change": "DELETED",
                            "before_sha256": digest, "after_sha256": None})
        elif after[rel] != digest:
            changes.append({"path": rel, "change": "MODIFIED",
                            "before_sha256": digest, "after_sha256": after[rel]})
    for rel, digest in (after or {}).items():
        if rel not in (before or {}):
            changes.append({"path": rel, "change": "ADDED",
                            "before_sha256": None, "after_sha256": digest})
    return sorted(changes, key=lambda item: item["path"])
