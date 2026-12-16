"""One submission per local C++ or Python job. A detached process owns the entire run."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from agenthub_workers.storage import read_json, atomic_write_json


def route(spec):
    if not isinstance(spec, dict) or set(spec) - {
        "goal","headers","sources","context","regression","test","independent"
    }:
        raise ValueError("local C++ or Python brief only")
    if not isinstance(spec.get("goal"), str) or not spec["goal"].strip():
        raise ValueError("goal required")
    for key in ("headers","sources","context"):
        if not isinstance(spec.get(key, []),list):
            raise ValueError(key)
    if type(spec.get("independent",False)) is not bool:
        raise ValueError("independent must be boolean")
    outputs = spec.get("headers", []) + spec.get("sources", [])
    if not outputs or any(not isinstance(x,str) for x in outputs):
        raise ValueError("specify production paths")
    # A declaration + its implementation is often just one small edit.
    stems = {Path(path).stem for path in outputs}
    if not spec.get("independent") and (len(set(outputs)) == 1 or
            (len(stems)==1 and not spec.get("regression"))):
        return "DIRECT"
    return "TEAM"


# Keep old and new suites separate so a green suite cannot hide zero coverage.
_UNITTEST = """import sys, unittest
sys.path[:0] = ['src', '.']
for name in sys.argv[1:]:
    suite = unittest.TestLoader().discover('tests',pattern=name)
    result = unittest.TextTestRunner().run(suite)
    if not result.wasSuccessful() or result.testsRun <= len(result.skipped)+len(result.expectedFailures):
        sys.exit(1)
