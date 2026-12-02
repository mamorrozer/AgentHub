"""Read-only bridge to the frozen V1.3 engine (plan_store / plan_scheduler / adapters).

The adaptive layer never copies or edits the release tree.  It imports the
release modules in place and records their SHA-256 so every run can prove which
baseline it was executed against.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

DEFAULT_RELEASE = Path(__file__).resolve().parents[3]

# Files whose digest identifies the reused contract surface.
FINGERPRINT_FILES = (
    "engine/plan_store.py",
    "engine/plan_scheduler.py",
    "engine/plan_model.py",
    "engine/task_protocol.py",
    "engine/scope.py",
    "antigravity/src/antigravity_worker/commands.py",
    "tools/agy/bin/agy.exe",
)


def release_root() -> Path:
    override = os.environ.get("AH_BASELINE_RELEASE", "").strip()
    root = Path(override) if override else DEFAULT_RELEASE
    if not (root / "engine" / "plan_store.py").is_file():
        raise RuntimeError("V1.3 baseline engine not found at %s" % root)
    return root.resolve()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def baseline_fingerprint(root: Path | None = None) -> dict:
    root = Path(root) if root else release_root()
    out = {}
    for rel in FINGERPRINT_FILES:
        path = root / rel
        out[rel] = sha256_file(path) if path.is_file() else "MISSING"
    return out


def bootstrap(root: Path | None = None) -> dict:
    """Put the release engine, antigravity worker and repo root on sys.path."""
    root = Path(root).resolve() if root else release_root()
    wanted = [root / "engine", root / "antigravity" / "src", root]
    added = []
    for path in wanted:
        text = str(path)
        if text not in sys.path:
            sys.path.insert(0, text)
            added.append(text)
    return {
        "release_root": str(root),
        "pythonpath_added": added,
        "baseline_fingerprint": baseline_fingerprint(root),
    }


def agy_executable(root: Path | None = None) -> Path:
    root = Path(root).resolve() if root else release_root()
    env = os.environ.get("ANTIGRAVITY_CLI_PATH", "").strip().strip('"')
    if env and Path(env).is_file():
        return Path(env)
    bundled = root / "tools" / "agy" / "bin" / "agy.exe"
    if bundled.is_file():
        return bundled
    raise RuntimeError("agy.exe not found under %s" % root)


def python_executable(root: Path | None = None) -> str:
    """Interpreter used for local deterministic work (same one as the release)."""
    override = os.environ.get("AH_PYTHON", "").strip()
    if override and Path(override).is_file():
        return override
    root = Path(root).resolve() if root else release_root()
    venv = root / ".venv" / "Scripts" / "python.exe"
    if venv.is_file():
        return str(venv)
    return sys.executable
