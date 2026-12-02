"""WorkBuddy / CodeBuddy headless adapter (official CLI, stream-json).

Verified official surface (WorkBuddy 5.11.3 bundles CodeBuddy CLI 2.176.0):

    codebuddy -p "<prompt>" --output-format stream-json
    codebuddy --json-schema '<schema>'
    codebuddy -r <session_id>
    codebuddy --permission-mode default --tools ""

The adapter never uses ``-y``/``--dangerously-*``: permission prompts are left
intact (the headless process denies what it cannot ask for, and the denial is
reported as ``CLIENT_PERMISSION_REQUIRED`` instead of being bypassed).

Authentication is a hard blocker in this profile: an unauthenticated headless
run is reported as ``MANUAL_REQUIRED`` so the caller knows a human login is
needed, without pretending the client ran.
"""

from __future__ import annotations

import json

from ..base import CliWorkerAdapter
from ..stdio import StreamProtocolError, decode_jsonl_text
from ._artifact_sync import ArtifactSyncMixin
from .codex import validate_schema

TOOL_BLOCK_TYPES = {"tool_use", "tool_result"}


class WorkBuddyHeadlessError(ValueError):
    pass


def _error(code, detail, **extra):
    result = {
        "ok": False, "reason_code": code, "detail": detail,
        "session_id": None, "model_id": None, "text": None, "usage": None,
        "client_report": None, "event_count": 0, "event_types": [],
        "stop_reason": None,
    }
    result.update(extra)
    return result


def parse_workbuddy_stream(stdout_text, *, expected_model=None, schema=None):
    try:
        events = decode_jsonl_text(stdout_text or "")
    except StreamProtocolError as exc:
        return _error(exc.code, exc.detail)
    if not events:
        return _error("NO_TERMINAL_EVENT", "WorkBuddy emitted no stream-json events")

    session_id = None
    model = None
    tools = []
    texts = []
    tool_calls = []
    result = None
    event_types = []
    for event in events:
        event_type = event.get("type")
        event_types.append(event_type)
        if event_type == "system" and event.get("subtype") == "init":
            session_id = event.get("session_id") or session_id
            model = event.get("model") or model
            tools = list(event.get("tools") or [])
        elif event_type == "assistant":
            message = event.get("message") or {}
            model = message.get("model") or model
            for block in message.get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    texts.append(block["text"])
                elif block.get("type") == "tool_use":
                    tool_calls.append(block.get("name"))
        elif event_type == "result":
            result = event

    if result is None:
        return _error("NO_TERMINAL_EVENT", "WorkBuddy emitted no result event",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id)
    errors = [str(item) for item in (result.get("errors") or [])]
    joined_error = " ".join(errors).lower()
    if "authentication required" in joined_error or "please use /login" in joined_error:
        return _error("CLIENT_AUTH_REQUIRED",
                      "WorkBuddy CLI is not logged in; a human login is required",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id, tools=tools,
                      client_report={"protocol": "workbuddy-stream-json",
                                     "subtype": result.get("subtype"),
                                     "errors": errors})
    if result.get("permission_denials"):
        return _error("CLIENT_PERMISSION_REQUIRED",
                      "WorkBuddy denied a tool without an interactive prompt",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id,
                      client_report={"permission_denials": result.get("permission_denials")})
    if result.get("is_error") is not False or result.get("subtype") not in {"success"}:
        return _error("CLIENT_ERROR_EVENT",
                      "WorkBuddy result is not success: %s" % result.get("subtype"),
                      event_count=len(events), event_types=event_types,
                      session_id=session_id, client_report={"errors": errors})
    if not session_id:
        return _error("SESSION_MISSING", "WorkBuddy emitted no session id",
                      event_count=len(events), event_types=event_types)
    text = "".join(texts).strip()
    if not text:
        return _error("INVALID_EVENT", "WorkBuddy emitted no assistant text",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id)
    if expected_model and expected_model not in {"auto", ""} and model and model != expected_model:
        return _error("MODEL_MISMATCH", "WorkBuddy model differs from the configured model",
                      event_count=len(events), event_types=event_types)

    document = None
    if isinstance(schema, dict):
        try:
            document = json.loads(text)
        except ValueError:
            return _error("OUTPUT_SCHEMA_INVALID", "result text is not JSON",
                          event_count=len(events), event_types=event_types,
                          session_id=session_id)
        valid, detail = validate_schema(document, schema)
        if not valid:
            return _error("OUTPUT_SCHEMA_INVALID", detail,
                          event_count=len(events), event_types=event_types,
                          session_id=session_id)

    return {
        "ok": True, "reason_code": "OK", "detail": None,
        "session_id": str(session_id),
        "model_id": str(model or "auto"),
        "text": text,
        "usage": result.get("usage") if isinstance(result.get("usage"), dict) else None,
        "client_report": {
            "protocol": "workbuddy-stream-json",
            "subtype": result.get("subtype"),
            "num_turns": result.get("num_turns"),
            "duration_ms": result.get("duration_ms"),
            "duration_api_ms": result.get("duration_api_ms"),
            "total_cost_usd": result.get("total_cost_usd"),
            "usage": result.get("usage"),
            "model_usage": result.get("modelUsage"),
            "tools_advertised": tools,
            "tool_calls": tool_calls,
            "structured_output": document is not None,
        },
        "event_count": len(events),
        "event_types": event_types,
        "stop_reason": result.get("subtype"),
    }


