"""Replay the Python comparisons offline. Needs local Git history and WSL CTest."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SOURCE = Path("src/agenthub_orchestration/lean_check.py")
BASE = "41f7199"
ORACLE = HERE.parent/"fix-proof/ctest_oracle.py"
PROGRESS = Path("tests/test_lean_ctest_progress.py")


def original(path, revision=BASE):
    return subprocess.check_output(["git","-C",str(ROOT),"show",revision+":"+path.as_posix()])


def check(arm, work):
    src = work/SOURCE
    src.parent.mkdir(parents=True)
    src.write_bytes(original(SOURCE))
    if arm=="current":
        src.write_bytes((ROOT/SOURCE).read_bytes())
    elif arm!="original":
        diff = (HERE/("py-"+arm+".patch")).read_text(encoding="utf8").encode()
        subprocess.run(["git","apply","--unidiff-zero","-"],cwd=work,input=diff,check=True)
    (work/"tests").mkdir()
    for filename in ("test_lean_ctest.py","test_lean_ctest_skips.py"):
        path = Path("tests")/filename
        (work/path).write_bytes(original(path))
    passed = True
    for suite in ("old","held_out","direct","focused"):
        args = ["-p","test_lean_ctest*.py"]
        red = arm=="original" and suite!="old"
        if suite!="old":
            if suite=="held_out":
                test = original(PROGRESS, "fb4cb8e")
            elif red:
                continue
            else:
                test = (HERE/("py-"+suite+"_test.py")).read_bytes()
            (work/PROGRESS).write_bytes(test)
            args = ["-p",PROGRESS.name]
        if red:
            # Exclude expensive long-line cases on the known quadratic baseline.
            args.extend(["-k","duplicate_skipped_progress_records_count_once"])
        proc = subprocess.run([sys.executable,"-B","-m","unittest","discover","-s","tests",*args],
                              env=dict(os.environ,PYTHONPATH=str(work/"src")),cwd=work,
                              stderr=subprocess.STDOUT,stdout=subprocess.PIPE,timeout=120)
        text=proc.stdout.decode("utf8","replace")
        count = re.search(r"Ran (\d+) tests? in ",text)
        expected = {"old":29,"held_out":13,"direct":7,"focused":12}
        failures = 1 if red else 3 if (arm,suite)==("focused","direct") else 0
        ok = (count and int(count[1])==(1 if red else expected[suite])
              and proc.returncode==int(bool(failures)) and
              (f"FAILED (failures={failures})" in text if failures else text.rstrip().endswith("OK")))
        if failures==3:
            ok = ok and "test_long_padding_and_near_misses" in text and "test_progress_does_not_consume" in text
        label = " reproduced known failure" if failures and ok else ""
        print(f"{arm}/{suite} n={count[1] if count else 0} exit={proc.returncode}{label}",flush=True)
        if not ok:
            print(text[-600:])
            passed = False
    p=subprocess.run([sys.executable,"-B",str(ORACLE),str(src)],capture_output=True,timeout=180)
    text=p.stdout.decode("utf8","replace")
    print(text.splitlines()[-1:] or p.stderr[-300:],flush=True)
    return passed and p.returncode==0 and "real runs: 62" in text


def main():
    with tempfile.TemporaryDirectory() as tmp:
        arms = ("original","direct","focused","current")
        return int(not all([check(arm,Path(tmp)/arm) for arm in arms]))


if __name__=="__main__":
    sys.exit(main())
