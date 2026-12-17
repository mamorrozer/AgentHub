"""Run the actual client and AGY acceptance commands against one fixed source archive."""
import ast
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[3]
BASE = "9021433"
sys.path.insert(0,str(ROOT/"scripts"))
import run_acceptance_tests as runner


def git(*args):
    return subprocess.check_output(["git","-C",str(ROOT),*args])


def commands(source):
    run = next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=="run")
    group = next(n.value for n in run.body if isinstance(n,ast.Assign)
                 and any(isinstance(t,ast.Name) and t.id=="commands" for t in n.targets))
    for node in group.elts:
        label = ast.literal_eval(node.elts[0])
        if label in ("clients","antigravity"):
            yield label, ast.literal_eval(node.elts[2].right), ast.literal_eval(node.elts[3])


def main():
    path="scripts/run_acceptance_tests.py"
    archive=git("archive","--format=zip",BASE,"adapters","src","tools","VERSION.json",":(top,glob)*.py")
    rows=[]
    for version,source in [("old",git("show",BASE+":"+path)),("new",(ROOT/path).read_bytes())]:
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            app=root/"app"
            zipfile.ZipFile(io.BytesIO(archive)).extractall(app)
            env={k:v for k,v in os.environ.items() if not k.upper().startswith(("AGENTHUB_","L05_"))}
            env.update(PYTHONPATH=os.pathsep.join([str(app),str(app/"src")]),PYTHONUTF8="1")
            for label,args,kind in commands(source):
                data=root/label
                data.mkdir()
                start=time.monotonic()
                p=subprocess.run([sys.executable,"-B","-X","utf8",*args],cwd=app,
                                 env=runner.suite_environment(env,label,data),stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT,timeout=240)
                output=p.stdout.decode("utf8","replace")
                counts=runner.test_counts(output,kind)
                passed=runner.suite_passed(p.returncode,counts)
                rows.append(dict(version=version,label=label,exit=p.returncode,passed=passed,
                                 counts=counts,seconds=round(time.monotonic()-start,3),
                                 sha256=hashlib.sha256(p.stdout).hexdigest()))
                if version=="old":
                    assert not passed and ("not importable" in output or "can't open file" in output)
                else:
                    assert passed and counts["pass"]=={"clients":131,"antigravity":21}[label],output[-500:]
    assert len(rows)==4
    print(json.dumps(rows,indent=2))


if __name__=="__main__":
    main()
