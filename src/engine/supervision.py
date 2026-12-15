"""Process supervision & honest AUTO_DISPATCH verdict (v0.1 design, reimplemented).

This module reimplements, with this task's own code, the v0.1 mechanisms that
were read-only inspected (never modified / copied verbatim):

  * dedicated subprocess launch with stdout/stderr capture;
  * timeout handling and dedicated-process cancellation via a request file;
  * exact task_id tool-scope filtering (a STDIO proxy predicate);
  * Leader MCP reconcile-style readback verification.

Critical distinction (must never be collapsed):
  ROUTE_ADVICE        - router produced a suggestion; nothing started.
  ACTUAL_LAUNCH       - a dedicated process was actually spawned.
  MODEL_TOOL_CALL     - a model emitted a tool call.
  BUSINESS_SUBMISSION - a business task was submitted to the Gateway.
  LEADER_RECONCILE    - Gateway readback confirmed the submission.

A successful process exit is NOT task success. ``AUTO_DISPATCH_PASS`` is only
returned by ``evaluate_readback`` when every required Gateway readback field is
present and consistent. In this v0.2.1 build NO real client is invoked and the
PASS verdict is reachable only with synthetic readback data in tests.
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime, timezone

# Distinct pipeline stages -- do not merge them.
ROUTE_ADVICE = "ROUTE_ADVICE"
ACTUAL_LAUNCH = "ACTUAL_LAUNCH"
MODEL_TOOL_CALL = "MODEL_TOOL_CALL"
BUSINESS_SUBMISSION = "BUSINESS_SUBMISSION"
LEADER_RECONCILE = "LEADER_RECONCILE"
STAGES = (
    ROUTE_ADVICE, ACTUAL_LAUNCH, MODEL_TOOL_CALL,
    BUSINESS_SUBMISSION, LEADER_RECONCILE,
)

# Verdict vocabulary. D03 fix: a self-consistent Gateway readback alone is only
# SYNTHETIC_PASS. AUTO_DISPATCH_PASS additionally requires current-round
# submission evidence observed through the Leader MCP (never inferred from an
# old submission or from a process exit code).
AUTO_DISPATCH_PASS = "AUTO_DISPATCH_PASS"
SYNTHETIC_PASS = "SYNTHETIC_PASS"
NOT_RUN = "NOT_RUN"
UNCERTAIN = "UNCERTAIN"
BLOCKED = "BLOCKED"

# Only an authoritative Leader MCP readback may carry current-round evidence.
_CURRENT_ROUND_SOURCES = {"leader_mcp", "leader_mcp_readback"}
# A task must have been claimable before this round's claim.
_CLAIMABLE_PRE_STATES = {"QUEUED"}

_STREAM_ERROR = re.compile(
    r'message="stream error".*?providerID=(\S+) modelID=(\S+) session\.id=(ses_[A-Za-z0-9]+)'
)
_PROVIDER_LIMIT = re.compile(
    r"free usage limit|rate limit exceeded|too many requests|insufficient[_ ]quota",
    re.IGNORECASE,
)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _write_json_atomic(path, payload):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".launch-", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


def classify_stage(route_decision=None, process_started=False, tool_call_seen=False,
                   submission_seen=False, readback_seen=False):
    """Return the furthest *actually reached* pipeline stage (no optimistic jumps)."""
    if readback_seen:
        return LEADER_RECONCILE
    if submission_seen:
        return BUSINESS_SUBMISSION
    if tool_call_seen:
        return MODEL_TOOL_CALL
    if process_started:
        return ACTUAL_LAUNCH
    if route_decision is not None:
        return ROUTE_ADVICE
    return None


def evaluate_readback(*, task_id, expected_worker, submission_id, gateway_view,
                      evidence=None, expected_claim_epoch=None):
    """Issue an honest verdict from a Gateway readback (D03 fix).

    A self-consistent Gateway view is only ``SYNTHETIC_PASS``: it may be an old
    submission left by a previous round. ``AUTO_DISPATCH_PASS`` additionally
    requires ``evidence`` observed in THIS round through the Leader MCP:
      - source=leader_mcp (or leader_mcp_readback), run_id, observed_at;
      - pre_claim_status was claimable (QUEUED);
      - the observed claim_instance_id and claim_epoch match the Gateway row;
      - the observed worker matches expected_worker;
      - a non-empty submission_id was observed this round and matches both the
        caller's submission_id and the Gateway result.
    A missing response or any mismatch is UNCERTAIN, never a PASS.
    """
    if not isinstance(gateway_view, dict):
        return {"verdict": UNCERTAIN, "reason": "no Gateway readback available",
                "requires_manual_reconcile": True}

    result = gateway_view.get("result") or {}
    failures = []
    if gateway_view.get("status") != "SUBMITTED":
        failures.append("status!=SUBMITTED")
    if gateway_view.get("task_id") != task_id:
        failures.append("task_id mismatch")
    if gateway_view.get("claimed_by") != expected_worker:
        failures.append("claimed_by mismatch")
    if result.get("submitted_by") != expected_worker:
        failures.append("submitted_by mismatch")
    if result.get("verdict") != "NORMAL":
        failures.append("verdict!=NORMAL")
    observed = result.get("submission_id")
    if not observed:
        failures.append("missing submission_id (gateway)")
    elif submission_id and str(observed) != str(submission_id):
        failures.append("submission_id mismatch")
    gateway_epoch = gateway_view.get("claim_epoch")
    if expected_claim_epoch is not None and str(gateway_epoch) != str(expected_claim_epoch):
        failures.append("claim_epoch mismatch (gateway)")
    if failures:
        return {"verdict": UNCERTAIN, "reason": ", ".join(failures),
                "requires_manual_reconcile": True}

    # Gateway view is internally consistent, but nothing proves that the
    # submission was produced by THIS dispatch. Never call that a PASS.
    if not isinstance(evidence, dict):
        return {
            "verdict": SYNTHETIC_PASS,
            "reason": "Gateway readback consistent but no current-round submission evidence; "
                      "a historical submission cannot be excluded",
            "submission_id": observed,
            "task_id": task_id,
            "checked_at": _now(),
            "source": "gateway_readback_only",
            "requires_manual_reconcile": False,
        }

    ev_failures = []
    if evidence.get("source") not in _CURRENT_ROUND_SOURCES:
        ev_failures.append("evidence source is not Leader MCP")
    if evidence.get("task_id") != task_id:
        ev_failures.append("evidence task_id mismatch")
    if evidence.get("claimed_by") != expected_worker:
        ev_failures.append("evidence worker mismatch")
    if not evidence.get("run_id"):
        ev_failures.append("missing run_id in evidence")
    if not evidence.get("observed_at"):
        ev_failures.append("missing observed_at in evidence")
    if evidence.get("pre_claim_status") not in _CLAIMABLE_PRE_STATES:
        ev_failures.append("pre_claim_status was not claimable")
    claim_instance = evidence.get("claim_instance_id")
    if not claim_instance:
        ev_failures.append("missing claim_instance_id in evidence")
    elif str(claim_instance) != str(gateway_view.get("claim_instance_id")):
        ev_failures.append("claim_instance_id mismatch")
    ev_epoch = evidence.get("claim_epoch")
    if ev_epoch is None or str(ev_epoch) == "":
        ev_failures.append("missing claim_epoch in evidence")
    else:
        if str(ev_epoch) != str(gateway_epoch):
            ev_failures.append("claim_epoch mismatch (evidence)")
        if expected_claim_epoch is not None and str(ev_epoch) != str(expected_claim_epoch):
            ev_failures.append("claim_epoch mismatch (expected)")
    if not submission_id:
        ev_failures.append("no submission_id observed this round")
    else:
        if str(evidence.get("submission_id") or "") != str(submission_id):
            ev_failures.append("submission_id mismatch (current round)")
        if str(evidence.get("submission_id") or "") != str(observed):
            ev_failures.append("submission_id mismatch (evidence vs gateway)")
    if ev_failures:
        return {"verdict": UNCERTAIN,
                "reason": "current-round evidence invalid: " + ", ".join(ev_failures),
                "requires_manual_reconcile": True}

    return {
        "verdict": AUTO_DISPATCH_PASS,
        "reason": "Leader MCP observed this round's claim and submission; "
                  "Gateway readback confirmed identity, epoch and status",
        "submission_id": observed,
        "task_id": task_id,
        "run_id": evidence.get("run_id"),
        "claim_epoch": str(ev_epoch),
        "claim_instance_id": claim_instance,
        "pre_claim_status": evidence.get("pre_claim_status"),
        "observed_at": evidence.get("observed_at"),
        "checked_at": _now(),
        "source": evidence.get("source"),
        "requires_manual_reconcile": False,
    }


def reconcile_after_lost_response(*, task_id, expected_worker, run_id, submission_id=None,
                                  gateway_view=None, evidence=None, expected_claim_epoch=None):
    """D03: a lost response never becomes a PASS; reconcile first."""
    verdict = evaluate_readback(
        task_id=task_id, expected_worker=expected_worker, submission_id=submission_id,
        gateway_view=gateway_view, evidence=evidence,
        expected_claim_epoch=expected_claim_epoch,
    )
    if verdict["verdict"] == AUTO_DISPATCH_PASS:
        return verdict
    return {
        "verdict": UNCERTAIN,
        "reason": "model response lost; reconcile with Leader MCP before any PASS: "
                  + verdict["reason"],
        "requires_manual_reconcile": True,
        "run_id": run_id,
        "task_id": task_id,
    }


def tool_call_allowed(tool_call, task_id, allowed_tools):
    """Exact task_id + tool-name gate for a Worker MCP STDIO proxy.

    Mirrors v0.1 worker_scope.allowed(): a tool call is forwarded only when the
    tool is in the dispatch allowlist and its task_id is exactly this dispatch's
    task_id. Everything else is rejected without touching the Gateway.
    """
    if not isinstance(tool_call, dict):
        return False
    params = tool_call.get("params") or {}
    arguments = params.get("arguments") or {}
    return params.get("name") in allowed_tools and arguments.get("task_id") == task_id


def read_events(path):
    """Read an NDJSON log of model/tool events (deduplicating malformed lines)."""
    events = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                events.append(event)
    return events


class ProcessSupervisor:
    """Own implementation of dedicated-process launch / watch / cancel.

    Never invoked with a real model client by this v0.2.1 build. It is provided
    so the v0.1 capability (subprocess launch, stdout/stderr collection,
    timeout, dedicated-process cancel, exact task_id scope, readback reconcile)
    exists as equivalent in-repo code without modifying v0.1.
    """

    def __init__(self, run_dir, timeout=120, allowed_tools=(), run_id=None,
                 evidence_dir=None, attempt_id=None):
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("timeout must be a finite positive number of seconds")
        self.run_dir = os.path.abspath(run_dir)
        self.timeout = float(timeout)
        self.allowed_tools = tuple(allowed_tools)
        self.run_id = run_id
        self.attempt_id = attempt_id
        os.makedirs(self.run_dir, exist_ok=True)
        self.stdout_path = os.path.join(self.run_dir, "stdout.jsonl")
        self.stderr_path = os.path.join(self.run_dir, "stderr.log")
        self.cancel_path = os.path.join(self.run_dir, "cancel.request")
        self.attempt_path = os.path.join(self.run_dir, "supervisor-attempt.json")
        proof_dir = os.path.abspath(evidence_dir) if evidence_dir else self.run_dir
        self.launch_path = os.path.join(proof_dir, "launch.json")
        self.outcome_path = os.path.join(proof_dir, "outcome.json")
        self.start_fact = None
        self._attempt_reserved = False

    def _reserve_attempt(self, run_id, attempt_id):
        """Atomically mark this run directory as single-use before any writes.

        A retry must receive a new run directory. This prevents accidental
        re-launch and, more importantly, prevents a second invocation from
        truncating the first invocation's stdout, stderr, launch, or outcome
        evidence. The exclusive create also serializes competing supervisors.
        """
        evidence_paths = (self.attempt_path, self.launch_path, self.outcome_path,
                          self.stdout_path, self.stderr_path)
        if self._attempt_reserved or self.start_fact is not None or any(
                os.path.lexists(path) for path in evidence_paths):
            raise RuntimeError(
                "supervisor run directory already has launch state; create a new run_id directory")
        try:
            with open(self.attempt_path, "x", encoding="utf-8", newline="\n") as marker:
                json.dump({"schema": "ah-process-attempt/1", "run_id": run_id,
                           "attempt_id": attempt_id,
                           "reserved_at": _now()}, marker, ensure_ascii=False,
                          sort_keys=True)
                marker.flush()
                os.fsync(marker.fileno())
        except FileExistsError as exc:
            raise RuntimeError(
                "supervisor run directory is already reserved; create a new run_id directory") from exc
        self._attempt_reserved = True

    def request_cancel(self):
        with open(self.cancel_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(_now())

    def launch(self, argv, cwd=None, env=None, run_id=None, *, attempt_id=None,
               before_spawn=None):
        """Refuse real launches until a verified OS isolation backend exists."""
        run_id = run_id or self.run_id
        attempt_id = attempt_id or self.attempt_id
        # No verified backend currently exists that creates the actual child
        # inside an OS boundary. A capability probe or caller assertion is not
        # such a backend. Refuse before consuming authority or creating evidence.
        self.start_fact = {"run_id": run_id, "attempt_id": attempt_id,
                           "process_started": False,
                           "reason": "OS_ISOLATION_UNAVAILABLE"}
        return None, {**self.start_fact, "exit_code": None}

    @staticmethod
    def _stop_child(child):
        try:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
        except Exception as exc:
            return "%s: %s" % (type(exc).__name__, exc)
        return None

    def _run_offline_fixture(self, run_id, attempt_id, consume_fixture_grant, fixture_child):
        """Exercise reservation, fixture grant, and monitoring without a launch.

        This private helper has no configuration or dispatcher entry point.
        The child and grant are supplied by an isolated test; its result must
        never be used as process evidence or a real budget decision.
        """
        if (not isinstance(run_id, str) or not run_id
                or not isinstance(attempt_id, str) or not attempt_id
                or run_id != self.run_id or attempt_id != self.attempt_id):
            raise ValueError("fixture run/attempt does not match supervisor")
        self._reserve_attempt(run_id, attempt_id)
        base = {"evidence_type": "SYNTHETIC_ONLY", "run_id": run_id,
                "attempt_id": attempt_id, "process_started": False}
        try:
            consume_fixture_grant(run_id, attempt_id)
        except Exception as exc:
            return {**base, "reason": "AUTHORITY_REFUSED", "exit_code": None,
                    "fixture_error": "%s: %s" % (type(exc).__name__, exc)}
        return {**base, **self._monitor_and_cleanup(fixture_child)}

    def _monitor_and_cleanup(self, child):
        """Monitor an already supplied child and always attempt cleanup.

        This helper does not start a process, decide authority, assign a PID,
        write launch evidence, or settle a budget. Its caller must establish
        the origin and identity of the child independently.
        """
        try:
            exit_code, reason = self._watch(child)
            outcome = {"exit_code": exit_code, "reason": reason}
        except Exception as exc:
            outcome = {"exit_code": None, "reason": "MONITOR_EXCEPTION",
                       "monitor_error": "%s: %s" % (type(exc).__name__, exc)}
        cleanup_error = self._stop_child(child)
        if cleanup_error:
            outcome["reason"] = "MONITOR_EXCEPTION"
            outcome["cleanup_error"] = cleanup_error
        return outcome

    def _watch(self, child):
        deadline = time.monotonic() + self.timeout
        while child.poll() is None:
            remaining = deadline - time.monotonic()
            reason = None
            if os.path.exists(self.cancel_path):
                reason = "CANCELLED"
            elif remaining <= 0:
                reason = "TIMED_OUT"
            else:
                try:
                    with open(self.stderr_path, "rb") as fh:
                        fh.seek(max(0, os.path.getsize(self.stderr_path) - 65536))
                        recent = fh.read(65536).decode("utf-8", errors="replace")
                    if _PROVIDER_LIMIT.search(recent):
                        reason = "PROVIDER_LIMIT"
                    elif _STREAM_ERROR.search(recent):
                        reason = "PROVIDER_STREAM_ERROR"
                except OSError:
                    pass
            if reason:
                child.kill()
                return child.wait(timeout=5), reason
            try:
                child.wait(timeout=min(0.25, max(0.01, remaining)))
            except subprocess.TimeoutExpired:
                continue
        return child.returncode, "EXITED"

    def reconcile_readback(self, gateway_view, *, task_id, expected_worker, submission_id,
                           evidence=None, expected_claim_epoch=None):
        """Standalone Leader-MCP-style reconcile using the same gated verdict."""
        verdict = evaluate_readback(
            task_id=task_id, expected_worker=expected_worker,
            submission_id=submission_id, gateway_view=gateway_view,
            evidence=evidence, expected_claim_epoch=expected_claim_epoch,
        )
        with open(os.path.join(self.run_dir, "reconcile.json"), "w", encoding="utf-8") as fh:
            json.dump(verdict, fh, ensure_ascii=False, indent=2, sort_keys=True)
        return verdict
