from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_workers.matrix import capability_matrix, matrix_markdown  # noqa: E402


def main():
    document = capability_matrix()
    (ROOT / "ADAPTER_CAPABILITY_MATRIX.json").write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (ROOT / "ADAPTER_CAPABILITY_MATRIX.md").write_text(
        matrix_markdown(document), encoding="utf-8",
    )
    print("wrote ADAPTER_CAPABILITY_MATRIX.json/.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
