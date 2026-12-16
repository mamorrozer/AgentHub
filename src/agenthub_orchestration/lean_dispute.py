"""No-reference resolution for reproducible string-equality checks in local WB matrices."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import tempfile

from agenthub_workers.storage import atomic_write_json, read_json
from .lean_mixed import CN, INTL
from .lean_transport import wb_ceiling
from .lean_verify import verify

# Only instrument one-line calls. Never ask a model to edit executable test code.
EQUAL = re.compile(r'^(?P<indent>\s*)check\((?P<input>[a-zA-Z_]\w*\([\w(), \t]*\))\s*==\s*(?P<rhs>"(?:\\.|[^"\\])*"|[a-zA-Z_]\w*)\);(?:\s*//.*)?$')
TRUE = re.compile(r'^(\s*check\([^;]+ != \w+) \|\| true(\);\s*)$')


def strengthen(source):
    result = []
    for line in source.splitlines(keepends=True):
        line = TRUE.sub(r"\1\2",line)
        if re.search(r"\|\|\s*(?:true|1)\s*\)|check\(\s*(?:true|1)\s*\)",line):
            raise RuntimeError("unsupported vacuous assertion")
        result.append(line)
    return "".join(result)


def instrument(source):
    out=[]
    calls={}
    for i,line in enumerate(source.splitlines(),1):
        m=EQUAL.fullmatch(line)
        if not m:
            out.append(line)
            continue
        calls[str(i)]=m
        out.append('{ const std::string ahGot=('+m["input"]+'), ahWant=('+m["rhs"]+'); '
                   'if(ahGot!=ahWant) std::cout<<"AH_DIFF '+str(i)+' "<<ahGot<<"\\t"<<ahWant<<"\\n"; '
                   'check(ahGot==ahWant); }')
    return "\n".join(out)+"\n",calls


def run_matrix(pool,job,snapshot,source,key):
    from .lean_native import materialize,case_report
    spec=job["worker_acceptance"]
    with tempfile.TemporaryDirectory() as tmp:
        materialize(Path(tmp),{**snapshot,"acceptance.cpp":source})
        result=verify(pool.folder,Path(tmp),key,spec["check"],job.get("check_timeout",90),
                      {"acceptance.cpp"},list(job["tasks"]))
    log=(pool.folder/f"check-{key}.txt").read_text(encoding="utf8",errors="replace")
    report=case_report(log,spec["min_cases"])
    ids=re.findall(r"AH_CASE ([\w.-]+) FAIL",log)
    if (report["status"]=="INVALID_CASES" or result["exit_code"]!=int(bool(ids))
            or len(ids)!=report["failed"] or result["status"] not in ("FAILED","PASS","EXIT_ZERO")):
        raise RuntimeError("dispute requires reproducible assertion exits, not a build failure")
    return report,ids,log


def evidence(pool,job,snapshot,source,report,ids):
    code,calls=instrument(source)
    probe,again,log=run_matrix(pool,job,snapshot,code,"probe")
    if probe!=report or again!=ids:
        raise RuntimeError("unstable assertion replay")
    rows={}
    pairs = re.findall(r"^AH_DIFF (\d+) ([^\t\r\n]*)\t([^\t\r\n]*)\nAH_CASE ([\w.-]+) FAIL$",log,re.M)
    if [x[3] for x in pairs]!=ids:
        raise RuntimeError("unmatched probe and case IDs")
    for key,actual,expected,_ in pairs:
        if key not in calls or key in rows or max(len(actual),len(expected))>600:
            raise RuntimeError("ambiguous assertion evidence")
        rows[key]=(actual,expected)
    if not 0<len(rows)==len(ids)<=10:
        raise RuntimeError("only isolated single-line check(call(...) == expected) supported")
    return rows,calls


def parse_vote(raw):
    # Persist compact JSON as text. The cache sorts object keys on disk.
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate vote key")
        return dict(pairs)
    vote = json.loads(raw.strip().removeprefix("```json").removesuffix("```"), object_pairs_hook=unique)
    if not isinstance(vote,dict) or not isinstance(vote.get("values"),dict):
        raise ValueError("missing predictions")
    values = vote["values"]
    if not all(isinstance(v,dict) for v in values.values()):
        raise ValueError("expected JSON object predictions")
    return dict(reason=vote.get("reason"), quote=vote.get("quote"), values={
        k:json.dumps(v,ensure_ascii=False,separators=(",",":"),allow_nan=False)
        for k,v in values.items()})


def verdict(pool,brief,source,rows,calls,reconcile=False):
    # No patch, runtime output, existing expectation, or other vote in either prompt.
    inputs={k:calls[k]["input"] for k in rows}
    names = set(re.findall(r"\b(\w+)\(", " ".join(inputs.values())))
    helpers=[]
    for line in source.splitlines():
        m = re.fullmatch(r"\s*auto (\w+) = \[\].*\{.*\};\s*",line)
        if m and m[1] in names and "check(" not in line and '"' not in line:
            helpers.append(line.strip())
    request=dict(goal=brief["goal"],helpers=helpers,inputs=inputs,
        instruction="只根据需求和输入推算每个调用正确的完整返回值，不猜测现有实现或旧断言。"
        "仅输出JSON对象，字段 values 为以输入编号为键、按契约字段顺序给出的JSON对象为值的映射，"
        "reason 为不超过200字依据。无法唯一确定时返回空 values。")
    def predict(pair):
        worker,method = pair
        token = wb_ceiling.set(8192)
        try:
            return pool.ask("plan",dict(request,method=method),
                lambda v:isinstance(v.get("values"),dict) and isinstance(v.get("reason"),str)
                         and 0<len(v["reason"])<=600 and all(isinstance(x,str) for x in v["values"].values()),
                parser=parse_vote,worker=worker,reserve=1)
        finally:
            wb_ceiling.reset(token)

    methods = [(CN,"先对所有输入逐一计算中间量，按规则分类，再核对每个输出与同类输入是否一致。"),
               (INTL,"从有效性条件与边界逐条独立复核，优先逐项检查所有约束再计算字段。")]
    with ThreadPoolExecutor(max_workers=2) as workers:
        votes = list(workers.map(predict,methods))
    atomic_write_json(pool.folder/"votes.json",votes)
    predictions=[vote["values"] for vote in votes]
    a,b=predictions
    if any(set(v)-set(rows) for v in predictions):
        raise RuntimeError("unexpected prediction IDs")
    agreed = {k:a[k] for k in rows if k in a and a[k]==b.get(k)}
    conflicts = {k:inputs[k] for k in rows if k in a and k in b and k not in agreed}
    if not conflicts or not reconcile:
        return agreed
    # Fresh context, no proposed answers or vote reasons. Only the disputed calls.
    appeal = dict(request,inputs=conflicts,method=(
        "对每条输入先核对实参对应的字段、约束的作用对象和适用前提。不要扩展需求中的约束。"
        "独立重新计算，额外给出字段 quote，逐字摘录决定结果的一句原始需求作为证据。"))
    token = wb_ceiling.set(8192)
    try:
        tie = pool.ask("plan",appeal,lambda v:isinstance(v.get("quote"),str)
            and 6<=len(v["quote"].strip()) and v["quote"] in brief["goal"]
            and isinstance(v.get("values"),dict) and isinstance(v.get("reason"),str)
            and 0<len(v["reason"])<=600,parser=parse_vote,worker=INTL,reserve=1)
    finally:
        wb_ceiling.reset(token)
    atomic_write_json(pool.folder/"recheck.json",tie)
    if set(tie["values"])-set(conflicts):
        raise RuntimeError("unexpected recheck IDs")
    for key,value in tie["values"].items():
        if value in (a[key],b[key]):
            agreed[key] = value
    return agreed


def structure(value):
    """For diagnostics only. Never relax a byte-exact assertion by normalizing JSON."""
    def unique(pairs):
        if len(dict(pairs))!=len(pairs):
            raise ValueError("duplicate key")
        return dict(pairs)
    try:
        obj=json.loads(value,object_pairs_hook=unique)
        if isinstance(obj,dict):
            return json.dumps(obj,sort_keys=True,ensure_ascii=False,allow_nan=False)
    except (ValueError, RecursionError):
        pass
    return None


def classify(rows,predictions):
    decisions={}
    for key,(actual,expected) in rows.items():
        derived=predictions.get(key)
        kind,why="UNRESOLVED","neither side uniquely supported"
        if derived is None:
            why="blind derivations disagree or recheck not consistent"
        elif actual!=expected and derived in (actual,expected):
            # A formatting-only mismatch has no reliable attribution from model JSON.
            # Formatting may have been introduced by the response parser itself.
            if structure(actual) is not None and structure(actual)==structure(expected):
                why="structure equal, byte contract disputed"
            elif derived==expected:
                kind,why="CODE","exact expected"
            else:
                kind,why="TEST","exact observed"
        decisions[key]=dict(kind=kind,reason=why)
    return decisions


def correct(source,rows,calls,predictions,*,folder=None,ids=None):
    decisions=classify(rows,predictions)
    if folder is not None:
        atomic_write_json(folder/"decisions.json",{
            i:dict(decisions[k],line=int(k)) for i,k in zip(ids,rows,strict=True)})
    unknown=[k for k,v in decisions.items() if v["kind"]=="UNRESOLVED"]
    if unknown:
        raise RuntimeError("UNRESOLVED lines "+",".join(unknown)+": "+decisions[unknown[0]]["reason"])
    lines=source.splitlines(keepends=True)
    kinds={}
    for key,(actual,expected) in rows.items():
        derived=predictions[key]
        if decisions[key]["kind"]=="CODE":
            kinds[key]="CODE"
            continue
        kinds[key]="TEST"
        line=calls[key]
        index=int(key)-1
        lines[index]=(lines[index][:line.start("rhs")]+json.dumps(derived,ensure_ascii=False)+");\n")
    return "".join(lines),kinds


def resolve(pool,job,brief,snapshot,source,initial=None):
    from .lean_native import digest
    original=source
    source=strengthen(source)
    report,ids,_=run_matrix(pool,job,snapshot,source,"dispute")
    if initial and (initial["ids_sha256"]!=report["ids_sha256"] or initial["failed"]!=len(ids)
                    or initial["exit_code"]!=1):
        raise RuntimeError("unstable initial matrix")
    if initial:
        first=(pool.folder/"check-matrix-0.txt").read_text(encoding="utf8",errors="replace")
        if re.findall(r"AH_CASE ([\w.-]+) FAIL",first)!=ids:
            raise RuntimeError("initial failure IDs changed")
    if not ids:
        raise RuntimeError("no reproducible dispute")
    rows,calls=evidence(pool,job,snapshot,source,report,ids)
    predictions=verdict(pool,brief,source,rows,calls,job.get("reconcile",False))
    corrected,kinds=correct(source,rows,calls,predictions,folder=pool.folder,ids=ids)
    post,remaining,_=run_matrix(pool,job,snapshot,corrected,"replay")
    expected=[i for i,k in zip(ids,rows) if kinds[k]=="CODE"]
    if (post["ids_sha256"]!=report["ids_sha256"] or remaining!=expected or
            post["total"]!=report["total"]):
        raise RuntimeError("replay changed passing cases or did not isolate the cause")
    summary=dict(original=digest({"acceptance.cpp":original}),strengthened=source!=original,
                 ids=ids,by_line=kinds,remaining=remaining,case_set=report["ids_sha256"],
                 corrected=digest({"acceptance.cpp":corrected}))
    atomic_write_json(pool.folder/"dispute.json",summary)
    feedback=[dict(call=calls[k]["input"],expected=predictions[k],observed=rows[k][0])
              for k,v in kinds.items() if v=="CODE"]
    post.update(exit_code=int(bool(remaining)),sha256=summary['corrected'])
    return corrected,summary,feedback,post


def repair(pool,job,brief,visible,files,invoke):
    from .lean_native import digest,materialize,turn,review_files
    from .lean_mixed import review
    folder=pool.folder
    test=job["dispute_test"]
    original=job["dispute_source"]
    fixed,summary,feedback,_=resolve(pool,job,brief,visible,original)
    data={n:visible[n] for n in files if n!=test}
    snapshot=folder/"resolution-code.json"
    if feedback:
        if not job.get("max_repairs",1):
            raise RuntimeError("production repair disabled")
        if snapshot.exists():
            saved=read_json(snapshot)
            data=saved["data"]
            if set(data)!=set(files)-{test} or saved["sha256"]!=digest(data):
                raise RuntimeError("repair checkpoint mismatch")
        else:
            if len(pool.events)+2>pool.limit:
                raise RuntimeError("no budget for repair and review")
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                work=Path(tmp)
                materialize(work,visible)
                prompt=("仅处理当前目录，不联网、不转派、不提交。只改生产代码，不修改或创建测试。"
                        "根据契约和独立复现修复根因，禁止硬编码特例。用旧回归验证。只简报结果。"
                        +json.dumps(dict(goal=brief["goal"],files=list(data),cases=feedback,
                                         check=brief["leader_plan"]["acceptance"]),ensure_ascii=False))
                turn(pool,work,"complex",prompt,job.get("native_timeout",300),invoke,0)
                for n in data:
                    p=work/n
                    if not p.resolve().is_relative_to(work.resolve()) or not 0<p.stat().st_size<=2000000:
                        raise ValueError("invalid repair output")
                    data[n]=p.read_bytes().decode()
            if all(v==visible[k] for k,v in data.items()):
                raise RuntimeError("code repair made no changes")
            atomic_write_json(snapshot,dict(data=data,sha256=digest(data)))
    data[test]=fixed
    candidate={**visible,**data}
    matrix,failed,_=run_matrix(pool,job,candidate,fixed,"final" if feedback else "replay")
    if failed or matrix["ids_sha256"]!=summary["case_set"]:
        raise RuntimeError("final matrix still fails or changed")
    with tempfile.TemporaryDirectory() as tmp:
        materialize(Path(tmp),candidate)
        info=verify(folder,Path(tmp),"original",job["check"],90,set(),files)
    if info["exit_code"] or info["status"] not in ("PASS","EXIT_ZERO"):
        raise RuntimeError("old regression failed after dispute")
    before={**visible,test:original}
    suite=dict(tests={"acceptance.cpp":fixed})
    row=review(pool,brief,before,data,suite)
    atomic_write_json(folder/"review-0.json",row)
    if row["verdict"]!="PASS":
        raise RuntimeError("independent review rejected dispute repair")
    materialize(folder/"candidate",candidate)
    matrix.update(exit_code=0,sha256=summary["corrected"])
    patches = review_files(folder,before,data)
    atomic_write_json(folder/"module-evidence.json",dict(check=info,sha256=digest(data),
                      patch_hashes=patches.get("patch_hashes"),reviewed=True,matrix=matrix,dispute=summary,repairs=int(bool(feedback))))
    return dict(status="CHECK_EXIT_ZERO",reviewed=True,repairs=int(bool(feedback)),
                fixes=list(summary["by_line"].values()),outputs=files)
