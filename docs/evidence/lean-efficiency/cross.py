"""Recheck both implementations against both test suites without calling a worker."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

here = Path(__file__).resolve().parent
repo = here.parents[2]
source = "src/agenthub_orchestration/lean_check.py"
old = "tests/test_lean_check.py"
new = "tests/test_lean_pytest.py"
baseline = "515c132"


def original(name):
    return subprocess.check_output(["git","show",baseline+":"+name],cwd=repo)


for arm in ("baseline","direct","delegated"):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root/source).parent.mkdir(parents=True)
        (root/old).parent.mkdir()
        (root/source).write_bytes(original(source))
        (root/old).write_bytes(original(old))
        (root/new).write_bytes((repo/new).read_bytes())
        (root/"tests/test_direct.py").write_bytes((here/"direct-test.py.txt").read_bytes())
        if arm=="direct":
            patch=(here/"direct.diff.txt").read_text().encode()
            subprocess.run(["git","apply","--no-index","-"],input=patch,cwd=root,check=True)
        if arm=="delegated":
            (root/source).write_bytes((repo/source).read_bytes())
        p=subprocess.run([sys.executable,"-B","-m","unittest","discover","-s","tests"],
                         cwd=root,env=dict(os.environ,PYTHONPATH=str(root/"src")),
                         capture_output=True,timeout=30)
        log=p.stderr.decode(errors="replace")
        end="FAILED (failures=18)" if arm=="baseline" else "OK"
        if (p.returncode!=int(arm=="baseline") or not re.search(r"Ran 24 tests in ",log)
                or not log.rstrip().endswith(end)):
            raise RuntimeError(log[-800:])
        print(arm,24,end)

        if arm=="baseline":
            continue
        from itertools import product
        import runpy
        compact=runpy.run_path(str(root/source))["compact"]
        # Independent expected counts. Include a clean segment after a masked failure.
        cases=[("no tests ran",0,0,0,0),("1 passed",1,0,0,0),("3 skipped",0,3,0,0),
               ("2 xfailed",0,2,0,0),("1 error",0,0,0,1),("2 errors",0,0,0,2),
               ("3 failed, 2 passed",2,0,3,0),("1 passed, 1 warning",1,0,0,0),
               ("3 passed, 1 skipped",3,1,0,0),("2 failed",0,0,2,0)]
        checks=0
        for rows in product(cases,repeat=3):
            log="\r\n".join("=== "+r[0]+" in 0.02s ===" for r in rows)
            ok,skip,fail,err=(sum(v) for v in list(zip(*rows))[1:])
            for code in (0,1):
                result=compact(log,code)
                expected="FAILED" if code or fail or err else "PASS" if ok else "NO_TESTS_RAN"
                actual=tuple(result[k] for k in ("status","tests","skipped","failures","errors"))
                if actual!=(expected,ok+skip+fail+err,skip,fail,err):
                    raise RuntimeError((rows,code,actual))
                checks+=1
        print(arm,checks,"independent combinations passed")
