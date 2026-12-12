"""Deep Codex CLI adapter.

Drop-in on the existing eight-operation worker contract: it subclasses
``agenthub_workers.base.CliWorkerAdapter`` and adds only what K02 needs, without
re-implementing the scheduler or lifecycle:

* auth mode must be declared and usable before a launch is prepared;
* recursion marker + structural isolation are enforced;
* the delivered context is the minimal payload (prompt + declared inputs);
* model and reasoning effort are explicit;
* usage (including cached input) is normalised into the client report;
* client files are published into ``outputs/`` all-or-nothing;
* a task's session key is bound to its native thread id.

The adapter still never spawns a process: launch goes through the injected Host
broker, exactly like the rest of the worker package.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from . import artifacts, auth, argv as argv_mod, context, recursion, result as result_mod
from .errors import CodexError
from .sessions import SessionStore

try:  # imported only when the worker package is on PYTHONPATH
    from agenthub_workers import fs_security as fs
    from agenthub_workers.base import CliWorkerAdapter
    from agenthub_workers.budget import BudgetLedger
    from agenthub_workers.ids import validate_task
    from agenthub_workers.manifest import MAX_INPUT_BYTES, _sensitive
    from agenthub_workers.storage import sha256_file
    from agenthub_workers.stdio import StreamProtocolError, decode_jsonl_text
except ImportError as exc:  # pragma: no cover - configuration error, not logic
    raise ImportError(
        "agenthub_workers must be importable (set PYTHONPATH to the release/"
        "worktree root before importing agenthub_codex.adapter)"
    ) from exc

ADAPTER_OWNED_ARTIFACTS = ("client_report.json",)


class _ProjectionError(ValueError):
    pass


class CodexDeepAdapter(CliWorkerAdapter):
    adapter_id = "codex-deep-adapter"
    client_id = "codex-deep"
    client_kind = "stdio-jsonl"
    auto_dispatch_candidate = True
    supported = True

    def __init__(self, config, broker, state_root, **kwargs):
        super().__init__(config, broker, state_root, **kwargs)
        self._sessions = None
        store_path = self.config.get("session_store")
        if store_path:
            self._sessions = SessionStore(store_path,
                                          project=self.config.get("project_id") or "agenthub")
        self._publish_summary = None
        self._context_payload = None

    # ------------------------------------------------------------------ gates
    def _auth_decision(self):
        return auth.classify(self.config, env=os.environ)
    def _recursion_decision(self, task=None):
        prompt = (task or {}).get("prompt")
        return recursion.check(os.environ, "codex", prompt=prompt)
    # ------------------------------------------------------------------ doctor
    def doctor(self):
        try:
            auth_decision = self._auth_decision().require()
            recursion_decision = self._recursion_decision().require()
        except CodexError as exc:
            return self._base_envelope("doctor", None, "BLOCKED", exc.code,
                                       reason_detail=exc.detail, data=exc.evidence)
        envelope = super().doctor()
        envelope["data"]["auth"] = auth.redacted_summary(auth_decision)
        envelope["data"]["recursion"] = recursion_decision.to_dict()
        envelope["data"]["usage_fields"] = [
            "input_tokens", "cached_input_tokens", "cache_write_input_tokens",
            "output_tokens", "reasoning_output_tokens",
        ]
        return envelope

    def capabilities(self):
        caps = super().capabilities()
        caps.update({
            "client_family": "Codex CLI (exec / app-server)",
            "backends": ["cli", "appserver"],
            "default_backend": "cli for fresh one-shot; appserver for resume/interrupt",
            "structured_output": True,
            "session_resume": True,
            "native_thread_binding": True,
            "cancel_semantics": "broker process-tree cancel, coordinated by supervisor",
            "quota_observability": "turn.completed.usage incl cached_input_tokens",
            "auth_modes": list(auth.MODES),
            "recursion_isolation": "mcp_servers={} + apps/plugins off + depth marker",
            "minimal_context": True,
            "atomic_artifacts": True,
            "project_gated": True,
        })
        return caps

    # --------------------------------------------------------------- prepare
    def _effective_config(self, task=None):
        cfg = dict(self.config)
        if isinstance(task, dict):
            if task.get("model"):
                cfg["model"] = task["model"]
            if task.get("reasoning_effort"):
                cfg["reasoning_effort"] = task["reasoning_effort"]
            elif task.get("effort"):
                cfg["reasoning_effort"] = task["effort"]
        return cfg

    def _input_context(self, task):
        """Keep source paths private and budget the bytes actually selected."""
        entries = task.get("inputs")
        if not isinstance(entries, list):
            raise CodexError("INPUT_INVALID", "inputs must be a list")
        root = self.config.get("project") or task.get("project")
        if entries and not root:
            raise CodexError("CONTEXT_INPUT_PATH_REFUSED", "a project root is required")
        project = Path(root).resolve(strict=True) if entries else None
        limits = {**context.LIMITS, **(self.config.get("context_limits") or {})}
        if len(entries) > limits["max_inputs"]:
            raise CodexError("CONTEXT_INPUT_COUNT_EXCEEDED", "too many inputs")
        sources, visible, seen = [], [], set()
        total = 0
        for item in entries:
            entry = {"path": item} if isinstance(item, str) else item
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                raise CodexError("INPUT_INVALID", "input path required")
            path = Path(entry["path"])
            rel = path.relative_to(project).as_posix() if path.is_absolute() else path.as_posix()
            rel = fs.check_relative(rel)
            if _sensitive(project / rel) or rel.split("/")[0].casefold() in {
                    ".git", ".agenthub", ".agenthub_personal"}:
                raise CodexError("SENSITIVE_INPUT_REFUSED", "private input refused")
            name = path.name.casefold()
            if name in seen:
                raise CodexError("INPUT_INVALID", "ambiguous input basename")
            seen.add(name)
            with fs.pin_target(project, rel, create_parents=False) as pin:
                size = pin.leaf["size"]
                if size is None or size > MAX_INPUT_BYTES:
                    raise CodexError("INPUT_INVALID", "missing or oversized input")
                if "bytes" in entry and (type(entry["bytes"]) is not int or entry["bytes"] != size):
                    raise CodexError("INPUT_INVALID", "input size changed")
                total += size
                if total > limits["max_input_bytes"]:
                    raise CodexError("CONTEXT_INPUT_BYTES_EXCEEDED", "input byte budget exceeded")
                digest = sha256_file(pin.target)
                if entry.get("sha256") is not None and str(entry["sha256"]).lower() != digest:
                    raise CodexError("INPUT_HASH_MISMATCH", "input content changed")
                sources.append({"path": str(pin.target), "sha256": digest})
                visible.append({"path": "inputs/" + path.name, "sha256": digest, "bytes": size})
        payload = context.build(task.get("prompt"), visible, limits=self.config.get("context_limits"))
        return dict(task, inputs=sources), payload

    def prepare(self, task):
        effective_config = self._effective_config(task)
        try:
            auth_decision = self._auth_decision().require()
        except CodexError as exc:
            return self._base_envelope("prepare", task, "BLOCKED", exc.code,
                                       reason_detail=exc.detail, data=exc.evidence)
        try:
            argv_mod._require_explicit(effective_config)
            resolved_exe = argv_mod.resolve_executable(effective_config, os.environ)
            if not effective_config.get("executable"):
                effective_config["executable"] = resolved_exe["executable"]
            self._recursion_decision(task).require()
            self._validate_resume(task)
        except CodexError as exc:
            return self._base_envelope("prepare", task, "BLOCKED", exc.code,
                                       reason_detail=exc.detail, data=exc.evidence)
        try:
            validate_task(task)
        except ValueError as exc:
            return self._base_envelope("prepare", task, "REJECTED", "INPUT_INVALID",
                                       reason_detail=str(exc))
        try:
            task, payload = self._input_context(task)
            for directory in ("inputs", "work"):
                fs.assert_no_links_in_chain(self.state_root, self._run_root(task) / directory)
        except (OSError, ValueError, fs.PathSafetyError) as exc:
            return self._base_envelope("prepare", task, "REJECTED", "CONTEXT_INPUT_PATH_REFUSED",
                                       reason_detail=str(exc))
        except CodexError as exc:
            return self._base_envelope("prepare", task, "REJECTED", exc.code,
                                       reason_detail=exc.detail, data=exc.evidence)
        self.config = effective_config
        self.model_id = effective_config.get("model")
        self._context_payload = payload
        try:
            envelope = super().prepare(task)
        except _ProjectionError as exc:
            return self._refuse_inputs("prepare", task, self._state_for(task), exc)
        envelope["data"]["context"] = {
            "prompt_chars": payload["prompt_chars"],
            "estimate_tokens": payload["estimate_tokens"],
            "inputs": len(payload["inputs"]),
            "input_bytes": payload["input_bytes"],
        }
        envelope["data"]["auth"] = auth.redacted_summary(auth_decision)
        return envelope

    def _session_key(self, task):
        return str(self.config.get("session_key") or task.get("task_id"))

    def _validate_resume(self, task):
        session_id = task.get("session_id")
        if not session_id or self._sessions is None:
            return True
        entry = self._sessions.get(self._session_key(task))
        if not entry or not entry.get("thread_id"):
            raise CodexError("SESSION_MAPPING_MISSING",
                             "no native thread recorded for this session key")
        if entry["thread_id"] != str(session_id):
            raise CodexError("SESSION_THREAD_MISMATCH",
                             "task asks to resume %s but the store holds %s"
                             % (session_id, entry["thread_id"]))
        return True

    def _refuse_inputs(self, operation, task, state, error):
        limit = (task.get("budget") or {}).get("max_launches", self.config.get("max_launches", 1))
        ledger = BudgetLedger(self._run_root(task), limit, test_only=not self.real_mode)
        ledger.release(task, reason="INPUT_INVALID")
        state.transition("REJECTED" if operation == "prepare" else "BLOCKED",
                         "INPUT_INVALID", detail=str(error), budget=ledger.snapshot())
        return self._envelope_for_state(operation, state)

    def _start_locked(self, task, state):
        try:
            doc = state.get()
        except FileNotFoundError:
            return super()._start_locked(task, state)
        if doc["status"] == "PREPARED":
            try:
                inputs = doc["request"]["inputs"]
                root = self._run_root(task)
                directory = root / "work" / "inputs"
                fs.assert_no_links_in_chain(self.state_root, directory)
                expected = {"inputs"} if inputs else set()
                if isinstance(self.config.get("output_schema"), dict):
                    expected.add("output_schema.json")
                if {p.name for p in directory.parent.iterdir()} != expected:
                    raise _ProjectionError("workspace file list changed")
                actual = {p.name for p in directory.iterdir()} if directory.exists() else set()
                if actual != {entry["source_name"] for entry in inputs}:
                    raise _ProjectionError("workspace input list changed")
                for entry in inputs:
                    with fs.pin_target(directory, entry["source_name"], create_parents=False) as pin:
                        fs.assert_written(pin, entry["sha256"], sha256_file)
            except (OSError, ValueError, fs.PathSafetyError) as exc:
                return self._refuse_inputs("start", task, state, exc)
        return super()._start_locked(task, state)

    # ------------------------------------------------------------------ argv
    def build_argv(self, task, work_dir, session_id):
        # The shared adapter staged the approved bytes before asking for argv.
        # Copy only those bytes, never a project tree or a live source file.
        if task.get("inputs"):
            try:
                fs.assert_no_links_in_chain(self.state_root, work_dir / "inputs")
                if any(work_dir.iterdir()):
                    raise _ProjectionError("work directory must be empty before projection")
                (work_dir / "inputs").mkdir(exist_ok=False)
                for i, entry in enumerate(task["inputs"]):
                    name = Path(entry["path"]).name
                    staged = "inputs/%03d_%s" % (i, name)
                    with fs.pin_target(work_dir.parent, staged, create_parents=False) as src, \
                            fs.pin_target(work_dir, "inputs/" + name, create_parents=False) as dst:
                        with src.target.open("rb") as reader, dst.target.open("xb") as writer:
                            shutil.copyfileobj(reader, writer)
                        fs.assert_written(dst, entry["sha256"], sha256_file)
            except (OSError, ValueError, fs.PathSafetyError) as exc:
                raise _ProjectionError("cannot project approved input: %s" % exc) from exc
        spec = argv_mod.build_exec_argv(
            self.config, task["prompt"], work_dir, session_id=session_id,
            schema=self.config.get("output_schema"),
            state_root=self.state_root, env=os.environ,
        )
        return spec.argv

    # ----------------------------------------------------------------- parse
    def parse_stdout(self, stdout_text, stderr_text, exit_code, task):
        effective_model = (task or {}).get("model") or self.config.get("model")
        effective_effort = (task or {}).get("reasoning_effort") or (task or {}).get("effort") or self.config.get("reasoning_effort")
        try:
            events = decode_jsonl_text(stdout_text or "")
        except StreamProtocolError as exc:
            parsed = result_mod._error(exc.code, exc.detail, requested_model=effective_model)
        else:
            parsed = result_mod.parse_cli_events(
                events, model=effective_model,
                effort=effective_effort,
                schema=self.config.get("output_schema"),
            )
        if exit_code not in (None, 0):
            if parsed.get("reason_code") in (None, "OK", "NO_TERMINAL_EVENT", "INVALID_JSON"):
                code, detail = result_mod.classify_codex_error(
                    parsed.get("detail"), stderr_text, exit_code=exit_code
                )
                parsed.update(ok=False, reason_code=code, detail=detail)
        if parsed.get("ok"):
            expected = [entry for entry in task.get("expected_artifacts") or []
                        if Path(str(entry.get("path", ""))).name not in ADAPTER_OWNED_ARTIFACTS]
            try:
                summary = artifacts.publish(self._run_root(task), expected)
            except (OSError, KeyError, ValueError) as exc:
                summary = {"ok": False, "reason_code": "ARTIFACT_PUBLISH_FAILED",
                           "detail": str(exc)[:200], "published": []}
            self._publish_summary = summary
            if not summary.get("ok"):
                parsed.update(ok=False, reason_code=summary.get("reason_code") or "ARTIFACT_PUBLISH_FAILED",
                              detail=summary.get("detail"))
        self._write_client_report(task, parsed)
        if parsed.get("ok") and self._sessions is not None:
            try:
                self._sessions.attach(
                    self._session_key(task), parsed["session_id"], backend="cli",
                    workspace=self._run_root(task) / "work",
                    model=effective_model,
                    effort=effective_effort,
                )
            except CodexError as exc:
                parsed.update({"ok": False, "reason_code": exc.code,
                               "detail": exc.detail})
        return parsed

    # ------------------------------------------------------- atomic artifacts
    def _ingest_terminal(self, state, response):
        self._publish_summary = None
        if response.get("timed_out") is True or response.get("timeout") is True:
            state.transition(
                "TIMEOUT",
                "TIMEOUT",
                detail=response.get("detail") or "broker terminated process on wall-clock timeout",
                replay_allowed=False,
                next_attempt_required=True,
            )
            state.event("TIMEOUT_OBSERVED", {"exit_code": response.get("exit_code")})
            return self._envelope_for_state("poll", state)
        if response.get("cancelled") is True:
            state.transition(
                "CANCELLED",
                "CANCELLED",
                detail=response.get("detail") or "broker confirmed process cancellation",
                replay_allowed=False,
                next_attempt_required=True,
            )
            return self._envelope_for_state("poll", state)

        document = state.get()
        task = self._task_from_state(document)
        exit_code = response.get("exit_code")
        if exit_code not in (None, 0):
            from agenthub_workers.stdio import read_text
            stdout_path = self._stdout_path(document, response)
            stderr_path = self._stderr_path(document, response)
            stdout_text = read_text(stdout_path) if stdout_path else ""
            stderr_text = read_text(stderr_path) if stderr_path else ""
            state.update(
                stdout_path=str(stdout_path) if stdout_path else None,
                stderr_path=str(stderr_path) if stderr_path else None,
            )
            parsed = self.parse_stdout(stdout_text, stderr_text, exit_code, task)
            reason_code = parsed.get("reason_code") or "PROCESS_EXITED_NONZERO"
            detail = parsed.get("detail") or f"client exit code {exit_code}"
            report = parsed.get("client_report") or {
                "protocol": "codex-exec-jsonl",
                "exit_code": exit_code,
                "requested_model": parsed.get("requested_model") or self.config.get("model") or "UNKNOWN",
                "reported_model": parsed.get("reported_model") or "UNKNOWN",
                "usage": parsed.get("usage"),
                "detail": detail,
            }
            if reason_code in {"QUOTA_EXHAUSTED", "UNAUTHENTICATED"}:
                state.transition(
                    "BLOCKED",
                    reason_code,
                    detail=detail,
                    session_id=parsed.get("session_id"),
                    client_report=report,
                    client_terminal=True,
                    replay_allowed=False,
                    next_attempt_required=True,
                )
                return self._envelope_for_state("poll", state)
            state.transition(
                "FAILED",
                reason_code,
                detail=detail,
                session_id=parsed.get("session_id"),
                client_report=report,
                client_terminal=True,
                replay_allowed=False,
                next_attempt_required=True,
            )
            state.event("PROCESS_EXIT", {"exit_code": exit_code, "reason_code": reason_code})
            return self._envelope_for_state("poll", state)

        envelope = super()._ingest_terminal(state, response)
        envelope["data"]["artifact_publish"] = self._publish_summary
        return envelope

    def _write_client_report(self, task, parsed):
        if not isinstance(parsed, dict) or not parsed.get("ok"):
            return None
        path = self._run_root(task) / "outputs" / "client_report.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "agenthub.client-report/1",
            "task_id": task["task_id"],
            "run_id": task["run_id"],
            "attempt_id": task["attempt_id"],
            "client_id": task["client_id"],
            "session_id": parsed.get("session_id"),
            "model_id": parsed.get("model_id"),
            "requested_model": parsed.get("requested_model") or self.config.get("model") or "UNKNOWN",
            "reported_model": parsed.get("reported_model") or "UNKNOWN",
            "usage": parsed.get("usage"),
            "usage_normalized": parsed.get("usage_detail"),
            "stop_reason": parsed.get("stop_reason"),
            "text": parsed.get("text"),
            "client_report": parsed.get("client_report"),
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        return path
