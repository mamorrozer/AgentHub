"""One-command disposable team demo. It never registers a production resource."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("goal")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 12) or sys.platform != "win32":
        parser.error("use Windows CPython 3.12")
    if args.out.exists() or not args.out.parent.is_dir() or args.out.suffix.lower() != ".zip":
        parser.error("choose an unused .zip path under an existing directory")
    # Never inherit an active production host or a provider's environment.
    for key in list(os.environ):
        if key.upper().startswith(("AGENTHUB", "OPENAI", "DEEPSEEK", "CODEX",
                                   "GEMINI", "ANTHROPIC", "WORKBUDDY", "ARK_", "HUNYUAN")):
            os.environ.pop(key)
    with tempfile.TemporaryDirectory() as root:
        os.environ.update(AGENTHUB_DATA_ROOT_MODE="test", AGENTHUB_TEST_DATA_ROOT=root,
                          PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        from tests.test_engineering_team import HostTeamTests
        case = HostTeamTests()
        try:
            case.setUp()
            case.migration()
            server = case.supervisor(serve=True)
            case.addCleanup(case.stop, server)
            code, result = case.cli(args.goal, "--out", args.out.resolve(), "--wait", 25)
            # Source ledger is disposable. Only the independently copied bundle persists.
            result.pop("artifacts", None)
            result.pop("resume", None)
            result["disposable"] = True
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return code
        finally:
            case.doCleanups()


if __name__ == "__main__":
    raise SystemExit(main())
