"""Reconcile R19 paired evidence without access to local session archives."""
import json
from datetime import datetime
from pathlib import Path
import sys

from agenthub_orchestration.lean_compare import compare, normalized_pair
from agenthub_orchestration.lean_economy import paired_cost
from .thread_meter import reconcile


def check_arm(case, row):
    for thread in row["segments"]:
        if thread["phases"] != reconcile(thread):
            raise ValueError("stage mismatch")
    if not all(any(datetime.fromisoformat(t["start"]).timestamp()-1 <= event["start"]
                   <= datetime.fromisoformat(t["finish"]).timestamp()+1
                   and event["start"] <= event["end"] <= datetime.fromisoformat(
                       (row["segments"][-1] if event["tag"]=="send" else t)["finish"]).timestamp()+1
                   for t in row["segments"]) for event in row["timeline"]):
        raise ValueError("execution falls outside recorded sessions")
    if not row["verified"]:
        return False
    spec = case["brief"]
    if set(row["verified"]) != {*spec["sources"],*spec.get("headers",[]),spec["test"]}:
        raise ValueError("wrong outputs")
    expected = {"red":1, "hidden":0, "public":0, "new":0}
    if spec["test"].endswith(".cpp"):
        expected["project-build"]=0
    last = {item["tag"]:item["code"] for item in row["timeline"]}
    if any(last.get(k)!=v for k,v in expected.items()):
        raise ValueError("missing final gates")
    return True


def total(arm):
    sessions=arm["segments"]
    fields=("input_tokens","cached_input_tokens","uncached_input","output_tokens",
            "uncached_plus_output","tool_calls","seconds")
    result={k:sum(t["total"][k] for t in sessions) for k in fields}
    result["seconds"]=round(result["seconds"],3)
    result["elapsed_with_gaps"]=round((datetime.fromisoformat(sessions[-1]["finish"])-
                                       datetime.fromisoformat(sessions[0]["start"])).total_seconds(),3)
    # Normalize the first turn only. Extra cold starts are a real takeover cost.
    result["first_uncached_input"]=sessions[0]["total"]["first_uncached_input"]
    return result


