"""Read only the five trial counters, frozen task files and matching local evidence."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from tools.lean_trials.thread_meter import extract
from agenthub_orchestration.lean_meter import measure

root = Path("D:/AgentHub/dev/r21")
out = Path(__file__).parent
sessions = Path.home()/".codex/sessions/2026/12/17"
runs = {"clock":"run-z_vx7y4q","delta":"run-npn9n8vr"}
ids = dict(clock_d="41c72b614080",clock_w="525628ce824a",clock_review="99d494045ab7",
           delta_d="9c723099849e",delta_w="779d97f99c03")

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def data(path):
    return json.loads(path.read_bytes())

def check(case, source, test):
    base = root/case
    mod = data(base/"base/brief.json")["sources"][0]
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        temp = Path(tmp)
        (temp/Path(mod).name).write_bytes((base/source/mod).read_bytes())
        code = (base/("w" if test=="bytes" else test)/"tests/test_new.py").read_text(encoding="utf8")
        if test=="bytes":
            code = code.replace("return lean_result.turn_delta(lines)",
                "return lean_result.turn_delta([v.encode() if isinstance(v,str) else v for v in lines])")
        (temp/"test_new.py").write_text(code,encoding="utf8")
        proc = subprocess.run([sys.executable,"-B","-m","unittest","test_new"],cwd=temp,
                              capture_output=True,timeout=30)
        log = root/f"{case}-{source}-{test}.log"
        log.write_bytes(proc.stdout+proc.stderr)
        return dict(exit=proc.returncode,sha256=sha(log),summary=proc.stderr.decode(errors="replace").strip().splitlines()[-1])

result = dict(sessions={},cases={})
for key, suffix in ids.items():
    path, = sessions.glob("*"+suffix+".jsonl")
    with path.open(encoding="utf8") as stream:
        if json.loads(next(stream))["payload"]["agent_path"]!="/root/r21_"+key:
            raise ValueError(key)
    row = extract(path)
    row["sha256"]=sha(path)
    result["sessions"][key]=row
    print(key,row["total"])
for case, run in runs.items():
    folder = Path.home()/".agenthub-lean"/run
    base = root/case/"base"
    frozen = {p.relative_to(base).as_posix():sha(p) for p in base.rglob("*") if p.is_file()}
    source = data(base/"brief.json")["sources"][0]
    for arm in ("d","w"):
        for name, digest in frozen.items():
            if name!=source and sha(root/case/arm/name)!=digest:
                raise ValueError(name)
    native = data(folder/"native.json")
    if any(sha(root/case/"w"/key)!=v for key,v in native["hashes"].items()):
        raise ValueError("candidate drift")
    checks = {}
    for arm in ("base","d","w"):
        for test in (["d","w","bytes"] if case=="delta" else ["d","w"]):
            checks[arm+"-"+test]=check(case,arm,test)
    print(case, {k:v["summary"] for k,v in checks.items()})
    result["cases"][case]=dict(base=frozen,brief=data(base/"brief.json"),cross=checks,
        meter=measure(folder),route=data(folder/"request.json")["job"]["economy"],
        attempts=data(folder/"attempts.json"),candidate=native["hashes"],
        summary=data(folder/"summary.json"),apply=[data(p) for p in folder.glob("apply-*.json")],
        artifacts={p.name:sha(p) for p in folder.glob("*.json")})
(out/"raw.json").write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding="utf8")
