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
from .lean_schedule import DELAYS

FLASH = "person-deepseek-v4-1-flash-261017"


class NativeTimeout(RuntimeError):
    pass


def launch(work, model, prompt, timeout):
    exe = Path(os.environ["LOCALAPPDATA"]) / "doubao_cli/app/current/doubao.exe"
    args = [str(exe), "-C", str(work), "-p", "-", "--model", model, "--effort", "low",
            "--permission-mode", "ask_risky", "--output-format", "stream-json"]
    with tempfile.TemporaryFile() as stream:
        proc = subprocess.Popen(args, cwd=work, stdin=subprocess.PIPE, stdout=stream,
                                stderr=subprocess.DEVNULL)
        try:
            proc.communicate(prompt.encode(), timeout=timeout)
        except subprocess.TimeoutExpired:
            _stop(proc)
            raise NativeTimeout("native CLI timeout; inspect run") from None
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
    prior = [e for e in pool.events if e.get("round") == idx and e["role"] == role]
    if prior and not (len(prior) == 1 and prior[0]["status"] == "timeout"):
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
    except NativeTimeout:
        event["status"] = "timeout"
        raise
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
    pairs = [("complex", FLASH), ("review", FLASH)]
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
    regression = job.get("regression")
    if regression is not None:
        if not isinstance(regression, dict):
            raise ValueError("invalid regression spec")
        tests = regression.get("tests")
        expected = regression.get("assertion_exit")
        if (not isinstance(tests, list) or not tests or not set(tests) < set(files)
                or not set(files).difference(tests).issubset(visible)
                or type(expected) is not int or not 1 <= expected <= 123):
            raise ValueError("specify test outputs and a dedicated assertion exit 1..123")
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
    # Earlier versions classified explicit native timeouts as generic failures.
    old = read_json(folder/"summary.json", {})
    if (old.get("reason") == "native CLI timeout; inspect run" and pool.events
            and pool.events[-1]["status"] == "failed" and pool.events[-1]["seconds"] >= limit):
        pool.events[-1]["status"] = "timeout"
        pool.save()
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
                partial = folder/f"partial-{idx}.json"
                if partial.exists():
                    materialize(work, read_json(partial))
                    prompt += " 上次超时，已保留局部变更，请检查并继续。"
                try:
                    answer = turn(pool, work, "complex", FLASH, prompt, limit, invoke, idx)
                except NativeTimeout:
                    saved = {}
                    for name in files:
                        path = work/name
                        if (path.resolve().is_relative_to(work.resolve()) and path.is_file()
                                and 0 < path.stat().st_size <= 2000000):
                            try:
                                saved[name] = path.read_bytes().decode()
                            except UnicodeError:
                                continue
                    atomic_write_json(partial, saved)
                    timed_out = [e for e in pool.events if e.get("round") == idx
                                 and e["role"] == "complex" and e["status"] == "timeout"]
                    if len(timed_out) == 1 and len(pool.events) + 2 <= pool.limit:
                        # Respect the shared scheduler cooldown and keep a review slot.
                        time.sleep(DELAYS["timeout"])
                        continue
                    raise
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
        differential = None
        if passed and regression:
            # Same verifier, only the test patch is overlaid on the original snapshot.
            with tempfile.TemporaryDirectory() as tmp:
                materialize(Path(tmp), {**visible, **{k:data[k] for k in tests}, **private})
                old = verify(folder, Path(tmp), f"baseline-{idx}", job["check"],
                             job.get("check_timeout",90), hidden, files)
            differential = dict(baseline_exit=old["exit_code"], candidate_exit=info["exit_code"],
                                assertion_exit=expected)
            modified_test = any(data[k] != visible.get(k) for k in tests)
            passed = modified_test and old["exit_code"] == expected and old["status"] == "FAILED"
            if not passed:
                info = dict(status="REGRESSION_NOT_PROVEN", exit_code=old["exit_code"],
                            diagnostics=["New tests must compile and fail by assertion on original code"])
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
                    prompt = (boundary + "独立审查当前实现与测试。主动构造边界反例，检查失败与取消路径；可在临时副本运行测试，不得改提交。只报告可复现缺陷，"
                          "没有阻断问题只回复 PASS，有问题回复 FIX 加具体路径和原因。需求：" + plan)
                    answer = turn(pool, Path(tmp), "review", FLASH, prompt, limit, invoke, idx)
                atomic_write_json(review_file, {"verdict":answer[:1200]})
            if answer.strip().upper() == "PASS":
                atomic_write_json(folder/"module-evidence.json", dict(check=info, sha256=digest(data),
                                  reviewed=True, repairs=idx, harness="doubao", differential=differential))
                return dict(status="CHECK_EXIT_ZERO", outputs=files, reviewed=True, repairs=idx)
            if not answer.startswith("FIX"):
                raise RuntimeError("independent review inconclusive")
            problem = answer[:850]
        state = dict(round=idx+1, phase="build", feedback=problem, hashes=digest(data))
        atomic_write_json(state_file, state)
    return dict(status="FAILED", reason=state["feedback"][:240])
