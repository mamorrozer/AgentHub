"""AgentHub offline regression fixtures and tests."""
from pathlib import Path
import sys

_TESTS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _TESTS_DIR.parent
for _extra in (
    _TESTS_DIR,
    _REPO_ROOT,
    _REPO_ROOT / "src",
    _REPO_ROOT / "src" / "integration" / "l04_collab",
    _REPO_ROOT / "adapters" / "client_integration" / "src",
    _REPO_ROOT / "adapters" / "antigravity" / "src",
    _REPO_ROOT / "integration" / "l04_collab",
    _REPO_ROOT / "client_integration" / "src",
    _REPO_ROOT / "antigravity" / "src",
):
    if _extra.is_dir() and str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))
