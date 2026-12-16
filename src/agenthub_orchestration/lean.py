"""Small independent file tasks. The calling leader owns the scope and checks."""
import argparse
from contextlib import closing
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


def routes(role, hour, cheap, agy):
    hy = "hy4flash"
    ds = "deepseek-v4.1-flash"
    first, second = (ds, hy) if hour in cheap else (hy, ds)
    result = [("cn", first), ("intl", hy + "-free"),
              ("opencode", "opencode/deepseek-v4.1-flash-free"), ("cn", second), ("intl", ds)]
    if role == "review":
        result = [("intl", hy + "-free"), ("cn", second), result[2], result[0], result[4]]
    result.sort(key=lambda pair: pair[0] == "opencode")
    if agy and role in ("complex", "plan", "review"):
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
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        raise TransportError("unavailable") from None


class Pool:
    def __init__(self, folder, limit, cheap=(), agy=None, call=invoke):
        self.limit, self.cheap, self.agy, self.call = limit, cheap, agy, call
        self.lock = threading.Lock()
        self.events = []
        self.folder = folder
        self.db = folder.parent / "cooldown.sqlite"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("create table if not exists cooldown (name primary key, until real)")

    def ask(self, role, content, validate, offset=0):
        prompt = json.dumps(content, ensure_ascii=False)
        if len(prompt) > 24000:
            raise ValueError("task context exceeds 24000 characters")
        hour = datetime.now(timezone(timedelta(hours=8))).hour
        order = routes(role, hour, self.cheap, self.agy)
        if role == "review":
            used = {e["route"] for e in self.events
                    if e["role"] in ("simple", "complex") and e["status"] == "ok"}
            order = [r for r in order if "/".join(r) not in used]
        if offset and role == "simple":
            order[0], order[1] = order[1], order[0]
        for channel, model in order:
            name = channel + "/" + model
            with self.lock, closing(sqlite3.connect(self.db)) as db, db:
                if channel == "agy" and any(e["route"].startswith("agy/") for e in self.events):
                    continue
                if len(self.events) >= self.limit:
                    raise RuntimeError("request cap")
                if db.execute("select 1 from cooldown where name=? and until>?",
                              (name, time.time())).fetchone():
                    continue
                event = dict(role=role, route=name, status="started")
                self.events.append(event)
                self.save()
            start = time.monotonic()
            try:
                raw = self.call(channel, model, prompt, 20 if channel == "opencode" else 60)
                value = json.loads(raw.strip().removeprefix("```json").removesuffix("```"))
                if not isinstance(value, dict) or not validate(value):
                    raise TransportError("invalid")
                status = "ok"
            except TransportError as exc:
                status = exc.code
            except ValueError:
                status = "invalid"
            with self.lock, closing(sqlite3.connect(self.db)) as db, db:
                event.update(status=status, seconds=round(time.monotonic()-start, 2))
                if status != "ok":
                    delay = {"429": 900, "auth": 1800, "invalid": 30}.get(status, 120)
                    db.execute("insert or replace into cooldown values (?,?)", (name, time.time()+delay))
                self.save()
            if status == "ok":
                return value
        raise RuntimeError("no available route")

    def save(self):
        (self.folder / "attempts.json").write_text(json.dumps(self.events, indent=2), encoding="utf8")


