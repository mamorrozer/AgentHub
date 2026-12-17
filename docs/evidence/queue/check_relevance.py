"""Windows offline replay of C++ changed-line checks against three pairs of tests."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]/"src"))
from agenthub_orchestration.lean_verify import coverage_command, coverage_result


def blob(repo, rev, name):
    return subprocess.check_output(["git","show",rev+":"+name],cwd=repo)


def probe(repo, sample, base, revision):
    spec = json.loads((HERE.parent/sample/"brief.json").read_bytes())
    targets = spec.get("headers",[]) + spec.get("sources",[])
    old = {n:blob(repo,base,n).decode() for n in targets}
    new = {n:blob(repo,revision,n).decode() for n in targets}
    fixed = {"tests/test_common.hpp",spec["test"],*targets,*spec.get("context",[])}
    if sample!="queue":
        fixed.update("include/edge_vision/"+h+".hpp" for h in ("metrics","stream_health","types"))
    results = {}
    for blank in (True,False):
        with tempfile.TemporaryDirectory() as root:
            for n in fixed:
                p=Path(root)/n
                p.parent.mkdir(parents=True,exist_ok=True)
                p.write_bytes(blob(repo,revision,n))
            if blank:
                (Path(root)/spec["test"]).write_text("int main(){return 0;}\n")
            output=subprocess.check_output(coverage_command(spec),cwd=root,timeout=90,
                                           stderr=subprocess.PIPE).decode("utf8")
            candidate = {**new, spec["test"]:(Path(root)/spec["test"]).read_text(encoding="utf8")}
            report=coverage_result(old,candidate,output.splitlines())
            if report["status"] != ("MISS" if blank else "HIT"):
                raise ValueError((sample,report))
            results["empty" if blank else "worker"]=report
    return results


if __name__=="__main__":
    repo=Path(sys.argv[1]).resolve(strict=True)
    rows=[("rates","5026374","22c7fea"),("alarm","22c7fea","c3c3bcc"),("queue","c3c3bcc","d54f129")]
    print(json.dumps({name:probe(repo,name,a,b) for name,a,b in rows},indent=2))
