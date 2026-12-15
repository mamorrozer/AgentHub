from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)


def run(command, log_name):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["PYTHONUTF8"] = "1"
    completed = subprocess.run(
        command, cwd=str(ROOT), env=env, text=True, encoding="utf-8",
        errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=300,
    )
    output = completed.stdout or ""
    (LOG_DIR / log_name).write_text(output, encoding="utf-8")
    print("$ " + " ".join(command))
    print(output)
    return completed.returncode, output


def main():
    tests_code, tests_output = run(
        [sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests", "-v"],
        "unit_tests.log",
    )
    demo_code, demo_output = run(
        [sys.executable, "-X", "utf8", str(ROOT / "tools" / "run_demo.py")],
        "dag_demo_console.log",
    )
    matrix_code, matrix_output = run(
        [sys.executable, "-X", "utf8", str(ROOT / "tools" / "build_matrix.py")],
        "matrix_build.log",
    )
    summary_match = re.search(r"Ran (\d+) tests? in", tests_output)
    summary = {
        "schema": "agenthub.test-summary/1",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tests_ran": int(summary_match.group(1)) if summary_match else None,
        "tests_ok": tests_code == 0 and "OK" in tests_output,
        "dag_pass": demo_code == 0 and '"pass": true' in json.dumps(
            json.loads((LOG_DIR / "dag_demo.json").read_text(encoding="utf-8"))
        ) if (LOG_DIR / "dag_demo.json").is_file() else False,
        "matrix_code": matrix_code,
        "test_only": True,
        "commands": {
            "tests_exit": tests_code,
            "demo_exit": demo_code,
            "matrix_exit": matrix_code,
        },
    }
    (LOG_DIR / "test_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if tests_code or demo_code or matrix_code:
        return 1
    manifest_code, _ = run(
        [sys.executable, "-X", "utf8", str(ROOT / "tools" / "make_manifest.py")],
        "manifest_build.log",
    )
    return 0 if manifest_code == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
