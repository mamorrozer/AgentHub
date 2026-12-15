# -*- coding: utf-8 -*-
"""WorkBuddy CN local HTTP Model-only Worker Adapter (R17-A10-R5).

Implements the standard eight-operation ``BaseWorkerAdapter`` lifecycle over an
owner-approved loopback OpenAI-compatible ``/v1/chat/completions`` endpoint for
pure text and structured JSON analysis tasks.

Hard safety boundaries:
* Loopback hosts only (``127.0.0.1``, ``localhost``, ``::1``).
* Zero redirects (3xx -> ``HTTP_REDIRECT_FORBIDDEN``).
* Zero system proxy inheritance (direct ``http.client`` loopback socket).
* Zero automatic retries (``max_launches=1``, ``retry="FORBIDDEN"``).
* Zero credential reads or vendor auth bypass.
* Never claims Agent file-editing capability (refuses ``agent_runtime`` or
  workspace file artifacts with ``PERMISSION_DENIED``).
* Real mode fails closed with ``COST_BOUNDARY_UNKNOWN`` unless the explicit
  data root holds a signed authority approval with a verified server-side cost
  cap, or the same signed record carries an explicit owner risk waiver.  A
  caller-supplied boolean is never accepted as that proof.
* Honest accounting: distinguishes ``local_http_requests`` (0 or 1),
  ``http_request_sent`` (bool), and ``actual_model_requests`` (0 only when
  proven not sent; ``None``/UNKNOWN whenever an upstream proxy could retry or
  execution is uncertain).
"""

from __future__ import annotations

import hashlib
import http.client
import json
import socket
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from ..base import BaseWorkerAdapter, _hash_value
from ..budget import BudgetError, BudgetLedger
from ..cost_boundary import CHANNEL_MODEL_ONLY_HTTP, resolve_cost_boundary
from ..ids import IdentityError, identity, run_dir_name, validate_task
from ..manifest import (
    ManifestError,
    collect_artifacts,
    normalize_expected_artifacts,
    stage_inputs,
    write_artifact_manifest,
)
from ..status import CLEANABLE_STATUSES, NO_REPLAY_STATUSES
from ..storage import atomic_write_json, path_lock, utc_now
from .codex import validate_schema
from .workbuddy_cn_readiness import _validate_loopback_url
from .workbuddy_evidence import capture_redacted_evidence_bundle, sanitize_text_for_evidence

