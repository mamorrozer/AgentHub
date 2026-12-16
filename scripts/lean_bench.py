"""Repeatable offline controller checks. No model calls, no account or quota probes."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--vision", type=Path, required=True)
    parser.add_argument("--java", required=True)
    parser.add_argument("--compiler-cp", required=True)
    parser.add_argument("--stdlib", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    vision = args.vision.resolve()
    env = dict(os.environ, PYTHONPATH=str(ROOT/"src"), PYTHONUTF8="1")
    python = [sys.executable,"-B"]
    results = []

    def run(name, command, *, cwd=ROOT, required=(), suite=False):
        start = time.monotonic()
        count = None
        try:
            proc = subprocess.run(command,cwd=cwd,env=env,capture_output=True,timeout=180)
            log = (proc.stdout+b"\n"+proc.stderr).decode("utf8","replace")
            passed = proc.returncode==0 and all(check in log for check in required)
            if suite:
                m = re.search(r"(?m)^Ran (\d+) tests? in ", log)
                count = int(m[1]) if m else 0
                passed = passed and count>0 and bool(re.search(r"(?m)^OK\s*$",log))
            status = "PASS" if passed else "FAIL"
            if not passed:
                print(name, log[-600:], file=sys.stderr)
        except (OSError,subprocess.TimeoutExpired) as error:
            status = type(error).__name__
        results.append(dict(name=name,status=status,seconds=round(time.monotonic()-start,3),unittests=count))
        print(name,status,flush=True)

    groups = {
        "python-summaries":["test_lean_check","test_lean_pytest"],
        "python-delivery":["test_lean_python"],
        "c-compile-repair":["test_lean_delivery.DeliveryTests.test_two_round_repair_with_compiler"],
        "cli-windows":["test_lean_cli"],
        "dispute-cases":["test_lean_dispute"],
        "route-health":["test_lean_health"],
        "timeouts-and-recovery":["test_lean_verify"],
    }
    for name, targets in groups.items():
        run(name,python+["-m","unittest",*targets],cwd=ROOT/"tests",suite=True)
    run("kotlin-reference",python+["scripts/verify_native_meal.py","--java",args.java,
        "--compiler-cp",args.compiler_cp,"--stdlib",args.stdlib],
        required=("8 public passed","2420 hidden passed"))
    run("vision-recorded",python+["evidence/disputes/replay_harness.py"],cwd=vision,
        required=("receipt and resume passed",))
    run("vision-holdout",["wsl.exe","--","python3","-B","evidence/disputes/replay.py"],cwd=vision,
        required=("both faults 64 /70","both fixed 70 /70","19312 unique arithmetic cases passed"))
    passed = sum(row["status"]=="PASS" for row in results)
    args.out.write_text(json.dumps(dict(version=1,offline=True,model_calls=0,passed=passed,
        total=len(results),results=results),indent=2)+"\n",encoding="utf8")
    return int(passed!=len(results))


if __name__=="__main__":
    sys.exit(main())
