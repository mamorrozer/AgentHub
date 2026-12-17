"""Aggregate tagged phase observations. Read only tool type and tag, never export the message."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

here=Path(__file__).resolve().parent
phases="plan locate implement test review repair takeover apply retest report unknown".split()
paths={}
for path in Path(sys.argv[1]).glob("rollout-*.jsonl"):
    with path.open("rb") as stream:
        agent=json.loads(next(stream))["payload"].get("agent_path") or ""
    if re.match(r"^/root/[bcd]_",agent):
        paths[hashlib.sha256(path.read_bytes()).hexdigest()]=path


def tool_counts(segment):
    calls=Counter()
    for line in paths[segment["archive_sha256"]].read_bytes().splitlines():
        data=json.loads(line)["payload"]
        if data.get("type") in ("function_call","custom_tool_call"):
            tag=re.search(r"(?m)^//\s*phase=(\w+)",data.get("input","")[:180])
            calls[tag[1] if tag and tag[1] in phases else "unknown"]+=1
    assert sum(calls.values())==segment["total"]["tool_calls"]
    return calls


def collect(rows,arm):
    result={}
    segments=[s for row in rows for s in row[arm]["segments"]]
    for s in segments:
        calls=tool_counts(s)
        for name,info in s["phases"].items():
            if info or calls[name]:
                stats=result.setdefault(name,Counter())
                stats["tool_calls"]+=calls[name]
                if info:
                    stats.update(info)
                    stats["uncached_input"]+=info["input_tokens"]-info["cached_input_tokens"]
    for key in ("input_tokens","cached_input_tokens","output_tokens","uncached_input","uncached_plus_output","tool_calls"):
        assert sum(s[key] for s in result.values())==sum(s["total"][key] for s in segments)
    return result


out={}
for label in "bcd":
    rows=json.loads((here.parent/f"r19{label}-economy/raw.json").read_bytes())["rows"]
    out[label]={arm:collect(rows.values(),arm) for arm in "dw"}
    if label=="c":
        original=[v for k,v in rows.items() if k not in ("nms","ipv6")]
        out["c_original"]={arm:collect(original,arm) for arm in "dw"}
print(json.dumps(out,indent=2))
