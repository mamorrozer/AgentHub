"""Backend capability comparison and default selection (CLI vs app server).

Facts, not preferences:

CLI (``codex exec``) is a per-turn process.  It returns a thread id, supports
``exec resume <thread_id>``, streams JSONL, reports ``turn.completed.usage``.
It has **no** in-process interrupt: the only cancel is terminating the process
tree, which is coarse and cannot distinguish "stopped between tools".

App server (``codex app-server``) is one long-lived JSON-RPC process that owns
threads and turns: ``thread/start``, ``thread/resume``, ``turn/start``,
``turn/interrupt``, plus ``thread/tokenUsage/updated`` notifications.  That is
what makes native resume, per-turn cancel and multi-session parallelism cheap.

Both paths are official.  Default policy in this package:

* fresh one-shot task with a declared model and no follow-up  -> CLI
  (smallest surface, historically verified end-to-end, no daemon to babysit);
* task that continues an existing native thread, needs a mid-turn cancel, or
  runs several sessions in parallel                        -> app server;
* ``backend: "auto"`` resolves that decision per task, so the caller does not
  have to know the transport.
"""

from __future__ import annotations

from .errors import CodexError

SCHEMA = "agenthub.codex.backend-matrix/1"

PROFILES = {
    "cli": {
        "name": "codex exec (CLI)",
        "transport": "per-turn subprocess, JSONL on stdout",
        "native_thread": True,
        "resume": "exec resume <thread_id>",
        "interrupt": "process tree kill (coarse)",
        "usage_stream": "turn.completed.usage (one record per turn)",
        "cached_input": True,
        "structured_output": "--output-schema",
        "sandbox_scope": "-C + --sandbox",
        "parallel_sessions": "one process per session (isolated cwd)",
        "crash_detection": "exit code + missing terminal event",
        "auth_modes": ["chatgpt_oauth", "api_key", "third_party_provider"],
        "startup_overhead": "process spawn per turn (~0.5-2 s)",
        "verified_real": True,
        "evidence": [
            "evidence/codex/run1/stdout.jsonl (turn.completed, thread.started)",
            "evidence/codex/resume_run.json (session_preserved=true)",
            "evidence/codex/cancel_run.json (process kill -> CANCELLED)",
        ],
    },
    "appserver": {
        "name": "codex app-server (stdio JSON-RPC)",
        "transport": "one long-lived process, JSON-RPC",
        "native_thread": True,
        "resume": "thread/resume (same thread object)",
        "interrupt": "turn/interrupt (per-turn)",
        "usage_stream": "thread/tokenUsage/updated (last + total)",
        "cached_input": True,
        "structured_output": "turn/start outputSchema (protocol v2)",
        "sandbox_scope": "thread/start cwd + sandbox",
        "parallel_sessions": "many threads over one process",
        "crash_detection": "transport closed + missing turn/completed",
        "auth_modes": ["chatgpt_oauth", "api_key", "third_party_provider"],
        "startup_overhead": "one process, then ~ms per RPC",
        "verified_real": False,
        "evidence": [
            "r03e_appserver: initialize/config-read/thread-start verified",
            "protocol schema: thread/tokenUsage/updated, turn/interrupt",
        ],
    },
}


def matrix():
    return {
        "schema": SCHEMA,
        "profiles": PROFILES,
        "default_policy": {
            "fresh_one_shot": "cli",
            "resume_native_thread": "appserver",
            "needs_mid_turn_cancel": "appserver",
            "parallel_sessions": "appserver",
            "auto_fallback": "cli",
        },
        "notes": [
            "appserver is preferred only when it adds a capability the task needs",
            "cli remains the fallback because it needs one process to trust",
        ],
    }


def _probe_ok(probe, backend):
    if probe is None:
        return None
    entry = (probe.get("backends") or {}).get(backend)
    if not isinstance(entry, dict):
        return None
    return entry.get("ok") is True


def select(config=None, *, task=None, probe=None):
    """Return the backend decision for one task.

    config keys: ``backend`` = auto|cli|appserver, ``require_interrupt``,
    ``require_native_resume``, ``parallel_sessions`` (int).
    """
    config = dict(config or {})
    requested = str(config.get("backend") or "auto").strip().lower()
    task = dict(task or {})
    reasons = []

    if requested not in ("auto", "cli", "appserver"):
        raise CodexError("BACKEND_CONFIG_INVALID",
                         "backend must be auto, cli or appserver")

    if requested in ("cli", "appserver"):
        available = _probe_ok(probe, requested)
        if available is False:
            raise CodexError("BACKEND_UNAVAILABLE",
                             "%s probe failed" % requested,
                             evidence={"probe": probe})
        return {"backend": requested, "reasons": ["EXPLICIT_CONFIG"],
                "fallbacks": []}

    needs = []
    if task.get("session_id"):
        needs.append("NATIVE_RESUME")
    if config.get("require_interrupt"):
        needs.append("MID_TURN_CANCEL")
    if int(config.get("parallel_sessions") or 1) > 1:
        needs.append("PARALLEL_SESSIONS")
    if not needs:
        reasons.append("FRESH_ONE_SHOT")
        return {"backend": "cli", "reasons": reasons + ["LEAST_MOVING_PARTS"],
                "fallbacks": []}

    available = _probe_ok(probe, "appserver")
    if available is False:
        reasons.append("APP_SERVER_PROBE_FAILED")
        if config.get("require_interrupt") or task.get("require_interrupt"):
            raise CodexError("BACKEND_UNAVAILABLE",
                             "task needs mid-turn cancel but app server probe failed",
                             evidence={"probe": probe, "needs": needs})
        return {"backend": "cli", "reasons": reasons + ["DEGRADED_RESUME_VIA_CLI"],
                "fallbacks": ["cli"]}
    reasons.extend(needs)
    return {"backend": "appserver", "reasons": reasons, "fallbacks": ["cli"]}


def explain(backend):
    profile = PROFILES.get(backend)
    if not profile:
        raise CodexError("BACKEND_UNKNOWN", str(backend))
    return profile
