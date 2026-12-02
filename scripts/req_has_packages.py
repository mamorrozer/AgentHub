"""Exit 0 if a requirements file has active entries, 1 otherwise.

Used by install.cmd so that an empty / comment-only requirements.lock is
skipped without any network access. Standard library only.
"""

from __future__ import annotations

import sys


def main() -> int:
    if len(sys.argv) != 2:
        return 1
    try:
        with open(sys.argv[1], "r", encoding="utf-8-sig") as fh:
            active = [
                line.strip()
                for line in fh
                if line.strip() and not line.lstrip().startswith("#")
            ]
    except OSError:
        return 1
    return 0 if active else 1


if __name__ == "__main__":
    sys.exit(main())
