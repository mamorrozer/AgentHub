"""Extract numeric single-turn samples, then reconcile totals with lean_compare."""
from datetime import datetime
import json
import re

from agenthub_orchestration.lean_compare import KEYS, measure

PHASES = ("plan","locate","implement","test","review","repair","takeover","apply","retest","report","unknown")


def elapsed(start, end):
    return round((datetime.fromisoformat(end)-datetime.fromisoformat(start)).total_seconds()*1000)


def extract(path, *, missing_end=False):
    lines = path.read_bytes().splitlines()
    aborted = any(json.loads(line)["payload"].get("type")=="turn_aborted" for line in lines)
    if missing_end:
        if any(json.loads(line)["payload"].get("type") in ("task_complete","turn_aborted") for line in lines):
            raise ValueError("unexpected terminal event on incomplete archive")
        aborted = True
    total = None if aborted else measure(lines)
    calls = starts = 0
    samples = []
    pending = []
    models = set()
    for raw in lines:
        event = json.loads(raw)
        data = event["payload"]
        if missing_end and event["type"]=="token_usage_record":
            # Use the per-response record stream exclusively. The final call
            # may have been written before its token_count mirror was emitted.
            data=dict(type="token_count",info=dict(last_token_usage=data["usage"],
                                                   total_token_usage=data["turn_token_usage"]))
            finish=event["timestamp"]
        elif missing_end and data.get("type")=="token_count":
            continue
        if event["type"] == "turn_context":
            models.add(data.get("model"))
        kind = data.get("type")
        if kind == "task_started":
            starts += 1
            start = previous = event["timestamp"]
        elif kind in ("task_complete","turn_aborted"):
            finish = event["timestamp"]
        elif kind in ("custom_tool_call","function_call"):
            calls += 1
            tag = re.search(r"(?m)^//\s*phase=(\w+)",data.get("input","")[:180])
            pending.append(tag[1] if tag and tag[1] in PHASES else "unknown")
        elif kind == "token_count" and data.get("info"):
            info = data["info"]
            phase = pending[0] if len(set(pending)) == 1 else "unknown"
            pending.clear()
            stamp = event["timestamp"]
            samples.append(dict(phase=phase,ms=elapsed(previous,stamp),
                                last={k:info["last_token_usage"][k] for k in KEYS},
                                cumulative={k:info["total_token_usage"][k] for k in KEYS}))
            if len(samples)>1 and samples[-1]["cumulative"]==samples[-2]["cumulative"]:
                # Terminal status refresh can repeat the last sample verbatim.
                if samples[-1]["last"] != samples[-2]["last"]:
                    raise ValueError("conflicting repeated observation")
                samples[-1]["repeat"]=True
            previous = stamp
    if starts!=1 or not samples:
        raise ValueError("expected single metered turn")
    if aborted:
        last=samples[-1]["cumulative"]
        first=samples[0]["last"]
        uncached=last["input_tokens"]-last["cached_input_tokens"]
        total=dict(**last,seconds=elapsed(start,finish)/1000, samples=len(samples),tool_calls=calls,
                   uncached_input=uncached,uncached_plus_output=uncached+last["output_tokens"],
                   first_uncached_input=first["input_tokens"]-first["cached_input_tokens"])
    if len(models) != 1 or None in models:
        raise ValueError("inconsistent leader model")
    if not aborted and not samples[-1].get("repeat") and samples[-1]["phase"]=="unknown":
        samples[-1]["phase"]="report"
    result = dict(interrupted=aborted,model=models.pop(),start=start,finish=finish,total=total,samples=samples)
    if missing_end:
        result["boundary"]="last_observed_usage_only"
    result["phases"] = reconcile(result)
    return result


def reconcile(row):
    running = dict.fromkeys(KEYS,0)
    stages = dict.fromkeys(PHASES)
    for i,sample in enumerate(row["samples"]):
        phase = sample["phase"]
        if phase not in stages or type(sample["ms"]) is not int or sample["ms"] < 0:
            raise ValueError("invalid stage")
        stats = stages[phase] or dict(ms=0,uncached_plus_output=0,**dict.fromkeys(KEYS,0))
        stages[phase]=stats
        stats["ms"]+=sample["ms"]
        if sample.get("repeat"):
            if not i or sample["cumulative"]!=running or sample["last"]!=row["samples"][i-1]["last"]:
                raise ValueError("invalid refresh")
            continue
        for key in KEYS:
            value=sample["last"][key]
            if type(value) is not int or value<0 or type(sample["cumulative"][key]) is not int:
                raise ValueError("invalid sample")
            running[key]+=value
            stats[key]+=value
        if running!=sample["cumulative"] or sample["last"]["cached_input_tokens"]>sample["last"]["input_tokens"]:
            raise ValueError("counter discontinuity")
        stats["uncached_plus_output"]=stats["input_tokens"]-stats["cached_input_tokens"]+stats["output_tokens"]
    total=row["total"]
    head=row["samples"][0]["last"]
    uncached=running["input_tokens"]-running["cached_input_tokens"]
    expected=dict(**running, uncached_input=uncached, samples=len(row["samples"]),
                  first_uncached_input=head["input_tokens"]-head["cached_input_tokens"],
                  uncached_plus_output=uncached+running["output_tokens"])
    if any(type(total[k]) is not int or total[k]!=v for k,v in expected.items()):
        raise ValueError("thread and samples disagree")
    ms=sum(s["ms"] for s in row["samples"])
    if abs(elapsed(row["start"],row["finish"])-total["seconds"]*1000)>1000 or ms>total["seconds"]*1000+1000:
        raise ValueError("time discrepancy")
    return stages
