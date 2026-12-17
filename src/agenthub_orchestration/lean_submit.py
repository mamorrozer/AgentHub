"""One submission per local C11, C++ or Python job. A detached process owns the entire run."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from agenthub_workers.storage import read_json, atomic_write_json
from .lean_verify import _PROOF_SUITE


def route(spec):
    if not isinstance(spec, dict) or set(spec) - {
        "goal","headers","sources","context","regression","test","independent","symbol","lookup","advisor"
    }:
        raise ValueError("local C11, C++ or Python brief only")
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


# Keep the controller process clean. A baseline suite may change module
# globals, imports or cwd, and neither suite may hide zero coverage.
_ONE_SUITE = """import sys, unittest
from pathlib import Path
completed = Path(sys.argv.pop())
sys.path[:0] = ['src', '.']
suite = unittest.TestLoader().discover('tests',pattern=sys.argv[1])
result = unittest.TextTestRunner().run(suite)
if not result.wasSuccessful() or result.testsRun <= len(result.skipped)+len(result.expectedFailures):
    sys.exit(1)
completed.touch()
"""

_UNITTEST = f"""import subprocess, sys, tempfile
from pathlib import Path
proof = sys.argv[-1] == "--match-cases-v1"
if proof:
    sys.argv.pop()
with tempfile.TemporaryDirectory() as tmp:
    for index, name in enumerate(sys.argv[1:]):
        completed = Path(tmp) / str(index)
        runner = {_PROOF_SUITE!r} if proof and index == 1 else {_ONE_SUITE!r}
        result = subprocess.run([sys.executable, "-I", "-B", "-c", runner, name, str(completed)])
        if result.returncode or not completed.is_file():
            sys.exit("ERROR: unittest did not pass: " + name)
