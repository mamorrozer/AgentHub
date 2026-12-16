"""Local empirical routing. No prompts, credentials or code enter the cost history."""
from collections import Counter
import hashlib
from pathlib import Path
import re
from statistics import median
from uuid import UUID

from agenthub_workers.storage import atomic_write_json, path_lock, read_json


def bucket(files, regression):
    if not regression:
        return "no-baseline"
    if len(files) == 1:
        return "one"
    if len(files) == 2 and len({Path(n).stem for n in files}) == 1:
        return "pair"
    return "multi"


def decide(spec, fallback, root):
    group = bucket(spec.get("headers", []) + spec.get("sources", []), spec.get("regression"))
    if spec.get("independent"):
        return dict(route="TEAM", reason="independent gate required")
    py = str(spec.get("test","")).endswith(".py")
    if (group=="one" or (group=="pair" and not py)) and len(spec["goal"].strip()) < 60:
        return dict(route="DIRECT",reason="short local change")
    if group == "no-baseline":
        return dict(route=fallback, reason="no existing regression")
    mode = "TEAM" if group == "multi" and not py else "SINGLE"
    if py:
        group="py-"+group
    elif str(spec.get("test","")).endswith(".c"):
        group="c11-"+group
    records = read_json(root/"economy.json", {})
    recent = [r for r in sorted(records.values(), key=lambda x:x["sequence"])
              if r["scope"] == group and r["mode"] == mode][-12:]
    if not recent:
        return dict(route=fallback, reason="no accepted comparison")
    if any(not r["accepted"] for r in recent[-2:]):
        return dict(route="DIRECT", reason="recent quality rejection")
    recent = [r for r in recent if r["accepted"]]
    saving = median(r["saved"] for r in recent)
    slowdown = median(r["time_ratio"] for r in recent)
    # Avoid a large extrapolation from one good run. Prefer tokens over latency.
    threshold = .25 if len(recent)==1 else .15
    if slowdown > 4:
        threshold += .10
    return dict(route=mode if saving >= threshold else "DIRECT", scope=group,
                samples=len(recent), median_saved_pct=round(100*saving,2),
                time_ratio=round(slowdown,2), repair_limit=int(saving >= .35))


def learn(root, run_id, direct, delegated, result, accepted, *, takeover=False):
    """The operator confirms both arms shared a brief and reports cross-check outcome."""
    if not re.fullmatch(r"run-[\w-]+",run_id) or type(accepted) is not bool:
        raise ValueError("invalid comparison label")
    folder = root/run_id
    from .lean_submit import receipt
    job = read_json(folder/"request.json")["job"]
    if "baseline_test" not in job or not job.get("baseline_test"):
        raise ValueError("only submit jobs with original regression are eligible")
    summary = read_json(folder/"summary.json")
    if UUID(direct)==UUID(delegated):
        raise ValueError("distinct threads required")
    if accepted and takeover:
        raise ValueError("takeover cannot count as accepted")
    failed_delivery = read_json(folder/"delivery.json",{}).get("status")=="BLOCKED"
    if accepted and failed_delivery:
        raise ValueError("delivery blocked")
    if not accepted and (failed_delivery or summary.get("status") in ("FAILED","BLOCKED","NO_FINDING")):
        state = "DELIVERY_BLOCKED" if failed_delivery and summary.get("status")=="CHECK_EXIT_ZERO" else summary["status"]
        report = dict(mode=job.get("mode","TEAM"),status=state)
    else:
        report = receipt(folder,summary)
        if report["status"] != "CHECK_EXIT_ZERO":
            raise ValueError("incomplete controller run")
    a,b = result["direct"],result["delegated"]
    if a["uncached_plus_output"]<=0 or b["uncached_plus_output"]<=0 or min(a["seconds"],b["seconds"])<=0:
        raise ValueError("invalid comparison counters")
    pair = hashlib.sha256((str(UUID(direct))+str(UUID(delegated))).encode()).hexdigest()
    files = [n for n in job["tasks"] if not n.startswith("tests/")]
    scope=bucket(files,True)
    if job.get("language")=="python":
        scope="py-"+scope
    elif job.get("language")=="c11":
        scope="c11-"+scope
    def counters(arm):
        return {key:arm.get(key) for key in ("input_tokens","cached_input_tokens","output_tokens",
                                             "uncached_plus_output","seconds")}
    row = dict(scope=scope,mode=report["mode"],accepted=accepted,
               outcome="accepted" if accepted else ("takeover" if takeover else "rejected"),
               controller=report["status"],attempts=summary.get("attempts"),repairs=summary.get("repairs"),
               direct=counters(a),delegated=counters(b),
               saved=1-b["uncached_plus_output"]/a["uncached_plus_output"],
               time_ratio=b["seconds"]/a["seconds"],pair=pair)
    path = root/"economy.json"
    with path_lock(path):
        rows = read_json(path,{})
        if run_id in rows:
            if rows[run_id]["pair"] != pair:
                raise ValueError("run already paired")
            row["sequence"] = rows[run_id]["sequence"]
        else:
            if any(r["pair"]==pair for r in rows.values()):
                raise ValueError("duplicate comparison")
            row["sequence"] = len(rows)+1
        rows[run_id] = row
        atomic_write_json(path,rows)
    return dict(scope=row["scope"],mode=row["mode"],accepted=accepted)

