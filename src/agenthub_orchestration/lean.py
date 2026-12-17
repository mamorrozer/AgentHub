"""Bounded file edits and dependency waves under a caller-owned plan."""
import argparse
import hashlib
from graphlib import TopologicalSorter
from agenthub_workers.budget import BudgetLedger
from agenthub_workers.storage import path_lock, atomic_write_json, read_json
from .lean_schedule import Schedule
from .lean_catalog import Catalog
from .lean_verify import preflight, verify
from . import lean_edit, lean_transport
from .lean_skills import select_skills
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time

from .lean_transport import send, TransportError


class LocalLedger(BudgetLedger):
    # Explicit local CLI limits only. Managed callers retain the original ceiling.
    ceiling = 24


def routes(role, hour, cheap, agy):
    hy = "hy4flash"
    ds = "deepseek-v4.1-flash"
    first, second = (ds, hy) if hour in cheap else (hy, ds)
    result = [("cn", first), ("intl", hy + "-free"),
              ("opencode", "opencode/deepseek-v4.1-flash-free"), ("cn", second), ("intl", ds)]
    if role == "complex":
        result = [("cn", ds), ("cn", hy), result[1], result[4], result[2]]
    if role == "review":
        result = [("intl", hy + "-free"), ("cn", second), result[2], result[0], result[4]]
    result.sort(key=lambda pair: pair[0] == "opencode")
    if agy == "auto":
        model = "gemini-4-hydrogen-low" if role == "simple" else "gemini-4-neon-medium"
        result.insert(-1, ("agy", model))
    elif agy and agy.startswith("claude-"):
        if role == "review":
            result.insert(0, ("agy", agy))
    elif agy and (role in ("complex", "plan", "review") or "hydrogen" in agy):
        result.insert(0, ("agy", agy))
    return result


def invoke(channel, model, prompt, timeout):
    if channel != "agy":
        return send(channel, model, prompt, timeout)
    exe = os.environ.get("AGENTHUB_LEAN_AGY") or shutil.which("agy")
    if not exe or (os.name == "nt" and not exe.lower().endswith(".exe")):
        raise TransportError("missing")
    try:
        with tempfile.TemporaryDirectory() as cwd:
            proc = subprocess.run([exe, "-p", prompt, "--model", model], cwd=cwd,
                                  capture_output=True, timeout=timeout)
        if proc.returncode or not proc.stdout.strip():
            raise TransportError("unavailable")
        return proc.stdout.decode().strip()
    except subprocess.TimeoutExpired:
        raise TransportError("timeout") from None
    except (OSError, UnicodeError):
        raise TransportError("unavailable") from None


