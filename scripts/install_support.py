"""Install-time helpers for AgentHub (P02).

Standard library only, no network. Called from install.cmd / start.cmd:

    python scripts/install_support.py sanitize-venv <install-root>
    python scripts/install_support.py check-venv <install-root>

``sanitize-venv`` rewrites a copied ``.venv/pyvenv.cfg`` so it no longer
contains build-machine ``home``/``executable``/``command`` lines.  The venv
interpreter itself keeps working either way; this only removes private paths
from a distributed tree.  It never deletes the venv.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

DRIVE_RE = re.compile(r"[A-Za-z]:\\")


def _venv_paths(root: Path) -> tuple[Path, Path]:
    venv = root / ".venv"
    return venv, venv / "pyvenv.cfg"


def sanitize_venv(root: Path) -> int:
    venv, cfg = _venv_paths(root)
    py = venv / "Scripts" / "python.exe"
    if not py.is_file():
        print("[ERROR] .venv\\Scripts\\python.exe missing")
        return 1
    if not cfg.is_file():
        print("[INFO] no pyvenv.cfg to sanitize")
        return 0
    text = cfg.read_text(encoding="utf-8", errors="replace")
    if not DRIVE_RE.search(text):
        print("[OK] pyvenv.cfg already portable")
        return 0

    keep = []
    for line in text.splitlines():
        key = line.split("=", 1)[0].strip().lower()
        if key in {"home", "executable", "command", "base-executable",
                   "base-prefix", "base-home"}:
            continue
        keep.append(line)

    base_home = Path(sys.base_prefix)
    base_python = base_home / "python.exe"
    keep.append("home = %s" % base_home)
    keep.append("executable = %s" % base_python)
    keep.append("command = python -m venv .venv")
    cfg.write_text("\n".join(keep) + "\n", encoding="utf-8")
    print("[OK] pyvenv.cfg sanitized (%d private lines removed)" % (text.count("\n") - len(keep) + 1))
    return 0


def check_venv(root: Path) -> int:
    venv, cfg = _venv_paths(root)
    py = venv / "Scripts" / "python.exe"
    if not py.is_file():
        print("[ERROR] .venv missing: run install.cmd first")
        return 1
    if cfg.is_file() and DRIVE_RE.search(cfg.read_text(encoding="utf-8", errors="replace")):
        print("[WARN] pyvenv.cfg still contains absolute build-machine paths")
        return 1
    print("[OK] venv present: %s" % py)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in {"sanitize-venv", "check-venv"}:
        print(__doc__.strip())
        return 2
    root = Path(argv[1]).resolve()
    return sanitize_venv(root) if argv[0] == "sanitize-venv" else check_venv(root)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
