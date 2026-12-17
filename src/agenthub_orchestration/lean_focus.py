"""Small local source windows. Heuristics guide reading and never count as test results."""
import ast
import hashlib
import json
import re


def stamp(job, *, options=None):
    # Retain link order and local checks. Do not bind the strategy written after inspection.
    payload = [job.get(k) for k in ("goal","inputs","baseline_test","ctest",
                                    "local_files","local_checks","reference","dispute_source")]
    payload += [list(job["inputs"]),list(job["tasks"]),options]
    if job.get("scope") or job.get("advisor"):
        payload.extend([job.get("scope"),job.get("advisor")])
    if "python_runtime" in job:
        payload.append(job["python_runtime"])
    raw = json.dumps(payload,sort_keys=True,separators=(",",":")).encode()
    return hashlib.sha256(raw).hexdigest()[:24]


def _functions(name, text):
    if name.endswith(".py"):
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return
        for node in ast.walk(tree):
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                yield node.name,node.lineno,node.end_lineno
        return
    # Limited to ordinary definitions. Prefer an explicit miss to falling
    # back to arbitrary matches in comments, call sites or function prototypes.
    lines = text.splitlines()
    for i,line in enumerate(lines):
        head, paren, _ = line.partition("(")
        if not paren or not re.fullmatch(r"[\w:<>,*& \t~\[\]]+",head,re.ASCII):
            continue
        match = re.search(r"([a-zA-Z_]\w{0,127})$",head.rstrip(),re.ASCII)
        if not match or not head[:match.start()].strip() or head[match.start()-1].isalnum():
            continue
        if head.strip().split()[0] in {"return","else","if","for","while","switch","catch","throw"}:
            continue
        signature = " ".join(lines[i:i+5]).split("{",1)
        if len(signature)<2 or ";" in signature[0] or ")" not in signature[0]:
            continue
        yield match[1],i+1,None


def contract_locations(goal, visible, tasks):
    """Hints from names already in the public contract, never read the project."""
    tokens = set(re.findall(r"\b[A-Za-z_]\w{2,79}\b", goal, re.ASCII))
    hits = []
    for path in tasks:
        if path not in visible or path.startswith("tests/"):
            continue
        for name, line, _ in _functions(path, visible[path]):
            if name in tokens:
                hit = f"{path}:{line} {name}"
                if len(hits) >= 6 or sum(map(len,hits)) + len(hit) > 300:
                    return hits
                hits.append(hit)
    return hits


def _simple_oneline(text):
    """True only for a function whose complete, unambiguous body is on one line."""
    stripped = text.rstrip()
    head, _, _ = stripped.partition("{")
    return (stripped.endswith("}") and text.count("{")==text.count("}")==1
            and not any(x in text for x in ('"', "'", "\\", "//", "/*", "*/"))
            and 0 <= head.rfind("(") < head.rfind(")"))


def _index(name, text):
    if len(text)>100000:
        return dict(path=name,lines=text.count("\n")+int(not text.endswith("\n")),index="TOO_LARGE")
    items = []
    for symbol,line,_ in _functions(name,text):
        if symbol.startswith(("test","check","expect","case_")) or symbol=="main":
            items.append(f"{line}:{symbol if len(symbol)<=52 else symbol[:49]+'...'}")
    return dict(path=name,lines=len(text.splitlines()),symbols=items[:8],more=max(0,len(items)-8))


def focus(job, symbol):
    if not re.fullmatch(r"[a-zA-Z_]\w{0,79}",symbol,re.ASCII):
        raise ValueError("focus requires one unqualified function name")
    matches = []
    for path in job["tasks"]:
        if path not in job["inputs"] or path.startswith("tests/"):
            continue
        for name,line,end in _functions(path,job["inputs"][path]):
            if name==symbol:
                matches.append((path,line,end))
    result = dict(symbol=symbol)
    old = job.get("baseline_test")
    if old:
        result["regression"] = _index(old,job["inputs"][old])
    if len(matches)!=1:
        return dict(result,status="AMBIGUOUS" if matches else "NOT_FOUND",
                    matches=len(matches),locations=[f"{p}:{n}" for p,n,_ in matches[:5]])
    path,line,end = matches[0]
    lines = job["inputs"][path].splitlines()
    if end is None:
        if _simple_oneline(lines[line-1]):
            end = line
        else:
            # A closing brace at declaration indentation is a display hint only.
            indent = len(lines[line-1])-len(lines[line-1].lstrip())
            end = next((i+1 for i in range(line,len(lines))
                        if lines[i].startswith(" "*indent+"}")),len(lines))
    source = "\n".join(lines[line-1:min(end,line+29)])
    return dict(result,status="WINDOW",file=path,line=line,snippet=source[:1600],
                clipped=end>line+29 or len(source)>1600)


