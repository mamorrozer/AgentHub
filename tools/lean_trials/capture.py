"""Read the local, frozen R19 experiment and single-turn Codex counters. No network."""
import hashlib
import json
from pathlib import Path
import sys

from agenthub_orchestration import lean_meter
from agenthub_orchestration.lean_submit import receipt
from .thread_meter import extract


def read(p):
    return json.loads(p.read_bytes())


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def gather(root, sessions, prefix=""):
    cases = read(root/"cases.json")
    ids = {f"/root/{prefix}{n}_{arm}" for n in cases for arm in ("d","w")}
    threads = {}
    for path in sessions.glob("rollout-*.jsonl"):
        with path.open("rb") as stream:
            agent = json.loads(next(stream))["payload"].get("agent_path")
        if agent in ids or (agent and agent.endswith("_finish") and agent[:-7] in ids):
            if agent in threads:
                raise ValueError(f"multiple threads for {agent}")
            threads[agent] = path
    if not ids.issubset(threads):
        raise ValueError("missing threads")
    rows = {}
    for name, case in cases.items():
        base = root/name/"base"
        if any(digest(base/k)!=v for k,v in case["baseline"].items()):
            raise ValueError("baseline drift")
        oracle, = (root/name/"private").glob("oracle.*")
        if digest(oracle)!=case["oracle"]:
            raise ValueError("oracle drift")
        rows[name] = {}
        for arm in ("d","w"):
            folder = root/name/arm
            logs = root/name/("logs-"+arm)
            segments = []
            for suffix in ("","_finish"):
                session=threads.get(f"/root/{prefix}{name}_{arm}"+suffix)
                if session:
                    missing = (prefix=="d_" and arm=="w" and not suffix and
                               (logs/"interruption.json").is_file())
                    thread=extract(session,missing_end=missing)
                    thread["archive_sha256"]=digest(session)
                    segments.append(thread)
            timeline = [json.loads(line) for line in (logs/"timeline.jsonl").read_bytes().splitlines()]
            verified = read(logs/"verified.json") if (logs/"verified.json").exists() else None
            if verified and any(digest(folder/k)!=v for k,v in verified.items()):
                raise ValueError("final candidate changed")
            row = dict(segments=segments,timeline=timeline,verified=verified,
                       logs={p.name:digest(p) for p in logs.glob("*.log")})
            rows[name][arm] = row
            if arm=="d":
                continue
            sent = list(logs.glob("send-*.json"))
            if len(sent)==1:
                run = Path.home()/".agenthub-lean"/read(sent[0])["run"]
            else:
                if sent or not segments[0]["interrupted"]:
                    raise ValueError("unexpected dispatch count")
                run = Path.home()/".agenthub-lean"/read(logs/"interruption.json")["run"]
            req = read(run/"request.json")
            job = req["job"]
            if any(k not in case["baseline"] or (base/k).read_bytes()!=v.encode()
                   for k,v in job["inputs"].items()):
                raise ValueError("unexpected worker input")
            if prefix == "d_":
                config = read(base/"private/gates.json")
                local = {k:(base/k).read_bytes().decode() for k in config["files"]}
                if (job["local_files"] != local or job["local_checks"] != config["checks"]
                        or any(k.startswith("private/") for k in job["inputs"])):
                    raise ValueError("private gate separation or identity mismatch")
            handoffs = []
            for file in sorted(logs.glob("apply-*.json")):
                event = read(file)
                check = event.get("check",{})
                if "log" in check and digest(Path(check.pop("log")))!=check["sha256"]:
                    raise ValueError("apply log changed")
                handoffs.append(event)
            attempts = read(run/"attempts.json") if (run/"attempts.json").exists() else []
            totals = lean_meter.measure(run)
            for worker, attempt in zip(totals["workers"], attempts, strict=True):
                worker.pop("ticket")
                worker.update({k:attempt.get(k) for k in ("role","round","seconds","queue_seconds","tools")})
            if job["goal"]!=case["brief"]["goal"] or not job["external_verification"]:
                raise ValueError("trial mismatch")
            report = (receipt(run,read(run/"summary.json")) if (run/"summary.json").exists()
                      else dict(status="UNKNOWN"))
            if any(h["run"]!=run.name or h["review_id"]!=report.get("review_id") for h in handoffs):
                raise ValueError("review mismatch")
            candidate = read(run/"module-evidence.json")["sha256"] if report.get("review_id") else None
            if handoffs and handoffs[-1]["status"]=="APPLIED" and verified!=candidate:
                raise ValueError("handoff mismatch")
            row.update(route=job["economy"],limit=req["limit"],worker=totals,handoffs=handoffs,
                       candidate=candidate,receipt={k:report.get(k) for k in
                        ("status","review_id","sum_seconds","repairs","attempts","fix_proof","review_scope")})
            if prefix == "d_":
                row["receipt"]["passed_checks"] = report.get("passed_checks")
                row["checksums"] = {p.name:digest(p) for p in run.glob("verify-*.json")}
    schema = {"c_":"r19-paired-extended-1", "d_":"r19-paired-medium-1"}.get(prefix,"r19-paired-1")
    return dict(schema=schema,cases=cases,rows=rows)


if __name__=="__main__":
    print(json.dumps(gather(Path(sys.argv[1]),Path(sys.argv[2]),*sys.argv[3:]),indent=2))
