"""Local native CLI harness. One charge per invocation, not per internal model turn."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from agenthub_workers.storage import atomic_write_json, read_json, path_lock
from .lean_catalog import Catalog
from .lean_verify import verify, _stop
from .lean_skills import select_skills

FLASH = "person-deepseek-v4-1-flash-261017"
SEED = "seed-2-2-preview"


def launch(work, model, prompt, timeout):
    exe = Path(os.environ["LOCALAPPDATA"]) / "doubao_cli/app/current/doubao.exe"
    args = [str(exe), "-C", str(work), "-p", "-", "--model", model, "--effort", "medium",
            "--permission-mode", "ask_risky", "--output-format", "stream-json"]
    with tempfile.TemporaryFile() as stream:
        proc = subprocess.Popen(args, cwd=work, stdin=subprocess.PIPE, stdout=stream,
                                stderr=subprocess.DEVNULL)
        try:
            proc.communicate(prompt.encode(), timeout=timeout)
        except subprocess.TimeoutExpired:
            _stop(proc)
            raise RuntimeError("native CLI timeout; inspect run") from None
        stream.seek(0)
        return summarize(stream, proc.returncode)


def summarize(stream, code):
    counts = Counter()
    result = None
    for line in stream:
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(row, dict):
            continue
        if row.get("type") == "assistant":
            message = row.get("message")
            if not isinstance(message, dict) or not isinstance(message.get("content"), list):
                continue
            for part in message["content"]:
                if isinstance(part, dict) and part.get("type") == "tool_use":
                    counts[str(part.get("name", "unknown"))[:64]] += 1
        if row.get("type") == "result":
            result = row
    if code or not result or result.get("is_error") or result.get("subtype") != "success":
        raise RuntimeError("native CLI failed or incomplete")
    answer = result.get("result", {})
    text = answer.get("content", "") if isinstance(answer, dict) else answer
    return str(text).strip(), dict(counts)


def materialize(root, data):
    root.mkdir(parents=True, exist_ok=True)
    for path, value in data.items():
        dest = root/path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(value.encode("utf8"))


def digest(data):
    return {name: hashlib.sha256(text.encode()).hexdigest() for name, text in data.items()}


def turn(pool, work, role, model, prompt, timeout, invoke, idx):
    if any(e.get("round") == idx and e["role"] == role for e in pool.events):
        raise RuntimeError("native turn already charged without usable checkpoint")
    if any(e["status"] == "started" for e in pool.events):
        raise RuntimeError("uncertain native launch; inspect attempts.json")
    if len(pool.events) >= pool.limit:
        raise RuntimeError("request cap")
    catalog = Catalog(pool.folder.parent/"workers.json")
    if ("doubao", model) not in catalog.candidates(role, [("doubao", model)], pool.allowed):
        raise RuntimeError("native worker disabled")
    with path_lock(pool.folder.parent / "doubao-native"):
        return charged(pool, work, role, model, prompt, timeout, invoke, idx)


def charged(pool, work, role, model, prompt, timeout, invoke, idx):
    ticket = pool.schedule.claim("doubao", model, role)
    if not ticket:
        raise RuntimeError("native worker busy or quota unavailable")
    task = dict(task_id=pool.folder.name, plan_id="native", step_id=str(len(pool.events)),
                run_id=pool.folder.name, attempt_id=ticket)
    event = dict(role=role, round=idx, route="doubao/"+model, ticket=ticket, status="started",
                 prompt_chars=len(prompt))
    start = time.monotonic()
    try:
        pool.ledger.reserve(task)
        pool.events.append(event)
        pool.save()
        pool.ledger.consume(task, reason="LOCAL_ATTEMPT_CHARGED_BEFORE_CALL")
        answer, tools = invoke(work, model, prompt, timeout)
        event.update(status="ok", tools=tools)
        return answer
    finally:
        if event["status"] == "started":
            event["status"] = "failed"
        event["seconds"] = round(time.monotonic() - start, 2)
        pool.schedule.finish(ticket, event["status"], event["seconds"])
        pool.save()


def execute(job, pool, files, hidden, invoke=None):
    invoke = invoke or launch
    if not job.get("leader_plan") or not job.get("check") or job.get("managed"):
        raise ValueError("native requires local plan and independent check")
    pairs = [("complex", FLASH), ("review", SEED)]
    catalog = Catalog(pool.folder.parent/"workers.json")
    if any(("doubao", model) not in catalog.candidates(role, [("doubao", model)], pool.allowed)
           for role, model in pairs):
        raise RuntimeError("native implementation or reviewer disabled")
    if set(files) != set(job["tasks"]) or job.get("edit_ranges"):
        raise ValueError("native requires complete scoped files")
    limit = job.get("native_timeout", 300)
    if type(limit) is not int or not 1 <= limit <= 900:
        raise ValueError("native_timeout outside 1..900")
    folder = pool.folder
    inputs = job.get("inputs", {})
    visible = {k:v for k,v in inputs.items() if k not in hidden}
    private = {k:inputs[k] for k in hidden}
    brief = {k:job[k] for k in ("goal","leader_plan","tasks")}
    guides = select_skills(job["goal"], "complex")
    if guides:
        brief["guidance"] = guides
    plan = json.dumps(brief, ensure_ascii=False)
    hints = job.get("exit_hints", {})
    if not isinstance(hints, dict) or any(not isinstance(v, str) or len(v)>300 for v in hints.values()):
        raise ValueError("invalid exit hints")
    boundary = ("仅在当前目录处理所给文件，不联网、不转派、不访问上级目录、不提交。"
                "禁止更改授权或修改本任务以外的文件。")
    state_file = folder/"native.json"
    state = read_json(state_file, {"round":0, "phase":"build", "feedback":""})
    candidate = folder/"candidate"
    while state["round"] <= job.get("max_repairs", 1):
        idx = state["round"]
        if state["phase"] == "build":
            if len(pool.events) + 2 > pool.limit:
                raise RuntimeError("native budget requires implementation and independent review")
            original = visible.copy()
            if idx:
                previous = {name:(candidate/name).read_bytes().decode() for name in files}
                if digest(previous) != state["hashes"]:
                    raise RuntimeError("native candidate changed before repair")
                original.update(previous)
            prompt = (boundary + "你独立负责整个模块。阅读必要文件，直接编辑 tasks 列出的文件，"
                      "自行编译、运行测试、分析报错并修复直至通过。不要在回答中返回代码。"
                      "最终只汇报测试命令、结果和未解决问题。需求：" + plan + "\n返工：" + state["feedback"])
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                work = Path(tmp)
                materialize(work, original)
                answer = turn(pool, work, "complex", FLASH, prompt, limit, invoke, idx)
                data = {}
                for name in files:
                    path = work/name
                    if not path.resolve().is_relative_to(work.resolve()) or not path.is_file() or not 0 < path.stat().st_size <= 2000000:
                        raise RuntimeError("missing or invalid native output: "+name)
                    data[name] = path.read_bytes().decode("utf8")
                if data == {k:original.get(k) for k in files}:
                    raise RuntimeError("native produced no changes")
                materialize(candidate, {**visible, **data})
                atomic_write_json(folder/f"worker-{idx}.json", {"summary":answer[:1200], "sha256":digest(data)})
            state.update(phase="verify", hashes=digest(data))
            atomic_write_json(state_file, state)
        data = {name:(candidate/name).read_bytes().decode() for name in files}
        if digest(data) != state["hashes"]:
            raise RuntimeError("native candidate changed after checkpoint")
        with tempfile.TemporaryDirectory() as tmp:
            materialize(Path(tmp), {**visible, **data, **private})
            info = verify(folder, Path(tmp), idx, job["check"], job.get("check_timeout",90), hidden, files)
        passed = info["status"] in ("PASS", "EXIT_ZERO") and not info["exit_code"]
        implementation = [dict(e, path=files[0]) for e in pool.events
                          if e["role"] == "complex" and e["status"] == "ok"]
        pool.schedule.verdict(implementation, str(idx), passed, files)
        if not passed:
            problem = json.dumps(info, ensure_ascii=False)[:850]
            if info.get("exit_code") and str(info["exit_code"]) in hints:
                problem += " " + hints[str(info["exit_code"])]
        else:
            review_file = folder/f"review-{idx}.json"
            if review_file.exists():
                answer = read_json(review_file)["verdict"]
            else:
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                    materialize(Path(tmp), {**visible, **data})
                    prompt = (boundary + "独立审查当前实现和测试，只读不改文件。只报告确定的功能缺陷，"
                          "没有阻断问题只回复 PASS，有问题回复 FIX 加具体路径和原因。需求：" + plan)
                    answer = turn(pool, Path(tmp), "review", SEED, prompt, limit, invoke, idx)
                atomic_write_json(review_file, {"verdict":answer[:1200]})
            if answer.strip().upper() == "PASS":
                atomic_write_json(folder/"module-evidence.json", dict(check=info, sha256=digest(data),
                                  reviewed=True, repairs=idx, harness="doubao"))
                return dict(status="CHECK_EXIT_ZERO", outputs=files, reviewed=True, repairs=idx)
            if not answer.startswith("FIX"):
                raise RuntimeError("independent review inconclusive")
            problem = answer[:850]
        state = dict(round=idx+1, phase="build", feedback=problem, hashes=digest(data))
        atomic_write_json(state_file, state)
    return dict(status="FAILED", reason=state["feedback"][:240])