def summarize(data):
    cases, rows = data["cases"], data["rows"]
    extended = data["schema"] == "r19-paired-extended-1"
    medium = data["schema"] == "r19-paired-medium-1"
    original = {"counter", "focus", "pair", "uri", "box", "iou"}
    extra = {"ipv6", "nms"}
    size = 3 if medium else 8 if extended else 6
    if (not (extended or medium or data["schema"]=="r19-paired-1") or set(cases)!=set(rows)
            or len(rows)!=size or len({c["oracle"] for c in cases.values()})!=size
            or (extended and set(rows)!=original | extra) or (medium and set(rows)!={"events","frame","letter"})):
        raise ValueError("incomplete or duplicate batch")
    totals, results, archives, runs = [], {}, set(), set()
    for name, case in cases.items():
        direct, delegated = rows[name]["d"], rows[name]["w"]
        for arm in (direct, delegated):
            for thread in arm["segments"]:
                key=thread["archive_sha256"]
                if key in archives:
                    raise ValueError("duplicate session")
                archives.add(key)
        if len({s["model"] for a in (direct,delegated) for s in a["segments"]})!=1:
            raise ValueError("leader mismatch")
        d,w = total(direct), total(delegated)
        incomplete=any(s["interrupted"] for a in (direct,delegated) for s in a["segments"])
        success = [check_arm(case, r) for r in (direct,delegated)]
        worker = delegated["worker"]
        runs.add(worker["run_id"])
        blocked_before_call = (medium and worker["status"]=="BLOCKED" and worker["attempts_complete"]
                               and not worker["workers"] and delegated["receipt"]["attempts"]==0
                               and not delegated["handoffs"] and not delegated["candidate"])
        if (worker["total_cost"] is not None or worker["worker_tokens"] != (0 if blocked_before_call else None) or
                any(a[k] is not None for a in worker["workers"] for k in ("input_tokens","output_tokens","cost"))):
            raise ValueError("unknown native metering for frozen R19 batch")
        if delegated["route"]["selection"]!="manual" or delegated["route"]["selected"]!="SINGLE":
            raise ValueError("wrong trial arm")
        if not worker["attempts_complete"] and worker["status"]!="NO_SUMMARY":
            raise ValueError("unexpected incomplete accounting")
        if (not worker["attempts_complete"] and not incomplete) or (not blocked_before_call and not 0 < len(worker["workers"]) <= delegated["limit"]):
            raise ValueError("worker accounting mismatch")
        if any(a["input_tokens"] is None or a["output_tokens"] is None for a in worker["workers"]):
            if worker["worker_tokens"] is not None:
                raise ValueError("unobserved worker usage")
        apps = delegated["handoffs"]
        applied = bool(apps and apps[-1]["status"]=="APPLIED")
        if medium and (worker["status"]=="NO_SUMMARY" and not incomplete):
            raise ValueError("missing interruption marker")
        if medium and (delegated["limit"] != 2 or
                       (applied and (delegated["receipt"].get("passed_checks") != ["contract"]
                                     or delegated["receipt"].get("fix_proof") != "ASSERTION_TO_PASS"))):
            raise ValueError("missing gate or incorrect budget")
        if applied:
            check = apps[-1]["check"]
            if (check["status"]!="PASS" or check["tests"]<1 or check["skipped"] or check["exit_code"]
                    or delegated["candidate"]!=delegated["verified"]
                    or apps[-1]["review_id"]!=delegated["receipt"]["review_id"]):
                raise ValueError("unverified apply")
        results[name] = dict(passed=success,applied=applied,lower_bound=incomplete,
                             rollback=any(a["status"]=="ROLLED_BACK" for a in apps),
                             automatic=delegated["route"]["selection"]=="auto",
                             adjusted=list(normalized_pair(d,w)),**compare(d,w))
        if medium and incomplete:
            results[name]["equal_start_saved_pct"]=None
            results[name]["reduction_percent"]=None
        totals.append(dict(direct=d,delegated=w,accepted=all(success)))
    if len(archives)<2*size or len(runs)!=size:
        raise ValueError("duplicate session or run")
    complete = [r for n,r in zip(results,totals) if not results[n]["lower_bound"]]
    clean = [r for n,r in zip(results,totals) if not results[n]["rollback"] and not results[n]["lower_bound"]]
    ordinary = [r for n,r in zip(results,totals) if n!="uri" and not results[n]["lower_bound"]]
    no_restart=[r for n,r in zip(results,totals) if all(len(arm["segments"])==1 for arm in rows[n].values())]
    if extended or medium:
        groups = {}
        cohorts = [("all",set(rows))]
        if extended:
            cohorts = [("original",original),("large",extra)] + cohorts
        for label, names in cohorts:
            subset = [item for name,item in zip(results, totals) if name in names]
            for item in subset:
                for arm in ("direct","delegated"):
                    first = item[arm]["first_uncached_input"]
                    if type(first) is not int or not 0 <= first <= item[arm]["uncached_input"]:
                        raise ValueError("missing or invalid initial input")
            groups[label] = paired_cost(subset)
            # Sensitivity only. Remove initial input entirely, retaining planning output.
            for arm in ("direct","delegated"):
                groups[label][arm]["after_initial_input"] = sum(
                    item[arm]["uncached_plus_output"] - item[arm]["first_uncached_input"]
                    for item in subset)
        if medium and len(complete)<len(totals):
            groups["all"]["observed_saved_pct"]=None
            groups["all"]["equal_start"]["saved_pct"]=None
            groups["all"]["bounds"]="partial counters and active time"
            groups["complete_only"]=paired_cost(complete)
        return dict(results=results,groups=groups)
    return dict(results=results,without_restart=paired_cost(no_restart),observed=paired_cost(totals),complete=paired_cost(complete),
                without_fixture_error=paired_cost(ordinary),without_rollback=paired_cost(clean),
                seconds={k:round(sum(r[k]["seconds"] for r in totals),3) for k in ("direct","delegated")})


if __name__=="__main__":
    print(json.dumps(summarize(json.loads(Path(sys.argv[1]).read_bytes())),indent=2))
