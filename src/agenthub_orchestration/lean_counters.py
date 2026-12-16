"""Optional, local, current-thread counter observations. Never collect chat text."""
import datetime
import json
import os
from pathlib import Path
import re


def windows(lines, start, finish, seconds):
    keys = ("input_tokens", "cached_input_tokens", "output_tokens")
    groups = {"before_dispatch": [], "during_worker": [], "after_return": []}
    for line in lines:
        if b'"type":"token_count"' not in line[:140]:
            continue
        try:
            row = json.loads(line)
            if row["type"] != "event_msg" or row["payload"]["type"] != "token_count":
                continue
            when = datetime.datetime.fromisoformat(row["timestamp"]).timestamp()
            if not start-seconds <= when <= finish+seconds:
                continue
            info = row["payload"]["info"]
            usage = info["last_token_usage"]
            if not all(type(usage[k]) is int and usage[k] >= 0 for k in keys):
                continue
            group = "before_dispatch" if when < start else "during_worker" if when < finish else "after_return"
            groups[group].append(tuple(usage[k] for k in keys))
        except (ValueError, KeyError, TypeError):
            continue
    return {name: dict(samples=len(rows), **{k:sum(r[i] for r in rows) for i,k in enumerate(keys)})
            if rows else None for name, rows in groups.items()}


def observe(folder, seconds):
    thread = os.environ.get("CODEX_THREAD_ID", "")
    if not re.fullmatch("[0-9a-fA-F-]{36}",thread) or not 1 <= seconds <= 300:
        raise ValueError("current Codex thread and 1..300 second window required")
    source = next((Path.home()/".codex/sessions").rglob("*"+thread+".jsonl"),None)
    if not source:
        raise ValueError("current thread counters unavailable")
    with source.open("rb") as lines:
        return windows(lines,(folder/"request.json").stat().st_mtime,
                       (folder/"summary.json").stat().st_mtime,seconds)