class WorkBuddyHeadlessAdapter(ArtifactSyncMixin, CliWorkerAdapter):
    adapter_id = "workbuddy-headless-adapter"
    client_id = "workbuddy-headless"
    client_kind = "stdio-stream-json"
    auto_dispatch_candidate = True
    supported = True

    def capabilities(self):
        caps = super().capabilities()
        caps.update({
            "client_family": "WorkBuddy / CodeBuddy CLI (official headless)",
            "official_interfaces": ["-p/--print", "--output-format stream-json",
                                    "--json-schema", "-r/--resume", "--acp"],
            "structured_output": True,
            "session_resume": True,
            "cancel_semantics": "process tree terminated through the Host broker",
            "quota_observability": "result.usage + modelUsage",
            "permission_policy": "never uses -y or bypassPermissions",
            "requires": ["desktop login (manual step)"],
        })
        return caps

    def build_argv(self, task, work_dir, session_id):
        executable = self.config["executable"]
        prefix = [str(part) for part in (self.config.get("argv_prefix") or [])]
        if not prefix:
            raise WorkBuddyHeadlessError("argv_prefix must contain the CodeBuddy CLI entry")
        mode = str(self.config.get("permission_mode") or "default")
        if mode in {"bypassPermissions", "dontAsk"}:
            raise WorkBuddyHeadlessError("permission mode %r bypasses prompts" % mode)
        argv = [executable] + prefix + ["-p", task["prompt"],
                                        "--output-format", "stream-json",
                                        "--permission-mode", mode]
        tools = self.config.get("tools")
        if tools is not None:
            argv += ["--tools", str(tools)]
        schema = self.config.get("output_schema")
        if isinstance(schema, dict):
            argv += ["--json-schema", json.dumps(schema, ensure_ascii=False,
                                                 separators=(",", ":"))]
        if session_id:
            argv += ["-r", str(session_id)]
        if self.config.get("model"):
            argv += ["-m", str(self.config["model"])]
        return argv

    def parse_stdout(self, stdout_text, stderr_text, exit_code, task):
        result = parse_workbuddy_stream(stdout_text,
                                        expected_model=self.config.get("model"),
                                        schema=self.config.get("output_schema"))
        self._write_client_report(task, result)
        return result

    def _ingest_terminal(self, state, response):
        """Map auth/permission blockers to MANUAL_REQUIRED instead of REJECTED."""
        result = super()._ingest_terminal(state, response)
        document = state.get()
        if document.get("status") == "REJECTED" and document.get("reason_code") in {
                "CLIENT_AUTH_REQUIRED", "CLIENT_PERMISSION_REQUIRED"}:
            state.transition("MANUAL_REQUIRED", document["reason_code"],
                             detail=document.get("reason_detail"),
                             replay_allowed=False, next_attempt_required=True,
                             manual_action=("log in to WorkBuddy with /login"
                                            if document["reason_code"] == "CLIENT_AUTH_REQUIRED"
                                            else "grant the tool permission interactively"))
            return self._envelope_for_state("poll", state)
        return result

    def poll(self, task):
        """A timed-out headless run may still have printed an auth blocker.

        WorkBuddy keeps the process alive after the auth error, so the broker
        reports TIMEOUT.  Parse the captured stream and report MANUAL_REQUIRED
        instead of a misleading timeout.
        """
        envelope = super().poll(task)
        if envelope.get("status") != "TIMEOUT":
            return envelope
        state = self._state_for(task)
        document = state.get()
        from ..stdio import read_text  # noqa: WPS433
        stdout_path = self._stdout_path(document, {})
        if stdout_path is None:
            return envelope
        text = read_text(stdout_path)
        if not _stream_has_auth_error(text):
            return envelope
        session_id = _stream_session_id(text)
        state.transition("MANUAL_REQUIRED", "CLIENT_AUTH_REQUIRED",
                         detail="WorkBuddy CLI is not logged in; a human login is required",
                         session_id=session_id,
                         replay_allowed=False, next_attempt_required=True,
                         manual_action="log in to WorkBuddy with /login")
        state.event("AUTH_BLOCKER_OBSERVED", {"from": "TIMEOUT"})
        return self._envelope_for_state("poll", state, status="MANUAL_REQUIRED",
                                        reason_code="CLIENT_AUTH_REQUIRED")


def _iter_events(text):
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def _stream_has_auth_error(text):
    for event in _iter_events(text):
        message = event.get("message") or {}
        for block in message.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                if "authentication required" in str(block.get("text") or "").lower():
                    return True
        for error in event.get("errors") or []:
            if "authentication required" in str(error).lower():
                return True
    return False


def _stream_session_id(text):
    for event in _iter_events(text):
        if event.get("session_id"):
            return str(event["session_id"])
    return None
