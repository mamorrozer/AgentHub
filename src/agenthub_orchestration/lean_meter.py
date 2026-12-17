"""Offline accounting. All costs use the supplied common currency.

Example --usage JSON (all measurements optional, run_id is mandatory):
{"run_id":"run-123","currency":"CNY","accepted":true,"summary_tokens":50,
 "planning":{"input_tokens":100,"output_tokens":20,"cost":0.1},
 "acceptance":{"input_tokens":90,"output_tokens":30,"cost":0.2},
 "workers":{"ticket-id":{"input_tokens":0,"output_tokens":0,"cost":0}}}

Include all attempts, even failures. Count summary tokens inside phase inputs.
One run is one task. No billing rates or inferred token estimates are used.
"""
import argparse
import hashlib
from decimal import Decimal
import json
import math
from pathlib import Path

from agenthub_workers.storage import atomic_write_json, path_lock, read_json
from agenthub_orchestration.lean_economy import controller_state


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _tokens(n):
    if n is not None and (type(n) is not int or n < 0):
        raise ValueError("expected a nonnegative token count")
    return n


def _record(data, currency):
    if not isinstance(data, dict) or data.get("currency", currency) != currency:
        raise ValueError("invalid measurement or currency mismatch")
    cost = data.get("cost")
    if cost is not None and (type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0):
        raise ValueError("invalid cost")
    return dict(input_tokens=_tokens(data.get("input_tokens", data.get("prompt_tokens"))),
                output_tokens=_tokens(data.get("output_tokens", data.get("completion_tokens"))),
                cost=cost)


def _total(rows):
    values = [row[key] for row in rows for key in ("input_tokens", "output_tokens")]
    return sum(values) if None not in values else None


def handoff(folder, events, status):
    """Observation only. Never authorizes replay or attests to a candidate."""
    last = events[-1] if events else {}
    checkpoint = read_json(folder/"native.json", {})
    returned = bool(events and (folder/f"return-{len(events)-1}.json").is_file())
    budget = read_json(folder/"budget.json", {})
    action = "INSPECT"
    if any(e.get("status") in ("started","timeout") for e in events):
        action = "VALIDATE_RETURN" if returned and last.get("status")=="started" else "UNKNOWN_HOLD"
    elif status == "NO_SUMMARY" and (returned or checkpoint):
        action = "VALIDATE_CHECKPOINT"
    elif status == "CHECK_EXIT_ZERO":
        action = "CHECK_DELIVERY_AND_REVIEW"
    return dict(action=action, phase=checkpoint.get("phase"), round=last.get("round"),
                ticket=last.get("ticket"), role=last.get("role"), returned=returned,
                consumed=budget.get("consumed"), reserved=budget.get("reserved"),
                limit=budget.get("max_launches"))


def _persist(path, report):
    with path_lock(path):
        if path.is_file():
            previous = _read(path)
            if previous == report:
                return
            key = hashlib.sha256(path.read_bytes()).hexdigest()
            atomic_write_json(path.with_name(f"prior-{path.stem}-{key}.json"), previous)
        atomic_write_json(path, report)


