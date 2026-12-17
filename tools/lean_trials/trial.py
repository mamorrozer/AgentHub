"""Offline fixtures. Run trial.py verify or trial.py NAME NEW_DIR.

Reference code is supplied for calibration, never counted as a DIRECT session.
Submit from NEW_DIR with AH.cmd submit brief.json --gates gates.json --focus SYMBOL.
The gate stays local. Never copy the full directory into the worker workspace.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

if __package__:
    from .cases import SENSORS, VISION, SERIAL
else:
    from cases import SENSORS, VISION, SERIAL

PROJECTS = {"sensor": SENSORS, "vision": VISION, "serial_frames": SERIAL}
CASES = {name: project for project, cases in PROJECTS.items() for name in cases}


def fixture(name):
    project = CASES[name]
    items = PROJECTS[project]
    signature, goal, bad, good, check, probe = items[name]
    ext = {"sensor":"c","vision":"cpp","serial_frames":"py"}[project]
    source = "src/"+project+"."+ext
    old = "tests/old."+ext
    oracle = "oracle."+ext
    brief = dict(goal="Fix "+signature+". "+goal+" Preserve all other APIs. No heap. Add independent regression tests.",
                 sources=[source],context=[],regression=old,test="tests/test_"+name+"."+ext)
    if ext == "py":
        brief.pop("context")
        brief["goal"]=brief["goal"].replace(" No heap.","")
        def body(code):
            return "def "+signature+":\n    "+code+"\n"
        function=signature.split("(")[0]
        load="import sys\nsys.path.insert(0,'src')\nfrom serial_frames import "+function+"\n"
        files={source:body(bad),old:load+"import unittest\nclass Old(unittest.TestCase):\n    def test_old(self): self.assertTrue("+check+")\nif __name__=='__main__': unittest.main()\n",
               oracle:load+probe+"\nprint('VERIFIED')\n"}
        def run(path):
            return ["python","-I","-B",path]
    else:
        header = "include/"+project+(".h" if ext=="c" else ".hpp")
        includes = '#include "' + Path(header).name + '"\n'
        def body(code):
            return includes+signature+" {\n    "+code+"\n}\n"
        files = {header:"#pragma once\n#include <stdint.h>\n"+signature+";\n", source:body(bad),
                 old:includes+"int main(void){return ("+check+") ? 0 : 1;}\n",
                 oracle:includes+'#include <stdio.h>\nint main(void){\n    '+probe+'\n    puts("VERIFIED"); return 0;\n}\n'}
        cmd = ("gcc -std=c11" if ext=="c" else "g++ -std=c++17")+" -Wall -Wextra -Werror -pedantic -DNDEBUG -Iinclude -fsanitize=undefined -fno-sanitize-recover=all "
        def run(path):
            return ["wsl.exe","--","bash","-c",cmd+source+" "+path+" -o unit && ./unit"]
        brief["context"]=[header]
        if ext=="c":
            brief["independent"]=True
    gates=dict(files=[oracle],checks=[dict(name="hidden",argv=run(oracle),success="VERIFIED",repair_exit=22,
                                        hint="Recheck boundary cases and arithmetic against the original contract.")])
    files.update({"brief.json":json.dumps(brief,indent=2)+"\n","gates.json":json.dumps(gates,indent=2)+"\n"})
    return files, source, body(good), run(old), run(oracle)


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def frozen(name):
    payload=fixture(name)
    records=json.loads(Path(__file__).with_name("replay.json").read_bytes())["results"]
    row,=(r for r in records if r["name"]==name)
    if row["snapshot"]!=digest(payload[0]) or row["reference_sha256"]!=hashlib.sha256(payload[2].encode()).hexdigest():
        raise ValueError("fixture drift: "+name)
    return payload


def create(name, root):
    files, *_ = frozen(name)
    root.mkdir(parents=True,exist_ok=False)
    for key,value in files.items():
        path=root/key
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(value.encode())


def verify(name):
    files, source, reference, public, hidden = frozen(name)
    result=dict(name=name,project=CASES[name],snapshot=digest(files),reference_sha256=hashlib.sha256(reference.encode()).hexdigest(),
                direct_session="NOT_RUN",worker="NOT_RUN",lead_tokens=None,worker_tokens=None,checks=[])
    for arm in ("baseline","reference"):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/"app"
            create(name,root)
            if arm=="reference":
                (root/source).write_bytes(reference.encode())
            for role,command in (("public",public),("hidden",hidden)):
                if command[0]=="python":
                    command=[sys.executable,*command[1:]]
                elif sys.platform!="win32":
                    command=command[2:]
                expected=22 if arm=="baseline" and role=="hidden" else 0
                start=time.monotonic()
                proc=subprocess.run(command,cwd=root,capture_output=True,timeout=60)
                passed=proc.returncode==expected and (role!="hidden" or expected==22 or b"VERIFIED" in proc.stdout.splitlines())
                result["checks"].append(dict(arm=arm,role=role,code=proc.returncode,expected=expected,ok=passed,
                                             seconds=round(time.monotonic()-start,3)))
    result["ok"]=all(c["ok"] for c in result["checks"])
    return result


if __name__=="__main__":
    if sys.argv[1:]==["verify"]:
        results=[verify(name) for name in CASES]
        print(json.dumps(dict(scope="SYNTHETIC",model_requests=0,results=results),indent=2))
        sys.exit(0 if all(row["ok"] for row in results) else 1)
    create(sys.argv[1], Path(sys.argv[2]))
