"""Local empirical routing. No prompts, credentials or code enter the cost history."""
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
    if group in {"one", "pair"} and len(spec["goal"].strip()) < 60:
        return dict(route="DIRECT",reason="short local change")
    if group == "no-baseline":
        return dict(route=fallback, reason="no existing regression")
    mode = "TEAM" if group == "multi" else "SINGLE"
    records = read_json(root/"economy.json", {})
    recent = [r for r in sorted(records.values(), key=lambda x:x["sequence"])
              if r["scope"] == group and r["mode"] == mode][-12:]
    if not recent:
        return dict(route=fallback, reason="no accepted comparison")
    saving = median(r["saved"] for r in recent)
    slowdown = median(r["time_ratio"] for r in recent)
    # Avoid a large extrapolation from one good run. Prefer tokens over latency.
    threshold = .25 if len(recent)==1 else .15
    if slowdown > 4:
        threshold += .10
    if any(not r["accepted"] for r in recent[-2:]):
        return dict(route="DIRECT", reason="recent quality rejection")
    return dict(route=mode if saving >= threshold else "DIRECT", scope=group,
                samples=len(recent), median_saved_pct=round(100*saving,2),
                time_ratio=round(slowdown,2), repair_limit=int(saving >= .35))


def learn(root, run_id, direct, delegated, result, accepted):
    """The operator confirms both arms shared a brief and reports cross-check outcome."""
    if not re.fullmatch(r"run-[\w-]+",run_id) or type(accepted) is not bool:
        raise ValueError("invalid comparison label")
    folder = root/run_id
    from .lean_submit import receipt
    job = read_json(folder/"request.json")["job"]
    if "baseline_test" not in job or not job.get("baseline_test"):
        raise ValueError("only submit jobs with original regression are eligible")
    report = receipt(folder,read_json(folder/"summary.json"))
    if report["status"] != "CHECK_EXIT_ZERO":
        raise ValueError("incomplete controller run")
    a,b = result["direct"],result["delegated"]
    if a["uncached_plus_output"]<=0 or b["uncached_plus_output"]<=0 or min(a["seconds"],b["seconds"])<=0:
        raise ValueError("invalid comparison counters")
    pair = hashlib.sha256((str(UUID(direct))+str(UUID(delegated))).encode()).hexdigest()
    files = [n for n in job["tasks"] if not n.startswith("tests/")]
    row = dict(scope=bucket(files,True),mode=report["mode"],accepted=accepted,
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
