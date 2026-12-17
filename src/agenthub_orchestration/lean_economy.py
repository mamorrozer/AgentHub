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


# Coarse attributes only. No text, path identifiers or embeddings in the ledger.
_FAMILIES = (
    ("mechanical", r"批量|改名|重命名|rename|机械替换"),
    ("test-output", r"pytest|unittest|ctest|测试摘要|test summary"),
    ("protocol", r"分片|重组|校验和|协议|编解码|fragment|crc16|protocol|codec"),
    ("state", r"并发|队列|切换|状态机|重连|时序|queue|concurren|reconnect"),
    ("numeric", r"计数|舍入|溢出|精度|百分|千分|延迟|latency|overflow|permille"),
)
_RISK = re.compile(r"并发|线程安全|时序|死锁|公共接口|数据竞争|溢出|concurren|atomic|overflow|public API",re.I)


def profile(goal, context_count, has_headers, gates, ctest=False):
    text=goal.strip()
    family=next((key for key,pattern in _FAMILIES if re.search(pattern,text,re.I)),"general")
    return dict(family=family,risk=bool(_RISK.search(text)),gates=bool(gates),
                headers=bool(has_headers),ctest=bool(ctest),context=min(3,context_count),
                size=sum(len(text)>=n for n in (60,200,500)))


def job_profile(job):
    if not job.get("goal"):
        return None
    files=job["tasks"]
    context=set(job.get("inputs",{}))-set(files)-{job.get("baseline_test")}
    return profile(job["goal"],len(context),any(n.endswith((".hpp",".h")) for n in files),
                   job.get("local_checks"), job.get("ctest"))


def _number(value):
    return type(value) in (int,float) and -1e300 < value < 1e300


def _eligible(row):
    # Historical aggregate-only comparisons can inform the policy, but
    # missing arm counters cannot justify a weighted cost claim.
    if (not isinstance(row,dict) or type(row.get("sequence")) is not int
            or type(row.get("accepted")) is not bool
            or not isinstance(row.get("scope"),str) or not isinstance(row.get("mode"),str)
            or type(row.get("independent",False)) is not bool):
        return False
    if (row.get("outcome", "accepted" if row["accepted"] else "rejected")
            not in (("accepted",) if row["accepted"] else ("rejected","takeover"))
            or (row["accepted"] and row.get("controller","CHECK_EXIT_ZERO")!="CHECK_EXIT_ZERO")):
        return False
    for key in ("direct","delegated"):
        arm=row.get(key)
        if arm is None:
            continue
        if not isinstance(arm,dict):
            return False
        cost=arm.get("uncached_plus_output")
        first=arm.get("first_uncached_input")
        if (type(cost) is not int or not 0<cost<10**30
                or first is not None and (type(first) is not int or not 0<=first<=cost)
                or any(arm.get(k) is not None and not _number(arm[k]) for k in ("seconds","tool_calls"))):
            return False
    if row.get("controller")=="NO_SUMMARY":
        return not row["accepted"]
    f=row.get("features")
    if f is not None and not (isinstance(f,dict) and isinstance(f.get("family"),str)
            and all(type(f.get(k)) is bool for k in ("headers","risk","gates"))
            and type(f.get("ctest",False)) is bool
            and all(type(f.get(k)) is int and 0<=f[k]<=3 for k in ("context","size"))):
        return False
    if "stage" in row and row["stage"]!=("project_ctest" if (f or {}).get("ctest") else "candidate"):
        return False
    return (_number(row.get("time_ratio")) and row["time_ratio"]>0
            and all(_number(row.get(k)) and row[k]<1 for k in ("saved","equal_start_saved")
                    if k=="saved" or k in row))


def _ledger(root):
    records=read_json(root/"economy.json",{})
    if not isinstance(records,dict):
        raise ValueError("invalid economy ledger")
    valid={k:r for k,r in records.items() if _eligible(r)}
    return valid,len(records)-len(valid)