class Pool:
    def __init__(self, folder, limit, cheap=(), agy=None, call=invoke):
        self.limit, self.cheap, self.agy, self.call = limit, cheap, agy, call
        self.lock = threading.Lock()
        self.folder = folder
        self.events = read_json(folder / "attempts.json", [])
        self.schedule = Schedule(folder.parent / "cooldown.sqlite")
        self.preference = "free_first"
        self.allowed = None
        self.ledger = LocalLedger(folder, limit, test_only=call is not invoke)
        self.cache = read_json(folder / "steps.json", {})
        self.started = time.monotonic()

    def ask(self, role, content, validate, offset=0, parser=None, *, worker=None, reserve=0):
        key = hashlib.sha256(json.dumps([role, content], sort_keys=True).encode()).hexdigest()
        if key in self.cache and validate(self.cache[key]):
            return self.cache[key]
        if any(e.get("key") == key and e["status"] in ("started","timeout") for e in self.events):
            raise RuntimeError("uncertain prior launch, inspect attempts.json")
        if any(e.get("key") == key and e["status"] == "truncated" for e in self.events):
            raise RuntimeError("truncated output; split scope before retry")
        if any(e["status"] == "refused" for e in self.events):
            raise RuntimeError("provider refusal; no automatic retry")
        skills = select_skills(content["goal"], role)
        if skills:
            content = dict(content, guidance=skills)
        prompt = json.dumps(content, ensure_ascii=False)
        if len(prompt) > 24000:
            raise ValueError("task context exceeds 24000 characters")
        hour = datetime.now(timezone(timedelta(hours=8))).hour
        order = routes(role, hour, self.cheap, self.agy)
        catalog = Catalog(self.folder.parent / "workers.json")
        order = catalog.candidates(role, order, self.allowed)
        if worker is not None:
            order = [pair for pair in order if catalog.name(pair) == worker]
        if role == "review":
            used = {e["route"] for e in self.events
                    if e["role"] in ("simple", "complex") and e["status"] == "ok"}
            order = [r for r in order if "/".join(r) not in used]
        if offset and role == "simple" and len(order)>1:
            order[0], order[1] = order[1], order[0]
        ordered = catalog.rank(order, role, self.preference, hour in self.cheap, self.agy,
                               schedule=self.schedule)
        module_step = role == "complex" and "outputs" in content
        if module_step and sum(e["status"] == "truncated" for e in self.events) >= 2:
            raise RuntimeError("module stopped after two truncations")
        if module_step or role == "review":
            exhausted = {e["route"] for e in self.events if e["status"] == "truncated"}
            ordered = [r for r in ordered if "/".join(r) not in exhausted]
        if module_step:
            # Reserve an eligible route as well as a call. Admission and
            # cooldown are still checked by the scheduler at launch time.
            reviewers = catalog.candidates("review", routes("review", hour, self.cheap, self.agy),
                                           self.allowed)
            used = {e["route"] for e in self.events
                    if e["role"] in ("simple", "complex") and e["status"] == "ok"}
            agy_used = any(e["route"].startswith("agy/") for e in self.events)
            free = {p for p in reviewers if "/".join(p) not in used | exhausted
                    and not (agy_used and p[0] == "agy")}
            ordered = [p for p in ordered if any(q != p and not (p[0] == q[0] == "agy")
                                                 for q in free)]
            if not ordered:
                raise RuntimeError("no available route preserving independent review")
            if content.get("feedback"):
                # Prefer a fresh implementer, but let the author repair if
                # switching workers would consume the remaining reviewer.
                previous = {e["route"] for e in self.events if e["status"] == "ok"
                            and set(e.get("paths", ())).intersection(content["outputs"])}
                ordered.sort(key=lambda p: "/".join(p) in previous)
        elif content.get("feedback"):
            failed = {e["route"] for e in self.events if e.get("path") == content.get("path")
                      and e["status"] == "ok"}
            ordered = [r for r in ordered if "/".join(r) not in failed]
        for channel, model in ordered:
            name = channel + "/" + model
            with self.lock:
                if any(e["status"] == "refused" for e in self.events):
                    raise RuntimeError("provider refusal; no automatic retry")
                if channel == "agy" and any(e["route"].startswith("agy/") for e in self.events):
                    continue
                if module_step and len(self.events) >= self.limit - 1:
                    raise RuntimeError("module budget reserved for independent review")
                if len(self.events) + reserve >= self.limit:
                    raise RuntimeError("request cap")
                ticket = self.schedule.claim(channel, model, role)
                if not ticket:
                    continue
                task = dict(task_id=self.folder.name, plan_id="goal", step_id=key,
                            run_id=self.folder.name, attempt_id=ticket)
                self.ledger.reserve(task)
                event = dict(role=role, worker=catalog.name((channel,model)), route=name, status="started", key=key,
                             ticket=ticket, path=content.get("path"), skills=list(skills), prompt_chars=len(prompt))
                if content.get("outputs") and role == "complex":
                    event["paths"] = content["outputs"]
                self.events.append(event)
                self.save()
                self.ledger.consume(task, reason="LOCAL_ATTEMPT_CHARGED_BEFORE_CALL")
            lean_transport.reset_usage()
            start = time.monotonic()
            try:
                if channel in catalog.custom and self.call is invoke:
                    raw = lean_transport.send(channel, model, prompt, 60, endpoint=catalog.custom[channel])
                else:
                    raw = self.call(channel, model, prompt, 20 if channel == "opencode" else 60)
                lean_transport.check_refusal(raw)
                value = parser(raw) if parser else json.loads(raw.strip().removeprefix("```json").removesuffix("```"))
                if not isinstance(value, dict) or not validate(value):
                    raise TransportError("invalid")
                status = "ok"
            except TransportError as exc:
                status = exc.code
            except ValueError:
                status = "invalid"
            with self.lock:
                event.update(usage=lean_transport.last_usage(), status=status, seconds=round(time.monotonic()-start, 2))
                self.schedule.finish(ticket, status, event["seconds"])
                if status == "ok":
                    self.cache[key] = value
                    atomic_write_json(self.folder / "steps.json", self.cache)
                self.save()
            if status == "timeout":
                raise RuntimeError("uncertain provider timeout; no automatic retry")
            if status == "refused":
                raise RuntimeError("provider refusal; no automatic retry")
            if status == "truncated":
                raise RuntimeError("truncated output; split scope before retry")
            if status == "ok":
                return value
        raise RuntimeError("no available route")

    def save(self):
        atomic_write_json(self.folder / "attempts.json", self.events)


