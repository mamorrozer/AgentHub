"""Measure a dedicated, finished Codex thread without exporting prompts or responses."""
import json
from pathlib import Path
from uuid import UUID

KEYS = ("input_tokens", "cached_input_tokens", "output_tokens")


def measure(lines):
    first = latest = started = complete = None
    samples = tool_calls = 0
    for raw in lines:
        if started and not complete and b'"type":"response_item"' in raw[:100]:
            # Count lead tools, including repeated status calls, without
            # collecting tool arguments, output, text or conversation IDs.
            if b'"function_call"' in raw[:240] or b'"custom_tool_call"' in raw[:240]:
                kind = json.loads(raw)["payload"]["type"]
                tool_calls += int(kind in ("function_call", "custom_tool_call"))
            continue
        if b'"type":"event_msg"' not in raw[:100]:
            continue
        row = json.loads(raw)
        event = row["payload"]
        kind = event["type"]
        if kind == "task_started":
            if started is not None:
                raise ValueError("use a dedicated single-turn thread")
            started = event["turn_id"]
        elif kind == "task_complete" and started and event["turn_id"] == started:
            complete = event
        elif kind == "token_count" and event.get("info") and not complete:
            usage = event["info"]["total_token_usage"]
            if not started or any(type(usage[k]) is not int or usage[k] < 0 or
                                  (latest and usage[k] < latest[k]) for k in KEYS):
                raise ValueError("invalid or reset counters")
            if usage["cached_input_tokens"] > usage["input_tokens"]:
                raise ValueError("invalid cache")
            if first is None:
                if any(usage[k] != event["info"]["last_token_usage"][k] for k in KEYS):
                    raise ValueError("missing start of counter history")
                first = usage
            latest = usage
            samples += 1
    if not complete or not latest:
        raise ValueError("incomplete task or missing counters")
    uncached = latest["input_tokens"] - latest["cached_input_tokens"]
    return dict({k:latest[k] for k in KEYS}, seconds=complete["duration_ms"]/1000,
                samples=samples, tool_calls=tool_calls, uncached_input=uncached, uncached_plus_output=uncached+latest["output_tokens"],
                first_uncached_input=first["input_tokens"]-first["cached_input_tokens"])


def session(thread):
    path, = (Path.home()/".codex/sessions").rglob("*-"+str(UUID(thread))+".jsonl")
    with path.open("rb") as stream:
        return measure(stream)


def normalized_pair(direct, team):
    """Sensitivity only. Charge both arms the larger first uncached input."""
    a,b=direct.get("first_uncached_input"),team.get("first_uncached_input")
    if a is None or b is None:
        return None
    common=max(a,b)
    return direct["uncached_plus_output"]-a+common, team["uncached_plus_output"]-b+common


def equal_start(direct, team):
    costs = normalized_pair(direct, team)
    if costs and costs[0]:
        return 1-costs[1]/costs[0]


def compare(direct, team):
    result = {}
    for key in ("uncached_plus_output", "input_tokens", "output_tokens", "seconds"):
        if direct[key]:
            result[key] = round(100*(1-team[key]/direct[key]), 2)
    if direct.get("tool_calls") and "tool_calls" in team:
        result["tool_calls"] = round(100*(1-team["tool_calls"]/direct["tool_calls"]),2)
    adjusted=equal_start(direct,team)
    return dict(direct=direct, delegated=team, reduction_percent=result, billed_quota=None,
                equal_start_saved_pct=None if adjusted is None else round(100*adjusted,2))


def main(argv):
    import argparse
    parser = argparse.ArgumentParser(description="Compare two dedicated completed local threads")
    parser.add_argument("direct")
    parser.add_argument("delegated")
    label = parser.add_mutually_exclusive_group()
    label.add_argument("--accepted-run")
    label.add_argument("--rejected-run")
    label.add_argument("--takeover-run")
    args = parser.parse_args(argv)
    try:
        if UUID(args.direct) == UUID(args.delegated):
            raise ValueError("distinct threads required")
        result = compare(session(args.direct), session(args.delegated))
        if args.accepted_run or args.rejected_run or args.takeover_run:
            from .lean_economy import learn
            result["learned"] = learn(Path.home()/".agenthub-lean",args.accepted_run or args.rejected_run or args.takeover_run,
                                      args.direct,args.delegated,result,bool(args.accepted_run),takeover=bool(args.takeover_run))
        print(json.dumps(result,indent=2))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    return 0