def measure(folder, usage=None):
    folder = Path(folder).resolve()
    if usage is not None and usage.get("run_id") != folder.name:
        raise ValueError("usage run_id must match directory")
    usage = usage or {}
    path = folder / "summary.json"
    if not path.exists() and not (folder/"request.json").is_file():
        raise FileNotFoundError(path)
    summary = _read(path) if path.exists() else {}
    delivery = folder / "delivery.json"
    state = controller_state(summary,_read(delivery) if delivery.exists() else {})
    events_path = folder / "attempts.json"
    events = _read(events_path) if events_path.exists() else []
    complete = (state != "NO_SUMMARY" and type(summary.get("attempts")) is int
                and summary["attempts"] == len(events))
    currency = usage.get("currency")
    if currency is not None and (not isinstance(currency, str) or not currency.strip()):
        raise ValueError("invalid currency")
    planning = _record(usage.get("planning", {}), currency)
    acceptance = _record(usage.get("acceptance", {}), currency)
    extra = dict(usage.get("workers", {}))
    seen, workers = set(), []
    for index, event in enumerate(events):
        ticket = event.get("ticket")
        if ticket and event.get("status")=="started" and "cli_ms" not in event:
            progress = read_json(folder/f"progress-{index}.json", {})
            if progress.get("ticket")==ticket:
                event = dict(event,cli_ms=progress["cli_ms"])
        if ticket is None:
            complete = False
        elif ticket in seen:
            raise ValueError("duplicate attempt ticket")
        seen.add(ticket)
        raw = {**(event.get("usage") or {}), **extra.pop(ticket, {})}
        if "cli_ms" in event:
            from .lean_cli import MARKS
            marks = event["cli_ms"]
            if (not isinstance(marks,dict) or set(marks) not in (set(MARKS),set(MARKS)-{"max_tool_gap"})
                    or any(v is not None and (type(v) is not int or v<0) for v in marks.values())):
                raise ValueError("invalid CLI timeline")
            for chain in (MARKS[:5],("created","first_event","result","drained"),
                          ("created","exit_observed","drained"),("last_tool","drained")):
                values=[marks[k] for k in chain if marks[k] is not None]
                if values!=sorted(values):
                    raise ValueError("unordered CLI timeline")
        workers.append(dict(ticket=ticket, route=event.get("route"), status=event.get("status"),
                            **({"cli_ms":event["cli_ms"]} if "cli_ms" in event else {}),
                            **_record(raw, currency)))
    if extra:
        raise ValueError("unmatched worker ticket")
    rows = [planning, acceptance, *workers]
    cost = None
    if complete and currency and all(r["cost"] is not None for r in rows):
        cost = float(sum(Decimal(str(r["cost"])) for r in rows))
    accepted = usage.get("accepted")
    if accepted is not None and type(accepted) is not bool:
        raise ValueError("expected boolean accepted")
    if state not in ("CANDIDATE", "CHECK_EXIT_ZERO", "CANDIDATE_READY", "COMPLETED", "PASSED"):
        accepted = False
    return dict(run_id=folder.name, status=state, accepted=accepted,
                handoff=handoff(folder,events,state),
                planning=planning, acceptance=acceptance,
                summary_tokens=_tokens(usage.get("summary_tokens")),
                attempts_complete=complete, workers=workers,
                worker_tokens=_total(workers) if complete else None,
                total_tokens=_total(rows) if complete else None, currency=currency,
                total_cost=cost, cost_per_success=cost if accepted else None)


def count_summary(folder):
    """Count the exact stdout body only when a local verified encoder is cached."""
    import hashlib
    import os
    import subprocess
    encoder_python = os.environ.get("AGENTHUB_TOKEN_PYTHON")
    cache = Path.home()/".agenthub-lean"
    vocab = cache/"o200k_base.tiktoken"
    line = folder/"last-response.txt"
    if not encoder_python or not line.is_file() or not vocab.is_file():
        return None
    try:
        if hashlib.sha256(vocab.read_bytes()).hexdigest() != "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d":
            return None
        # Force tiktoken to load only the local verified vocabulary.
        script = ("import sys,tiktoken,tiktoken.load as loader;"
                  "loader.read_file_cached=lambda *a,**kw:open(sys.argv[1],'rb').read();"
                  "print(len(tiktoken.get_encoding('o200k_base').encode_ordinary(sys.stdin.buffer.read().decode())))")
        proc = subprocess.run([encoder_python,"-I","-c",script,str(vocab)],
                              input=line.read_bytes(), capture_output=True, timeout=8)
        return int(proc.stdout) if proc.returncode == 0 else None
    except (ValueError,OSError,subprocess.TimeoutExpired):
        return None

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--usage", type=Path)
    parser.add_argument("--codex-window", type=int, help="current thread seconds either side, observational only")
    parser.add_argument("--project-result", type=Path, help="leader closeout JSON, run in project root")
    args = parser.parse_args(argv)
    report = measure(args.folder, _read(args.usage) if args.usage else None)
    if any((w.get("route") or "").startswith(("doubao/","wb-cn/","wb-intl/")) for w in report["workers"]):
        events = _read(args.folder / "attempts.json")
        report["native"] = dict(unit="CLI launches, not internal API calls",
                                cli_launches=len(events), tool_calls=sum(
                                    sum(e.get("tools", {}).values()) for e in events))
        for worker, event in zip(report["workers"], events):
            worker.update(role=event.get("role"), seconds=event.get("seconds"),
                          tools=event.get("tools", {}))
    if report["summary_tokens"] is None:
        report["summary_tokens"] = count_summary(args.folder)
    if args.codex_window is not None:
        from .lean_counters import observe
        report["observations"] = observe(args.folder, args.codex_window)
    if args.project_result:
        from .lean_result import closeout
        report["project"] = closeout(_read(args.project_result), Path.cwd())
        _persist(args.folder / "project-result.json", report)
    _persist(args.folder / "meter.json", report)
    report["attempts"] = len(report.pop("workers"))
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
