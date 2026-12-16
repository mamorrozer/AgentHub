"""Environment plumbing for the R17-D07 acceptance run.

Every child process is bound to an explicit temporary data root
(``AGENTHUB_DATA_ROOT_MODE=test`` + ``AGENTHUB_TEST_DATA_ROOT``) so the
acceptance never touches the owner's real AgentHub data.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
PYTHON = sys.executable
RUNTIME_ROOT = REPO.parent / "_d07_runtime"


def _clean_env() -> dict:
    env = dict(os.environ)
    for name in ("AGENTHUB_DATA_DIR", "L05_DATA_DIR", "AGENTHUB_S03_DATA",
                 "AGENTHUB_DATA_ROOT_MODE", "AGENTHUB_TEST_DATA_ROOT",
                 "AGENTHUB_DATA_ROOT_ALLOW_DRIFT",
                 "AH_TEST_PROVIDER", "AH_TEST_MODE", "AH_TEST_REPORT_MODEL",
                 "R17_D07_HOST", "AGENTHUB_E03_TEST_PROFILE"):
        env.pop(name, None)
    return env


def format_env(extra: dict | None = None) -> dict:
    """Environment without any data-root declaration (refusal probe)."""
    env = _clean_env()
    paths = [str(REPO), str(REPO / "src"), str(REPO / "client_integration" / "src"),
             str(REPO / "antigravity" / "src")]
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    for key, value in (extra or {}).items():
        env[key] = str(value)
    return env


def test_env(data_root: Path, extra: dict | None = None) -> dict:
    """Environment bound to an explicit test data root."""
    env = format_env(extra)
    env["AGENTHUB_DATA_ROOT_MODE"] = "test"
    env["AGENTHUB_TEST_DATA_ROOT"] = str(Path(data_root).resolve())
    return env


class CaseWorkspace:
    """One disposable root per case: data root, project, synthetic worker."""

    def __init__(self, case_id: str, *, unique: bool = True):
        name = case_id
        if unique:
            import time
            name = f"{case_id}-{time.strftime('%H%M%S')}-{os.getpid()}"
        root = RUNTIME_ROOT / name
        if root.exists():
            shutil.rmtree(root, ignore_errors=True)
        if root.exists():
            import time
            time.sleep(0.2)
            shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.data_root = root / "data"
        self.data_root.mkdir()
        self.project = root / "project"
        self.project.mkdir()

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)