def blocked_category(reason):
    text = str(reason).lower()
    for kind, labels in (
        ("dispute", ("dispute", "unresolved", "blind derivations")),
        ("route", ("available route", "routes unavailable", "cooldown")),
        ("truncated", ("truncat",)),
        ("budget", ("budget", "request cap")),
        ("uncertain", ("uncertain","checkpoint")),
        ("timeout", ("timeout",)),
        ("scope", ("edit range","invalid path")),
        ("review", ("review",)),
        ("cli", ("native cli",)),
    ):
        if any(word in text for word in labels):
            return kind
    return "other"


def run_stats(root):
    """Read compact local outcomes only. No launched probe or prompt export."""
    statuses, blocks, outcomes = Counter(),Counter(),Counter()
    attempts = missing = 0
    for folder in root.glob("run-*"):
        if not folder.is_dir() or not any((folder/f).is_file() for f in ("request.json","summary.json","delivery.json")):
            continue
        try:
            row = read_json(folder/"summary.json",{})
            delivery = read_json(folder/"delivery.json",{})
            if not isinstance(row,dict) or not isinstance(delivery,dict):
                raise ValueError
            state = row.get("status","NO_SUMMARY")
            if state=="CHECK_EXIT_ZERO" and delivery.get("status")=="BLOCKED":
                state="DELIVERY_BLOCKED"
            if state in ("BLOCKED","DELIVERY_BLOCKED"):
                blocks[blocked_category((delivery if state=="DELIVERY_BLOCKED" else row).get("reason"))]+=1
            if type(row.get("attempts")) is int:
                attempts+=row["attempts"]
            else:
                missing+=1
            statuses[state if state in ("CHECK_EXIT_ZERO","BLOCKED","DELIVERY_BLOCKED","FAILED",
                      "CANDIDATE","NO_FINDING","NO_SUMMARY","PLAN_REQUIRED","QUESTION") else "OTHER"]+=1
        except (OSError,ValueError,TypeError):
            statuses["UNREADABLE"]+=1
    for row in read_json(root/"economy.json",{}).values():
        outcomes[row.get("outcome","accepted" if row["accepted"] else "rejected")]+=1
    return dict(runs=sum(statuses.values()),statuses=dict(statuses),blocked=dict(blocks),
                attempts_recorded=attempts,unknown_attempt_counts=missing,comparisons=dict(outcomes))

def shadow(spec, selected):
    """Explain-only alternative. Never launches, changes the cap or reads source files."""
    if spec.get("independent"):
        return dict(route="TEAM", reason="independent check required")
    if not spec.get("regression"):
        return dict(route=selected, reason="no regression for single worker")
    goal=spec["goal"]
    sensitive=re.search(r"并发|时序|死锁|公共接口|数据竞争|溢出|concurren|atomic|overflow|public API",goal,re.I)
    mechanical=re.search(r"批量|改名|重命名|rename|机械替换",goal,re.I)
    if sensitive:
        if str(spec.get("test","")).endswith(".py"):
            return dict(route="DIRECT", reason="independent Python gate unavailable")
        return dict(route="TEAM",reason="interface, concurrency or numeric risk")
    if mechanical and len(spec.get("sources",[]))+len(spec.get("headers",[]))>1:
        return dict(route="SINGLE",reason="mechanical with regression")
    return dict(route=selected, reason="no additional signal")
