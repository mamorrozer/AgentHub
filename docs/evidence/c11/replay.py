"""Replay a real C11 submission with recorded workers and live local tests. No network."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from agenthub_orchestration import lean_native, lean_submit
from agenthub_orchestration.lean import run

HERE=Path(__file__).resolve().parent


def main(project, inject):
    spec=json.loads((HERE/"brief.json").read_bytes())
    record=json.loads((HERE/"worker.json").read_bytes())
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)/"run-c11"
        folder.mkdir()
        base=Path(tmp)/"before"
        for name in [*spec["context"],spec["regression"],"tests/test_fragment_wire.py","tests/check_frag_mutations.py"]:
            dest=base/name
            dest.parent.mkdir(exist_ok=True,parents=True)
            dest.write_bytes((project/name).read_bytes().replace(b"\r\n",b"\n"))
        job=lean_submit.prepare(spec,"separate v2 extension",base)
        lean_submit.bind_gates(job,HERE/"gates.json",base)
        data={}
        for name,digest in record["sha256"].items():
            source=(project/name).read_bytes()
            if hashlib.sha256(source).hexdigest()!=digest:
                source=source.replace(b"\r\n",b"\n")
            if hashlib.sha256(source).hexdigest()!=digest:
                raise RuntimeError("use the recorded project revision: "+name)
            data[name]=source.decode()
        roles=[]

        def edit(work,model,prompt,timeout):
            for n in job["local_files"]:
                if (work/n).exists() or n in prompt:
                    raise RuntimeError("private check in worker context")
            values=data.copy()
            if inject and not roles:
                # Leave the worker test cases untouched. Reject a valid non-boundary size.
                n=spec["sources"][0]
                needle="(total == 0u)"
                if needle not in values[n]:
                    raise RuntimeError("stale fault injection")
                values[n]=values[n].replace(needle,"(total == 0u || total == 317u)",1)
            if roles and job["local_checks"][0]["hint"] not in prompt:
                raise RuntimeError("expected public hint")
            roles.append("edit")
            lean_native.materialize(work,values)
            return "recorded",{}

        def review(channel,model,prompt,timeout):
            if any(n in prompt for n in job["local_files"]):
                raise RuntimeError("private check in review")
            roles.append("review")
            return json.dumps(record["review"])

        with patch.object(lean_native,"launch",edit):
            result=run(folder,job,limit=record["limit"],call=review)
            if result["status"]!="CHECK_EXIT_ZERO":
                print(result)
                for f in folder.glob("check-*.txt"):
                    print(f.name, ascii(f.read_text(errors="replace")[-450:]))
                raise RuntimeError("controller stopped")
            before=(folder/"attempts.json").read_bytes()
            if result!=run(folder,call=review) or before!=(folder/"attempts.json").read_bytes():
                raise RuntimeError("resume changed recorded attempts")
        receipt=lean_submit.receipt(folder,result)
        if (result["status"]!="CHECK_EXIT_ZERO" or roles!=["edit"]*(1+int(inject))+["review"]
            or receipt["passed_checks"]!=["wire","mutation"] or receipt["repairs"]!=int(inject)):
            raise RuntimeError(receipt)
        print(json.dumps(dict(offline=True,live_calls=0,injected=inject,receipt=receipt),ensure_ascii=False))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("project",type=Path)
    parser.add_argument("--inject",action="store_true")
    args=parser.parse_args()
    main(args.project,args.inject)