def _history(root, records):
    # Backfill pre-profile labels in memory only. Never modify historic requests.
    for name,row in sorted(records.items(),key=lambda item:item[1]["sequence"]):
        if "features" not in row and re.fullmatch(r"run-[\w-]+",name):
            try:
                old=read_json(root/name/"request.json",{}).get("job",{})
                row=dict(row,features=job_profile(old))
            except (OSError,ValueError,KeyError,TypeError,AttributeError):
                row=dict(row,features=None)
        if row.get("direct") and row.get("delegated"):
            # Old ledgers may have both counters but only the unadjusted ratio.
            from .lean_compare import equal_start
            a,b=row["direct"],row["delegated"]
            row=dict(row,saved=1-b["uncached_plus_output"]/a["uncached_plus_output"])
            adjusted=equal_start(a,b)
            if adjusted is not None:
                row["equal_start_saved"]=adjusted
        yield row


def _distance(features, row):
    other=row.get("features")
    if not features or not other:
        return None
    if features.get("ctest",False) != other.get("ctest",False):
        return None
    if any(features[k]!=other[k] for k in ("gates","risk","family","headers")):
        return None
    return abs(features["context"]-other["context"])+abs(features["size"]-other["size"])


def _neighbors(rows, features):
    scored=[]
    for row in rows:
        distance=_distance(features,row)
        if distance is not None and distance<=2:
            scored.append((distance,row))
    # Newer observations break ties. Never combine unknown and attributed data.
    # Keep the two most recent comparable verdicts in the quality guard, even
    # when five older exact matches would hide a slightly more distant failure.
    recent = sorted(scored, key=lambda pair:-pair[1]["sequence"])[:2]
    if any(not r["accepted"] for _,r in recent):
        return [r for _,r in recent]
    scored.sort(key=lambda pair:(pair[0],-pair[1]["sequence"]))
    return [r for _,r in scored[:5]]


def _gain(row):
    value=min(row["saved"],row.get("equal_start_saved",row["saved"]))
    return value if row["accepted"] else min(0,value)


def _weighted_shadow(choices, score):
    """Equal-start totals for exactly these trials. DIRECT contributes its cost to both arms."""
    from .lean_compare import normalized_pair
    before = after = 0
    for row, delegated in choices:
        a, b = row.get("direct") or {}, row.get("delegated") or {}
        if any(not isinstance(arm,dict) or type(arm.get("uncached_plus_output")) is not int
               or type(arm.get("first_uncached_input")) is not int
               or not 0 <= arm["first_uncached_input"] <= arm["uncached_plus_output"]
               or not arm["uncached_plus_output"] for arm in (a,b)):
            return None
        direct, worker = normalized_pair(a,b)
        before += direct
        # Rejections can incur losses but cannot earn positive savings.
        if not row["accepted"]:
            worker = max(direct,worker)
        after += worker if delegated else direct
    if before > 0:
        return dict(saved_pct=round(100*(1-after/before),2), direction_conflict=score*(before-after)<0)


def _policy(rows, mode, floor=.15):
    # Repeated unrelated successes must not cover up a takeover.
    if any(not r["accepted"] for r in sorted(rows,key=lambda r:-r["sequence"])[:2]):
        return dict(route="DIRECT",reason="recent quality rejection",samples=len(rows),repair_limit=0)
    # A rejected output cannot earn positive savings. Include its measured cost.
    gains=[_gain(r) for r in rows]
    saving=min(median(gains),sum(gains)/len(gains))
    slowdown=median(r["time_ratio"] for r in rows)
    threshold=round(floor+(.10 if len(rows)==1 else 0)+(.10 if slowdown>4 else 0),2)
    selected=saving>=threshold
    return dict(route=mode if selected else "DIRECT",samples=len(rows),
                median_saved_pct=round(100*median(gains),2),score_pct=round(100*saving,2),
                threshold_pct=round(100*threshold,2),time_ratio=round(slowdown,2),
                repair_limit=int(selected and saving>=.35))


def _modes(scope):
    # Only C++ with an existing regression supports adaptive team sizing.
    return ("TEAM", "SINGLE") if scope in ("pair", "multi") else ("SINGLE",)


def _short(scope, features):
    return features["size"]==0 and scope in ("one","pair","py-one","c11-one","c11-pair")