def test_excerpt(name, text, line):
    result = _index(name,text)
    lines = text.splitlines()
    if type(line) is int and 1 <= line <= len(lines):
        start = max(0,line-12)
        # Preserve the actual assertion even on a long surrounding line.
        before = "\n".join(lines[start:line-1])
        after = "\n".join(lines[line-1:line+2])
        result.update(reported_line=line,snippet=(before[-420:]+"\n"+after[:260]).lstrip("\n"))
    return result


def discover(goal, symbol, root, path_hint=None):
    """Local hints only. Never add inferred files to a worker request."""
    from pathlib import Path
    import subprocess
    if not isinstance(goal,str) or not goal.strip() or not re.fullmatch(r"[a-zA-Z_]\w{0,79}",symbol,re.ASCII):
        raise ValueError("expected goal and unqualified function name")
    if path_hint is not None and (not isinstance(path_hint,str) or not path_hint.startswith(("src/","include/"))):
        raise ValueError("expected tracked implementation path")
    command=["git","ls-files","-z","--","src","include","tests"]
    try:
        proc=subprocess.run(command,cwd=root,capture_output=True,timeout=15)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Git discovery timed out; supply explicit paths") from exc
    if proc.returncode:
        raise ValueError("discovery requires a Git project; supply explicit paths instead")
    remaining=32_000_000
    inputs={}
    tests=[]
    skipped=0
    token=re.compile(r"\b"+symbol+r"\b",re.ASCII)
    for name in proc.stdout.decode("utf8").split("\0"):
        if not re.fullmatch(r"(?:src|include|tests)/(?:[\w-]+/)*[\w-]+\.(?:py|cpp|hpp|c|h)",name,re.ASCII):
            continue
        if path_hint and not name.startswith("tests/") and name!=path_hint:
            continue
        path=root/name
        if path.resolve()!=path or not path.is_file() or path.stat().st_size>min(remaining,500000):
            skipped+=1
            continue
        raw=path.read_bytes()
        remaining-=len(raw)
        try:
            text=raw.decode("utf-8-sig")
        except UnicodeError:
            skipped+=1
            continue
        if name.startswith("tests/"):
            if len(path.relative_to(root).parts)==2:
                tests.append((name,text))
        elif token.search(text):
            inputs[name]=text
    view=focus(dict(inputs=inputs,tasks=inputs),symbol)
    row=dict(status="LOCAL_ONLY",attempts=0,focus=view,skipped=skipped)
    if view["status"]!="WINDOW":
        return row
    src=Path(view["file"])
    ext={".hpp":".cpp",".h":".c"}.get(src.suffix,src.suffix)
    ranked=[]
    for name,text in tests:
        if not name.endswith(ext):
            continue
        score=2*bool(token.search(text))+int(src.stem in Path(name).stem)+int(src.stem in text)
        if score:
            ranked.append((-score,name))
    ranked.sort()
    row.update(tests=[name for _,name in ranked[:5]],oversized=(root/src).stat().st_size>24000)
    new="tests/test_"+symbol+"_fix"+ext
    if (ranked and not skipped and not row["oversized"] and not (root/new).exists()
            and (root/ranked[0][1]).stat().st_size<=24000
            and (len(ranked)==1 or ranked[0][0]!=ranked[1][0])):
        key="headers" if src.suffix in (".hpp",".h") else "sources"
        row["draft"]={"goal":goal,key:[view["file"]],"regression":ranked[0][1],"test":new}
    return row
