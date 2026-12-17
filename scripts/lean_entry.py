"""Start Lean from a checkout without exporting AgentHub's imports to target tools."""
from pathlib import Path
import sys


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from agenthub_orchestration.lean import main

    raise SystemExit(main())