def _select(scope, features, history, fallback):
    """Select evidence before applying a savings floor, also during forward replay."""
    candidates = {}
    available = sum(len(rows) for rows in history.values())
    detail = dict(scope=scope, family=features["family"], available=available, basis="fallback")
    for mode in _modes(scope):
        rows = history.get(mode, [])
        matched = _neighbors(rows, features)
        legacy = rows and not features.get("ctest") and not any(r.get("features") for r in rows)
        if legacy and (mode == fallback or len(_modes(scope)) == 1):
            matched = rows
        if not matched:
            if (mode == fallback or len(_modes(scope)) == 1) and any(not r["accepted"] for r in rows[-2:]):
                return dict(detail, route="DIRECT", basis="quality_guard", reason="recent quality rejection"), None
            continue
        plan = _policy(matched, mode)
        if plan.get("reason") == "recent quality rejection":
            return dict(detail, evaluated_mode=mode, basis="quality_guard", **plan), matched
        if mode == "SINGLE" and scope in ("pair", "multi"):
            if features["risk"] or (scope == "multi" and len(matched) < 2):
                continue
        candidates[mode] = (plan, matched)
    if not candidates:
        reason = "no comparable task" if available else "no accepted comparison"
        return dict(detail, route=fallback, reason=reason, samples=0), None
    # Compare margins after sample and runtime penalties. TEAM wins ties.
    def margin(mode):
        plan = candidates[mode][0]
        return round(plan["score_pct"] - plan["threshold_pct"], 2)
    mode = max(candidates, key=margin)
    plan, matched = candidates[mode]
    if len(candidates) > 1:
        detail["margins_pct"] = {m: margin(m) for m in candidates}
    if not any(r.get("features") for r in matched):
        detail["legacy"]=True
    return dict(detail, evaluated_mode=mode, basis="legacy" if detail.get("legacy") else "measured", **plan), matched


def decide(spec, fallback, root, *, gates=False, ctest=False):
    group=bucket(spec.get("headers",[])+spec.get("sources",[]),spec.get("regression"))
    if spec.get("independent"):
        return dict(route="TEAM",reason="independent gate required",basis="constraint")
    test=str(spec.get("test",""))
    py=test.endswith(".py")
    if group=="no-baseline":
        return dict(route=fallback,reason="no existing regression",basis="fallback")
    scope=("py-" if py else "c11-" if test.endswith(".c") else "")+group
    features=profile(spec["goal"],len(spec.get("context",[])),spec.get("headers"),gates,ctest)
    if _short(scope,features):
        return dict(route="DIRECT",reason="short local change",basis="constraint")
    records,invalid=_ledger(root)
    history = {}
    for mode in _modes(scope):
        same = {k:r for k,r in records.items() if r.get("controller")!="NO_SUMMARY" and not r.get("independent")
                and r["scope"]==scope and r["mode"]==mode}
        keys = sorted(same,key=lambda name:same[name]["sequence"])[-12:]
        history[mode] = list(_history(root,{name:same[name] for name in keys}))
    plan, neighbors = _select(scope, features, history, fallback)
    if invalid:
        plan["invalid_records"]=invalid
    if neighbors and "score_pct" in plan:
        plan["weighted_shadow"] = _weighted_shadow(((r,True) for r in neighbors),plan["score_pct"])
    return plan


def paired_cost(rows, *, comparable=True):
    """Observed lead cost of both arms, including unsuccessful handoffs."""
    measured = [r for r in rows if all((r.get(k) or {}).get("uncached_plus_output")
                                        for k in ("direct","delegated"))]
    results = dict(pairs=len(measured), missing=len(rows)-len(measured),
                   rejected=sum(not r["accepted"] for r in measured))
    if not measured:
        return results
    for arm in ("direct","delegated"):
        results[arm] = {}
        for key in ("uncached_plus_output","seconds","tool_calls"):
            values = [r[arm].get(key) for r in measured]
            if None not in values:
                results[arm][key] = round(sum(values),3)
    if not comparable:
        return results
    before = results["direct"]["uncached_plus_output"]
    after = results["delegated"]["uncached_plus_output"]
    # Keep actual arm totals; a failed handoff can lose tokens but never earn savings.
    penalty=sum(max(0,r["direct"]["uncached_plus_output"]-r["delegated"]["uncached_plus_output"])
                for r in measured if not r["accepted"])
    results["observed_saved_pct"] = round(100*(1-(after+penalty)/before),2)
    # A warm start for one arm can reverse the conclusion. Sum adjusted
    # counts per pair before taking the ratio. Never impute missing history.
    from .lean_compare import normalized_pair
    adjusted = [normalized_pair(r["direct"], r["delegated"]) for r in measured]
    usable = [p for p in adjusted if p]
    if usable:
        a, b = map(sum, zip(*usable))
        penalty=sum(max(0,p[0]-p[1]) for r,p in zip(measured,adjusted) if p and not r["accepted"])
        results["equal_start"] = dict(pairs=len(usable), direct=a, delegated=b,
            saved_pct=round(100*(1-(b+penalty)/a),2),
            reversed=sum((r["direct"]["uncached_plus_output"]-r["delegated"]["uncached_plus_output"])
                         * (p[0]-p[1]) < 0 for r,p in zip(measured,adjusted) if p))
    return results