"""


def python_brief(spec):
    return str(spec.get("test","")).endswith(".py")


def c_brief(spec):
    return str(spec.get("test","")).endswith(".c")


def prepare_c(spec, strategy, root):
    """Build C11 host tests from a scoped snapshot, including read-only support sources."""
    old, test = spec.get("regression"), spec["test"]
    if not spec.get("sources") or not old:
        raise ValueError("C11 needs production source and original regression")
    inputs, tasks, seen = {}, {}, set()
    groups = (("headers",spec.get("headers",[]),"h"),("sources",spec["sources"],"c"),
              ("context",spec.get("context",[]),"ch"),("tests",[old,test],"c"))
    for key, names, ext in groups:
        for n in names:
            if (not isinstance(n,str) or not re.fullmatch(r"(?:[\w][\w-]*/)*[\w][\w-]*\.["+ext+"]",n,re.ASCII)
                    or n.casefold() in seen):
                raise ValueError("invalid C11 path or collision")
            seen.add(n.casefold())
            path=(root/n).resolve()
            if not path.is_relative_to(root.resolve()):
                raise ValueError("outside project")
            if key=="tests" and not n.startswith("tests/"):
                raise ValueError("expected C tests below tests/")
            if key in ("headers","sources"):
                if n.casefold().startswith("tests/"):
                    raise ValueError("test cannot be a production target")
                tasks[n]="按契约实现，保留其他接口"
                if not path.exists():
                    continue
            if n==test:
                if path.exists():
                    raise ValueError("new test already exists")
                continue
            if not path.is_file() or path.stat().st_size>32000:
                raise ValueError("missing or oversized C input")
            inputs[n]=path.read_bytes().decode("utf8")
    from .lean_native import CASE_GUIDE
    tasks[test]=("独立 main，主动设计边界和错误用例。每项输出 AH_CASE 唯一编号 PASS 或 FAIL，"
                 "至少 10 个有效检查。任一失败返回非零，禁用 assert 后仍有效。" + CASE_GUIDE)
    # Derive paths with their original spelling on case-sensitive filesystems.
    inc={"."}
    for n in [*inputs,*tasks]:
        parts=n.split("/")
        inc.add("/".join(parts[:-1]) or ".")
        if "include" in parts:
            inc.add("/".join(parts[:parts.index("include")+1]))
    flags=("gcc -std=c11 -Wall -Wextra -Werror -Wpedantic -Wconversion -Wshadow -Wstrict-prototypes "
           "-DNDEBUG -fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer -no-pie "
           + " ".join("-I"+i for i in sorted(inc))+" ")
    sources=spec["sources"]+[n for n in spec.get("context",[]) if n.endswith(".c")]
    # Build the production object once. Check its symbols before linking either test.
    # Test utilities may use libc independently of the embedded implementation.
    command=" && ".join([
        "set -o pipefail",
        flags+"-fno-builtin -r -nostdlib "+" ".join(sources)+" -o ah_core.o",
        "nm -u ah_core.o | awk '/[[:space:]](malloc|calloc|realloc|free|aligned_alloc)$/ "
        "{ print \"heap symbol:\", $0; bad=1 } END {exit bad}'",
        flags+"ah_core.o "+old+" -o old_tests", "./old_tests",
        flags+"ah_core.o "+test+" -o new_tests", "echo AH_NEW_SUITE", "./new_tests",
    ])
    return dict(goal=spec["goal"],language="c11",harness="native",mode="TEAM",workers=[
                "doubao-dsflash","cn-deepseek","intl-deepseek"],native_timeout=720,
                leader_plan=dict(strategy=strategy,risks="零动态分配，保留旧接口和旧测试",
                                 acceptance="WSL bash: "+command),
                check=["wsl.exe","--exec","bash","-c",command],baseline_test=old,c11_symbol_gate=True,
                inputs=inputs,tasks=tasks,max_repairs=1)


_CPP_HEADER = r"(?:include|tests)/(?:[\w-]+/)*[\w-]+\.hpp"
_CPP_SOURCE = r"src/(?:[\w-]+/)*[\w-]+\.cpp"


def local_headers(spec, root):
    """Opt-in C++ quoted includes, bounded to project include/ and tests/."""
    if not str(spec.get("test","")).endswith(".cpp"):
        raise ValueError("--local-headers requires C++")
    root = root.resolve()
    todo = [*spec.get("sources",[]), *spec.get("headers",[]), *spec.get("context",[])]
    if spec.get("regression"):
        todo.append(spec["regression"])
    known = set(todo)
    costs = 0
    added = []
    for name in todo:
        if not isinstance(name,str) or not re.fullmatch(
                _CPP_HEADER+"|"+_CPP_SOURCE+r"|tests/[\w-]+\.cpp",name,re.ASCII):
            raise ValueError("invalid C++ dependency path")
        path = root/name
        if path.resolve() != path or not path.is_file() or path.stat().st_size > 24000:
            raise ValueError("invalid or oversized C++ dependency: " + name)
        for inc in re.findall(r'(?m)^[ \t]*#[ \t]*include[ \t]*"([^"\r\n]+)"',path.read_text(encoding="utf-8-sig")):
            if not re.fullmatch(r"(?:[\w-]+/)*[\w-]+\.hpp",inc,re.ASCII):
                raise ValueError("unsupported quoted header: " + inc[:100])
            hit = next((base/inc for base in (path.parent,root/"include",root/"tests")
                        if (base/inc).is_file()),None)
            if hit is None or hit.resolve()!=hit:
                raise ValueError("missing or linked project header: " + inc[:100])
            rel = hit.relative_to(root).as_posix()
            if not re.fullmatch(_CPP_HEADER,rel,re.ASCII):
                raise ValueError("header outside include/ or tests/: " + rel)
            if rel in known:
                continue
            costs += hit.stat().st_size
            if len(added)>=12 or costs>48000:
                raise ValueError("automatic header scope exceeded")
            known.add(rel)
            todo.append(rel)
            added.append(rel)
    return added


def prepare(spec, strategy, root, *, resolve=False):
    if not isinstance(strategy,str) or not strategy.strip():
        raise ValueError("supply lead strategy")
    if "advisor" in spec and (not c_brief(spec) or not spec.get("independent") or spec["advisor"]!="cn-deepseek"):
        raise ValueError("advisor requires independent C11 and cn-deepseek")
    if ("symbol" in spec or "lookup" in spec) and (not python_brief(spec) or "symbol" not in spec):
        raise ValueError("symbol requires Python")
    if c_brief(spec):
        if resolve:
            raise ValueError("C11 cannot use C++ matrix resolution")
        job=prepare_c(spec,strategy,root)
        if "advisor" in spec:
            job["advisor"]=spec["advisor"]
        return job
    groups = [("headers",r"include/(?:[\w-]+/)*[\w-]+\.hpp"),
              ("sources",_CPP_SOURCE), ("context",_CPP_HEADER+"|"+_CPP_SOURCE)]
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
        cap=500000 if "symbol" in spec and n in spec["sources"] else 24000
        if not path.is_relative_to(root.resolve()) or path.stat().st_size>cap:
            raise ValueError("outside project or too large")
        inputs[n] = path.read_bytes().decode("utf8")
    if py:
        tasks = {n:"按契约最小修改" for n in spec["sources"]}
        tasks[test] = "新增独立 unittest 回归，覆盖契约和反例"
        job=dict(goal=spec["goal"],language="python",mode="SINGLE",harness="native",
                    leader_plan=dict(strategy=strategy,risks="兼容旧接口，不改旧回归",
                        acceptance="从副本根目录将 src 加入 Python 搜索路径，分别运行 "
                        + " 和 ".join("python -m unittest discover -s tests -p "+Path(n).name
                                     for n in (old,test))+"，每套至少执行一个未跳过的测试"),
                    inputs=inputs,tasks=tasks,baseline_test=old,workers=["doubao-dsflash"],
                    check=[sys.executable,"-I","-B","-c",_UNITTEST,Path(old).name,Path(test).name],
                    max_repairs=1,native_timeout=720)
        from . import lean_runtime
        lean_runtime.bind(job)
        if "symbol" in spec:
            from .lean_scope import bind
            bind(job,spec)
        return job
    flags = "g++ -std=c++17 -Iinclude -Itests -pthread -Wall -Wextra -Wshadow -Wpedantic -Werror -DNDEBUG "
    san = "-fsanitize=undefined -fno-sanitize-recover=all "
    support = [n for n in spec.get("context",[]) if n.endswith(".cpp")]
    sources = " ".join([*spec.get("sources",[]), *support])+" "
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
        risks="保持旧行为和接口，不改原测试",acceptance="WSL bash: "+" && ".join(checks)),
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


def bind_gates(job, path, root):
    """Freeze caller-approved local checks separately from worker-visible inputs."""
    if job.get("mode")=="RESOLVE":
        raise ValueError("project checks do not support RESOLVE")
    spec=json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(spec,dict) or set(spec)!={"files","checks"}:
        raise ValueError("expected files and checks")
    files,checks=spec["files"],spec["checks"]
    if not isinstance(files,list) or len(files)>100 or not isinstance(checks,list) or not 1<=len(checks)<=8:
        raise ValueError("invalid project check scope")
    known={x.casefold() for x in [*job["inputs"],*job["tasks"]]}
    saved={}
    for name in files:
        if (not isinstance(name,str) or not re.fullmatch(r"(?:[\w.-]+/)*[\w.-]+",name,re.ASCII)
                or name.casefold() in known or any(part in ("..",".") or part.endswith(".") for part in name.split("/"))):
            raise ValueError("invalid private check path")
        src=(root/name).resolve()
        if not src.is_relative_to(root.resolve()) or not src.is_file() or src.stat().st_size>256000:
            raise ValueError("invalid private check input")
        saved[name]=src.read_bytes().decode("utf8")
        known.add(name.casefold())
    seen=set()
    for check in checks:
        if not isinstance(check,dict) or set(check)-{"name","argv","success","repair_exit","hint","timeout"}:
            raise ValueError("invalid project check")
        key,argv,marker=check.get("name"),check.get("argv"),check.get("success")
        if (not isinstance(key,str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}",key) or key in seen
                or not isinstance(argv,list) or not argv or not all(isinstance(v,str) and v for v in argv)
                or not isinstance(marker,str) or not 1<=len(marker.strip())<=160 or len(marker.splitlines())!=1
                or type(check.get("timeout",90)) is not int or not 1<=check.get("timeout",90)<=600):
            raise ValueError("project check requires unique name, argv, timeout and success line")
        if "repair_exit" in check or "hint" in check:
            code=check.get("repair_exit")
            if (type(code) is not int or not 1<=code<=123 or not isinstance(check.get("hint"),str)
                    or not 1<=len(check["hint"].strip())<=240):
                raise ValueError("repair needs a dedicated assertion exit and public hint")
        seen.add(key)
    job["local_checks"]=checks
    job["local_files"]=saved


def timings(folder):
    """Report summed durations, not elapsed time. Parallel workers may overlap."""
    attempts=read_json(folder/"attempts.json",[])
    checks=[read_json(f) for f in folder.glob("verify-*.json")]
    def total(rows,key):
        if rows and all(isinstance(r.get(key),(float,int)) for r in rows):
            return round(sum(r[key] for r in rows),3)
    result = dict(workers=total(attempts,"seconds"),copy=total(checks,"copy_seconds"),
                  checks=total(checks,"check_seconds"))
    queued = total(attempts, "queue_seconds")
    if queued is not None:
        result["queue"] = queued
    return result


def _inline_review(report, patch):
    # Keep medium, verified changes in one response, without partial hunks.
    return len(patch) <= 1000 or (report.get("patches_verified") and len(patch) <= 3200
                                     and patch.count("\n") <= 100)


def review_tail(report, changes):
    """For short C++ fixes return the full verified review once, without repeat hunks."""
    test = report.get("test_review", {})
    path = test.get("path", "")
    patch = report.get("production", "")
    if (not report.get("patches_verified") or report.get("review_scope") != "full"
            or not path.endswith(".cpp") or not patch.startswith("--- a/")
            or not changes or len(changes) > 5600 or changes.count("\n") > 130
            or not changes.startswith(patch + "--- a/" + path + "\n+++ b/" + path + "\n")):
        return report
    index = {k:v for k,v in test.items() if k != "snippet"}
    return dict(report, review_tail=changes[len(patch):], test_review=index)


def receipt(folder, summary, *, review_text=None):
    result = {k:summary[k] for k in ("status","attempts","repairs","reason","remaining") if k in summary}
    result["run"] = folder.name
    if summary.get("attempts") is not None:
        result["sum_seconds"]=timings(folder)
    if summary["status"] != "CHECK_EXIT_ZERO":
        if summary["status"]=="BLOCKED":
            from .lean_economy import blocked_category
            result["category"]=blocked_category(summary.get("reason"))
            interrupted = read_json(folder/"controller-exit.json", {})
            if type(interrupted.get("code")) is int:
                result["controller_exit"] = interrupted["code"]
        return result
    result["final_review"] = "REQUIRED"
    from .lean_native import digest
    proof = read_json(folder/"module-evidence.json")
    job = read_json(folder/"request.json")["job"]
    data = {k:(folder/"candidate"/k).read_bytes().decode() for k in job["tasks"]}
    matrix = proof["matrix"]
    single = job.get("mode") == "SINGLE"
    if digest(data)!=proof["sha256"] or proof["check"]["exit_code"]:
        raise ValueError("invalid delivery evidence")
    if job.get("fix_test"):
        from .lean_verify import case_protocol, fix_asserted, match_cases
        idx = proof["repairs"]
        old = read_json(folder/f"verify-baseline-{idx}.json", {})
        green = read_json(folder/f"verify-{idx}.json", {})
        expected = dict(baseline_exit=42, candidate_exit=0, assertion_exit=42)
        if case_protocol(job):
            cases = match_cases(folder, idx)
            if not cases:
                raise ValueError("missing or invalid assertion-to-pass cases")
            expected["cases"] = cases
            result["matched_failures"] = cases["matched"]
        if job.get("fix_location"):
            from .lean_verify import reported_line
            from .lean_focus import test_excerpt
            expected["line"] = reported_line(folder,idx)
            name = job["fix_test"]
            result["test_review"] = test_excerpt(name,data[name],expected["line"])
        if (not single or summary.get("repairs") != idx or
                proof.get("differential") != expected
                or old.get("state") != "done" or not fix_asserted(folder, idx, old.get("info", {}))
                or green.get("state") != "done" or green.get("info") != proof["check"]
                or proof["check"]["status"] not in ("PASS", "EXIT_ZERO")):
            raise ValueError("missing or invalid assertion-to-pass evidence")
        result["fix_proof"] = "ASSERTION_TO_PASS"
    if "audit" in proof:
        from .lean_scope import audit
        if proof["audit"]!=audit(folder,job,proof["repairs"],proof["reviewed"]):
            raise ValueError("candidate verification artifacts changed")
        if job.get("advisor"):
            result["advisor"]=job["advisor"]
    # Verify the same bytes that the lead will read, including original line endings.
    patch = (folder/"production.patch").read_bytes().decode("utf8")
    changes = None
    if proof.get("patch_hashes") is not None:
        changes = (folder/"review.patch").read_bytes().decode("utf8") if review_text is None else review_text
        if digest({"production.patch":patch,"review.patch":changes}) != proof["patch_hashes"]:
            raise ValueError("review patch changed after verification")
        result["patches_verified"] = True
        from .lean_apply import review_id
        result["review_id"] = review_id(job, proof)
    if job.get("ctest"):
        from .lean_apply import registration
        cmake = job["ctest"]
        result["ctest"],_ = registration(cmake["original"],job["baseline_test"],cmake["test"])
    c11=job.get("language")=="c11"
    if c11:
        if (not matrix or matrix["status"]!="PASS" or matrix["failed"] or matrix["total"]<10
                or proof["reviewed"]==single or not job["baseline_test"]):
            raise ValueError("missing C11 host evidence")
        if not single:
            roles=proof.get("text_roles",[])
            if not roles or roles[-1].get("role")!="review" or roles[-1].get("worker") not in ("cn-deepseek","intl-deepseek"):
                raise ValueError("missing C11 independent review")
            result["reviewer"]=roles[-1]["worker"]
    elif single:
        if proof["reviewed"] or matrix or not job.get("baseline_test"):
            raise ValueError("unexpected single-worker evidence")
    elif (not proof["reviewed"] or matrix["status"]!="PASS" or matrix["exit_code"]
          or matrix["failed"] or matrix["total"] < job["worker_acceptance"]["min_cases"]):
        raise ValueError("invalid delivery evidence")
    if job.get("coverage_check"):
        coverage = proof.get("coverage") or {}
        if coverage.get("status") not in ("HIT","NO_LINES","TOO_LARGE","UNAVAILABLE"):
            raise ValueError("missing or failed test coverage evidence")
        if coverage["status"] == "HIT" and not 0 < coverage["hit"] <= coverage["measured"]:
            raise ValueError("invalid changed-line coverage")
        result["new_test_lines"] = coverage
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
    if c11:
        result.update(matrix=matrix["total"],gates="C11 Werror ASan UBSan original+new",hardware="NOT_RUN",
                      heap_symbols="checked" if job.get("c11_symbol_gate") else "NOT_RUN")
    if job.get("local_checks"):
        names=[g["name"] for g in job["local_checks"]]
        if proof.get("project_checks")!=names:
            raise ValueError("incomplete project checks")
        result["passed_checks"]=names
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
        if changes is None:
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
        production = []
        for name in changed:
            diff = difflib.unified_diff(before.get(name,"").splitlines(True),
                                        data[name].splitlines(True),n=0)
            local = Counter()
            lines = []
            for line in islice(diff,2,None):
                local[line[:1]] += 1
                if line.startswith("@@ ") and len(lines) < 4:
                    start = int(line.split("+",1)[1].split()[0].split(",")[0])
                    lines.append(max(1,start))
            counts.update(local)
            if Path(name).parts[0] != "tests":
                production.append(dict(path=name,added=local["+"],removed=local["-"],lines=lines))
        result.update(changed=len(changed),added=counts["+"],removed=counts["-"],
                      production_files=len(production))
        if len(patch)>1000 and not _inline_review(result,patch):
            # The complete verified patch stays on disk. Bound lead context
            # even with long paths, many files or hundreds of small hunks.
            index = []
            for item in sorted(production,key=lambda r: -(r["added"]+r["removed"])):
                if len(index)<5 and len(json.dumps(index+[item]))<=720:
                    index.append(item)
            result["review_index"] = index
        attempts=read_json(folder/"attempts.json",[])
        if attempts:
            result["calls"]=dict(Counter(e["route"].split("/")[0] for e in attempts))
        if (folder/"decisions.json").is_file():
            result["decisions"]=dict(Counter(v["kind"] for v in read_json(folder/"decisions.json").values()))
    if result.get("patches_verified") and job.get("fix_test"):
        # A reading hint only. Never discard a hunk or relax review/apply.
        compact = (result.get("test_review",{}).get("snippet") and result.get("matched_failures") and result.get("production_files")==1
                   and not result.get("skipped") and not summary.get("repairs")
                   and len(patch)<=1200 and len(patch.splitlines())<=40
                   and not re.search(r"(?m)^[+-]\s*(?:async |def |class |@|from |import )",patch)
                   and job.get("economy",{}).get("shadow",{}).get("route")=="SINGLE")
        result["review_scope"]="focused" if compact else "full"
    if job.get("scope"):
        from .lean_scope import merge, window
        bound=window(job,data)
        if merge(job,bound)!=proof.get("scope") or bound!=data:
            raise ValueError("scope evidence mismatch")
        result["scoped_symbol"]=job["scope"]["symbol"]
        result["review_scope"]="full"
    if _inline_review(result,patch):
        result["production"] = patch
    else:
        result["production"] = "see production.patch"
        result["review_dir"] = str(folder)
    return review_tail(result, changes)


def finalize(folder):
    from .lean import run
    try:
        result = receipt(folder,run(folder))
    except Exception as exc:
        result = dict(status="BLOCKED",run=folder.name,reason=str(exc)[:180])
    atomic_write_json(folder/"delivery.json",result)
    return result


def own(folder):
    return 0 if finalize(folder)["status"]=="CHECK_EXIT_ZERO" else 2


def wait_receipt(folder, code):
    """Distinguish controller loss from a native CLI error. Never replay work here."""
    delivery = read_json(folder/"delivery.json")
    if delivery is not None:
        return delivery
    # Leave delivery and summary to the controller (including concurrent resume).
    # Persist only the controller status, never its logs or command line.
    atomic_write_json(folder/"controller-exit.json", dict(code=code))
    return receipt(folder, dict(status="BLOCKED",
        reason="controller exited without delivery; checkpoint uncertain",
        attempts=len(read_json(folder/"attempts.json", []))))


def main(argv):
    parser=argparse.ArgumentParser()
    parser.add_argument("brief", type=Path)
    parser.add_argument("--strategy",default="")
    parser.add_argument("--mode",choices=["auto","single","team","mixed"],default="auto")
    parser.add_argument("--external-verification",action="store_true")
    parser.add_argument("--gates",type=Path)
    parser.add_argument("--resolve",type=Path)
    parser.add_argument("--reconcile",action="store_true")
    parser.add_argument("--reference",type=Path)
    parser.add_argument("--explain",action="store_true")
    parser.add_argument("--focus",metavar="FUNCTION",help="offline source window and route preview")
    parser.add_argument("--expect",metavar="SNAPSHOT",help="require the previewed work inputs")
    parser.add_argument("--local-headers",action="store_true")
    parser.add_argument("--ctest",action="store_true")
    parser.add_argument("--prove-fix",action="store_true")
    parser.add_argument("--wait",action="store_true")
    args=parser.parse_args(argv)
    if args.focus is not None:
        args.explain = True
    try:
        spec=json.loads(args.brief.read_text(encoding="utf-8-sig"))
        if args.focus and isinstance(spec,dict) and set(spec) in ({"goal"},{"goal","path"}):
            if args.expect or args.gates or args.ctest or args.local_headers or args.reference or args.resolve:
                raise ValueError("supply explicit paths for scoped preview")
            from .lean_focus import discover
            print(json.dumps(discover(spec["goal"],args.focus,Path.cwd(),spec.get("path")),ensure_ascii=False,separators=(",",":")))
            return 0
        from .lean_economy import decide
        root=Path.home()/".agenthub-lean"
        fallback=route(spec)
        if args.local_headers:
            added=local_headers(spec,Path.cwd())
            spec=dict(spec,context=[*spec.get("context",[]),*added])
        if c_brief(spec):
            if args.mode=="mixed" or args.reference or args.resolve or args.reconcile or not spec.get("regression"):
                raise ValueError("C11 requires original regression and SINGLE or TEAM")
            plan=decide(spec,"SINGLE",root,gates=bool(args.gates),ctest=args.ctest)
        elif python_brief(spec):
            if (args.mode not in ("auto","single") or args.reference or args.resolve or args.reconcile
                    or spec.get("independent") or not spec.get("regression") or spec.get("headers")):
                raise ValueError("Python submit requires original unittest and SINGLE capability")
            plan=decide(spec,"SINGLE",root,gates=bool(args.gates),ctest=args.ctest)
        else:
            plan=decide(spec,fallback,root,gates=bool(args.gates),ctest=args.ctest)
        decision=plan["route"] if args.mode=="auto" else args.mode.upper()
        if args.ctest:
            from .lean_apply import bind_ctest
            cmake,registration = bind_ctest(spec,Path.cwd())
            plan["ctest"] = registration
        if args.gates and args.resolve:
            raise ValueError("--gates is incompatible with --resolve")
        if args.gates and decision=="DIRECT":
            plan["local_checks"]="Run trusted gates locally after direct work. No worker or gate launched."
        if args.resolve:
            if args.mode!="auto" or args.reference or not spec.get("regression"):
                raise ValueError("--resolve needs original regression without reference or override")
            decision="RESOLVE"
        if args.reconcile and (decision not in ("MIXED","RESOLVE") or args.reference):
            raise ValueError("--reconcile requires mixed or resolve without reference")
        if args.external_verification and decision!="SINGLE":
            raise ValueError("external verification requires single mode")
        if args.prove_fix:
            if (c_brief(spec) or decision not in ("SINGLE", "DIRECT") or
                    not spec.get("regression") or spec.get("independent")):
                raise ValueError("--prove-fix needs C++ or Python SINGLE with original regression")
            plan["fix_proof"] = "LOCAL_REQUIRED" if decision=="DIRECT" else "ASSERTION_TO_PASS"
        if args.mode == "single" and (spec.get("independent") or not spec.get("regression")):
            raise ValueError("single requires original regression and no independent requirement")
        from .lean_economy import shadow
        # Compute once for preview and dispatch. A manual selection can agree
        # with the automatic recommendation without being an automatic run.
        plan.update(selected=decision, selection="auto" if args.mode=="auto" and not args.resolve else "manual",
                    stage="project_ctest" if args.ctest else "candidate",
                    shadow=shadow(spec,plan["route"]))
        if args.explain and args.local_headers:
            plan["added_headers"]=added
        preview = args.explain or decision=="DIRECT"
        if preview and args.focus is None and args.expect is None:
            print(json.dumps(dict(plan,status=decision,attempts=0),ensure_ascii=False,separators=(",",":")))
            return 0
        job=prepare(spec,"preview" if preview else args.strategy,Path.cwd(),resolve=decision=="RESOLVE")
        if job.get("advisor"):
            plan["advisor"]=job["advisor"]
        if job.get("scope"):
            plan["edit_scope"]=job["scope"]
        if args.gates:
            bind_gates(job,args.gates,Path.cwd())
        if args.ctest:
            if "CMakeLists.txt" in job.get("local_files",{}):
                raise ValueError("CMakeLists.txt already in local gates")
            job["ctest"]=cmake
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
        if args.focus is not None or args.expect is not None:
            from .lean_focus import focus, stamp
            options = [decision,plan["selection"],plan["route"],args.prove_fix,args.external_verification,args.reconcile,
                       bool(spec.get("independent")),job["max_repairs"]]
            plan["snapshot"]=stamp(job,options=options)
            if args.expect is not None and plan["snapshot"] != args.expect:
                raise ValueError("preview inputs changed; inspect the scoped files again")
            if args.focus is not None:
                plan["focus"]=focus(job,args.focus)
            if preview:
                print(json.dumps(dict(plan,status=decision,attempts=0),ensure_ascii=False,separators=(",",":")))
                return 0
        job["economy"]=plan
        if decision=="MIXED":
            job.update(mode="MIXED",workers=["doubao-dsflash","cn-deepseek","intl-deepseek"])
        if decision=="SINGLE":
            job["workers"]=["doubao-dsflash"]
            job.pop("worker_acceptance",None)
            job.update(mode="SINGLE",external_verification=args.external_verification)
            if args.prove_fix:
                job["fix_test"] = spec["test"]
                job["fix_location"] = True
                if not python_brief(spec):
                    # JSON persistence sorts object keys. Retain the actual link order.
                    job["fix_sources"] = [*spec.get("sources",[]),
                                          *(n for n in spec.get("context",[]) if n.endswith(".cpp"))]
            if not c_brief(spec) and not python_brief(spec):
                from .lean_verify import coverage_command
                job["coverage_check"]=coverage_command(spec)
    except (ValueError,OSError) as exc:
        parser.error(str(exc))
    root=Path.home()/".agenthub-lean"
    root.mkdir(exist_ok=True)
    folder=Path(tempfile.mkdtemp(prefix="run-",dir=root))
    limit = 1+job["max_repairs"] if decision=="SINGLE" else 3+2*job["max_repairs"]
    if decision=="TEAM" and job.get("language")=="c11":
        limit=2+2*job["max_repairs"]
    if decision=="MIXED":
        limit += 1
    if decision=="RESOLVE":
        limit=4
    if args.reconcile:
        job["reconcile"]=True
        limit+=1 if decision=="RESOLVE" else 2
    atomic_write_json(folder/"request.json",dict(job=job,limit=limit,agy=None))
    # Keep the checkout on the controller's path only. An exported PYTHONPATH
    # can make the target's tests import an unrelated copy of the same package.
    bootstrap = ("import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); "
                 "runpy.run_module(sys.argv.pop(1),run_name='__main__')")
    flags=(subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name=="nt" else 0
    with (folder/"controller.log").open("wb") as log:
        proc=subprocess.Popen([sys.executable,"-I","-X","utf8","-c",bootstrap,
            str(Path(__file__).resolve().parents[1]),__spec__.name,str(folder)],
            cwd=folder,creationflags=flags,start_new_session=os.name!="nt",
            stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT)
    if not args.wait:
        print(json.dumps(dict(status="SUBMITTED",run=folder.name,pid=proc.pid)))
        return 0
    code=proc.wait()
    result=wait_receipt(folder,code)
    line=json.dumps(result, ensure_ascii=False, separators=(",",":"))
    (folder/"last-response.txt").write_text(line,encoding="utf8")
    if os.environ.get("AGENTHUB_LEAN_VIEW") == "lead":
        from .lean_lead import render
        print(render(result))
    else:
        print(line)
    return code if code else (0 if result["status"] == "CHECK_EXIT_ZERO" else 2)


if __name__=="__main__":
    raise SystemExit(own(Path(sys.argv[1])))