"""


def python_brief(spec):
    return str(spec.get("test","")).endswith(".py")


def prepare(spec, strategy, root, *, resolve=False):
    if not isinstance(strategy,str) or not strategy.strip():
        raise ValueError("supply lead strategy")
    groups = [("headers",r"include/(?:[\w-]+/)*[\w-]+\.hpp"),
              ("sources",r"src/(?:[\w-]+/)*[\w-]+\.cpp"),
              ("context",r"(?:include|tests)/(?:[\w-]+/)*[\w-]+\.hpp")]
    py = python_brief(spec)
    if py:
        if resolve or spec.get("headers") or not spec.get("sources") or not spec.get("regression") or spec.get("independent"):
            raise ValueError("Python requires sources, old unittest and single mode")
        groups = [("sources",r"(?:[a-zA-Z_]\w*/)*[a-zA-Z_]\w*\.py"),
                  ("context",r"(?:[a-zA-Z_]\w*/)*[a-zA-Z_]\w*\.py")]
    names = []
    for key, pattern in groups:
        for name in spec.get(key,[]):
            if not isinstance(name,str) or not re.fullmatch(pattern,name,re.ASCII):
                raise ValueError("invalid "+key)
            names.append(name)
    test, old = spec.get("test"), spec.get("regression")
    for n in ([test,old] if old is not None else [test]):
        pattern = r"tests/[a-zA-Z_]\w*\.py" if py else r"tests/[\w-]+\.cpp"
        if not isinstance(n,str) or not re.fullmatch(pattern,n,re.ASCII):
            raise ValueError("expected tests/name.cpp or tests/name.py")
    if old:
        names.append(old)
    if len(set(n.lower() for n in names+[test])) != len(names)+1 or (root/test).exists():
        raise ValueError("duplicate path or existing output test")
    if py and any(n.casefold().startswith("tests/") for n in spec["sources"]):
        raise ValueError("tests cannot be Python production outputs")
    inputs = {}
    for n in names:
        path = (root/n).resolve()
        if not path.is_relative_to(root.resolve()) or path.stat().st_size>24000:
            raise ValueError("outside project or too large")
        inputs[n] = path.read_bytes().decode("utf8")
    if py:
        tasks = {n:"按契约最小修改" for n in spec["sources"]}
        tasks[test] = "新增独立 unittest 回归，覆盖契约和反例"
        return dict(goal=spec["goal"],language="python",mode="SINGLE",harness="native",
                    leader_plan=dict(strategy=strategy,risks="兼容旧接口，不改旧回归",
                        acceptance="从副本根目录将 src 加入 Python 搜索路径，运行 python -m unittest discover -s tests"),
                    inputs=inputs,tasks=tasks,baseline_test=old,workers=["doubao-dsflash"],
                    check=[sys.executable,"-I","-B","-c",_UNITTEST,Path(old).name,Path(test).name],
                    max_repairs=1,native_timeout=720)
    flags = "g++ -std=c++17 -Iinclude -Itests -pthread -Wall -Wextra -Wshadow -Wpedantic -Werror -DNDEBUG "
    san = "-fsanitize=undefined -fno-sanitize-recover=all "
    sources = " ".join(spec.get("sources",[]))+" "
    def check(target, opts=""):
        return flags+opts+sources+target+" -o unit && ./unit"
    checks = [check(test),check(test,san)]
    if old:
        checks.append(check(old))
    if resolve:
        checks = [check(old,san)]
    prefix = ["wsl.exe","--","bash","-c"]
    tasks = {n:"按契约最小修改" for n in spec.get("headers",[])+spec.get("sources",[])}
    tasks[test] = "独立 main，有效断言，禁用 assert 后仍生效"
    return dict(goal=spec["goal"],leader_plan=dict(strategy=strategy,
        risks="保持旧行为和接口，不改原测试",acceptance="WSL bash: "+checks[0]),
        harness="native",workers=["doubao-dsflash"],max_repairs=1,native_timeout=720,
        inputs=inputs,tasks=tasks,baseline_test=old,check=prefix+[" && ".join(checks)],
        worker_acceptance=dict(min_cases=50,check=prefix+[
            "g++ -std=c++17 -Iinclude -Itests -pthread -DNDEBUG "+san+sources+
            "acceptance.cpp -o ac && ./ac"]))


def reference_files(folder,job):
    ref = {}
    for name in job["tasks"]:
        if name.startswith("tests/"):
            continue
        p = (folder/name).resolve()
        if not p.is_relative_to(folder.resolve()) or p.stat().st_size>100000:
            raise ValueError("invalid reference path or size")
        ref[name]=p.read_bytes().decode("utf8")
    if all(job["inputs"].get(k)==v for k,v in ref.items()):
        raise ValueError("reference identical to original")
    return ref


def receipt(folder, summary):
    result = {k:summary[k] for k in ("status","attempts","repairs","reason","remaining") if k in summary}
    result["run"] = folder.name
    if summary["status"] != "CHECK_EXIT_ZERO":
        if summary["status"]=="BLOCKED":
            from .lean_economy import blocked_category
            result["category"]=blocked_category(summary.get("reason"))
        return result
    from .lean_native import digest
    proof = read_json(folder/"module-evidence.json")
    job = read_json(folder/"request.json")["job"]
    data = {k:(folder/"candidate"/k).read_bytes().decode() for k in job["tasks"]}
    matrix = proof["matrix"]
    single = job.get("mode") == "SINGLE"
    if digest(data)!=proof["sha256"] or proof["check"]["exit_code"]:
        raise ValueError("invalid delivery evidence")
    if single:
        if proof["reviewed"] or matrix or not job.get("baseline_test"):
            raise ValueError("unexpected single-worker evidence")
    elif (not proof["reviewed"] or matrix["status"]!="PASS" or matrix["exit_code"]
          or matrix["failed"] or matrix["total"] < job["worker_acceptance"]["min_cases"]):
        raise ValueError("invalid delivery evidence")
    if job.get("mode")=="MIXED":
        roles=proof.get("text_roles",[])
        if ([e["role"] for e in roles[:2]] != ["plan","plan"] or not roles
                or roles[-1]["role"]!="review" or
                any(e["worker"] not in ("cn-deepseek","intl-deepseek") for e in roles)):
            raise ValueError("missing WB evidence")
        result["wb"]=[e["worker"].split("-")[0] for e in roles]
    result.update(matrix=None if single else matrix["total"], reviewed=not single,
                  verified_files=len(data),mode=job.get("mode","TEAM"),
                  gates="Werror+UBSan"+("+original" if job.get("baseline_test") else ""))
    if job.get("language")=="python":
        if proof["check"].get("status")!="PASS" or proof["check"]["tests"]-proof["check"]["skipped"]<2:
            raise ValueError("missing Python test evidence")
        result.update(gates="unittest original+new",tests=proof["check"]["tests"],
                      skipped=proof["check"]["skipped"])
    if job.get("mode")=="RESOLVE":
        dispute = proof["dispute"]
        if (dispute["corrected"]!=digest({"acceptance.cpp":data[job["dispute_test"]]})
                or matrix["ids_sha256"]!=dispute["case_set"]):
            raise ValueError("dispute proof mismatch")
        changes = (folder/"review.patch").read_text(encoding="utf8")
        lines = [x for x in changes.splitlines() if x.startswith(("+","-")) and not x.startswith(("+++","---"))]
        result.update(fixes=summary["fixes"],gates="original+matrix UBSan",review="review.patch")
        if len(changes)<=1800 and "CODE" not in summary["fixes"]:
            result["test_changes"]="\n".join(lines)
    if "inputs" in job and summary.get("attempts") is not None:
        from collections import Counter
        from itertools import islice
        import difflib
        before = job["inputs"].copy()
        if job.get("dispute_test"):
            before[job["dispute_test"]]=job["dispute_source"]
        changed=[n for n,v in data.items() if v!=before.get(n)]
        counts = Counter()
        for name in changed:
            diff = difflib.unified_diff(before.get(name,"").splitlines(True),
                                        data[name].splitlines(True),n=0)
            counts.update(line[:1] for line in islice(diff,2,None))
        result.update(changed=len(changed),added=counts["+"],removed=counts["-"])
        attempts=read_json(folder/"attempts.json",[])
        if attempts:
            result["calls"]=dict(Counter(e["route"].split("/")[0] for e in attempts))
        if (folder/"decisions.json").is_file():
            result["decisions"]=dict(Counter(v["kind"] for v in read_json(folder/"decisions.json").values()))
    patch = (folder/"production.patch").read_text(encoding="utf8")
    result["production"] = patch if len(patch)<=1000 else "see production.patch"
    return result


def own(folder):
    from .lean import run
    try:
        result = receipt(folder,run(folder))
    except Exception as exc:
        result = dict(status="BLOCKED",run=folder.name,reason=str(exc)[:180])
    atomic_write_json(folder/"delivery.json",result)
    return 0 if result["status"]=="CHECK_EXIT_ZERO" else 2


def main(argv):
    parser=argparse.ArgumentParser()
    parser.add_argument("brief", type=Path)
    parser.add_argument("--strategy",default="")
    parser.add_argument("--mode",choices=["auto","single","team","mixed"],default="auto")
    parser.add_argument("--external-verification",action="store_true")
    parser.add_argument("--resolve",type=Path)
    parser.add_argument("--reconcile",action="store_true")
    parser.add_argument("--reference",type=Path)
    parser.add_argument("--explain",action="store_true")
    parser.add_argument("--wait",action="store_true")
    args=parser.parse_args(argv)
    try:
        spec=json.loads(args.brief.read_text(encoding="utf-8-sig"))
        from .lean_economy import decide
        root=Path.home()/".agenthub-lean"
        fallback=route(spec)
        if python_brief(spec):
            if (args.mode not in ("auto","single") or args.reference or args.resolve or args.reconcile
                    or spec.get("independent") or not spec.get("regression") or spec.get("headers")):
                raise ValueError("Python submit requires original unittest and SINGLE capability")
            plan=decide(spec,"SINGLE",root)
        else:
            plan=decide(spec,fallback,root)
        decision=plan["route"] if args.mode=="auto" else args.mode.upper()
        if args.resolve:
            if args.mode!="auto" or args.reference or not spec.get("regression"):
                raise ValueError("--resolve needs original regression without reference or override")
            decision="RESOLVE"
        if args.reconcile and (decision not in ("MIXED","RESOLVE") or args.reference):
            raise ValueError("--reconcile requires mixed or resolve without reference")
        if args.external_verification and decision!="SINGLE":
            raise ValueError("external verification requires single mode")
        if args.mode == "single" and (spec.get("independent") or not spec.get("regression")):
            raise ValueError("single requires original regression and no independent requirement")
        if args.explain:
            from .lean_economy import shadow
            plan["shadow"]=shadow(spec,plan["route"])
        if args.explain or decision=="DIRECT":
            print(json.dumps(dict(plan,status=decision,attempts=0)))
            return 0
        job=prepare(spec,args.strategy,Path.cwd(),resolve=decision=="RESOLVE")
        job["economy"]=dict(plan,selected=decision)
        if args.mode=="auto" and decision!="RESOLVE":
            job["max_repairs"]=plan.get("repair_limit",1)
        if args.reference:
            if decision!="MIXED":
                raise ValueError("--reference requires mixed")
            job["reference"]=reference_files(args.reference,job)
        if decision=="RESOLVE":
            if (not args.resolve.resolve().is_relative_to(Path.cwd()) or args.resolve.stat().st_size>18000
                    or args.resolve.resolve() in {Path(n).resolve() for n in job["inputs"]}):
                raise ValueError("expected separate local WB acceptance file")
            job.update(mode=decision,workers=["doubao-dsflash","cn-deepseek","intl-deepseek"],
                       dispute_test=spec["test"],dispute_source=args.resolve.read_text(encoding="utf8"))
        if decision=="MIXED":
            job.update(mode="MIXED",workers=["doubao-dsflash","cn-deepseek","intl-deepseek"])
        if decision=="SINGLE":
            job.pop("worker_acceptance",None)
            job.update(mode="SINGLE",external_verification=args.external_verification)
    except (ValueError,OSError) as exc:
        parser.error(str(exc))
    root=Path.home()/".agenthub-lean"
    root.mkdir(exist_ok=True)
    folder=Path(tempfile.mkdtemp(prefix="run-",dir=root))
    limit = 1+job["max_repairs"] if decision=="SINGLE" else 3+2*job["max_repairs"]
    if decision=="MIXED":
        limit += 1
    if decision=="RESOLVE":
        limit=4
    if args.reconcile:
        job["reconcile"]=True
        limit+=1 if decision=="RESOLVE" else 2
    atomic_write_json(folder/"request.json",dict(job=job,limit=limit,agy=None))
    env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    flags=(subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name=="nt" else 0
    with (folder/"controller.log").open("wb") as log:
        proc=subprocess.Popen([sys.executable,"-P","-m",__spec__.name,str(folder)],
            cwd=folder,creationflags=flags,start_new_session=os.name!="nt",env=env,
            stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT)
    if not args.wait:
        print(json.dumps(dict(status="SUBMITTED",run=folder.name,pid=proc.pid)))
        return 0
    code=proc.wait()
    result=read_json(folder/"delivery.json",dict(status="BLOCKED",run=folder.name))
    print(json.dumps(result,ensure_ascii=False))
    return code


if __name__=="__main__":
    raise SystemExit(own(Path(sys.argv[1])))