def execute(job, pool):
    # A restart may recompute a different prompt or role. A new cache key
    # cannot prove that an earlier paid invocation did not execute.
    uncertain = any(e["status"] in ("started","timeout") for e in pool.events)
    if not job.get("managed") and (job.get("harness") in ("doubao","native")
                                   or any("request_sha256" in e for e in pool.events)):
        from .lean_native import reconcile
        uncertain = reconcile(pool)
    if uncertain:
        raise RuntimeError("uncertain prior launch already charged without usable checkpoint; inspect attempts.json")
    goal = job["goal"]
    pool.allowed = job.get("workers")
    if pool.allowed is not None and (not isinstance(pool.allowed,list) or
            not pool.allowed or not all(isinstance(n,str) for n in pool.allowed)):
        raise ValueError("workers must be a nonempty list of ids")
    pool.preference = job.get("preference", "free_first")
    if pool.preference not in ("history", "free_first", "cn_first"):
        raise ValueError("invalid route preference")
    repairs = job.get("max_repairs", 1)
    if type(repairs) is not int or not 0 <= repairs <= 3:
        raise ValueError("max_repairs outside 0..3")
    leader = job.get("leader_plan")
    tasks = job.get("tasks")
    if leader is not None and (not isinstance(leader, dict) or any(
            not isinstance(leader.get(k), str) or not leader[k].strip()
            for k in ("strategy", "risks", "acceptance"))):
        raise ValueError("incomplete leader plan")
    if not tasks and (leader is not None or job.get("worker_plan") is not True):
        return dict(status="PLAN_REQUIRED", reason="Current chat must supply tasks and acceptance")
    files = job.get("outputs") or (list(tasks) if isinstance(tasks,dict) else None)
    if files is None:
        proposal = pool.ask("plan", dict(goal=goal, inputs=list(job.get("inputs", {})),
            instruction='Return only JSON {"tasks":{"relative filename":"requirements and acceptance"}} for 1-12 independent files. If essential information missing return {"question":"one question with recommendation"}.'),
            lambda x: isinstance(x.get("tasks"), dict) and 1 <= len(x["tasks"]) <= 12 or
            isinstance(x.get("question"), str) and x["question"].strip())
        if proposal.get("question"):
            return dict(status="QUESTION", question=proposal["question"][:400])
        files = list(proposal["tasks"])
        job = dict(job, tasks=proposal["tasks"])
    inputs = job.get("inputs", {})
    hidden = set(job.get("private_inputs", []))
    if any(Path(name).is_reserved() or any(part.endswith((" ", ".")) for part in Path(name).parts)
           for name in [*inputs, *files]):
        raise ValueError("invalid path")
    if not hidden <= set(inputs) or hidden.intersection(files):
        raise ValueError("private inputs must be independent of outputs")
    if type(job.get("check_timeout",90)) not in (int,float) or not 0 < job.get("check_timeout",90) <= 600:
        raise ValueError("invalid check timeout")
    if not isinstance(goal, str) or not goal.strip() or not isinstance(files, list) or not 1 <= len(files) <= 12:
        raise ValueError("need goal and 1-12 independent outputs")
    for name in [*files, *inputs]:
        path = Path(name)
        if path.anchor or ".." in path.parts or not path.name or ":" in name:
            raise ValueError("relative names only")
    names = set(files) | set(inputs)
    if any(str(Path(h)).casefold() == str(Path(f)).casefold() for f in files for h in hidden):
        raise ValueError("private output collision")
    if len(set(files)) != len(files) or len({str(Path(f)).casefold() for f in names}) != len(names):
        raise ValueError("overlapping outputs")
    check = job.get("check")
    if check and (not isinstance(check, list) or not all(isinstance(x, str) for x in check)):
        raise ValueError("check must be argv")
    if job.get("harness") in ("doubao", "native"):
        from . import lean_native
        return lean_native.execute(job, pool, files, hidden)
    if job.get("harness"):
        raise ValueError("unknown worker harness")
    if check and not pool.events:
        preflight({"check": check, "inputs": inputs}, files)
    deps = job.get("depends_on", {})
    if not isinstance(deps, dict) or not set(deps) <= set(files) or any(
            not isinstance(d, list) or not set(d) <= set(files) for d in deps.values()):
        raise ValueError("invalid dependencies")
    graph = TopologicalSorter({name:deps.get(name, []) for name in files})
    graph.prepare()
    waves = []
    while graph.is_active():
        wave = graph.get_ready()
        waves.append([(files.index(name), name) for name in wave])
        graph.done(*wave)
    plan = job.get("tasks")
    def valid(tasks):
        return isinstance(tasks, dict) and tasks.keys() == set(files) and all(
            isinstance(v, str) and v.strip() for v in tasks.values())
    if plan is None:
        obj = pool.ask("plan", dict(goal=goal, outputs=files, inputs=list(inputs),
            instruction='Split goal. Return only JSON {"tasks":{"each exact output path":"requirements and acceptance"}} or {"question":"one essential clarification"} if blocked.'),
            lambda x: valid(x.get("tasks")) or isinstance(x.get("question"), str) and x["question"].strip())
        if not valid(obj.get("tasks")):
            return dict(status="QUESTION", question=obj["question"][:400])
        plan = obj["tasks"]
    if not valid(plan):
        raise ValueError("task paths must match outputs")
    folder = pool.folder
    (folder / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf8")
    work = folder / "candidate"
    work.mkdir(exist_ok=True)
    def write(name, text):
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8", newline="")
    for key, text in inputs.items():
        write(key, text)
    results = {}
    spans = {name: lean_edit.section(inputs.get(name), bounds)
             for name, bounds in job.get("edit_ranges", {}).items()}
    if not set(spans) <= set(files):
        raise ValueError("unknown edit range")
    def produce(pair, feedback=""):
        i, name = pair
        context = {p: v for p, v in inputs.items() if p not in hidden and (p not in files or p == name)}
        context.update({path:results[path] for path in deps.get(name, [])})
        role = "complex" if name in job.get("complex", []) or deps.get(name) else "simple"
        original = results.get(name, inputs.get(name))
        parse = lambda raw: lean_edit.parse(raw, original)
        instruction = lean_edit.instruction(original)
        if name in spans:
            before, old, after = spans[name]
            end = len(original) - len(after)
            if not original.startswith(before) or not original.endswith(after):
                raise ValueError("out of scope edit")
            parts = before, original[len(before):end], after
            context[name] = parts[1]
            instruction = ("Replace ONLY the supplied excerpt. Return its complete replacement "
                           "including required indentation, no explanation. Use literal delimiter lines:\n"
                           "<<<FILE>>>\nreplacement lines\n<<<END>>>")
            parse = lambda raw: lean_edit.splice(raw, parts)
        elif original is not None:
            context[name] = original
        obj = pool.ask(role, dict(goal=goal, leader_plan=leader, path=name, task=plan[name], inputs=context,
            feedback=feedback, instruction=instruction),
            lambda v: isinstance(v.get("content"), str) and bool(v["content"].strip()), i % 2,
            parser=parse)
        write(name, obj["content"])
        results[name] = obj["content"]
    from . import lean_module
    module = job.get("module") is True
    review_enabled = module or job.get("review", leader is None)

    def batch(targets, feedback, remaining=0):
        try:
            changes = lean_module.implement(pool, goal, leader, plan, inputs, hidden,
                                            spans, results, targets, feedback, reserve=remaining+1)
        except RuntimeError as exc:
            if str(exc) != "truncated output; split scope before retry" or len(targets) < 2:
                raise
            mid = len(targets) // 2
            batch(targets[:mid], feedback, remaining+1)
            batch(targets[mid:], feedback, remaining)
            return
        for name, text in changes.items():
            write(name, text)
        results.update(changes)

    if module:
        if not check or not leader:
            raise ValueError("module requires check and leader plan")
        ordered_files = [name for wave in waves for _, name in wave]
        if (len(files) + 1) // 2 + 1 > pool.limit:
            raise ValueError("insufficient module budget for implementation and review")
        for start in range(0, len(files), 2):
            batch(ordered_files[start:start+2], "", (len(files)-start-1)//2)
    else:
        with ThreadPoolExecutor(max_workers=2) as workers:
            for wave in waves:
                list(workers.map(produce, wave))
    for round_id in range(repairs + 1):
        feedback = ""
        targets = []
        if check:
            info = verify(folder, work, round_id, check, job.get("check_timeout", 90), hidden, files)
            if info["status"] == "TIMEOUT":
                raise RuntimeError("check timed out; inspect local evidence before rework")
            if info["status"] in ("PASS","EXIT_ZERO","FAILED"):
                passed = info["status"] in ("PASS","EXIT_ZERO") and not info["exit_code"]
                pool.schedule.verdict(pool.events, str(round_id), passed,
                                      files if passed else info.get("targets") or
                                      (files if len(files)==1 else job.get("repair_targets", [])))
            if info["status"] == "START_FAILED":
                raise RuntimeError("check command unavailable")
            if info["exit_code"] or info["status"] in ("NO_TESTS_RAN", "UNVERIFIED", "FAILED"):
                feedback = json.dumps(info, ensure_ascii=False)[:1200]
                targets = info.get("targets", [])
                if not targets:
                    targets = job.get("repair_targets", [])
        if not feedback and review_enabled:
            review = pool.ask("review", dict(goal=goal, leader_plan=leader, requirements=plan, files=lean_module.excerpts(results, spans), iteration=round_id,
                excerpts=sorted(spans),
                check_result=info if check else None,
                instruction='Review implementation and tests against requirements. Excerpts are partial files. Return only JSON {"ok":true} or {"ok":false,"reason":"specific bug","targets":["exact affected output path"]}.'),
                lambda v: v.get("ok") is True or v.get("ok") is False and
                isinstance(v.get("reason"), str) and v["reason"].strip())
            if not review["ok"]:
                feedback = review["reason"][:1200]
                targets = review.get("targets") or job.get("repair_targets", [])
                if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
                    targets = []
        if not feedback:
            if module:
                evidence = dict(check=info, reviewed=True, repairs=round_id,
                                sha256={name: hashlib.sha256((work / name).read_bytes()).hexdigest()
                                        for name in files})
                atomic_write_json(folder / "module-evidence.json", evidence)
            return dict(status="CHECK_EXIT_ZERO" if check else "CANDIDATE", outputs=files,
                        reviewed=review_enabled, repairs=round_id)
        if round_id < repairs:
            if len(files) == 1:
                targets = files
            if not targets or not set(targets) <= set(files):
                return dict(status="FAILED", reason=feedback[:300], action="identify affected files")
            if module:
                batch([name for name in files if name in targets], feedback)
                continue
            for wave in waves:
                for pair in wave:
                    if pair[1] in targets:
                        produce(pair, feedback)
    return dict(status="FAILED", reason=feedback[:300])


def run(folder, job=None, limit=8, agy=None, call=invoke):
    with path_lock(folder / "execution"):
        manifest = folder / "request.json"
        if manifest.exists():
            request = read_json(manifest)
            if job is not None and job != request["job"]:
                raise ValueError("run already bound to another request")
            job, limit, agy = request["job"], request["limit"], request["agy"]
        elif job is None:
            raise ValueError("unknown run")
        else:
            atomic_write_json(manifest, dict(job=job, limit=limit, agy=agy))
        summary_file = folder / "summary.json"
        if summary_file.exists():
            summary = read_json(summary_file)
            if summary["status"] != "BLOCKED":
                return summary
        pool = Pool(folder, limit, job.get("cheap_hours_hk", []), agy, call)
        try:
            summary = execute(job, pool)
        except (RuntimeError, ValueError, OSError, KeyError, TypeError, sqlite3.Error,
                subprocess.TimeoutExpired) as exc:
            summary = dict(status="BLOCKED", reason=str(exc)[:200])
        if job.get("leader_plan"):
            summary.update(planner="current_chat", final_review="REQUIRED")
        summary.update(attempts=len(pool.events), folder=str(folder),
                       seconds=round(time.monotonic()-pool.started, 2),
                       remaining=pool.ledger.snapshot()["available"],
                       failures=[e["status"] for e in pool.events if e["status"] != "ok"])
        if summary_file.exists():
            previous = summary_file.read_bytes()
            atomic_write_json(folder/f"prior-summary-{hashlib.sha256(previous).hexdigest()}.json",
                              json.loads(previous))
        atomic_write_json(summary_file, summary)
        return summary


def main():
    import sys
    if sys.argv[1:2] == ["workers"]:
        from .lean_catalog import main as workers_main
        return workers_main(sys.argv[2:], Path.home() / ".agenthub-lean")
    if sys.argv[1:] == ["stats","--routing"]:
        from .lean_economy import routing_stats
        print(json.dumps(routing_stats(Path.home()/".agenthub-lean"),separators=(",",":")))
        return 0
    if sys.argv[1:] == ["stats","--runs"]:
        from .lean_economy import run_stats
        print(json.dumps(run_stats(Path.home()/".agenthub-lean"),separators=(",",":")))
        return 0
    if sys.argv[1:2] == ["stats"]:
        root = Path.home() / ".agenthub-lean"
        root.mkdir(exist_ok=True)
        schedule = Schedule(root / "cooldown.sqlite")
        rows = schedule.health() if sys.argv[1:] == ["stats","--health"] else schedule.stats()
        print(json.dumps(rows, separators=(",",":")))
        return 0
    if sys.argv[1:2] == ["apply"]:
        from .lean_apply import main as apply_main
        return apply_main(sys.argv[2:])
    if sys.argv[1:2] == ["submit"]:
        from .lean_submit import main as submit_main
        return submit_main(sys.argv[2:])
    if sys.argv[1:2] == ["compare"]:
        from .lean_compare import main as compare_main
        return compare_main(sys.argv[2:])
    if sys.argv[1:2] == ["meter"]:
        from .lean_meter import main as meter_main
        return meter_main(sys.argv[2:])
    if sys.argv[1:2] == ["check"]:
        from .lean_check import main as check_main
        return check_main(sys.argv[2:])
    parser = argparse.ArgumentParser()
    parser.add_argument("job", type=Path, nargs="?")
    parser.add_argument("--goal")
    parser.add_argument("--output", action="append")
    parser.add_argument("--input", action="append", default=[])
    parser.add_argument("--limit", type=int, default=8, choices=range(1, 25))
    parser.add_argument("--agy-model")
    parser.add_argument("--resume")
    parser.add_argument("--worker-plan", action="store_true", help="explicit legacy delegation")
    args = parser.parse_args()
    root = Path.home() / ".agenthub-lean"
    root.mkdir(exist_ok=True)
    if args.resume:
        folder = root / args.resume
        if folder.parent != root or not folder.name.startswith("run-") or not folder.is_dir():
            parser.error("expected run-... identifier")
        if args.job or args.goal or args.output or args.input or args.agy_model:
            parser.error("resume uses the saved job")
        if (folder / "managed.json").exists():
            from .lean_managed import workflow
            summary = workflow(folder)
        else:
            request = read_json(folder/"request.json", {})
            if "economy" in request.get("job",{}) or request.get("job",{}).get("mode") in ("MIXED","RESOLVE"):
                from .lean_submit import finalize
                summary = finalize(folder)
            else:
                summary = run(folder)
    else:
        if args.job and not (args.goal or args.output or args.input):
            job = json.loads(args.job.read_text(encoding="utf-8-sig"))
        elif not args.job and args.goal:
            project = Path.cwd().resolve()
            inputs = {}
            for name in args.input:
                path = (project / name).resolve()
                if not path.is_relative_to(project) or path.stat().st_size > 24000:
                    parser.error("input outside project or over 24KB")
                inputs[name] = path.read_bytes().decode("utf-8")
            job = dict(goal=args.goal, outputs=args.output, inputs=inputs)
        else:
            parser.error("supply job.json or --goal")
        if "preset" in job:
            from .lean_header import expand
            try:
                job = expand(job)
            except ValueError as exc:
                parser.error(str(exc))
        if args.worker_plan:
            job["worker_plan"] = True
        if not job.get("worker_plan") and not (job.get("leader_plan") and job.get("tasks")):
            print(json.dumps(dict(status="PLAN_REQUIRED", attempts=0,
                reason="Use agenthub skill in the current chat; supply leader_plan and tasks")))
            return 2
        if not job.get("managed") and not job.get("harness") and len(job.get("tasks") or {}) > args.limit:
            parser.error("insufficient launch cap for requested output count")
        if job.get("tasks") and not job.get("outputs"):
            job["outputs"] = list(job["tasks"])
        if job.get("managed"):
            if job.get("private_inputs"):
                parser.error("managed workflow cannot guarantee private inputs; split work or use local checks")
        for name in job.pop("read_files", []):
            path = (Path.cwd() / name).resolve()
            cap = 2_000_000 if name in job.get("edit_ranges", {}) or name in job.get("private_inputs", []) else 24000
            if not path.is_relative_to(Path.cwd().resolve()) or path.stat().st_size > cap:
                parser.error("input outside project or over local size cap")
            job.setdefault("inputs", {})[name] = path.read_bytes().decode("utf-8")
        policy = read_json(root / "policy.json", {})
        job.setdefault("cheap_hours_hk", policy.get("cheap_hours_hk", []))
        job.setdefault("preference", policy.get("preference", "free_first"))
        folder = Path(tempfile.mkdtemp(dir=root, prefix="run-"))
        print("run_id=" + folder.name, file=sys.stderr, flush=True)
        if job.get("managed"):
            from .lean_managed import workflow
            if args.agy_model == "auto" or (args.agy_model or "").startswith("claude-"):
                parser.error("managed implementation requires an explicit Gemini model")
            summary = workflow(folder, job, args.agy_model)
        else:
            summary = run(folder, job, args.limit, args.agy_model or policy.get("agy_fallback"))
    line = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
    (folder / "last-response.txt").write_text(line, encoding="utf8")
    print(line)
    return 0 if summary["status"] in ("CHECK_EXIT_ZERO", "CANDIDATE", "PASSED", "COMPLETED", "CANDIDATE_READY") else 1


if __name__ == "__main__":
    raise SystemExit(main())
