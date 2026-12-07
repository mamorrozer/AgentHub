"""Print the product version declared by VERSION.json next to this package.

Used by the batch launchers so that their banners never hard-code a release
identity that has drifted from VERSION.json.
"""

import json
import pathlib
import sys


def main(argv: list[str]) -> int:
    root = pathlib.Path(sys.argv[1]) if len(argv) > 1 else pathlib.Path(__file__).resolve().parent.parent
    try:
        doc = json.loads((root / "VERSION.json").read_text(encoding="utf-8"))
    except Exception:
        print("unknown")
        return 0
    print(str(doc.get("version") or "unknown"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
