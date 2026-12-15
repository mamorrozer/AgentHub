"""Codex adapter over the official ``codex exec`` CLI (project-gated).

TASK46 replaces the hard-coded ``CODEX_DISABLED`` stub with a real adapter that
uses only official programmatic surfaces:

* ``codex exec --json``               - JSONL event stream
* ``codex exec --output-schema``      - structured final response
* ``codex exec -o``                   - last message captured to a file
* ``codex exec resume <thread_id>``   - session continuation
* ``-C/--sandbox``                    - workspace scoping

Enablement is data, not code: the adapter refuses to run unless the project
configuration says ``enabled`` and ``subscription_status == available``.  When
the subscription is unavailable the policy layer routes to another client; the
adapter itself never patches that decision.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..base import CliWorkerAdapter
from ..stdio import StreamProtocolError, decode_jsonl_text
from ._artifact_sync import ArtifactSyncMixin

ALLOWED_SANDBOXES = {"read-only", "workspace-write"}
TOOL_ITEM_TYPES = {"command_execution", "file_change", "mcp_tool_call", "web_search",
                   "reasoning", "todo_list", "collab_tool_call"}


class CodexRequestError(ValueError):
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


def validate_schema(document, schema):
    """Minimal JSON-Schema check for the structured-output contract."""
    if not isinstance(schema, dict):
        return True, None
    if schema.get("type") == "object":
        if not isinstance(document, dict):
            return False, "structured output is not a JSON object"
        for key in schema.get("required") or []:
            if key not in document:
                return False, "structured output missing key: %s" % key
        if schema.get("additionalProperties") is False:
            allowed = set((schema.get("properties") or {}).keys())
            extra = set(document.keys()) - allowed
            if extra:
                return False, "structured output has unexpected keys: %s" % sorted(extra)
        for key, spec in (schema.get("properties") or {}).items():
            if key not in document or not isinstance(spec, dict):
                continue
            expected = spec.get("type")
            value = document[key]
            checks = {
                "integer": (int,), "string": (str,), "number": (int, float),
                "boolean": (bool,), "object": (dict,), "array": (list,),
            }
            if expected in checks and not isinstance(value, checks[expected]):
                return False, "structured output key %s is not %s" % (key, expected)
    return True, None


class CodexExecAdapter(ArtifactSyncMixin, CliWorkerAdapter):
    adapter_id = "codex-exec-adapter"
    client_id = "codex"
    client_kind = "stdio-jsonl"
    # Codex requires an explicit provider task and owner-approved profile; it
    # is never selected as an automatic fallback route.
    auto_dispatch_candidate = False
    supported = True

    # ------------------------------------------------------------------ gate
    def _project_gate(self):
        """Project-level enablement and subscription / auth availability."""
        if self.config.get("project_enabled") is False:
            return "PROJECT_DISABLED_CODEX", "project configuration disabled Codex"
        if self.config.get("enabled") is not True:
            return "PROJECT_DISABLED_CODEX", "project configuration disabled Codex"
        auth_mode = str(self.config.get("auth_mode") or "chatgpt_oauth").strip().lower()
        status = str(self.config.get("subscription_status") or "unknown").lower()
        if auth_mode == "api_key":
            pass
        elif status == "unavailable":
            return ("CODEX_SUBSCRIPTION_UNAVAILABLE",
                    "project configuration reports the Codex subscription as unavailable")
        elif status != "available":
            return ("CODEX_SUBSCRIPTION_UNKNOWN",
                    "project configuration must state subscription_status=available")
        if not self.config.get("model") or not self.config.get("reasoning_effort"):
            return ("CODEX_MODEL_CONFIGURATION_REQUIRED",
                    "explicit model and reasoning_effort are required before launch")
        return None, None

    def _preflight(self):
        code, detail = self._project_gate()
        if code:
            return {"ok": False, "reason_code": code, "detail": detail}
        return super()._preflight()

    def doctor(self):
        code, detail = self._project_gate()
        if code:
            return self._base_envelope("doctor", None, "BLOCKED", code,
                                       reason_detail=detail,
                                       data={"capabilities": self.capabilities()})
        return super().doctor()

    def capabilities(self):
        caps = super().capabilities()
        caps.update({
            "client_family": "Codex CLI (official exec / app-server)",
            "official_interfaces": ["codex exec --json", "codex exec resume",
                                    "codex app-server (stdio JSON-RPC)",
                                    "codex exec --output-schema"],
            "structured_output": True,
            "session_resume": True,
            "cancel_semantics": "process tree terminated through the Host broker",
            "quota_observability": "turn.completed.usage",
            "project_gated": True,
            "requires": ["executable pin", "enabled=true", "subscription_status=available"],
        })
        return caps

    # ----------------------------------------------------------------- argv
    def build_argv(self, task, work_dir, session_id):
        prompt = str(task["prompt"])
        if len(prompt) > 4096 or "\x00" in prompt:
            raise CodexRequestError("prompt must be at most 4096 characters without NUL")
        task = dict(task, prompt=prompt.replace("\r", " ").replace("\n", " "))
        executable = self.config["executable"]
        prefix = [str(part) for part in (self.config.get("argv_prefix") or [])]
        sandbox = str(self.config.get("sandbox") or "workspace-write")
        if sandbox not in ALLOWED_SANDBOXES:
            raise CodexRequestError("sandbox %r is not allowed for this adapter" % sandbox)
        schema = self.config.get("output_schema")
        schema_path = None
        if isinstance(schema, dict):
            schema_path = Path(work_dir) / "output_schema.json"
            schema_path.write_text(json.dumps(schema, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        last_message = Path(work_dir) / "codex_last_message.json"
        model = self.config.get("model")
        effort = self.config.get("reasoning_effort")
        if effort is not None and effort not in {"minimal", "low", "medium", "high", "xhigh"}:
            raise CodexRequestError("invalid reasoning_effort")
        effort_args = ["-c", "model_reasoning_effort=" + json.dumps(effort)] if effort else []

        if session_id:
            argv = [executable] + prefix + ["exec", "resume", "--json",
                                            "--skip-git-repo-check",
                                            "-o", str(last_message)]
            if schema_path:
                argv += ["--output-schema", str(schema_path)]
            if model:
                argv += ["-m", str(model)]
            argv += effort_args
            argv += ["--", str(session_id), task["prompt"]]
            return argv

        argv = [executable] + prefix + ["exec", "--json", "--skip-git-repo-check",
                                        "--sandbox", sandbox, "-C", str(work_dir),
                                        "-o", str(last_message), str(task["prompt"])]
        if schema_path:
            argv[-1:-1] = ["--output-schema", str(schema_path)]
        if model:
            argv[-1:-1] = ["-m", str(model)]
        argv[-1:-1] = effort_args
        argv.insert(len(argv) - 1, "--")
        return argv

    # ---------------------------------------------------------------- parse
    def parse_stdout(self, stdout_text, stderr_text, exit_code, task):
        result = self._parse_stdout(stdout_text, stderr_text, exit_code, task)
        self._write_client_report(task, result)
        return result

    def _parse_stdout(self, stdout_text, stderr_text, exit_code, task):
        try:
            events = decode_jsonl_text(stdout_text or "")
        except StreamProtocolError as exc:
            return _error(exc.code, exc.detail)
        if not events:
            return _error("NO_TERMINAL_EVENT", "codex emitted no JSONL events")

        thread_id = None
        reported_model = None
        messages = []
        usage = None
        terminal = False
        failures = []
        tool_types = []
        event_types = []
        for event in events:
            if isinstance(event.get("model"), str) and event.get("model"):
                reported_model = event["model"]
            event_type = event.get("type")
            event_types.append(event_type)
            if event_type == "thread.started":
                thread_id = event.get("thread_id")
            elif event_type == "turn.completed":
                terminal = True
                usage = event.get("usage")
            elif event_type == "turn.failed":
                failures.append(json.dumps(event.get("error") or event)[:300])
            elif event_type == "error":
                failures.append(str(event.get("message"))[:300])
            elif event_type == "item.completed":
                item = event.get("item") or {}
                item_type = item.get("type")
                if item_type == "agent_message":
                    messages.append(item.get("text") or "")
                elif item_type in TOOL_ITEM_TYPES:
                    tool_types.append(item_type)

        if failures and not terminal:
            msg = failures[0][:300]
            low = (msg + " " + (stderr_text or "")).lower()
            code = "CLIENT_ERROR_EVENT"
            if any(k in low for k in ("unauthenticated", "unauthorized", "invalid api key", "not logged in", "401")):
                code = "UNAUTHENTICATED"
            elif any(k in low for k in ("rate limit", "too many requests", "429")):
                code = "RATE_LIMITED"
            elif any(k in low for k in ("quota", "insufficient_quota", "billing", "credits")):
                code = "QUOTA_EXHAUSTED"
            elif any(k in low for k in ("model not found", "unsupported model", "invalid model")):
                code = "MODEL_UNAVAILABLE"
            elif any(k in low for k in ("not eligible", "eligibility", "entitlement")):
                code = "ACCOUNT_ELIGIBILITY_DENIED"
            return _error(code, msg,
                          event_count=len(events), event_types=event_types)
        if not terminal:
            low_err = (stderr_text or "").lower()
            if any(k in low_err for k in ("unauthenticated", "unauthorized", "401")):
                return _error("UNAUTHENTICATED", (stderr_text or "")[:300],
                              event_count=len(events), event_types=event_types)
            if any(k in low_err for k in ("rate limit", "429")):
                return _error("RATE_LIMITED", (stderr_text or "")[:300],
                              event_count=len(events), event_types=event_types)
            if any(k in low_err for k in ("quota", "insufficient_quota")):
                return _error("QUOTA_EXHAUSTED", (stderr_text or "")[:300],
                              event_count=len(events), event_types=event_types)
            return _error("NO_TERMINAL_EVENT", "codex emitted no turn.completed event",
                          event_count=len(events), event_types=event_types)
        if not thread_id:
            return _error("SESSION_MISSING", "codex emitted no thread id",
                          event_count=len(events), event_types=event_types)
        if not messages:
            return _error("INVALID_EVENT", "codex emitted no agent_message",
                          event_count=len(events), event_types=event_types)

        text = messages[-1]
        expected_model = self.config.get("model")
        schema = self.config.get("output_schema")
        parsed_document = None
        if isinstance(schema, dict):
            try:
                parsed_document = json.loads(text)
            except ValueError:
                return _error("OUTPUT_SCHEMA_INVALID", "final message is not JSON",
                              event_count=len(events), event_types=event_types,
                              session_id=thread_id)
            valid, detail = validate_schema(parsed_document, schema)
            if not valid:
                return _error("OUTPUT_SCHEMA_INVALID", detail,
                              event_count=len(events), event_types=event_types,
                              session_id=thread_id)

        normalized_usage = None
        if isinstance(usage, dict):
            normalized_usage = dict(usage)
            in_tok = int(usage.get("input_tokens") or 0)
            out_tok = int(usage.get("output_tokens") or 0)
            normalized_usage.setdefault("cached_input_tokens", int(usage.get("cached_input_tokens") or 0))
            normalized_usage.setdefault("reasoning_output_tokens", int(usage.get("reasoning_output_tokens") or 0))
            normalized_usage.setdefault("total_tokens", in_tok + out_tok)

        return {
            "ok": True, "reason_code": "OK", "detail": None,
            "session_id": str(thread_id),
            "model_id": reported_model or "UNKNOWN",
            "text": text,
            "usage": normalized_usage,
            "client_report": {
                "protocol": "codex-exec-jsonl",
                "thread_id": str(thread_id),
                "requested_model": expected_model or "UNKNOWN",
                "reported_model": reported_model or "UNKNOWN",
                "reasoning_effort": self.config.get("reasoning_effort") or "UNKNOWN",
                "usage": normalized_usage,
                "tool_items": tool_types,
                "structured_output": parsed_document is not None,
                "messages": len(messages),
            },
            "event_count": len(events),
            "event_types": event_types,
            "stop_reason": "turn.completed",
        }
