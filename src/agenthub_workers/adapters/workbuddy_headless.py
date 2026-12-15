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
import os
import re
import shutil
from pathlib import Path

from ..base import CliWorkerAdapter
from ..stdio import StreamProtocolError, decode_jsonl_text
from ._artifact_sync import ArtifactSyncMixin
from .codex import validate_schema
from .workbuddy_usage import summarize_stream_usage

TOOL_BLOCK_TYPES = {"tool_use", "tool_result"}
EXECUTION_MODES = {"model_only", "agent_runtime"}
DEFAULT_CN_INSTALL_ROOT = "%LOCALAPPDATA%\\Programs\\WorkBuddy"
DEFAULT_CN_IDENTITY = {
    "product_name": "WorkBuddy",
    "endpoint": "https://www.workbuddy.cn",
    "is_oversea": False,
}


def _semver_key(name: str) -> tuple[int, ...]:
    parts = [int(token) for token in re.findall(r"\d+", name)]
    return tuple(parts) if parts else (0,)


def discover_workbuddy_cn_cli(install_root=None, node_executable=None):
    """Discover the official WorkBuddy CN bundled Headless CLI without reading credentials.

    Checks versioned installs (``versions/<ver>/resources/app.asar.unpacked/cli``)
    newest-first, then falls back to the legacy unversioned ``resources/...`` layout.
    Validates ``product.json`` identity and ``node_modules`` presence.
    """
    raw_root = str(install_root or DEFAULT_CN_INSTALL_ROOT)
    expanded_root = Path(os.path.expandvars(raw_root))
    node_path = (
        os.path.expandvars(str(node_executable))
        if node_executable
        else (shutil.which("node.exe") or shutil.which("node"))
    )
    base = {
        "schema": "agenthub.workbuddy.cli-discovery/1",
        "region": "CN",
        "available": False,
        "reason_code": "CLI_NOT_FOUND",
        "install_root": str(expanded_root),
        "app_version": None,
        "cli_entry": None,
        "product_json": None,
        "node_executable": node_path,
        "dependencies_present": False,
        "product_identity": None,
        "warnings": [],
    }
    if not expanded_root.is_dir():
        base["reason_code"] = "INSTALL_ROOT_NOT_FOUND"
        return base

    candidates = []
    versions_dir = expanded_root / "versions"
    if versions_dir.is_dir():
        version_dirs = [
            child for child in versions_dir.iterdir()
            if child.is_dir() and not child.name.startswith(".")
        ]
        version_dirs.sort(key=lambda item: _semver_key(item.name), reverse=True)
        for vdir in version_dirs:
            candidates.append((vdir.name, vdir / "resources" / "app.asar.unpacked" / "cli"))
    candidates.append(("legacy", expanded_root / "resources" / "app.asar.unpacked" / "cli"))

    for app_version, cli_dir in candidates:
        entry = cli_dir / "dist" / "codebuddy-lite-wb.mjs"
        pjson = cli_dir / "product.json"
        if not entry.is_file():
            continue
        base["app_version"] = app_version
        base["cli_entry"] = str(entry)
        base["product_json"] = str(pjson) if pjson.is_file() else None
        deps_dir = cli_dir / "node_modules"
        deps_ok = deps_dir.is_dir()
        base["dependencies_present"] = deps_ok
        if not pjson.is_file():
            base["reason_code"] = "PRODUCT_JSON_MISSING"
            return base
        try:
            doc = json.loads(pjson.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            base["reason_code"] = "PRODUCT_JSON_INVALID"
            return base
        if doc.get("productName") != DEFAULT_CN_IDENTITY["product_name"]:
            base["reason_code"] = "PRODUCT_IDENTITY_MISMATCH"
            return base
        if bool(doc.get("isOversea")) != DEFAULT_CN_IDENTITY["is_oversea"]:
            base["reason_code"] = "PRODUCT_REGION_MISMATCH"
            return base
        if str(doc.get("endpoint") or "") != DEFAULT_CN_IDENTITY["endpoint"]:
            base["reason_code"] = "PRODUCT_ENDPOINT_MISMATCH"
            return base
        base["product_identity"] = {
            "product_name": doc.get("productName"),
            "endpoint": doc.get("endpoint"),
            "is_oversea": bool(doc.get("isOversea")),
            "install_root": str(expanded_root),
            "product_json": str(pjson),
            "verify_before_launch": True,
        }
        if doc.get("genieVersion"):
            base["app_version"] = str(doc["genieVersion"])
        if not deps_ok:
            base["reason_code"] = "CLI_DEPENDENCIES_MISSING"
            return base
        if not node_path:
            base["reason_code"] = "NODE_EXECUTABLE_NOT_FOUND"
            return base
        base["available"] = True
        base["reason_code"] = "OK"
        return base

    return base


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
    usage_summary = summarize_stream_usage(events, result)
    quota_markers = ("insufficient credit", "credits exhausted", "quota exceeded",
                     "not enough credits", "credit balance")
    if any(marker in joined_error for marker in quota_markers):
        return _error("CLIENT_QUOTA_EXHAUSTED",
                      "WorkBuddy reported an exhausted credit balance",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id, tools=tools,
                      client_report={"protocol": "workbuddy-stream-json",
                                     "subtype": result.get("subtype"),
                                     "errors": errors, "credits": usage_summary})
    if "authentication required" in joined_error or "please use /login" in joined_error:
        return _error("CLIENT_AUTH_REQUIRED",
                      "WorkBuddy CLI is not logged in; a human login is required",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id, tools=tools,
                      client_report={"protocol": "workbuddy-stream-json",
                                     "subtype": result.get("subtype"),
                                     "errors": errors, "credits": usage_summary})
    if result.get("permission_denials"):
        return _error("CLIENT_PERMISSION_REQUIRED",
                      "WorkBuddy denied a tool without an interactive prompt",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id,
                      client_report={"permission_denials": result.get("permission_denials"),
                                     "credits": usage_summary})
    if result.get("is_error") is not False or result.get("subtype") not in {"success"}:
        return _error("CLIENT_ERROR_EVENT",
                      "WorkBuddy result is not success: %s" % result.get("subtype"),
                      event_count=len(events), event_types=event_types,
                      session_id=session_id,
                      client_report={"errors": errors, "credits": usage_summary})
    if not session_id:
        return _error("SESSION_MISSING", "WorkBuddy emitted no session id",
                      event_count=len(events), event_types=event_types)
    text = "".join(texts).strip()
    if not text:
        return _error("INVALID_EVENT", "WorkBuddy emitted no assistant text",
                      event_count=len(events), event_types=event_types,
                      session_id=session_id)
    if expected_model and expected_model not in {"auto", "", "UNKNOWN"}:
        if not model:
            return _error("MODEL_UNVERIFIED",
                          "WorkBuddy did not report the model that produced the result",
                          event_count=len(events), event_types=event_types,
                          session_id=session_id)
        if model != expected_model:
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
        "model_id": str(model or "UNKNOWN"),
        "text": text,
        "usage": result.get("usage") if isinstance(result.get("usage"), dict) else None,
        "client_report": {
            "protocol": "workbuddy-stream-json",
            "subtype": result.get("subtype"),
            "model_id": str(model or "UNKNOWN"),
            "num_turns": result.get("num_turns"),
            "duration_ms": result.get("duration_ms"),
            "duration_api_ms": result.get("duration_api_ms"),
            "total_cost_usd": result.get("total_cost_usd"),
            "usage": result.get("usage"),
            "model_usage": result.get("modelUsage"),
            "tools_advertised": tools,
            "tool_calls": tool_calls,
            "structured_output": document is not None,
            "credits": usage_summary,
            "credit_status": usage_summary.get("credit_status"),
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
            "region": self.config.get("region") or "CN",
            "official_interfaces": ["-p/--print", "--output-format stream-json",
                                    "--json-schema", "-r/--resume", "--acp"],
            "structured_output": True,
            "session_resume": True,
            "cancel_semantics": "process tree terminated through the Host broker",
            "quota_observability": "result.usage + usage_update credits (per turn)",
            "credit_reporting": True,
            "permission_policy": "never uses -y or bypassPermissions",
            "requires": ["desktop login (manual step)"],
            "product_identity_guard": bool(self.config.get("product_identity")),
            "execution_modes": ["model_only", "agent_runtime"],
            "current_execution_mode": str(self.config.get("execution_mode") or (
                "model_only" if self.config.get("tools") == "" else "agent_runtime"
            )),
            "cli_discovery": "official_versioned_install",
        })
        return caps

    def _verify_product_identity(self, expected, *, entry_path=None):
        """Refuse to launch a CLI bundle that is not the configured product.

        The same CodeBuddy binary ships in the China and international builds;
        only ``cli/product.json`` tells them apart.  A mismatch would send the
        wrong region's credentials to the wrong endpoint, so it is a hard error.
        """
        path = Path(os.path.expandvars(str(expected.get("product_json") or "")))
        if not path.is_file():
            raise WorkBuddyHeadlessError("product.json not found: %s" % path)
        document = json.loads(path.read_text(encoding="utf-8"))
        if document.get("productName") != expected.get("product_name"):
            raise WorkBuddyHeadlessError(
                "product identity mismatch: %r != %r"
                % (document.get("productName"), expected.get("product_name")))
        if bool(document.get("isOversea")) != bool(expected.get("is_oversea")):
            raise WorkBuddyHeadlessError("product region mismatch (isOversea)")
        endpoint = str(expected.get("endpoint") or "")
        if endpoint and str(document.get("endpoint") or "") != endpoint:
            raise WorkBuddyHeadlessError("product endpoint mismatch: %r" % document.get("endpoint"))
        root = os.path.normpath(os.path.expandvars(str(expected.get("install_root") or "")))
        raw_entry = entry_path if entry_path is not None else (self.config.get("argv_prefix") or [""])[0]
        entry = os.path.normpath(os.path.expandvars(str(raw_entry)))
        if root and entry and not entry.lower().startswith(root.lower()):
            raise WorkBuddyHeadlessError("CLI entry is outside the verified install root")

    def build_argv(self, task, work_dir, session_id):
        executable_raw = self.config.get("executable")
        prefix = [os.path.expandvars(str(part)) for part in (self.config.get("argv_prefix") or [])]
        identity = self.config.get("product_identity")
        if (not prefix or not executable_raw) and self.config.get("auto_discover_cli"):
            discovery = discover_workbuddy_cn_cli(
                install_root=self.config.get("install_root"),
                node_executable=executable_raw,
            )
            if not discovery.get("available"):
                raise WorkBuddyHeadlessError(
                    "WorkBuddy CN CLI discovery failed: %s" % discovery.get("reason_code")
                )
            executable_raw = executable_raw or discovery["node_executable"]
            if not prefix:
                prefix = [discovery["cli_entry"]]
            if not isinstance(identity, dict):
                identity = discovery["product_identity"]
        if not executable_raw:
            raise WorkBuddyHeadlessError("executable must be configured")
        executable = os.path.expandvars(str(executable_raw))
        if not prefix:
            raise WorkBuddyHeadlessError("argv_prefix must contain the CodeBuddy CLI entry")
        if isinstance(identity, dict) and identity.get("verify_before_launch"):
            self._verify_product_identity(identity, entry_path=prefix[0])
        extra = [str(item) for item in (self.config.get("extra_args") or [])]
        forbidden = {"-y", "--dangerously-skip-permissions",
                     "--dangerously-bypass-approvals-and-sandbox"}
        if any(item in forbidden for item in extra):
            raise WorkBuddyHeadlessError("extra_args must not bypass permissions")
        mode = str(self.config.get("permission_mode") or "default")
        if mode in {"bypassPermissions", "dontAsk"}:
            raise WorkBuddyHeadlessError("permission mode %r bypasses prompts" % mode)
        exec_mode = self.config.get("execution_mode")
        if exec_mode is not None and exec_mode not in EXECUTION_MODES:
            raise WorkBuddyHeadlessError("unsupported execution_mode: %r" % exec_mode)
        argv = [executable] + prefix + extra + ["-p", task["prompt"],
                                                "--output-format", "stream-json",
                                                "--permission-mode", mode]
        tools = self.config.get("tools")
        if exec_mode == "model_only":
            argv.append("--tools=")
        elif exec_mode == "agent_runtime":
            tool_val = str(tools if tools not in (None, "") else "Read,Edit,Write")
            argv += ["--tools", tool_val]
        elif tools is not None:
            tool_val = str(tools)
            if tool_val == "":
                argv.append("--tools=")
            else:
                argv += ["--tools", tool_val]
        schema = self.config.get("output_schema")
        if isinstance(schema, dict):
            argv += ["--json-schema", json.dumps(schema, ensure_ascii=False,
                                                 separators=(",", ":"))]
        if self.config.get("max_turns") is not None:
            max_turns = int(self.config["max_turns"])
            if max_turns < 1:
                raise WorkBuddyHeadlessError("max_turns must be >= 1")
            argv += ["--max-turns", str(max_turns)]
        if self.config.get("strict_mcp_config"):
            argv.append("--strict-mcp-config")
        if self.config.get("no_session_persistence"):
            argv.append("--no-session-persistence")
        if session_id:
            argv += ["-r", str(session_id)]
        model = str(self.config.get("model") or "").strip()
        if model and model not in {"auto", "UNKNOWN"}:
            argv += ["--model", model]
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
        if document.get("status") == "REJECTED" \
                and document.get("reason_code") == "CLIENT_QUOTA_EXHAUSTED":
            state.transition("BLOCKED", "CLIENT_QUOTA_EXHAUSTED",
                             detail=document.get("reason_detail"),
                             replay_allowed=False, next_attempt_required=False,
                             manual_action=("wait for the credit reset or select a zero-credit "
                                            "model; AgentHub never auto-pays"))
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
