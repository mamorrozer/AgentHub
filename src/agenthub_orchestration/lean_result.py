"""Local project closeout. Source deltas are measured, judgments are supplied by the leader."""
import json
import os
from pathlib import Path
import re
import subprocess


def turn_delta(lines):
    previous = baseline = started = latest = None
    keys = ("input_tokens", "cached_input_tokens", "output_tokens")
    for line in lines:
        if not any(t in line[:140] for t in (b'"task_started"', b'"token_count"')):
            continue
        try:
            row = json.loads(line)
            if row["type"] != "event_msg":
                continue
            payload = row["payload"]
            if payload["type"] == "task_started":
                baseline, started, latest = previous, row["timestamp"], None
            elif payload["type"] == "token_count":
                usage = payload["info"]["total_token_usage"]
                if all(type(usage[k]) is int and usage[k] >= 0 for k in keys):
                    previous, latest = usage, row["timestamp"]
        except (ValueError, KeyError, TypeError):
            continue
    if not (baseline and latest):
        return None
    change = {k: previous[k] - baseline[k] for k in keys}
    if min(change.values()) < 0 or change["cached_input_tokens"] > change["input_tokens"]:
        return None
    return dict(change, started=started, through=latest,
                uncached_input_tokens=change["input_tokens"] - change["cached_input_tokens"])


def snapshot():
    thread = os.environ.get("CODEX_THREAD_ID", "")
    if re.fullmatch("[0-9a-fA-F-]{36}", thread):
        try:
            for source in (Path.home()/".codex/sessions").rglob("*"+thread+".jsonl"):
                with source.open("rb") as lines:
                    return turn_delta(lines)
        except OSError:
            pass
    return None


def closeout(spec, root):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, timeout=15).decode("utf8")

    base = spec["base"]
    if not re.fullmatch("[0-9a-f]{7,64}", base):
        raise ValueError("expected base commit id")
    base = git("rev-parse", "--verify", base+"^{commit}").strip()
    head = git("rev-parse", "HEAD").strip()
    git("merge-base", "--is-ancestor", base, head)
    changed = set(git("diff", "--name-only", "-z", base, head).split("\0")) - {""}
    selected = spec["files"]
    if not isinstance(selected, list) or len(set(selected)) != len(selected) or set(selected) - changed:
        raise ValueError("list each meaningful committed path once")
    issues = spec["issues"]
    if not isinstance(issues, dict) or any(v is not None and
            (not isinstance(v, str) or not v.strip()) for v in issues.values()):
        raise ValueError("map each issue to fix evidence or null")
    tests = spec["tests"]
    if not isinstance(tests, dict):
        raise ValueError("expected named independent checks")
    checks = {}
    for name, (passed, total) in tests.items():
        if type(passed) is not int or type(total) is not int or not 0 <= passed <= total:
            raise ValueError("expected passed, total")
        checks[name] = dict(passed=passed, total=total, rate=passed/total if total else None)
    repro = spec["reproduce"]
    if repro is not None and (not isinstance(repro, str) or not repro.strip()):
        raise ValueError("expected reproduction command or null")
    return dict(base=base, head=head, meaningful_files=len(selected), files=selected,
                issues_found=len(issues), fixed=sum(v is not None for v in issues.values()),
                issues=issues, independent=checks, reproduce=repro,
                leader_reported="files, issues, independent, reproduce",
                current_codex_turn_snapshot=snapshot(), quota_percent=None)
