"""Standalone native-session runner (CLI or app-server) for one turn.

This is the piece the scheduler calls when a task needs a *native* Codex
session: a real thread id, a real resume, a per-turn cancel, or several sessions
in parallel.  It does not own planning, dispatch or budgets - it executes one
already-decided step and returns a normalised result.

Two transports, chosen by :mod:`agenthub_codex.backend`:

* ``cli``       - one ``codex exec`` process (direct spawn allowed only when the
  config explicitly marks this runner local/offline);
* ``appserver`` - one long-lived process, native threads and turns.

Every exit path closes the process tree.  A transport failure is reported as
``UNCERTAIN`` / ``TIMEOUT`` / ``CRASHED`` - never as a successful turn with
missing text.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

from . import (appserver, artifacts, auth, backend as backend_mod, context,
               recursion, result as result_mod, supervisor)
from .errors import CodexError, LaunchRefused, ProtocolError
from .sessions import SessionStore, workspace_for

SCHEMA = "agenthub.codex.native-run/1"


class NativeSessionRunner:
    def __init__(self, config, state_root, *, store=None, client_factory=None,
                 env=None, clock=time.monotonic):
        self.config = dict(config or {})
        self.state_root = Path(state_root)
        self.state_root.mkdir(parents=True, exist_ok=True)
        store_path = self.config.get("session_store") or str(
            self.state_root / "codex_sessions.sqlite3"
        )
        self.store = store or SessionStore(
            store_path, project=self.config.get("project_id") or "agenthub"
        )
        self._client_factory = client_factory
        self._env = dict(os.environ if env is None else env)
        self._clock = clock
        self._active = {}

    # --------------------------------------------------------------- helpers
    def _session_key(self, task):
        return str(task.get("session_key") or self.config.get("session_key")
                   or task.get("task_id"))

    def _run_root(self, task):
        digest = hashlib.sha256(str(task.get("run_id") or task.get("task_id")).encode()).hexdigest()[:16]
        root = self.state_root / "native_runs" / ("%s-%s" % (task.get("task_id"), digest))
        (root / "work").mkdir(parents=True, exist_ok=True)
        (root / "outputs").mkdir(parents=True, exist_ok=True)
        return root

    def _workspace(self, task, session_key):
        mapped = self.store.get(session_key)
        if mapped and mapped.get("workspace"):
            return Path(mapped["workspace"])
        return workspace_for(self.store, session_key, root=self.state_root)

    def _guards(self, task):
        payload = context.build(task.get("prompt"),
                                [entry for entry in (task.get("inputs") or [])
                                 if isinstance(entry, dict)],
                                limits=self.config.get("context_limits"))
        auth_decision = auth.classify(self.config, env=self._env).require()
        recursion_decision = recursion.check(self._env, "codex",
                                             prompt=task.get("prompt")).require()
        return payload, auth_decision, recursion_decision

    def _env_for_child(self):
        from agenthub_workers.commands import _SAFE_ENV_KEYS
        allowed = set(_SAFE_ENV_KEYS) | {recursion.DEPTH_ENV, recursion.ANCESTRY_ENV}
        env = {key: value for key, value in self._env.items() if key in allowed}
        return recursion.child_env(env, "codex")

    # ------------------------------------------------------------------- run
    def run(self, task, *, backend=None, probe=None):
        started = self._clock()
        session_key = self._session_key(task)
        try:
            payload, auth_decision, recursion_decision = self._guards(task)
        except CodexError as exc:
            return self._result(False, "BLOCKED", exc.code, exc.detail, started,
                                evidence=exc.evidence)
        decision = backend_mod.select(
            {**self.config, "backend": backend or self.config.get("backend") or "auto"},
            task=task, probe=probe,
        )
        chosen = decision["backend"]
        roots = self._run_root(task)
        (roots / "context.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if chosen == "cli":
            return self._run_cli(task, payload, session_key, roots, decision,
                                 auth_decision, started)
        return self._run_appserver(task, payload, session_key, roots, decision,
                                   auth_decision, started)

    # ---------------------------------------------------------------- CLI path
    def _run_cli(self, task, payload, session_key, roots, decision, auth_decision,
                 started):
        if self.config.get("allow_direct_process") is not True:
            return self._result(
                False, "BLOCKED", "DIRECT_PROCESS_NOT_AUTHORIZED",
                "standalone runner needs allow_direct_process=true", started,
                backend="cli",
            )
        from . import argv as argv_mod
        mapped = self.store.get(session_key)
        session_id = task.get("session_id") or (mapped or {}).get("thread_id")
        workspace = Path(self._workspace(task, session_key))
        spec = argv_mod.build_exec_argv(
            {**self.config, "state_root": str(self.state_root)},
            payload["prompt"], workspace,
            session_id=session_id, schema=self.config.get("output_schema"),
            state_root=self.state_root, env=self._env,
        )
        mode = "resume" if session_id else "new"
        try:
            self.store.claim(session_key, "resume" if session_id else "new",
                             workspace=spec.cwd)
        except CodexError as exc:
            return self._result(False, "BLOCKED", exc.code, exc.detail, started,
                               backend="cli", evidence=exc.evidence)
        timeout = float(self.config.get("timeout_seconds") or 300)
        proc = None
        try:
            proc = subprocess.Popen(spec.argv, cwd=spec.cwd, env=self._env_for_child(),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace",
                                    shell=False)
            self._active[session_key] = {"backend": "cli", "proc": proc,
                                         "thread_id": None, "turn_id": None}
            started_turn = self._clock()
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
                timed_out = False
            except subprocess.TimeoutExpired:
                appserver.stop_process_tree(proc)
                stdout, stderr = "", ""
                timed_out = True
            elapsed = self._clock() - started_turn
            (roots / "stdout.log").write_text(stdout or "", encoding="utf-8")
            (roots / "stderr.log").write_text(stderr or "", encoding="utf-8")
            if timed_out:
                self.store.mark_uncertain(session_key)
                return self._result(False, "TIMEOUT", "TURN_TIMEOUT",
                                    "turn exceeded %.0fs" % timeout, started,
                                    backend="cli", session_written=True)
            if proc.returncode not in (0, None):
                self.store.finish(session_key, "FAILED")
                return self._result(False, "FAILED", "PROCESS_EXITED_NONZERO",
                                    "exit code %s" % proc.returncode, started,
                                    backend="cli", elapsed_turn=elapsed)
            try:
                from agenthub_workers.stdio import decode_jsonl_text
                parsed = result_mod.parse_cli_events(
                    decode_jsonl_text(stdout or ""),
                    model=spec.model, effort=spec.reasoning_effort,
                    schema=self.config.get("output_schema"),
                )
            except Exception as exc:  # protocol framing failure is not success
                self.store.mark_uncertain(session_key)
                return self._result(False, "UNCERTAIN", "STREAM_PROTOCOL_ERROR",
                                    str(exc)[:200], started, backend="cli")
            if not parsed.get("ok"):
                self.store.mark_uncertain(session_key)
                return self._result(False, "REJECTED", parsed["reason_code"],
                                    parsed.get("detail"), started, backend="cli")
            self.store.attach(session_key, parsed["session_id"], backend="cli",
                              workspace=spec.cwd, model=spec.model,
                              effort=spec.reasoning_effort)
            self.store.finish(session_key, "OK", turn_completed=True)
            published = artifacts.publish(
                roots, [entry for entry in (task.get("expected_artifacts") or [])
                        if Path(str(entry.get("path", ""))).name != "client_report.json"],
                source_root=workspace)
            status = "SUCCEEDED" if published["ok"] else "REJECTED"
            return self._result(
                published["ok"], status, "OK" if published["ok"] else published["reason_code"],
                None if published["ok"] else published.get("detail"), started,
                backend="cli", thread_id=parsed["session_id"], parsed=parsed,
                artifacts_summary=published, elapsed_turn=elapsed,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            self.store.mark_uncertain(session_key)
            return self._result(False, "UNCERTAIN", "PROCESS_LAUNCH_FAILED",
                                str(exc)[:200], started, backend="cli")
        finally:
            if proc is not None:
                appserver.stop_process_tree(proc)
            self._active.pop(session_key, None)

    # ---------------------------------------------------------- appserver path
    def _run_appserver(self, task, payload, session_key, roots, decision,
                       auth_decision, started):
        from . import argv as argv_mod
        workspace = self._workspace(task, session_key)
        mapped = self.store.get(session_key)
        resume_id = task.get("session_id") or (mapped or {}).get("thread_id")
        try:
            spec = argv_mod.build_appserver_argv(
                {**self.config, "state_root": str(self.state_root)}, workspace,
                env=self._env,
            )
            self.store.claim(session_key, "resume" if resume_id else "new",
                             workspace=str(workspace))
        except CodexError as exc:
            return self._result(False, "BLOCKED", exc.code, exc.detail, started,
                                backend="appserver", evidence=exc.evidence)

        client = None
        try:
            client = (self._client_factory(spec) if self._client_factory
                      else appserver.AppServerClient(spec, env=self._env_for_child(),
                                                     timeout=float(self.config.get("rpc_timeout") or 30),
                                                     turn_timeout=float(self.config.get("timeout_seconds") or 300)))
            client.open()
            if resume_id:
                thread_id = client.resume_thread(str(resume_id))
            else:
                thread_id = client.start_thread()
            turn_started = self._clock()
            turn_id = client.start_turn(thread_id, payload["prompt"])
            self._active[session_key] = {"backend": "appserver", "client": client,
                                         "thread_id": thread_id, "turn_id": turn_id}
            turn = client.wait_turn(thread_id, turn_id, timeout=float(
                self.config.get("timeout_seconds") or 300))
            elapsed = self._clock() - turn_started
            self.store.attach(session_key, thread_id, backend="appserver",
                              workspace=str(workspace), model=spec["model"],
                              effort=spec["reasoning_effort"], release=False)
            parsed = result_mod.from_appserver(
                turn, thread_id=thread_id, model=spec["model"],
                effort=spec["reasoning_effort"], schema=self.config.get("output_schema"),
            )
            if not parsed.get("ok"):
                if parsed["reason_code"] == "TURN_INTERRUPTED":
                    self.store.finish(session_key, "FAILED")
                    return self._result(False, "CANCELLED", "CANCELLED", None, started,
                                        backend="appserver", thread_id=thread_id,
                                        elapsed_turn=elapsed)
                self.store.mark_uncertain(session_key)
                return self._result(False, "REJECTED", parsed["reason_code"],
                                    parsed.get("detail"), started,
                                    backend="appserver", thread_id=thread_id,
                                    elapsed_turn=elapsed)
            self.store.finish(session_key, "OK", turn_completed=True)
            published = artifacts.publish(
                roots, [entry for entry in (task.get("expected_artifacts") or [])
                        if Path(str(entry.get("path", ""))).name != "client_report.json"],
                source_root=workspace)
            status = "SUCCEEDED" if published["ok"] else "REJECTED"
            return self._result(
                published["ok"], status,
                "OK" if published["ok"] else published["reason_code"],
                None if published["ok"] else published.get("detail"), started,
                backend="appserver", thread_id=thread_id, parsed=parsed,
                artifacts_summary=published, elapsed_turn=elapsed,
                evidence={"session": {"thread_id": thread_id,
                                      "resumed": bool(resume_id)}},
            )
        except ProtocolError as exc:
            self.store.mark_uncertain(session_key)
            status = {"TURN_TIMEOUT": "TIMEOUT", "TIMEOUT": "TIMEOUT",
                      "TRANSPORT_CLOSED": "UNCERTAIN",
                      "THREAD_ID_MISMATCH": "REJECTED",
                      "SESSION_WORKSPACE_MISMATCH": "BLOCKED"}.get(exc.code, "FAILED")
            return self._result(False, status, exc.code, exc.detail, started,
                                backend="appserver", evidence=exc.evidence)
        except CodexError as exc:
            self.store.mark_uncertain(session_key)
            return self._result(False, "BLOCKED", exc.code, exc.detail, started,
                                backend="appserver", evidence=exc.evidence)
        except (OSError, RuntimeError) as exc:
            self.store.mark_uncertain(session_key)
            return self._result(False, "UNCERTAIN", "TRANSPORT_FAILED",
                                str(exc)[:200], started, backend="appserver")
        finally:
            if client is not None:
                client.close()
            self._active.pop(session_key, None)

    # ---------------------------------------------------------------- cancel
    def cancel(self, session_key, *, grace_seconds=3.0):
        active = self._active.get(session_key)
        if not active:
            return {"attempted": False, "confirmed": False, "reason": "NO_ACTIVE_TURN"}
        if active.get("backend") == "appserver" and active.get("client"):
            try:
                active["client"].interrupt(active["thread_id"], active["turn_id"])
                return {"attempted": True, "confirmed": True,
                        "method": "turn/interrupt"}
            except ProtocolError as exc:
                return {"attempted": True, "confirmed": False,
                        "reason": exc.code, "detail": exc.detail}
        proc = active.get("proc")
        if proc is not None:
            stopped = appserver.stop_process_tree(proc)
            return {"attempted": True, "confirmed": bool(stopped),
                    "method": "process_tree_kill"}
        return {"attempted": False, "confirmed": False, "reason": "NO_CANCEL_TARGET"}

    # ---------------------------------------------------------------- result
    def _result(self, ok, status, reason_code, detail, started, *, backend=None,
                thread_id=None, parsed=None, artifacts_summary=None, evidence=None,
                session_written=False, elapsed_turn=None):
        parsed = parsed or {}
        return {
            "schema": SCHEMA,
            "ok": bool(ok),
            "status": status,
            "reason_code": reason_code,
            "detail": detail,
            "backend": backend,
            "thread_id": thread_id or parsed.get("session_id"),
            "turn_id": parsed.get("client_report", {}).get("turn_id")
            if isinstance(parsed.get("client_report"), dict) else None,
            "model_id": parsed.get("model_id"),
            "text": parsed.get("text"),
            "usage": parsed.get("usage_detail"),
            "client_report": parsed.get("client_report"),
            "artifacts": artifacts_summary,
            "timings": {
                "total_seconds": round(self._clock() - started, 3),
                "turn_seconds": round(elapsed_turn, 3) if elapsed_turn is not None else None,
            },
            "session_written": bool(session_written),
            "evidence": dict(evidence or {}),
        }
