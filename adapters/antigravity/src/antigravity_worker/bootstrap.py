# -*- coding: utf-8 -*-
"""Import bootstrap for the Antigravity AgentHub V1 worker integration.

Adds this package's ``src/`` directory along with the read-only
``client_integration`` (.deps, vendor/task27_src, vendor, src) and the
personal main-line root to ``sys.path`` without modifying any
global configuration, permissions, or credentials.

MAINLINE ADAPTATION (2026-12-01)
--------------------------------
The TASK33 original located sibling packages with ``ROOT.parent`` and
``ROOT.parent.parent``.  That only works in the parallel lab layout and breaks
in a release directory.  This version discovers the main-line root by walking
up from this file and looking for a real ``client_integration/src/`` package,
then picks the sibling ``personal/core.py``.  Every root can be overridden by
environment variables, and no absolute developer path is hardcoded.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]       # <mainline>/antigravity
SRC = ROOT / "src"


def _env_path(*names: str) -> Path | None:
    for name in names:
        raw = os.environ.get(name, "").strip()
        if raw:
            return Path(raw).expanduser().resolve()
    return None


def _discover_roots() -> tuple[Path, Path, Path]:
    """Return (main_root, client_integration_root, personal_root) read-only."""
    # 1. Explicit operator overrides always win.
    main_override = _env_path("AGENTHUB_PERSONAL_ROOT", "AGENTHUB_ROOT")
    ci_override = _env_path("AGENTHUB_CLIENT_INTEGRATION_ROOT")
    if main_override is not None and (
        (main_override / "adapters" / "client_integration").is_dir()
        or (main_override / "client_integration").is_dir()
    ):
        main_root = main_override
    else:
        # 2. Walk upward from this package. A main-line root owns a real
        #    adapters/client_integration/src/client_integration or client_integration/src/client_integration package.
        main_root = None
        for ancestor in (ROOT, *ROOT.parents):
            if (
                (ancestor / "adapters" / "client_integration" / "src" / "client_integration").is_dir()
                or (ancestor / "client_integration" / "src" / "client_integration").is_dir()
            ):
                main_root = ancestor
                break
        if main_root is None:
            # 3. Parallel-lab fallback: the sibling client_integration of the
            #    directory that contains this antigravity package.
            main_root = ROOT.parents[1] if ROOT.parent.name == "adapters" else ROOT.parent

    if ci_override:
        client_integration = ci_override
    elif (main_root / "adapters" / "client_integration").is_dir():
        client_integration = main_root / "adapters" / "client_integration"
    else:
        client_integration = main_root / "client_integration"

    # The personal main line may be the same root, or a sibling directory in
    # the parallel lab.  Prefer whichever actually contains personal/core.py.
    personal = main_root
    if not ((personal / "src" / "personal" / "core.py").is_file() or (personal / "personal" / "core.py").is_file()):
        sibling = main_root.parent / "agenthub_v1_personal"  # portability:ignore: lab-only sibling fallback, absent in a release tree
        if (sibling / "src" / "personal" / "core.py").is_file() or (sibling / "personal" / "core.py").is_file():
            personal = sibling
    return main_root, client_integration, personal


MAIN_ROOT, CLIENT_INTEGRATION_ROOT, PERSONAL_ROOT = _discover_roots()
# Backward-compatible alias used by the original TASK33 module export.
LAB_ROOT = MAIN_ROOT

_CANDIDATE_PATHS = (
    SRC,
    CLIENT_INTEGRATION_ROOT / ".deps",
    CLIENT_INTEGRATION_ROOT / "vendor" / "task27_src",
    CLIENT_INTEGRATION_ROOT / "vendor",
    CLIENT_INTEGRATION_ROOT / "src",
    PERSONAL_ROOT / "src",
    PERSONAL_ROOT,
)

for _candidate in reversed(_CANDIDATE_PATHS):
    _text = str(_candidate)
    if _candidate.exists() and _text not in sys.path:
        sys.path.insert(0, _text)

__all__ = [
    "ROOT",
    "SRC",
    "MAIN_ROOT",
    "LAB_ROOT",
    "CLIENT_INTEGRATION_ROOT",
    "PERSONAL_ROOT",
]