def execute(job, pool):
    goal = job["goal"]
    files = job["outputs"]
    inputs = job.get("inputs", {})
    if not isinstance(goal, str) or not goal.strip() or not isinstance(files, list) or not 1 <= len(files) <= 4:
        raise ValueError("need goal and 1-4 independent outputs")
    for name in [*files, *inputs]:
        path = Path(name)
        if path.anchor or ".." in path.parts or not path.name or ":" in name:
            raise ValueError("relative names only")
    names = set(files) | set(inputs)
    if len(set(files)) != len(files) or len({str(Path(f)).casefold() for f in names}) != len(names):
        raise ValueError("overlapping outputs")
    check = job.get("check")
    if check and (not isinstance(check, list) or not all(isinstance(x, str) for x in check)):
        raise ValueError("check must be argv")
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
    work.mkdir()
    def write(name, text):
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")
    for key, text in inputs.items():
        write(key, text)
    results = {}
    def produce(pair, feedback=""):
        i, name = pair
        context = {p: v for p, v in inputs.items() if p not in files or p == name}
        role = "complex" if name in job.get("complex", []) else "simple"
        obj = pool.ask(role, dict(goal=goal, path=name, task=plan[name], inputs=context,
            previous=results.get(name), feedback=feedback,
            instruction='Return only JSON {"content":"complete requested file text"} without markdown. No tools.'),
            lambda v: isinstance(v.get("content"), str) and 0 < len(v["content"].strip()) <= 16000, i % 2)
        write(name, obj["content"])
        results[name] = obj["content"]
    with ThreadPoolExecutor(max_workers=2) as workers:
        list(workers.map(produce, enumerate(files)))
    for round_id in range(2):
        feedback = ""
        if check:
            with tempfile.TemporaryDirectory() as tmp:
                shutil.copytree(work, tmp, dirs_exist_ok=True)
                proc = subprocess.run(check, cwd=tmp, capture_output=True, timeout=90)
            log = (proc.stdout + proc.stderr).decode("utf8", "replace")
            (folder / f"check-{round_id}.txt").write_text(f"exit={proc.returncode}\n"+log, encoding="utf8")
            if proc.returncode:
                feedback = f"exit={proc.returncode}\n"+log[-1200:]
        if not feedback and job.get("review", True):
            review = pool.ask("review", dict(goal=goal, requirements=plan, files=results,
                instruction='Review correctness. Return only JSON {"ok":true} or {"ok":false,"reason":"specific bug"}.'),
                lambda v: v.get("ok") is True or v.get("ok") is False and
                isinstance(v.get("reason"), str) and v["reason"].strip())
            if not review["ok"]:
                feedback = review["reason"][:1200]
        if not feedback:
            return dict(status="CHECK_EXIT_ZERO" if check else "CANDIDATE", outputs=files,
                        reviewed=job.get("review", True), repairs=round_id)
        if round_id == 0:
            for pair in enumerate(files):
                produce(pair, feedback)
    return dict(status="FAILED", reason=feedback[:300])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("job", type=Path, nargs="?")
    parser.add_argument("--goal")
    parser.add_argument("--output", action="append")
    parser.add_argument("--input", action="append", default=[])
    parser.add_argument("--limit", type=int, required=True, choices=range(1, 17))
    parser.add_argument("--agy-model")
    args = parser.parse_args()
    if args.job and not (args.goal or args.output or args.input):
        job = json.loads(args.job.read_text(encoding="utf-8-sig"))
    elif not args.job and args.goal and args.output:
        root = Path.cwd().resolve()
        inputs = {}
        for name in args.input:
            path = (root / name).resolve()
            if not path.is_relative_to(root) or path.stat().st_size > 24000:
                parser.error("input outside project or over 24KB")
            inputs[name] = path.read_text(encoding="utf-8-sig")
        job = dict(goal=args.goal, outputs=args.output, inputs=inputs)
    else:
        parser.error("supply job.json or --goal with --output")
    root = Path.home() / ".agenthub-lean"
    root.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=root, prefix="run-"))
    pool = Pool(folder, args.limit, job.get("cheap_hours_hk", []), args.agy_model)
    try:
        summary = execute(job, pool)
    except (RuntimeError, ValueError, OSError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        summary = dict(status="BLOCKED", reason=str(exc)[:200])
    summary.update(attempts=len(pool.events), folder=str(folder),
                   failures=[e["status"] for e in pool.events if e["status"] != "ok"])
    (folder / "summary.json").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["status"] in ("CHECK_EXIT_ZERO", "CANDIDATE") else 1


if __name__ == "__main__":
    raise SystemExit(main())