def routing_stats(root):
    """Walk forward in ledger order. Only score a choice if both arms were measured."""
    records,invalid=_ledger(root)
    interrupted=[r for r in records.values() if r.get("controller")=="NO_SUMMARY"]
    history=list(_history(root,{k:r for k,r in records.items() if r.get("controller")!="NO_SUMMARY"}))
    trials=[]
    buckets={}
    reasons = Counter()
    for row in history:
        scope, mode = row["scope"], row["mode"]
        if row.get("independent"):
            reasons["independent"]+=1
            continue
        if mode not in _modes(scope):
            reasons["unsupported_mode"] += 1
            continue
        past = buckets.setdefault(scope, {})
        features = row.get("features")
        if not features:
            reasons["missing_features"] += 1
        elif _short(scope,features):
            reasons["short_local"] += 1
        else:
            fallback = "DIRECT" if scope == "one" else _modes(scope)[0]
            plan, neighbors = _select(scope, features, past, fallback)
            if not neighbors:
                reasons["no_match"] += 1
            elif plan["evaluated_mode"] != mode:
                reasons["unobserved_mode"] += 1
            else:
                trials.append((row,neighbors))
        past[mode] = past.get(mode, [])[-11:] + [row]
    sweep=[]
    for floor in (.05,.15,.25):
        delegated=rejected=0
        saved=0
        choices=[]
        for row,neighbors in trials:
            plan=_policy(neighbors,row["mode"],floor)
            choices.append((row,plan["route"]!="DIRECT"))
            if plan["route"]!="DIRECT":
                delegated+=1
                rejected+=int(not row["accepted"])
                saved+=_gain(row)
        sweep.append(dict(floor_pct=round(100*floor),delegated=delegated,quality_misses=rejected,
                          weighted_shadow=_weighted_shadow(choices,saved),
                          mean_saved_pct=round(saved*100/len(trials),2) if trials else None))
    by_stage = {}
    for row in history:
        by_stage.setdefault(row.get("stage","candidate"),[]).append(row)
    return dict(invalid_records=invalid,by_stage={name:paired_cost(rows) for name,rows in by_stage.items()},
                interrupted=paired_cost(interrupted,comparable=False),
                comparisons=len(history),forward_matches=len(trials),unscored=len(history)-len(trials),
                paired=paired_cost(history), unscored_reasons=dict(reasons), calibration="observational only",thresholds=sweep)


def _applied(folder, report):
    if not report.get("review_id") or not report.get("ctest"):
        return False
    plan = report["ctest"]
    for path in folder.glob("apply-*.json"):
        row = read_json(path)
        check = row.get("check",{})
        if (row.get("status") == "APPLIED" and row.get("review_id") == report["review_id"]
                and row.get("ctest") == plan and "CMakeLists.txt" in row.get("files",[])
                and check.get("status") == "PASS" and check.get("exit_code") == 0
                and check.get("ctest_passed") == [plan["after"],plan["target"]]):
            return True
    return False


def controller_state(summary, delivery):
    if not isinstance(summary,dict) or not isinstance(delivery,dict):
        raise ValueError("invalid controller evidence")
    state = summary.get("status","NO_SUMMARY")
    if delivery.get("status")=="BLOCKED" and state not in ("BLOCKED","FAILED","NO_SUMMARY","NO_FINDING"):
        return "DELIVERY_BLOCKED"
    return state


