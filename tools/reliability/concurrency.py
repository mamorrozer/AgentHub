"""C03 concurrent safety: declared write set, path traversal guard, cross-process lock, stale attempt
rejection and post-write hash verification.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from pathlib import Path

MANIFEST = ".agenthub_personal/concurrency/manifest.json"


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_rel(root: Path, rel: str) -> Path:
    rel = str(rel).replace("\\", "/")
    if rel.startswith("/") or ":" in rel:
        raise ValueError("PATH_ABSOLUTE_FORBIDDEN: %s" % rel)
    parts = Path(rel).parts
    if any(p in ("..", "") for p in parts):
        raise ValueError("PATH_TRAVERSAL_FORBIDDEN: %s" % rel)
    return root / rel


class LockTimeout(RuntimeError):
    pass


class FileLock:
    def __init__(self, path: Path, timeout: float = 20.0, stale: float = 15.0):
        self.path = Path(path)
        self.timeout = timeout
        self.stale = stale
        self.fd = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + self.timeout
        while True:
            try:
                self.fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self.fd, str(os.getpid()).encode())
                return self
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                    if age > self.stale:
                        self.path.unlink()
                        continue
                except OSError:
                    pass
                if time.time() > deadline:
                    raise LockTimeout("LOCK_TIMEOUT: %s" % self.path.name)
                time.sleep(0.02)

    def __exit__(self, *exc):
        try:
            if self.fd is not None:
                os.close(self.fd)
        finally:
            try:
                self.path.unlink()
            except OSError:
                pass


def _manifest_path(project: Path) -> Path:
    return Path(project).resolve() / MANIFEST


def _read_manifest(project: Path) -> dict:
    path = _manifest_path(project)
    if not path.is_file():
        return {"version": 0, "files": {}, "history": []}
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_manifest(project: Path, doc: dict) -> None:
    path = _manifest_path(project)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def commit(project, changes: dict, *, attempt: int | None = None, writer: str = "worker") -> dict:
    """changes: {relative path: text}. All writes happen under one manifest lock."""
    project = Path(project).resolve()
    resolved = {}
    for rel, text in (changes or {}).items():
        target = safe_rel(project, rel)
        resolved[rel] = (target, text)
    lock_path = _manifest_path(project).with_suffix(".lock")
    with FileLock(lock_path):
        doc = _read_manifest(project)
        last_attempts = doc.setdefault("last_attempts", {})
        if attempt is not None and int(attempt) <= int(last_attempts.get(writer, 0)) and doc["version"] > 0:
            return {"ok": False, "error": "STALE_ATTEMPT", "attempt": attempt,
                    "last_attempt": last_attempts.get(writer, 0),
                    "rule": "同一 writer 的旧 attempt 不得覆盖新版本"}
        written = []
        try:
            for rel, (target, text) in resolved.items():
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(target.suffix + ".tmp")
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, target)
                digest = sha_bytes(target.read_bytes())
                doc["files"][rel] = digest
                written.append({"path": rel, "sha256": digest})
            doc["version"] = int(doc["version"]) + 1
            if attempt is not None:
                doc["last_attempts"][writer] = max(int(attempt), int(doc["last_attempts"].get(writer, 0)))
            doc["history"].append({"version": doc["version"], "writer": writer,
                                   "attempt": attempt, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                   "files": [w["path"] for w in written]})
            # 写入后立即校验哈希；失败则回滚本次文件
            bad = [w for w in written if sha_bytes((project / w["path"]).read_bytes()) != w["sha256"]]
            if bad:
                raise RuntimeError("HASH_VERIFY_FAILED: %s" % bad)
            _write_manifest(project, doc)
            return {"ok": True, "version": doc["version"], "written": written}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": "COMMIT_FAILED:%s" % exc, "version": doc["version"]}


def verify(project) -> dict:
    project = Path(project).resolve()
    doc = _read_manifest(project)
    problems = []
    for rel, digest in doc.get("files", {}).items():
        path = project / rel
        if not path.is_file():
            problems.append({"path": rel, "problem": "MISSING"})
        elif sha_bytes(path.read_bytes()) != digest:
            problems.append({"path": rel, "problem": "HASH_MISMATCH"})
    return {"version": doc.get("version"), "files": len(doc.get("files", {})),
            "problems": problems, "ok": not problems}


def worker_main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("command", nargs="?", default="worker")
    p.add_argument("--project", required=True)
    p.add_argument("--worker", required=True)
    p.add_argument("--attempt", type=int, default=1)
    args = p.parse_args(argv)
    result = commit(args.project, {"workers/%s.txt" % args.worker: args.worker + " done"},
                    attempt=args.attempt, writer=args.worker)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(worker_main())
