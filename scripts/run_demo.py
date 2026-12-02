"""Run a small, real end-to-end personal-local demo against personal/cli.py.

All artifacts are written under demo/results/demo_<timestamp>/. Nothing is
deleted. Standard library only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CLI_FILE = os.path.join(ROOT, "personal", "cli.py")
RESULTS_DIR = os.path.join(ROOT, "demo", "results")
STAMP = time.strftime("%Y%m%d_%H%M%S")
DEMO_DIR = os.path.join(RESULTS_DIR, "demo_" + STAMP)
LOG_FILE = os.path.join(DEMO_DIR, "demo.log")
SUMMARY_FILE = os.path.join(DEMO_DIR, "summary.json")
# V1.1: optionally assign real clients to the demonstrable steps.  Default is
# local-only so the historical stdlib-only demo keeps working unchanged.  Set
# AGENTHUB_DEMO_AGENTS=local,doubao to let STEP-02 be executed by the real
# logged-in Doubao CLI through the mainline Host Launch Broker.  No retry is
# performed; a failed/blocked step stays failed.
DEMO_AGENTS = os.environ.get("AGENTHUB_DEMO_AGENTS", "local").strip() or "local"

GOAL = (
    "Implement a tiny stdlib-only function add(a, b) that returns the sum, "
    "with a self-check showing 1 + 2 = 3."
)
REQUIREMENT = (
    "# Demo task: tiny add function\n\n"
    "Implement `add(a, b)` returning `a + b` using only the Python standard "
    "library. Verify with `add(1, 2) == 3`. Keep the answer short.\n"
)


def _write_text(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _run_step(log, title: str, command: list, timeout: int = 300) -> dict:
    header = "\n===== %s =====\n$ %s\n" % (title, " ".join(command))
    print(header.strip())
    log.write(header)
    log.flush()
    started = time.time()
    try:
        proc = subprocess.run(
            command,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        output = proc.stdout or ""
        code = proc.returncode
    except subprocess.TimeoutExpired as exc:
        output = (exc.stdout or "") + "\n[TIMEOUT after %ds]\n" % timeout
        code = 124
    elapsed = round(time.time() - started, 3)
    if output and not output.endswith("\n"):
        output += "\n"
    log.write(output)
    log.write("---- exit=%d elapsed=%ss ----\n" % (code, elapsed))
    log.flush()
    print(output, end="")
    print("---- exit=%d elapsed=%ss ----" % (code, elapsed))
    return {
        "title": title,
        "command": command,
        "exit_code": code,
        "elapsed_seconds": elapsed,
    }


def main() -> int:
    os.makedirs(DEMO_DIR, exist_ok=True)
    _write_text(os.path.join(DEMO_DIR, "requirement.md"), REQUIREMENT)

    if not os.path.isfile(CLI_FILE):
        print("[ERROR] personal/cli.py not found: %s" % CLI_FILE)
        return 2

    base = [sys.executable, "-B", "-X", "utf8", CLI_FILE]
    steps = []
    with open(LOG_FILE, "a", encoding="utf-8") as log:
        log.write("===== AgentHub personal demo %s =====\n" % STAMP)
        log.write("project: %s\n" % DEMO_DIR)
        log.write("agents: %s\n" % DEMO_AGENTS)
        log.flush()
        steps.append(_run_step(log, "project-init",
                    base + ["--project", DEMO_DIR, "project-init", "--goal", GOAL]))
        steps.append(_run_step(log, "plan",
                    base + ["--project", DEMO_DIR, "plan", "--agents", DEMO_AGENTS,
                            "--parallel", "2", "--timeout", "120", "--budget", "8"]))
        steps.append(_run_step(log, "run",
                    base + ["--project", DEMO_DIR, "run"], timeout=600))
        status = _run_step(log, "status",
                    base + ["--project", DEMO_DIR, "status", "--json"])
        steps.append(status)

    summary = {
        "timestamp": STAMP,
        "project": DEMO_DIR,
        "goal": GOAL,
        "agents": DEMO_AGENTS,
        "steps": steps,
        "all_passed": all(s["exit_code"] == 0 for s in steps),
    }
    _write_text(SUMMARY_FILE, json.dumps(summary, indent=2, ensure_ascii=False) + "\n")

    print("\n===== Demo summary =====")
    for step in steps:
        print("  %-14s exit=%d" % (step["title"], step["exit_code"]))
    print("[INFO] Artifacts: %s" % DEMO_DIR)
    print("[INFO] Log: %s" % LOG_FILE)
    return 0 if summary["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
