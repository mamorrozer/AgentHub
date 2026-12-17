"""Recompute phase-independent indicators from archived R19B/C observations."""
import json
from pathlib import Path

here = Path(__file__).resolve().parent
read = lambda p: json.loads(p.read_bytes())
data = read(here/"raw.json")
current = read(here/"report.json")
old = read(here.parent/"r19b-economy/raw.json")
assert all(data["cases"][n] == v for n,v in old["cases"].items())


def metrics(dataset,names,arm,first_only=False):
    threads = [t for n in names for t in dataset["rows"][n][arm]["segments"][:1 if first_only else None]]
    total = {k:sum(t["total"][k] for t in threads)
             for k in ("input_tokens","cached_input_tokens","uncached_input","output_tokens",
                       "uncached_plus_output","tool_calls","seconds")}
    total["seconds"] = round(total["seconds"],3)
    total["first_input"] = sum(dataset["rows"][n][arm]["segments"][0]["total"]["first_uncached_input"] for n in names)
    total["later_uncached_input"] = total["uncached_input"] - total["first_input"]
    total["after_initial_input"] = total["later_uncached_input"] + total["output_tokens"]
    return total


def aggregate(dataset,names,first_only=False):
    return {a:metrics(dataset,names,a,first_only) for a in ("d","w")}


names = list(old["cases"])
for label, dataset, subset, first_only in (
    ("R19B", old, names, False), ("R19C",data,names,False),
    ("C_first_attempts_only",data,names,True), ("larger",data,["nms","ipv6"],False),
    ("all",data,list(data["cases"]),False)):
    print(label,aggregate(dataset,subset,first_only))

for n,arms in data["rows"].items():
    w=arms["w"]
    print(n, w["worker"]["run_id"], len(w["worker"]["workers"]),w["receipt"]["sum_seconds"],
          current["results"][n]["equal_start_saved_pct"])
