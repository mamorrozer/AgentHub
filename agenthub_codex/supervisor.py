"""Cancellation, timeout and crash recovery policy for Codex attempts.

The worker contract already defines the states; this module decides what to do
when the process outcome is ambiguous.  It never invents certainty:

* a broker ``poll`` that still says RUNNING after the deadline is a timeout,
  and the process tree is cancelled before the attempt is closed;
* a cancel is only ``CANCELLED`` when the broker confirms it; otherwise the
  attempt is ``UNCERTAIN`` and needs a reconcile receipt;
* a process that exited non-zero, or exited zero without a terminal turn
  event, is a crash - not a success with missing text;
* restart after an uncertain outcome is not allowed for the same attempt.
"""

from __future__ import annotations

import time

TERMINAL_STATES = {"EXITED", "COMPLETED", "SUCCEEDED", "FAILED", "FINISHED"}
RUNNING_STATES = {"RUNNING", "STARTED", "POLLED", "ALIVE"}
CANCELLED_STATES = {"CANCELLED", "CANCELED", "TERMINATED"}

_POLL_INTERVAL = 0.05


def _state(response):
    return str((response or {}).get("state") or (response or {}).get("status") or "").upper()


def wait_until_done(broker, launch, *, timeout_seconds, interval=_POLL_INTERVAL,
                    clock=time.monotonic, sleep=time.sleep, cancel_on_timeout=True):
    """Poll until terminal, cancelled or deadline; cancel the tree on deadline."""
    started = clock()
    polls = 0
    while True:
        response = broker.poll(launch) or {}
        state = _state(response)
        polls += 1
        if state in TERMINAL_STATES or state in CANCELLED_STATES:
            return {"outcome": "TERMINAL", "state": state, "response": response,
                    "elapsed": clock() - started, "polls": polls}
        if state in {"DISCONNECTED", "UNKNOWN"}:
            return {"outcome": "DISCONNECTED", "state": state, "response": response,
                    "elapsed": clock() - started, "polls": polls}
        elapsed = clock() - started
        if elapsed >= float(timeout_seconds):
            cancelled = None
            if cancel_on_timeout:
                cancelled = cancel(broker, launch, clock=clock, sleep=sleep)
            return {"outcome": "TIMEOUT", "state": state, "response": response,
                    "elapsed": elapsed, "polls": polls, "cancel": cancelled}
        sleep(interval)


def cancel(broker, launch, *, grace_seconds=3.0, interval=_POLL_INTERVAL,
           clock=time.monotonic, sleep=time.sleep):
    """Cancel with escalation; returns only confirmed outcomes as confirmed."""
    response = broker.cancel(launch) or {}
    attempts = 1
    state = _state(response)
    if state in CANCELLED_STATES:
        return {"confirmed": True, "state": state, "attempts": attempts}
    if state in {"NOT_STARTED", "PROCESS_NOT_STARTED"}:
        return {"confirmed": True, "state": "NOT_STARTED", "attempts": attempts}
    started = clock()
    while clock() - started < float(grace_seconds):
        polled = broker.poll(launch) or {}
        state = _state(polled)
        if state in CANCELLED_STATES:
            return {"confirmed": True, "state": state, "attempts": attempts}
        if state in {"NOT_STARTED", "PROCESS_NOT_STARTED"}:
            return {"confirmed": True, "state": "NOT_STARTED", "attempts": attempts}
        if state in TERMINAL_STATES:
            return {"confirmed": False, "state": state, "attempts": attempts,
                    "detail": "process finished before the cancel was confirmed"}
        sleep(interval)
    # Escalation: one more cancel, then report honestly.
    broker.cancel(launch)
    attempts += 1
    return {"confirmed": False, "state": "UNCERTAIN", "attempts": attempts,
            "detail": "broker did not confirm cancellation within grace period"}


def classify_termination(response, *, parsed, exit_code=None):
    """Map one terminal broker response plus the parsed client stream."""
    state = _state(response)
    if state in CANCELLED_STATES:
        return {"status": "CANCELLED", "reason_code": "CANCELLED", "crash": False}
    code = exit_code if exit_code is not None else (response or {}).get("exit_code")
    if code not in (None, 0):
        return {"status": "FAILED", "reason_code": "PROCESS_EXITED_NONZERO", "crash": True,
                "detail": "client exit code %s" % code}
    if not parsed or not parsed.get("ok"):
        reason = (parsed or {}).get("reason_code") or "NO_TERMINAL_EVENT"
        return {"status": "REJECTED", "reason_code": reason, "crash": True,
                "detail": (parsed or {}).get("detail")}
    return {"status": "RESULT_READY", "reason_code": "OK", "crash": False}


def recover_attempt(document, *, is_alive, has_terminal_event, artifacts_verified=None):
    """Decide what one interrupted attempt may do next.

    ``document`` is the worker state dict.  The answer is one of
    ``WAIT``, ``INGEST``, ``SAFE_REPLAY``, ``RECONCILE_REQUIRED``,
    ``NEW_ATTEMPT``.
    """
    status = str((document or {}).get("status") or "UNKNOWN").upper()
    if status == "RUNNING":
        if is_alive:
            return {"decision": "WAIT", "reason": "PROCESS_ALIVE"}
        if has_terminal_event:
            return {"decision": "INGEST", "reason": "TERMINAL_EVENT_ON_DISK"}
        if artifacts_verified:
            # Files are complete, but the turn may still have committed.
            return {"decision": "INGEST", "reason": "ARTIFACTS_VERIFIED"}
        return {"decision": "RECONCILE_REQUIRED",
                "reason": "PROCESS_GONE_WITHOUT_OUTCOME",
                "replay_allowed": False, "next_attempt_required": True}
    if status == "PREPARED":
        return {"decision": "SAFE_REPLAY", "reason": "NEVER_STARTED",
                "replay_allowed": True, "next_attempt_required": False}
    if status in ("TIMEOUT", "CANCELLED", "FAILED", "DEGRADED"):
        return {"decision": "NEW_ATTEMPT", "reason": status,
                "replay_allowed": False, "next_attempt_required": True}
    if status in ("RESULT_READY", "UNCERTAIN", "BLOCKED", "REJECTED"):
        return {"decision": "NOOP", "reason": status,
                "replay_allowed": False, "next_attempt_required": status == "UNCERTAIN"}
    return {"decision": "RECONCILE_REQUIRED", "reason": "STATUS_UNKNOWN",
            "replay_allowed": False, "next_attempt_required": True}


def backoff_seconds(attempt, *, base=0.5, cap=8.0):
    value = base * (2 ** max(0, int(attempt) - 1))
    return float(min(value, cap))
