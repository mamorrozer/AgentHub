"""Bounded Python function edits. The full source stays on the controller."""
import ast
import hashlib
import json
from pathlib import Path

from agenthub_workers.storage import atomic_write_json


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def region(text, symbol):
    try:
        tree = ast.parse(text)
    except (SyntaxError, RecursionError) as exc:
        raise ValueError("unparseable scoped source") from exc
    defs = [n for n in ast.walk(tree) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))
            and n.name == symbol]
    if len(defs)!=1 or defs[0] not in tree.body or defs[0].decorator_list:
        raise ValueError("need one undecorated top-level function")
    node=defs[0]
    lines=text.splitlines(keepends=True)
    if len(lines)!=text.count("\n")+int(not text.endswith("\n")):
        raise ValueError("unsupported source line separators")
    start,end=node.lineno-1,node.end_lineno
    return "".join(lines[:start]),"".join(lines[start:end]),"".join(lines[end:])


def bind(job, spec):
    symbol=spec["symbol"]
    lookup=spec.get("lookup",[])
    if (not isinstance(lookup,list) or len(lookup)>12 or len(spec["sources"])!=1
            or not all(isinstance(k,str) and k.isidentifier() for k in [symbol,*lookup])
            or len(set([symbol,*lookup]))!=1+len(lookup)):
        raise ValueError("invalid symbol scope")
    path=spec["sources"][0]
    text=job["inputs"][path]
    for key in [symbol,*lookup]:
        if len(region(text,key)[1].encode())>24000:
            raise ValueError("symbol exceeds window")
    job["scope"]=dict(path=path,symbol=symbol,lookup=lookup,baseline=sha(text))


def window(job,original):
    s=job["scope"]
    path=s["path"]
    if sha(job["inputs"][path])!=s["baseline"]:
        raise ValueError("scoped baseline drift")
    return {**original,path:region(original[path],s["symbol"])[1]}


def merge(job,data):
    s=job["scope"]
    path=s["path"]
    old=job["inputs"][path]
    before,body,after=region(old,s["symbol"])
    part=data[path]
    if len(part.encode())>24000 or region(part,s["symbol"])[1]!=part:
        raise ValueError("outside scoped function")
    if body.endswith("\n") and not part.endswith("\n"):
        part += "\n"  # The controller owns the original line boundary.
    if "\r\n" in body:
        part=part.replace("\r\n","\n").replace("\n","\r\n")
    full=before+part+after
    if region(full,s["symbol"])!=(before,part,after):
        raise ValueError("scoped boundary drift")
    data[path]=full
    return dict(original=sha(old),region=sha(body),replacement=sha(part),candidate=sha(full))


def feedback(info, test):
    # Never echo tracebacks, assertion text, source paths or hidden test names.
    result={k:info[k] for k in ("status","exit_code","errors","failures","gate","hint") if k in info}
    try:
        names={n.name for n in ast.walk(ast.parse(test)) if isinstance(n,ast.FunctionDef)}
    except (SyntaxError,RecursionError):
        return result
    failures=[]
    for line in info.get("diagnostics",[]):
        words=line.split()
        if (len(words)>=2 and words[0] in ("FAIL:","ERROR:") and words[1] in names
                and words[1] not in failures and len(words[1])<=80):
            failures.append(words[1])
    if failures:
        result["failed_tests"]=failures[:4]
    return result


def request(job,work,folder,pool,idx,slots):
    path=work/"AH_CONTEXT.json"
    if not path.exists():
        return None
    if (idx or len(pool.events)+slots>pool.limit or path.resolve()!=path or not path.is_file()
            or path.stat().st_size>500):
        raise ValueError("invalid context request or insufficient budget")
    query=json.loads(path.read_bytes())
    s=job["scope"]
    if not isinstance(query,dict) or len(query)!=1:
        raise ValueError("expected one context request")
    kind,key=next(iter(query.items()))
    if not isinstance(key,str) or key not in s["lookup"] or kind not in ("function","interface","references"):
        raise ValueError("context outside approved scope")
    text=region(job["inputs"][s["path"]],key)[1]
    if kind=="interface":
        node=ast.parse(text).body[0]
        text=key+"("+ast.unparse(node.args)+")"
    if kind=="references":
        # Reveal line numbers only in functions explicitly allowed by the brief.
        text=json.dumps({n:[node.lineno for node in ast.walk(ast.parse(
            region(job["inputs"][s["path"]],n)[1])) if isinstance(node,ast.Name)
            and node.id==key][:10] for n in [s["symbol"],*s["lookup"]]})
    if len(text)>4000:
        raise ValueError("context exceeds 4000 characters")
    atomic_write_json(folder/"context.json",dict(request=query,source=s["baseline"],
                      ticket=pool.events[-1]["ticket"],sha256=sha(text)))
    return json.dumps(dict(request=query,content=text),ensure_ascii=False)


def advise(pool,job):
    # One named text route, no fallback. Leave implementation and review intact.
    request=dict(goal=job["goal"],strategy=job["leader_plan"]["strategy"],
                 task="仅依据契约给实施者建议，不用工具，不转派。仅返回 JSON，invariants 和 risk 两个字符串，各不超过240字。")
    prior=[e for e in pool.events if e.get("role")=="plan"]
    path=pool.folder/"advisor.json"
    if prior:
        if len(prior)!=1 or prior[0]["status"]!="ok" or not path.is_file():
            raise RuntimeError("advisor already charged")
        row=json.loads(path.read_bytes())
        if row["ticket"]!=prior[0]["ticket"] or row["request"]!=request:
            raise RuntimeError("advisor task changed")
        return json.dumps(row["answer"],ensure_ascii=False)
    if pool.limit-len(pool.events)<3:
        raise RuntimeError("advisor requires reserved implementation and review")
    answer=pool.ask("plan",request,lambda x:set(x)=={"invariants","risk"} and
                    all(isinstance(v,str) and 0<len(v.strip())<=240 for v in x.values()),
                    worker=job["advisor"],reserve=2)
    atomic_write_json(path,dict(ticket=pool.events[-1]["ticket"],request=request,answer=answer))
    return json.dumps(answer,ensure_ascii=False)


def audit(folder,job,idx,reviewed):
    names=[f"verify-{idx}.json",f"check-{idx}.txt",f"worker-{idx}.json"]
    if reviewed:
        names.append(f"review-{idx}.json")
    if job.get("advisor"):
        names.append("advisor.json")
    if job.get("scope") and (folder/"context.json").exists():
        names.append("context.json")
    for gate in job.get("local_checks",[]):
        key=f'project-{idx}-{gate["name"]}'
        names.extend([f"verify-{key}.json",f"check-{key}.txt"])
    result={}
    for name in names:
        if not (folder/name).is_file():
            raise ValueError("verification artifact missing")
        result[name]=hashlib.sha256((folder/name).read_bytes()).hexdigest()
    return result
