"""A04 — incremental result protocol for controller status/artifacts/summarize.

The controller is polled by the Leader.  Today each poll can replay the whole
log, which costs reasoning turns and bytes.  This module defines the compact
protocol the controller can adopt as-is:

* every log entry carries a monotonically increasing ``seq``;
* a query passes a ``cursor`` (the last seq the caller has consumed) and gets
  back only the delta: changed steps, key errors, artifact references — never
  the raw log;
* raw log lines are available through an explicit bounded ``read_range``;
* the cursor survives a disconnect, so a re-query continues where it stopped
  and never misses an event;
* waiting uses a bounded local wait that a ``cancel`` wakes immediately, so the
  Leader does not burn turns polling.

Nothing here calls a model; the byte/request savings are measured on fixtures.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable

SCHEMA = "agenthub.effops.incremental/1"
TERMINAL = {"RESULT_READY", "FAILED", "CANCELLED", "CLEANED"}
ERROR_LEVELS = {"ERROR", "FAILED", "FATAL"}


@dataclass
class Event:
    seq: int
    step_id: str
    kind: str                       # e.g. STARTED / STATE_TRANSITION / ERROR / ARTIFACT
    values: dict = field(default_factory=dict)
    at: str | None = None
    raw: str = ""

    def as_dict(self) -> dict:
        return {"seq": self.seq, "step_id": self.step_id, "kind": self.kind,
                "values": self.values, "at": self.at}


def events_from_lines(lines: Iterable[str]) -> list[Event]:
    out = []
    for index, line in enumerate(lines, start=1):
        line = (line or "").strip()
        if not line:
            continue
        try:
            body = json.loads(line)
        except ValueError:
            body = {}
        out.append(Event(
            seq=_int(body.get("seq"), index),
            step_id=str(body.get("task_id") or body.get("step_id") or body.get("run_id") or "unknown"),
            kind=str(body.get("event") or body.get("kind") or "LOG"),
            values=body.get("values") or {},
            at=body.get("at"),
            raw=line,
        ))
    return out


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def compact(events: list[Event]) -> dict:
    """Summarise a delta: changed steps, key errors, artifact refs only."""
    steps: dict[str, str] = {}
    errors: list[dict] = []
    artifacts: list[dict] = []
    for event in events:
        status = event.values.get("to") or event.values.get("status") or event.kind
        steps[event.step_id] = status
        if event.kind in ERROR_LEVELS or status in ERROR_LEVELS:
            errors.append({"step_id": event.step_id, "seq": event.seq,
                           "code": event.values.get("code") or event.kind,
                           "message": (event.values.get("message") or "")[:200]})
        for ref in event.values.get("artifacts") or []:
            artifacts.append({"step_id": event.step_id, "path": ref.get("path"),
                              "sha256": ref.get("sha256")})
    return {"changed_steps": steps, "errors": errors,
            "artifacts": artifacts, "event_count": len(events)}


def query(events: list[Event], cursor: int = 0, *, mode: str = "delta") -> dict:
    """Return only what changed after ``cursor``.

    ``mode='delta'`` is the default compact response; ``mode='full'`` exists for
    explicit debugging and is the only mode that returns the raw log.
    """
    delta = [e for e in events if e.seq > cursor]
    next_cursor = delta[-1].seq if delta else cursor
    if mode == "full":
        return {"schema": SCHEMA, "mode": "full", "cursor": next_cursor,
                "changed": bool(delta), "events": [e.as_dict() for e in delta],
                "bytes": sum(len(e.raw) for e in delta)}
    body = compact(delta)
    body.update({"schema": SCHEMA, "mode": "delta", "cursor": next_cursor,
                 "changed": bool(delta), "bytes": len(json.dumps(body, ensure_ascii=False))})
    return body


def read_range(events: list[Event], start: int, end: int, *, limit: int = 200) -> dict:
    window = [e for e in events if start < e.seq <= end][:limit]
    return {"schema": SCHEMA + ".range", "start": start, "end": end,
            "lines": [e.raw for e in window], "truncated": len(window) >= limit}


class Waiter:
    """Bounded local wait; ``cancel`` wakes the waiter immediately."""

    def __init__(self):
        self._cv = threading.Condition()
        self._version = 0
        self._cancelled = False

    def notify(self):
        with self._cv:
            self._version += 1
            self._cv.notify_all()

    def cancel(self):
        with self._cv:
            self._cancelled = True
            self._cv.notify_all()

    def wait(self, timeout: float, predicate: Callable[[], bool] | None = None) -> dict:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cv:
            while not self._cancelled:
                if predicate and predicate():
                    return {"woken": True, "reason": "change", "cancelled": False}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"woken": False, "reason": "timeout", "cancelled": False}
                self._cv.wait(remaining)
            return {"woken": True, "reason": "cancel", "cancelled": True}


def simulate(query_count: int = 20, *, events: list[Event] | None = None) -> dict:
    """Compare polling the full log against incremental deltas over N polls."""
    events = events if events is not None else events_from_lines(
        ['{"seq": %d, "task_id": "STEP-%d", "event": "STATE_TRANSITION", "values": {"to": "RUNNING"}}'
         % (i, i % 5) for i in range(1, 1001)])
    full_bytes = sum(len(e.raw) for e in events)
    delta_bytes = 0
    cursor = 0
    empty_polls = 0
    for _ in range(max(1, query_count)):
        response = query(events, cursor)
        delta_bytes += response["bytes"]
        cursor = response["cursor"]
        if not response["changed"]:
            empty_polls += 1
    return {"schema": SCHEMA + ".simulation",
            "events": len(events),
            "polls": max(1, query_count),
            "full_log_bytes": full_bytes,
            "full_replay_bytes_naive": full_bytes * max(1, query_count),
            "incremental_bytes": delta_bytes,
            "empty_polls": empty_polls,
            "bytes_saved": full_bytes * max(1, query_count) - delta_bytes,
            "empty_poll_changed": query(events, cursor)["changed"]}