def learn(root, run_id, direct, delegated, result, accepted, *, takeover=False):
    """The operator confirms both arms shared a brief and reports cross-check outcome."""
    if not re.fullmatch(r"run-[\w-]+",run_id) or type(accepted) is not bool:
        raise ValueError("invalid comparison label")
    folder = root/run_id
    from .lean_submit import receipt
    job = read_json(folder/"request.json")["job"]
    if "baseline_test" not in job or not job.get("baseline_test"):
        raise ValueError("only submit jobs with original regression are eligible")
    summary = read_json(folder/"summary.json",{})
    if UUID(direct)==UUID(delegated):
        raise ValueError("distinct threads required")
    if accepted and takeover:
        raise ValueError("takeover cannot count as accepted")
    state = controller_state(summary,read_json(folder/"delivery.json",{}))
    if state in ("FAILED","BLOCKED","NO_FINDING","DELIVERY_BLOCKED","NO_SUMMARY"):
        if accepted:
            raise ValueError("incomplete or blocked controller run")
        report = dict(mode=job.get("mode","TEAM"),status=state)
    else:
        report = receipt(folder,summary)
        if report["status"] != "CHECK_EXIT_ZERO":
            raise ValueError("incomplete controller run")
    if accepted and job.get("ctest") and not _applied(folder, report):
        raise ValueError("missing approved project application and named CTest results")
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
                                             "uncached_plus_output","seconds","first_uncached_input","tool_calls")}
    row = dict(scope=scope,mode=report["mode"],accepted=accepted,features=job_profile(job),
               stage="project_ctest" if job.get("ctest") else "candidate",
               outcome="accepted" if accepted else ("takeover" if takeover else "rejected"),
               controller=report["status"],attempts=summary.get("attempts"),repairs=summary.get("repairs"),
               direct=counters(a),delegated=counters(b),pair=pair)
    if state != "NO_SUMMARY":
        from .lean_compare import equal_start
        row.update(saved=1-b["uncached_plus_output"]/a["uncached_plus_output"],
                   time_ratio=b["seconds"]/a["seconds"])
        adjusted = equal_start(a,b)
        if adjusted is not None:
            row["equal_start_saved"]=adjusted
    if job.get("economy",{}).get("reason")=="independent gate required":
        row["independent"]=True
    if not _eligible(dict(row,sequence=0)):
        raise ValueError("invalid comparison evidence")
    path = root/"economy.json"
    with path_lock(path):
        rows = read_json(path,{})
        if run_id in rows:
            if rows[run_id]["pair"] != pair:
                raise ValueError("run already paired")
            # Don't leak a later completed verdict into earlier forward trials.
            if rows[run_id].get("controller")=="NO_SUMMARY" and state!="NO_SUMMARY":
                row["sequence"] = max(r["sequence"] for r in rows.values())+1
            else:
                row["sequence"] = rows[run_id]["sequence"]
        else:
            if any(r["pair"]==pair for r in rows.values()):
                raise ValueError("duplicate comparison")
            row["sequence"] = max((r["sequence"] for r in rows.values()),default=0)+1
        rows[run_id] = row
        atomic_write_json(path,rows)
    return dict(scope=row["scope"],mode=row["mode"],accepted=accepted)

def blocked_category(reason):
    text = str(reason).lower()
    for kind, labels in (
        ("contention", ("native lanes busy", "timed out waiting for a file lock")),
        ("check_environment", ("check command unavailable",)),
        ("dispute", ("dispute", "unresolved", "blind derivations")),
        ("route", ("available route", "routes unavailable", "cooldown")),
        ("truncated", ("truncat",)),
        ("budget", ("budget", "request cap")),
        ("uncertain", ("uncertain","checkpoint")),
        ("timeout", ("timeout","timed out")),
        ("scope", ("edit range","invalid path")),
        ("review", ("review",)),
        ("cli", ("native cli",)),
    ):
        if any(word in text for word in labels):
            return kind
    return "other"