_QUOTA_MARKERS = (
    "insufficient credit",
    "credits exhausted",
    "quota exceeded",
    "not enough credits",
    "credit balance",
    "insufficient_quota",
)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _float_or_none(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value >= 0:
        return float(value)
    return None


def _normalize_http_usage(raw_usage: Any) -> dict[str, Any] | None:
    if not isinstance(raw_usage, dict):
        return None
    prompt_tokens = _int_or_none(raw_usage.get("prompt_tokens", raw_usage.get("input_tokens")))
    completion_tokens = _int_or_none(raw_usage.get("completion_tokens", raw_usage.get("output_tokens")))
    total_tokens = _int_or_none(raw_usage.get("total_tokens"))
    if prompt_tokens is None and completion_tokens is None and total_tokens is None:
        return None
    return {
        "input_tokens": prompt_tokens,
        "output_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


def _extract_upstream_request_count(headers: Any, payload: dict[str, Any]) -> int | None:
    """Return an explicit upstream request count only if the server declares it."""
    if headers is not None:
        raw_hdr = headers.get("X-AgentHub-Upstream-Requests")
        if raw_hdr is not None:
            try:
                val = int(str(raw_hdr).strip())
                if val >= 0:
                    return val
            except ValueError:
                pass
    raw_usage = payload.get("usage")
    if isinstance(raw_usage, dict):
        val = _int_or_none(raw_usage.get("upstream_requests"))
        if val is not None:
            return val
    return None


def _classify_http_error(status_code: int, body_text: str) -> tuple[str, str, str]:
    """Map non-200 HTTP status to (worker_status, reason_code, detail)."""
    lowered = (body_text or "").lower()
    if 300 <= status_code < 400:
        return ("REJECTED", "HTTP_REDIRECT_FORBIDDEN", f"HTTP {status_code} redirect refused")
    if status_code == 401:
        return ("MANUAL_REQUIRED", "CLIENT_AUTH_REQUIRED", "HTTP 401 authentication required")
    if status_code == 403:
        return ("MANUAL_REQUIRED", "CLIENT_PERMISSION_REQUIRED", "HTTP 403 permission denied")
    if status_code == 402 or (status_code == 429 and any(m in lowered for m in _QUOTA_MARKERS)):
        return ("BLOCKED", "CLIENT_QUOTA_EXHAUSTED", f"HTTP {status_code} quota/credits exhausted")
    if status_code == 429:
        return ("REJECTED", "RATE_LIMITED", "HTTP 429 rate limited (auto-retry forbidden)")
    if status_code >= 500:
        return ("FAILED", "CLIENT_ERROR_EVENT", f"HTTP {status_code} server error")
    return ("FAILED", "CLIENT_ERROR_EVENT", f"HTTP {status_code} client error")


class _InFlightHttpCall:
    """Tracks one single-attempt in-flight loopback HTTP POST."""

    def __init__(self) -> None:
        self.cancel_event = threading.Event()
        self.sent_event = threading.Event()
        self.done_event = threading.Event()
        self.conn_lock = threading.Lock()
        self.conn: http.client.HTTPConnection | None = None
        self.outcome: dict[str, Any] | None = None
        self.thread: threading.Thread | None = None

    def abort_socket(self) -> None:
        self.cancel_event.set()
        with self.conn_lock:
            conn = self.conn
            sock = conn.sock if conn is not None else None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass


class WorkBuddyHttpModelAdapter(BaseWorkerAdapter):
    """Loopback HTTP Model-only adapter for WorkBuddy CN (text & JSON analysis only)."""

    adapter_id = "workbuddy-cn-http-adapter"
    client_id = "workbuddy-cn-http"
    client_kind = "loopback-http-openai-model-only"
    auto_dispatch_candidate = False
    supported = True

    def __init__(self, config, broker=None, state_root=".", *, adapter_id=None, client_id=None):
        super().__init__(config, broker, state_root, adapter_id=adapter_id, client_id=client_id)
        self.connect_timeout_seconds = float(self.config.get("connect_timeout_seconds", 5.0))
        self.read_timeout_seconds = float(self.config.get("read_timeout_seconds", 60.0))
        self.max_tokens = int(self.config.get("max_tokens", 512))
        self._inflight_lock = threading.Lock()
        self._inflight: dict[str, _InFlightHttpCall] = {}
        self._cost_boundary_state: dict[str, Any] = {}

    def capabilities(self):
        caps = super().capabilities()
        caps.update({
            "client_family": "WorkBuddy CN Local HTTP (Model-only)",
            "region": self.config.get("region") or "CN",
            "execution_form": "model_only",
            "supports_agent_file_edit": False,
            "structured_output": True,
            "session_resume": False,
            "allow_redirects": False,
            "use_env_proxy": False,
            "retry_policy": "FORBIDDEN",
            "connect_timeout_seconds": self.connect_timeout_seconds,
            "read_timeout_seconds": self.read_timeout_seconds,
            "cancel_semantics": "cooperative pre-send cancel + active socket shutdown",
            "cost_boundary_enforced": True,
        })
        return caps

    def _endpoint_parts(self) -> tuple[bool, str, dict[str, Any]]:
        raw_url = str(self.config.get("endpoint") or "").strip()
        ok, reason, clean = _validate_loopback_url(raw_url)
        if not ok:
            return False, reason, {}
        parsed = urllib.parse.urlparse(clean)
        host = parsed.hostname or "127.0.0.1"
        scheme = parsed.scheme.lower()
        port = parsed.port or (443 if scheme == "https" else 80)
        base_path = parsed.path.rstrip("/")
        rel_path = str(self.config.get("chat_completions_path") or "/v1/chat/completions").strip()
        if not rel_path.startswith("/"):
            rel_path = "/" + rel_path
        if base_path.endswith("/v1") and rel_path.startswith("/v1/"):
            full_path = base_path + rel_path[3:]
        else:
            full_path = base_path + rel_path
        return True, "OK", {
            "scheme": scheme,
            "host": host,
            "port": port,
            "path": full_path,
            "safe_endpoint": f"{scheme}://{host}:{port}{full_path}",
        }

    def _cost_boundary_decision(self) -> dict[str, Any]:
        """Resolve the signed cost-boundary approval for this route.

        The caller may only supply ``{"approval_id": "cbappr-..."}``; every
        boolean in that dict is compared against the signed record and a
        contradiction fails closed.  In test mode no real request is sent, so
        the gate is reported as ``TEST_ONLY`` without pretending to be verified.
        """
        if not self.real_mode:
            return {
                "ok": True,
                "code": "OK",
                "detail": "test_only synthetic endpoint",
                "mode": "TEST_ONLY",
                "server_side_cap_verified": False,
                "max_requests": None,
                "max_cost_usd": None,
            }
        data_root = self.config.get("data_root")
        decision = resolve_cost_boundary(
            data_root=data_root,
            channel=CHANNEL_MODEL_ONLY_HTTP,
            claim=self.config.get("cost_boundary"),
            client_id=self.client_id,
            model=str(self.config.get("model") or "").strip() or None,
        )
        self._cost_boundary_state = decision
        return decision

    def _check_cost_boundary(self) -> tuple[bool, str, str]:
        """Fail closed in real mode when no verifiable cost boundary exists."""
        decision = self._cost_boundary_decision()
        if decision.get("ok") is True:
            if decision.get("mode") == "TEST_ONLY":
                return True, "OK", "test_only synthetic endpoint"
            if decision.get("mode") == "VERIFIED_SERVER_CAP":
                return True, "OK", "signed authority approval with a verified server-side cost cap"
            return True, "OK", "signed authority approval records an explicit owner unbounded-cost risk waiver"
        return (
            False,
            "COST_BOUNDARY_UNKNOWN",
            "%s: %s" % (decision.get("code"), decision.get("detail")),
        )

    def _preflight(self):
        if not self.real_mode and not self.test_only:
            return {
                "ok": False,
                "reason_code": "PREFLIGHT_NOT_APPROVED",
                "detail": "neither real_mode nor test_only is approved",
            }
        if self.config.get("enabled") is not True:
            return {
                "ok": False,
                "reason_code": "CLIENT_NOT_AVAILABLE",
                "detail": "client is disabled in configuration",
            }
        approval_key = "real_preflight_approved" if self.real_mode else "preflight_approved"
        if self.config.get(approval_key) is not True:
            return {
                "ok": False,
                "reason_code": "PREFLIGHT_NOT_APPROVED",
                "detail": f"{approval_key} is not approved",
            }
        if self.config.get("allow_redirects") is True:
            return {
                "ok": False,
                "reason_code": "HTTP_REDIRECT_FORBIDDEN",
                "detail": "HTTP redirects must remain disabled",
            }
        if self.config.get("use_env_proxy") is True:
            return {
                "ok": False,
                "reason_code": "PERMISSION_DENIED",
                "detail": "inheriting environment proxy is forbidden on loopback HTTP route",
            }
        ok_url, url_reason, ep = self._endpoint_parts()
        if not ok_url:
            return {
                "ok": False,
                "reason_code": url_reason,
                "detail": f"endpoint validation failed: {url_reason}",
            }
        model_id = str(self.config.get("model") or "").strip()
        if not model_id or model_id.upper() == "UNKNOWN":
            return {
                "ok": False,
                "reason_code": "MODEL_UNKNOWN",
                "detail": "concrete model id must be configured",
            }
        if self.connect_timeout_seconds <= 0 or self.read_timeout_seconds <= 0:
            return {
                "ok": False,
                "reason_code": "INPUT_INVALID",
                "detail": "connect_timeout_seconds and read_timeout_seconds must be > 0",
            }
        cb_ok, cb_code, cb_detail = self._check_cost_boundary()
        if not cb_ok:
            return {"ok": False, "reason_code": cb_code, "detail": cb_detail}
        return {
            "ok": True,
            "reason_code": "OK",
            "endpoint": ep["safe_endpoint"],
            "cost_boundary_note": cb_detail,
        }

    def doctor(self):
        pre = self._preflight()
        if pre["ok"]:
            status = "SUPPORTED" if self.real_mode else "SUPPORTED_TEST_ONLY"
            reason = "OK"
            detail = (
                "WorkBuddy CN HTTP Model-only route is ready (no request sent)"
                if self.real_mode
                else "Synthetic loopback HTTP Model-only path is ready; real endpoint NOT_RUN"
            )
        else:
            status = "BLOCKED"
            reason = pre["reason_code"]
            detail = pre.get("detail")
        return self._base_envelope(
            "doctor",
            None,
            status,
            reason,
            reason_detail=detail,
            data={
                "capabilities": self.capabilities(),
                "checks": {
                    "endpoint": pre.get("endpoint"),
                    "cost_boundary": pre.get("cost_boundary_note") or pre.get("reason_code"),
                },
                "real_client_status": "VERIFIED" if self.real_mode else "NOT_RUN",
                "test_only": not self.real_mode,
                "model_request": "NONE",
            },
        )

    # --------------------------------------------------------------- prepare
    def prepare(self, task):
        try:
            validate_task(task)
        except (IdentityError, ValueError) as exc:
            return self._base_envelope("prepare", task, "REJECTED", "INPUT_INVALID", reason_detail=str(exc))
        state = self._state_for(task)
        try:
            existing = state.get()
        except FileNotFoundError:
            existing = None
        if existing is not None:
            return self._envelope_for_state(
                "prepare",
                existing,
                status=existing["status"],
                reason_code="IDEMPOTENT_REPLAY",
                data={"idempotent": True},
            )
        state.create(self.adapter_id)
        pre = self._preflight()
        if not pre["ok"]:
            state.transition("BLOCKED", pre["reason_code"], detail=pre.get("detail"))
            return self._envelope_for_state("prepare", state)

        # Model-only route must refuse Agent file-editing requests.
        if task.get("execution_form") == "agent_runtime" or task.get("requires_file_edit") is True:
            state.transition(
                "REJECTED",
                "PERMISSION_DENIED",
                detail="Model-only HTTP route does not support Agent file editing; use workbuddy-cn CLI",
            )
            return self._envelope_for_state("prepare", state)

        try:
            expected = normalize_expected_artifacts(task["expected_artifacts"])
        except ManifestError as exc:
            state.transition("REJECTED", "INPUT_INVALID", detail=str(exc))
            return self._envelope_for_state("prepare", state)

        for entry in expected:
            rel = str(entry.get("path") or "").replace("\\", "/")
            if rel != "client_report.json":
                state.transition(
                    "REJECTED",
                    "PERMISSION_DENIED",
                    detail=(
                        f"Model-only HTTP route cannot produce workspace artifact {rel!r}; "
                        "only client_report.json is supported"
                    ),
                )
                return self._envelope_for_state("prepare", state)

        try:
            staged_inputs = stage_inputs(self._run_root(task), task["inputs"])
        except ManifestError as exc:
            reason = (
                "SENSITIVE_INPUT_REFUSED"
                if "SENSITIVE_INPUT_REFUSED" in str(exc)
                else ("INPUT_HASH_MISMATCH" if "INPUT_HASH_MISMATCH" in str(exc) else "INPUT_INVALID")
            )
            state.transition("REJECTED", reason, detail=str(exc))
            return self._envelope_for_state("prepare", state)

        budget_max = (task.get("budget") or {}).get("max_launches", self.config.get("max_launches", 1))
        # A signed server-side request cap can only lower the launch budget, never raise it.
        cap_requests = (self._cost_boundary_state or {}).get("max_requests")
        if isinstance(cap_requests, int) and not isinstance(cap_requests, bool) and cap_requests >= 1:
            budget_max = min(budget_max, cap_requests)
        ledger = BudgetLedger(self._run_root(task), budget_max, test_only=not self.real_mode)
        try:
            reservation = ledger.reserve(task)
        except BudgetError as exc:
            state.transition("BLOCKED", "BUDGET_EXHAUSTED", detail=str(exc))
            return self._envelope_for_state("prepare", state, budget=ledger.snapshot())

        work_dir = self._run_root(task) / "work"
        output_dir = self._run_root(task) / "outputs"
        work_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)

        _, _, ep = self._endpoint_parts()
        req_model = str(task.get("model") or self.config.get("model") or "").strip()
        prompt_sha = hashlib.sha256(task["prompt"].encode("utf-8")).hexdigest()
        input_sha = _hash_value(staged_inputs)
        local_request = {
            "schema": "agenthub.worker-http-request/1",
            "identity": identity(task),
            "endpoint": ep["safe_endpoint"],
            "model": req_model,
            "prompt": task["prompt"],
            "prompt_sha256": prompt_sha,
            "inputs": staged_inputs,
            "input_manifest_sha256": input_sha,
            "expected_artifacts": expected,
            "connect_timeout_seconds": self.connect_timeout_seconds,
            "read_timeout_seconds": self.read_timeout_seconds,
            "max_tokens": self.max_tokens,
            "output_schema": task.get("output_schema") or self.config.get("output_schema"),
            "created_at": utc_now(),
            "test_only": not self.real_mode,
        }
        atomic_write_json(self._run_root(task) / "request.json", local_request)
        state.update(request=local_request, budget=reservation["snapshot"])
        state.transition(
            "PREPARED",
            "OK",
            prepared={
                "endpoint": ep["safe_endpoint"],
                "model": req_model,
                "prompt_sha256": prompt_sha,
            },
            budget=reservation["snapshot"],
        )
        state.event("PREPARED", {"endpoint": ep["safe_endpoint"], "model": req_model})
        return self._envelope_for_state("prepare", state)

    # ----------------------------------------------------------------- start
    def start(self, task):
        try:
            validate_task(task)
            state = self._state_for(task)
        except (IdentityError, ValueError) as exc:
            return self._base_envelope("start", task, "REJECTED", "INPUT_INVALID", reason_detail=str(exc))
        with path_lock(state.path):
            return self._start_locked(task, state)

    def _start_locked(self, task, state):
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("start", task, "BLOCKED", "PROCESS_NOT_STARTED",
                                       reason_detail="prepare must be called first")
        if document["status"] == "RUNNING":
            return self._envelope_for_state(
                "start",
                document,
                status="RUNNING",
                reason_code="IDEMPOTENT_REPLAY",
                data={"idempotent": True, "no_second_launch": True},
            )
        if document["status"] in {"RESULT_READY", "FAILED", "REJECTED", "CANCELLED"}:
            return self._envelope_for_state(
                "start",
                document,
                status=document["status"],
                reason_code="IDEMPOTENT_REPLAY",
                data={"idempotent": True, "no_second_launch": True},
            )
        if document["status"] in NO_REPLAY_STATUSES:
            return self._envelope_for_state(
                "start",
                document,
                status=document["status"],
                reason_code="NO_SAFE_REPLAY",
                data={"idempotent": False, "no_second_launch": True, "next_attempt_required": True},
            )
        if document["status"] != "PREPARED":
            return self._envelope_for_state(
                "start", document, status=document["status"], reason_code="PROCESS_NOT_STARTED"
            )

        ledger = BudgetLedger(
            self._run_root(task),
            document["budget"]["max_launches"],
            test_only=not self.real_mode,
        )
        consumed = ledger.consume(task)
        call = _InFlightHttpCall()
        run_key = run_dir_name(task)
        with self._inflight_lock:
            self._inflight[run_key] = call

        req_doc = document["request"]
        state.transition(
            "RUNNING",
            "OK",
            launch={
                "transport": "loopback-http",
                "endpoint": req_doc["endpoint"],
                "model": req_doc["model"],
                "started_at": utc_now(),
            },
            budget=consumed["snapshot"],
        )
        state.event("HTTP_REQUEST_DISPATCHED", {"endpoint": req_doc["endpoint"], "model": req_doc["model"]})

        thread = threading.Thread(
            target=self._run_http_call,
            args=(call, req_doc),
            name=f"wb-http-{run_key[:24]}",
            daemon=True,
        )
        call.thread = thread
        thread.start()
        return self._envelope_for_state("start", state)

    def _run_http_call(self, call: _InFlightHttpCall, req_doc: dict[str, Any]) -> None:
        started = time.monotonic()
        _, _, ep = self._endpoint_parts()
        model = str(req_doc["model"])
        payload_body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": req_doc["prompt"]}],
            "stream": False,
            "max_tokens": int(req_doc.get("max_tokens") or self.max_tokens),
        }
        schema = req_doc.get("output_schema")
        if isinstance(schema, dict) and self.config.get("send_response_format"):
            payload_body["response_format"] = {"type": "json_object"}
        body_bytes = json.dumps(payload_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Connection": "close",
        }

        obs: dict[str, Any] = {
            "endpoint": ep["safe_endpoint"],
            "requested_model": model,
            "reported_model": None,
            "http_status": None,
            "local_http_requests": 0,
            "http_request_sent": False,
            "actual_model_requests": 0,
            "external_execution_state": "NOT_SENT",
            "connect_timeout_seconds": self.connect_timeout_seconds,
            "read_timeout_seconds": self.read_timeout_seconds,
            "elapsed_ms": None,
            "response_bytes": None,
            "response_sha256": None,
            "usage": None,
            "cost_usd": None,
            "credits": None,
            "cost_status": "UNKNOWN",
            "zero_cost_assumed": False,
            "error_class": None,
        }

        conn: http.client.HTTPConnection | None = None
        try:
            if call.cancel_event.is_set():
                call.outcome = {
                    "status": "CANCELLED",
                    "reason_code": "CANCELLED",
                    "detail": "cancelled before HTTP connect",
                    "observation": obs,
                }
                return

            conn_cls = (
                http.client.HTTPSConnection if ep["scheme"] == "https" else http.client.HTTPConnection
            )
            conn = conn_cls(ep["host"], ep["port"], timeout=self.connect_timeout_seconds)
            with call.conn_lock:
                call.conn = conn

            # Phase 1: TCP connect with dedicated connect_timeout_seconds
            try:
                conn.connect()
            except (TimeoutError, socket.timeout) as exc:
                obs["error_class"] = type(exc).__name__
                obs["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 2)
                call.outcome = {
                    "status": "TIMEOUT",
                    "reason_code": "HTTP_CONNECT_TIMEOUT",
                    "detail": f"connect timed out after {self.connect_timeout_seconds}s",
                    "observation": obs,
                }
                return
            except OSError as exc:
                obs["error_class"] = type(exc).__name__
                obs["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 2)
                if call.cancel_event.is_set():
                    call.outcome = {
                        "status": "CANCELLED",
                        "reason_code": "CANCELLED",
                        "detail": "cancelled during connect before send",
                        "observation": obs,
                    }
                    return
                call.outcome = {
                    "status": "FAILED",
                    "reason_code": "HTTP_CONNECT_FAILED",
                    "detail": sanitize_text_for_evidence(f"connect failed: {exc}") or "connect failed",
                    "observation": obs,
                }
                return

            if call.cancel_event.is_set():
                obs["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 2)
                call.outcome = {
                    "status": "CANCELLED",
                    "reason_code": "CANCELLED",
                    "detail": "cancelled after connect, before request bytes sent",
                    "observation": obs,
                }
                return

            # Phase 2: Send single POST and read with dedicated read_timeout_seconds
            if conn.sock is not None:
                conn.sock.settimeout(self.read_timeout_seconds)

            call.sent_event.set()
            obs["http_request_sent"] = True
            obs["local_http_requests"] = 1
            obs["actual_model_requests"] = None
            obs["external_execution_state"] = "UNCERTAIN"

            try:
                conn.request("POST", ep["path"], body=body_bytes, headers=headers)
                resp = conn.getresponse()
                http_status = int(resp.status)
                obs["http_status"] = http_status
                raw_bytes = resp.read()
                resp_headers = resp.headers
            except (TimeoutError, socket.timeout) as exc:
                obs["error_class"] = type(exc).__name__
                obs["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 2)
                if call.cancel_event.is_set():
                    call.outcome = {
                        "status": "CANCELLED",
                        "reason_code": "CANCELLED",
                        "detail": "cancelled in flight after request sent; external execution uncertain",
                        "observation": obs,
                    }
                    return
                call.outcome = {
                    "status": "TIMEOUT",
                    "reason_code": "HTTP_READ_TIMEOUT",
                    "detail": f"read timed out after {self.read_timeout_seconds}s; external execution uncertain",
                    "observation": obs,
                }
                return
            except (http.client.HTTPException, OSError, EOFError) as exc:
                obs["error_class"] = type(exc).__name__
                obs["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 2)
                if call.cancel_event.is_set():
                    call.outcome = {
                        "status": "CANCELLED",
                        "reason_code": "CANCELLED",
                        "detail": "cancelled in flight after request sent; external execution uncertain",
                        "observation": obs,
                    }
                    return
                call.outcome = {
                    "status": "UNCERTAIN",
                    "reason_code": "DISCONNECTED",
                    "detail": sanitize_text_for_evidence(f"connection interrupted after send: {exc}")
                    or "connection interrupted after send",
                    "observation": obs,
                }
                return

            obs["elapsed_ms"] = round((time.monotonic() - started) * 1000.0, 2)
            obs["response_bytes"] = len(raw_bytes)
            obs["response_sha256"] = hashlib.sha256(raw_bytes).hexdigest()
            body_text = raw_bytes.decode("utf-8", errors="replace")

            if http_status != 200:
                w_status, r_code, r_detail = _classify_http_error(http_status, body_text)
                if 300 <= http_status < 400 or http_status in {401, 402, 403, 429}:
                    obs["external_execution_state"] = "REJECTED_BY_SERVER"
                call.outcome = {
                    "status": w_status,
                    "reason_code": r_code,
                    "detail": r_detail,
                    "observation": obs,
                }
                return

            try:
                doc = json.loads(body_text)
            except ValueError:
                call.outcome = {
                    "status": "REJECTED",
                    "reason_code": "INVALID_JSON",
                    "detail": "HTTP 200 response is not valid JSON",
                    "observation": obs,
                }
                return

            if not isinstance(doc, dict):
                call.outcome = {
                    "status": "REJECTED",
                    "reason_code": "INVALID_EVENT",
                    "detail": "HTTP 200 JSON payload must be an object",
                    "observation": obs,
                }
                return

            reported_model = str(doc.get("model") or "").strip() or None
            obs["reported_model"] = reported_model
            obs["usage"] = _normalize_http_usage(doc.get("usage"))
            obs["actual_model_requests"] = _extract_upstream_request_count(resp_headers, doc)
            raw_cost = _float_or_none(doc.get("total_cost_usd"))
            if raw_cost is not None:
                obs["cost_usd"] = raw_cost
                obs["cost_status"] = "REPORTED"

            if model not in {"auto", "", "UNKNOWN"} and reported_model != model:
                obs["external_execution_state"] = "COMPLETED_MODEL_MISMATCH"
                call.outcome = {
                    "status": "REJECTED",
                    "reason_code": "MODEL_MISMATCH",
                    "detail": f"requested model {model!r} != reported model {reported_model!r}",
                    "observation": obs,
                }
                return

            choices = doc.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                call.outcome = {
                    "status": "REJECTED",
                    "reason_code": "INVALID_EVENT",
                    "detail": "response missing choices[0]",
                    "observation": obs,
                }
                return
            choice0 = choices[0]
            message = choice0.get("message") if isinstance(choice0.get("message"), dict) else {}
            if message.get("tool_calls") or message.get("function_call"):
                call.outcome = {
                    "status": "REJECTED",
                    "reason_code": "UNEXPECTED_TOOL_EVENT",
                    "detail": "Model-only HTTP route refused unexpected tool_calls in response",
                    "observation": obs,
                }
                return

            text = message.get("content")
            if not isinstance(text, str) or not text.strip():
                call.outcome = {
                    "status": "REJECTED",
                    "reason_code": "INVALID_EVENT",
                    "detail": "response missing non-empty assistant content",
                    "observation": obs,
                }
                return
            text = text.strip()

            structured_doc = None
            if isinstance(schema, dict):
                try:
                    structured_doc = json.loads(text)
                except ValueError:
                    call.outcome = {
                        "status": "REJECTED",
                        "reason_code": "OUTPUT_SCHEMA_INVALID",
                        "detail": "assistant content is not valid JSON for required output_schema",
                        "observation": obs,
                    }
                    return
                valid, detail = validate_schema(structured_doc, schema)
                if not valid:
                    call.outcome = {
                        "status": "REJECTED",
                        "reason_code": "OUTPUT_SCHEMA_INVALID",
                        "detail": detail,
                        "observation": obs,
                    }
                    return

            obs["external_execution_state"] = "COMPLETED"
            call.outcome = {
                "status": "RESULT_READY",
                "reason_code": "OK",
                "detail": None,
                "text": text,
                "structured_output": structured_doc is not None,
                "finish_reason": choice0.get("finish_reason"),
                "response_id": doc.get("id"),
                "observation": obs,
            }
        finally:
            with call.conn_lock:
                if call.conn is not None:
                    try:
                        call.conn.close()
                    except OSError:
                        pass
                    call.conn = None
            call.done_event.set()

    # ------------------------------------------------------------------ poll
    def poll(self, task):
        try:
            validate_task(task)
        except (IdentityError, ValueError) as exc:
            return self._base_envelope("poll", task, "REJECTED", "INPUT_INVALID", reason_detail=str(exc))
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("poll", task, "BLOCKED", "PROCESS_NOT_STARTED",
                                       reason_detail="no prepared attempt")
        if document["status"] != "RUNNING":
            return self._envelope_for_state("poll", document)

        run_key = run_dir_name(task)
        with self._inflight_lock:
            call = self._inflight.get(run_key)

        if call is None:
            state.transition(
                "UNCERTAIN",
                "UNKNOWN_REQUIRES_RECONCILE",
                detail="in-flight HTTP call handle lost; external execution uncertain",
                replay_allowed=False,
                next_attempt_required=True,
                reconcile_required=True,
                external_execution_state="UNCERTAIN",
            )
            return self._envelope_for_state("poll", state)

        if not call.done_event.is_set():
            return self._envelope_for_state(
                "poll",
                document,
                status="RUNNING",
                reason_code="OK",
                data={"http_request_sent": call.sent_event.is_set()},
            )

        with self._inflight_lock:
            self._inflight.pop(run_key, None)

        return self._ingest_http_outcome(task, state, document, call.outcome or {})

    def _ingest_http_outcome(self, task, state, document, outcome: dict[str, Any]):
        obs = outcome.get("observation") or {}
        status = str(outcome.get("status") or "UNCERTAIN")
        reason_code = str(outcome.get("reason_code") or "UNKNOWN_REQUIRES_RECONCILE")
        detail = outcome.get("detail")

        # Release budget ONLY when proven zero bytes were sent to server.
        budget_snapshot = document.get("budget")
        if obs.get("http_request_sent") is False and status != "RESULT_READY":
            ledger = BudgetLedger(
                self._run_root(task),
                document["budget"]["max_launches"],
                test_only=not self.real_mode,
            )
            released = ledger.release(task, reason=f"HTTP_NOT_SENT:{reason_code}")
            budget_snapshot = released["snapshot"]

        state.update(
            http_observation=obs,
            external_execution_state=obs.get("external_execution_state", "UNKNOWN"),
            budget=budget_snapshot,
        )

        if status != "RESULT_READY":
            reconcile_req = status == "UNCERTAIN"
            state.transition(
                status,
                reason_code,
                detail=detail,
                replay_allowed=False,
                next_attempt_required=True,
                reconcile_required=reconcile_req,
            )
            state.event("HTTP_TERMINAL", {"status": status, "reason_code": reason_code})
            self._maybe_capture_failure_evidence(task, state)
            return self._envelope_for_state("poll", state, model_id=obs.get("reported_model") or self.model_id)

        # Write verifiable outputs/client_report.json
        client_report_meta = {
            "protocol": "openai-chat-completions-http",
            "execution_form": "model_only",
            "endpoint": obs.get("endpoint"),
            "response_id": outcome.get("response_id"),
            "finish_reason": outcome.get("finish_reason"),
            "requested_model": obs.get("requested_model"),
            "reported_model": obs.get("reported_model"),
            "structured_output": bool(outcome.get("structured_output")),
            "local_http_requests": obs.get("local_http_requests"),
            "http_request_sent": obs.get("http_request_sent"),
            "actual_model_requests": obs.get("actual_model_requests"),
            "usage": obs.get("usage"),
            "cost_usd": obs.get("cost_usd"),
            "cost_status": obs.get("cost_status"),
            "zero_cost_assumed": False,
        }
        report_path = self._run_root(task) / "outputs" / "client_report.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(
            report_path,
            {
                "schema": "agenthub.client-report/1",
                "task_id": task["task_id"],
                "run_id": task["run_id"],
                "attempt_id": task["attempt_id"],
                "client_id": task["client_id"],
                "session_id": outcome.get("response_id"),
                "model_id": obs.get("reported_model"),
                "usage": obs.get("usage"),
                "stop_reason": outcome.get("finish_reason"),
                "text": outcome.get("text"),
                "client_report": client_report_meta,
            },
        )
        state.update(
            session_id=outcome.get("response_id"),
            client_report=client_report_meta,
            client_terminal=True,
        )
        artifact_result = collect_artifacts(
            self._run_root(task), document["request"]["expected_artifacts"], task
        )
        manifest_path = write_artifact_manifest(self._run_root(task), task, artifact_result)
        state.update(artifacts=artifact_result)
        if not artifact_result["verified"]:
            reason = next(
                (a["reason"] for a in artifact_result["artifacts"] if a.get("reason")),
                "ARTIFACT_MISSING",
            )
            state.transition(
                "REJECTED",
                reason,
                detail="declared artifact verification failed",
                replay_allowed=False,
                next_attempt_required=True,
                artifact_manifest=manifest_path.name,
            )
            self._maybe_capture_failure_evidence(task, state)
            return self._envelope_for_state("poll", state)

        state.transition(
            "RESULT_READY",
            "OK",
            replay_allowed=False,
            next_attempt_required=False,
            artifact_manifest=manifest_path.name,
        )
        state.event("ARTIFACTS_VERIFIED", {"count": len(artifact_result["artifacts"])})
        return self._envelope_for_state(
            "poll", state, model_id=obs.get("reported_model") or self.model_id
        )

    def _maybe_capture_failure_evidence(self, task, state) -> None:
        ev_path = self.config.get("failure_evidence_path")
        if not ev_path:
            return
        doc = state.get()
        capture_redacted_evidence_bundle(
            route="local_http_model_only",
            client_id=self.client_id,
            adapter_id=self.adapter_id,
            execution_form="model_only",
            requested_model=self.config.get("model"),
            state_document=doc,
            run_root=self._run_root(task),
            evidence_path=ev_path,
        )

    def _envelope_for_state(self, operation, state, *, status=None, reason_code=None,
                            detail=None, data=None, budget=None, model_id=None):
        document = state if isinstance(state, dict) else state.get()
        extra = dict(data or {})
        if "http_observation" in document:
            extra.setdefault("http_observation", document["http_observation"])
        if "external_execution_state" in document:
            extra.setdefault("external_execution_state", document["external_execution_state"])
        env = super()._envelope_for_state(
            operation,
            document,
            status=status,
            reason_code=reason_code,
            detail=detail,
            data=extra,
            budget=budget,
        )
        if model_id is not None:
            env["model_id"] = model_id
        elif isinstance(document.get("http_observation"), dict) and document["http_observation"].get("reported_model"):
            env["model_id"] = document["http_observation"]["reported_model"]
        return env

    # ---------------------------------------------------------------- cancel
    def cancel(self, task):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("cancel", task, "BLOCKED", "PROCESS_NOT_STARTED",
                                       reason_detail="no prepared attempt")
        if document["status"] in {"CANCELLED", "CLEANED"}:
            return self._envelope_for_state(
                "cancel", document, reason_code="IDEMPOTENT_REPLAY", data={"idempotent": True}
            )
        if document["status"] == "PREPARED":
            ledger = BudgetLedger(
                self._run_root(task),
                document["budget"]["max_launches"],
                test_only=not self.real_mode,
            )
            ledger.release(task, reason="CANCELLED_BEFORE_START")
            state.update(
                http_observation={
                    "http_request_sent": False,
                    "local_http_requests": 0,
                    "actual_model_requests": 0,
                    "external_execution_state": "NOT_SENT",
                    "cost_status": "UNKNOWN",
                    "zero_cost_assumed": False,
                },
                external_execution_state="NOT_SENT",
            )
            state.transition(
                "CANCELLED",
                "CANCELLED",
                detail="cancelled before HTTP start",
                budget=ledger.snapshot(),
                replay_allowed=False,
                next_attempt_required=True,
            )
            return self._envelope_for_state("cancel", state)

        if document["status"] != "RUNNING":
            return self._envelope_for_state("cancel", document)

        state.event("CANCEL_REQUESTED", {"at": utc_now()})
        run_key = run_dir_name(task)
        with self._inflight_lock:
            call = self._inflight.get(run_key)

        if call is None:
            state.transition(
                "UNCERTAIN",
                "UNKNOWN_REQUIRES_RECONCILE",
                detail="in-flight HTTP handle missing during cancel",
                replay_allowed=False,
                next_attempt_required=True,
                reconcile_required=True,
                external_execution_state="UNCERTAIN",
            )
            return self._envelope_for_state("cancel", state)

        call.abort_socket()
        if call.thread is not None:
            call.thread.join(timeout=2.0)

        with self._inflight_lock:
            self._inflight.pop(run_key, None)

        if call.done_event.is_set() and call.outcome is not None:
            return self._ingest_http_outcome(task, state, document, call.outcome)

        sent = call.sent_event.is_set()
        obs = {
            "http_request_sent": sent,
            "local_http_requests": 1 if sent else 0,
            "actual_model_requests": None if sent else 0,
            "external_execution_state": "UNCERTAIN" if sent else "NOT_SENT",
            "cost_status": "UNKNOWN",
            "zero_cost_assumed": False,
        }
        budget_snapshot = document.get("budget")
        if not sent:
            ledger = BudgetLedger(
                self._run_root(task),
                document["budget"]["max_launches"],
                test_only=not self.real_mode,
            )
            budget_snapshot = ledger.release(task, reason="CANCELLED_BEFORE_SEND")["snapshot"]
        state.update(
            http_observation=obs,
            external_execution_state=obs["external_execution_state"],
            budget=budget_snapshot,
        )
        state.transition(
            "CANCELLED",
            "CANCELLED",
            detail="cancelled in flight" + ("; external execution uncertain" if sent else " before send"),
            replay_allowed=False,
            next_attempt_required=True,
        )
        self._maybe_capture_failure_evidence(task, state)
        return self._envelope_for_state("cancel", state)

    # -------------------------------------------------------------- reconcile
    def reconcile(self, task, *, actor=None, note=None):
        if not actor or not note:
            return self._base_envelope(
                "reconcile",
                task,
                "BLOCKED",
                "INPUT_INVALID",
                reason_detail="explicit actor and note are required",
            )
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("reconcile", task, "BLOCKED", "PROCESS_NOT_STARTED",
                                       reason_detail="no prepared attempt")

        # If still running and background call completed, ingest it first.
        if document["status"] == "RUNNING":
            self.poll(task)
            document = state.get()

        obs = document.get("http_observation") or {}
        decision = {
            "status": document["status"],
            "reason_code": document.get("reason_code"),
            "http_request_sent": obs.get("http_request_sent"),
            "external_execution_state": document.get("external_execution_state", "UNKNOWN"),
            "disposition": "HELD_NO_REFUND_NO_REPLAY"
            if document["status"] in {"UNCERTAIN", "TIMEOUT", "CANCELLED"} and obs.get("http_request_sent")
            else "OBSERVED",
        }
        evidence_sha = _hash_value({"actor": actor, "note": note, "decision": decision})
        receipt = {
            "schema": "agenthub.reconcile-receipt/1",
            "evidence_sha256": evidence_sha,
            "actor": actor,
            "note": note,
            "decision": decision,
            "at": utc_now(),
            "test_only": not self.real_mode,
        }
        created, _ = state.add_reconcile_receipt(evidence_sha, receipt)
        if not created:
            return self._envelope_for_state(
                "reconcile",
                state,
                reason_code="IDEMPOTENT_REPLAY",
                data={"idempotent": True, "evidence_sha256": evidence_sha},
            )
        return self._envelope_for_state(
            "reconcile",
            state,
            reason_code=document.get("reason_code") or "UNKNOWN_REQUIRES_RECONCILE",
            data={"idempotent": False, "evidence_sha256": evidence_sha, "disposition": decision["disposition"]},
        )

    # ---------------------------------------------------------------- cleanup
    def cleanup(self, task):
        state = self._state_for(task)
        try:
            document = state.get()
        except FileNotFoundError:
            return self._base_envelope("cleanup", task, "BLOCKED", "PROCESS_NOT_STARTED",
                                       reason_detail="no prepared attempt")
        if document["status"] == "CLEANED":
            return self._envelope_for_state(
                "cleanup", document, reason_code="IDEMPOTENT_REPLAY", data={"idempotent": True}
            )
        if document["status"] == "RUNNING" or document["status"] not in CLEANABLE_STATUSES:
            return self._envelope_for_state(
                "cleanup", document, status="BLOCKED", reason_code="CLEANUP_REFUSED_NOT_TERMINAL"
            )
        budget = document.get("budget")
        if document["status"] == "PREPARED":
            ledger = BudgetLedger(
                self._run_root(task),
                document["budget"]["max_launches"],
                test_only=not self.real_mode,
            )
            budget = ledger.release(task, reason="CLEANED_BEFORE_START")["snapshot"]
        previous = document["status"]
        state.transition(
            "CLEANED",
            "CLEANED",
            previous_status=previous,
            replay_allowed=False,
            next_attempt_required=True,
            budget=budget,
            cleanup={"evidence_retained": True},
        )
        state.event("CLEANED", {"previous_status": previous, "evidence_retained": True})
        return self._envelope_for_state("cleanup", state)


__all__ = ["WorkBuddyHttpModelAdapter"]