def _controller_mode(folder, decisions=None):
    # Early summaries have no mode. Bound the local manifest read and keep
    # missing or unfamiliar metadata out of the native TEAM default.
    path = folder / "request.json"
    try:
        if path.stat().st_size > 1024 * 1024:
            return "UNKNOWN"
        job = read_json(path)["job"]
        if not isinstance(job, dict) or not job:
            return "UNKNOWN"
        if job.get("harness") not in ("native", "doubao"):
            return "NON_NATIVE"
        mode = job.get("mode", "TEAM")
        plan = job.get("economy")
        if decisions is not None and isinstance(plan, dict):
            origin, stage = plan.get("selection"), plan.get("stage")
            recommended = plan.get("route")
            alternative = plan.get("shadow")
            if (origin in ("auto", "manual") and stage in ("candidate", "project_ctest")
                    and recommended in ("DIRECT", "SINGLE", "TEAM", "MIXED")
                    and mode in ("SINGLE", "TEAM", "MIXED", "RESOLVE")
                    and mode == plan.get("selected") and (origin != "auto" or mode == recommended)
                    and isinstance(alternative, dict)
                    and alternative.get("route") in ("DIRECT", "SINGLE", "TEAM", "MIXED")):
                decisions[(stage, origin, recommended, mode, alternative["route"])] += 1
        return mode if mode in ("TEAM", "SINGLE", "MIXED", "RESOLVE") else "UNKNOWN"
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return "UNKNOWN"


def _controller_outcome(state, repairs):
    if state in ("BLOCKED", "DELIVERY_BLOCKED"):
        return "blocked"
    if state == "FAILED":
        return "failed"
    if state == "CHECK_EXIT_ZERO" and type(repairs) is int and repairs >= 0:
        return "repaired_check_ok" if repairs else "first_check_ok"
    return "unknown"


def run_stats(root):
    """Local controller outcomes only. Operator verdicts stay in comparisons."""
    by_mode = {}
    decisions = Counter()
    statuses, blocks, outcomes = Counter(),Counter(),Counter()
    attempts = missing = 0
    for folder in root.glob("run-*"):
        if not folder.is_dir() or not any((folder/f).is_file() for f in ("request.json","summary.json","delivery.json")):
            continue
        counts = by_mode.setdefault(_controller_mode(folder, decisions), Counter())
        try:
            row = read_json(folder/"summary.json",{})
            delivery = read_json(folder/"delivery.json",{})
            state = controller_state(row,delivery)
            if state in ("BLOCKED","DELIVERY_BLOCKED"):
                blocks[blocked_category((delivery if state=="DELIVERY_BLOCKED" else row).get("reason"))]+=1
            if type(row.get("attempts")) is int:
                attempts+=row["attempts"]
            else:
                missing+=1
            statuses[state if state in ("CHECK_EXIT_ZERO","BLOCKED","DELIVERY_BLOCKED","FAILED",
                      "CANDIDATE","NO_FINDING","NO_SUMMARY","PLAN_REQUIRED","QUESTION") else "OTHER"]+=1
            counts[_controller_outcome(state, row.get("repairs"))] += 1
        except (OSError,ValueError,TypeError,RecursionError):
            statuses["UNREADABLE"]+=1
            counts["unknown"] += 1
    for row in _ledger(root)[0].values():
        outcomes[row.get("outcome","accepted" if row["accepted"] else "rejected")]+=1
    return dict(runs=sum(statuses.values()),statuses=dict(statuses),blocked=dict(blocks),
                decisions=[dict(stage=k[0],selection=k[1],recommended=k[2],selected=k[3],shadow=k[4],runs=n)
                           for k,n in sorted(decisions.items())],
                unclassified_runs=sum(statuses.values())-sum(decisions.values()),
                controller_by_mode={mode:dict(counts) for mode,counts in by_mode.items()},
                attempts_recorded=attempts,unknown_attempt_counts=missing,comparisons=dict(outcomes))

def shadow(spec, selected):
    """Explain-only alternative. Never launches, changes the cap or reads source files."""
    if spec.get("independent"):
        return dict(route="TEAM", reason="independent check required")
    if not spec.get("regression"):
        return dict(route=selected, reason="no regression for single worker")
    goal=spec["goal"]
    features=profile(goal,0,False,False)
    if features["risk"]:
        if str(spec.get("test","")).endswith(".py"):
            return dict(route="DIRECT", reason="independent Python gate unavailable")
        return dict(route="TEAM",reason="interface, concurrency or numeric risk")
    if features["family"]=="mechanical" and len(spec.get("sources",[]))+len(spec.get("headers",[]))>1:
        return dict(route="SINGLE",reason="mechanical with regression")
    return dict(route=selected, reason="no additional signal")
