"""Synthetic-tested WorkBuddy Open API adapter proposal.

This module is an isolated candidate and is not wired into the frozen v0.2.9
source tree. It implements only documented Local Assistant endpoints. It never
starts the WorkBuddy desktop process, performs OAuth, persists credentials, or
claims server-side cancellation/session support.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass


@dataclass(frozen=True)
class ApiResult:
    status: str
    operation: str
    data: object = None
    error_code: str | None = None
    error_summary: str | None = None
    run_id: str | None = None
    session_id: str | None = None
    message_id: str | None = None
    completion_status: str | None = None

    def as_dict(self):
        result = {
            "status": self.status,
            "operation": self.operation,
            "data": self.data,
            "error_code": self.error_code,
            "error_summary": self.error_summary,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "message_id": self.message_id,
        }
        if self.completion_status is not None:
            result["completion_status"] = self.completion_status
        return result


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Never forward an authorization header to a redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class WorkBuddyOpenApiAdapter:
    API_PREFIX = "/localassistant"
    adapter_id = "workbuddy-openapi"
    OFFICIAL_API_HOST = "www.workbuddy.cn"
    LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

    def __init__(self, *, base_url="https://www.workbuddy.cn/openapi/v2", bearer_provider=None, timeout=10.0):
        self.base_url = base_url.rstrip("/")
        self._bearer_provider = bearer_provider
        self.timeout = float(timeout)
        self._run_to_message: dict[str, str] = {}
        self._dispatch_attempted: set[str] = set()
        self._dispatch_lock = threading.Lock()
        parsed = urllib.parse.urlsplit(self.base_url)
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("invalid WorkBuddy endpoint port") from exc
        host = parsed.hostname.lower() if parsed.hostname else None
        has_userinfo = parsed.username is not None or parsed.password is not None
        if (not host or has_userinfo or parsed.query or parsed.fragment):
            raise ValueError("invalid WorkBuddy endpoint")
        official = (host == self.OFFICIAL_API_HOST and parsed.scheme == "https"
                    and port in (None, 443))
        loopback = (host in self.LOOPBACK_HOSTS and parsed.scheme in ("http", "https"))
        if not (official or loopback):
            raise ValueError("WorkBuddy bearer requests require the official HTTPS host or a loopback mock")
        self._loopback_mock = loopback

    @staticmethod
    def _uncertain_post(operation):
        return ApiResult("UNCERTAIN", operation, error_code="REQUEST_OUTCOME_UNCERTAIN",
                         error_summary="The POST outcome is ambiguous; no automatic retry was attempted.")

    @staticmethod
    def _is_application_rejection(payload):
        return (
            isinstance(payload, dict)
            and type(payload.get("code")) is int
            and payload["code"] != 0
            and isinstance(payload.get("msg"), str)
            and bool(payload["msg"].strip())
            and isinstance(payload.get("request_id"), str)
            and bool(payload["request_id"].strip())
            and isinstance(payload.get("data"), dict)
        )

    def discover(self):
        return ApiResult("NOT_VERIFIED", "discover", error_code="NO_DISCOVERY_ENDPOINT",
                         error_summary="The documented Local Assistant API does not expose client discovery metadata.").as_dict()

    def capabilities(self):
        operations = {
            "discover": "NOT_VERIFIED",
            "health_check": "SUPPORTED",
            "capabilities": "SUPPORTED",
            "ensure_session": "UNSUPPORTED",
            "launch": "UNSUPPORTED",
            "dispatch": "SUPPORTED",
            "watch": "SUPPORTED",
            "poll": "SUPPORTED",
            "status": "NOT_VERIFIED",
            "cancel": "UNSUPPORTED",
            "resume": "UNSUPPORTED",
            "transcript": "SUPPORTED",
            "get_result": "NOT_VERIFIED",
            "reconcile": "NOT_VERIFIED",
        }
        return {"adapter_id": self.adapter_id, "status": "NOT_VERIFIED", "support": operations}

    def _request(self, method, path, *, query=None, body=None):
        if not callable(self._bearer_provider):
            return None, ApiResult("BLOCKED", method.lower(), error_code="AUTH_REQUIRED",
                                   error_summary="User authorization and an in-memory bearer provider are required.")
        # Keep credentials scoped to the request; never put them in return values or diagnostics.
        try:
            bearer = self._bearer_provider()
        except Exception:
            return None, ApiResult("BLOCKED", method.lower(), error_code="AUTH_REQUIRED",
                                   error_summary="Authorized credentials are unavailable.")
        if not bearer or not isinstance(bearer, str):
            return None, ApiResult("BLOCKED", method.lower(), error_code="AUTH_REQUIRED",
                                   error_summary="Authorized credentials are unavailable.")
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Authorization": "Bearer " + bearer, "Accept": "application/json"}
        if raw is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=raw, headers=headers, method=method)
        try:
            opener = urllib.request.build_opener(_NoRedirectHandler())
            with opener.open(request, timeout=self.timeout) as response:
                response_bytes = response.read()
        except urllib.error.HTTPError as exc:
            if method == "POST":
                try:
                    rejection = json.loads(exc.read().decode("utf-8"))
                except Exception:
                    return None, self._uncertain_post(method.lower())
                if 400 <= exc.code < 500 and self._is_application_rejection(rejection):
                    code = rejection["code"]
                    return None, ApiResult("BLOCKED", method.lower(),
                                           error_code=f"WORKBUDDY_API_{code}",
                                           error_summary="WorkBuddy API rejected the request.")
                return None, self._uncertain_post(method.lower())
            return None, ApiResult("BLOCKED", method.lower(), error_code=f"HTTP_{exc.code}",
                                   error_summary="WorkBuddy API returned an HTTP error.")
        except Exception:
            state = "UNCERTAIN" if method == "POST" else "BLOCKED"
            code = "REQUEST_OUTCOME_UNCERTAIN" if state == "UNCERTAIN" else "TRANSPORT_ERROR"
            return None, ApiResult(state, method.lower(), error_code=code,
                                   error_summary="WorkBuddy API transport failed; no automatic retry was attempted.")
        try:
            payload = json.loads(response_bytes.decode("utf-8"))
        except Exception:
            if method == "POST":
                return None, self._uncertain_post(method.lower())
            return None, ApiResult("BLOCKED", method.lower(), error_code="INVALID_JSON",
                                   error_summary="WorkBuddy API returned invalid JSON.")
        if not isinstance(payload, dict):
            if method == "POST":
                return None, self._uncertain_post(method.lower())
            return None, ApiResult("BLOCKED", method.lower(), error_code="INVALID_RESPONSE",
                                   error_summary="WorkBuddy API response must be a JSON object.")
        if self._is_application_rejection(payload):
            code = payload["code"]
            return None, ApiResult("BLOCKED", method.lower(), error_code=f"WORKBUDDY_API_{code}",
                                   error_summary="WorkBuddy API reported an application error.")
        if type(payload.get("code")) is not int or payload["code"] != 0:
            if method == "POST":
                return None, self._uncertain_post(method.lower())
            return None, ApiResult("BLOCKED", method.lower(), error_code="INVALID_RESPONSE",
                                   error_summary="WorkBuddy API response has no valid application status.")
        return payload.get("data", {}), None

    def health_check(self):
        data, error = self._request("GET", self.API_PREFIX)
        if error:
            return error.as_dict()
        online = data.get("online") if isinstance(data, dict) else None
        return ApiResult("READY" if isinstance(online, bool) else "NOT_VERIFIED", "health_check",
                         data={"online": online} if isinstance(online, bool) else None).as_dict()

    def ensure_session(self, _task):
        return ApiResult("UNSUPPORTED", "ensure_session", error_code="CAPABILITY_UNSUPPORTED",
                         error_summary="The Local Assistant API has no documented session-create operation.").as_dict()

    def launch(self, _task=None):
        return ApiResult("UNSUPPORTED", "launch", error_code="CAPABILITY_UNSUPPORTED",
                         error_summary="The Open API does not launch the local desktop process.").as_dict()

    def dispatch(self, task):
        if not self._loopback_mock:
            # The official message API has no documented model selector or
            # terminal task event. Do not open an ungoverned real-model entry.
            return ApiResult("MANUAL_REQUIRED", "dispatch", error_code="AUTHORITATIVE_MODEL_UNAVAILABLE",
                             error_summary="Official API execution needs an authoritative model/terminal contract; use the bounded file handoff route.",
                             run_id=task.get("run_id")).as_dict()
        prompt = task.get("prompt")
        run_id = task.get("run_id")
        if not isinstance(prompt, str) or not prompt.strip() or not isinstance(run_id, str) or not run_id:
            return ApiResult("BLOCKED", "dispatch", error_code="INVALID_TASK",
                             error_summary="A nonempty prompt and run_id are required.", run_id=run_id).as_dict()
        with self._dispatch_lock:
            duplicate = run_id in self._dispatch_attempted
            # A reused run identity must never keep pointing at an earlier message.
            self._run_to_message.pop(run_id, None)
            if duplicate:
                return ApiResult("UNCERTAIN", "dispatch", error_code="DUPLICATE_RUN_ID",
                                 error_summary="This run_id was already used; dispatch was not retried.",
                                 run_id=run_id).as_dict()
            self._dispatch_attempted.add(run_id)
        data, error = self._request("POST", self.API_PREFIX + "/message",
                                    body={"content": prompt, "msg_type": "text"})
        if error:
            result = error.as_dict()
            result["run_id"] = run_id
            return result
        message_id = data.get("message_id") if isinstance(data, dict) else None
        if not isinstance(message_id, str) or not message_id.strip():
            return ApiResult("UNCERTAIN", "dispatch", error_code="MISSING_MESSAGE_ID",
                             error_summary="The request may have been accepted but no message_id was returned.", run_id=run_id).as_dict()
        with self._dispatch_lock:
            self._run_to_message[run_id] = message_id
        return ApiResult("SUBMITTED", "dispatch", data={"message_id": message_id},
                         run_id=run_id, message_id=message_id).as_dict()

    def watch(self, run_id):
        return self.poll(run_id)

    def poll(self, run_id):
        with self._dispatch_lock:
            message_id = self._run_to_message.get(run_id)
            if not message_id:
                return ApiResult("NOT_VERIFIED", "poll", error_code="MESSAGE_ID_UNKNOWN",
                                 error_summary="No locally recorded message_id is associated with this run_id.", run_id=run_id).as_dict()
            # Keep the mapping stable through the GET. A repeated dispatch for
            # this run_id cannot return UNCERTAIN while a stale poll is still
            # about to issue a request for its prior message_id.
            data, error = self._request("GET", self.API_PREFIX + "/message",
                                        query={"message_id": message_id})
            if error:
                result = error.as_dict()
                result["run_id"] = run_id
                return result
            return ApiResult("READY", "poll", data=data, run_id=run_id, message_id=message_id,
                             completion_status="NOT_VERIFIED").as_dict()

    def status(self, _run_id):
        return ApiResult("NOT_VERIFIED", "status", error_code="NO_RUN_STATUS_ENDPOINT",
                         error_summary="The documented Local Assistant API has message history, not per-run lifecycle status.").as_dict()

    def cancel(self, _run_id):
        return ApiResult("UNSUPPORTED", "cancel", error_code="CAPABILITY_UNSUPPORTED",
                         error_summary="No server-side cancellation endpoint is documented for Local Assistant messages.").as_dict()

    def resume(self, _run_id):
        return ApiResult("UNSUPPORTED", "resume", error_code="CAPABILITY_UNSUPPORTED",
                         error_summary="There is no documented resumable session identifier for this API.").as_dict()

    def transcript(self, run_id):
        return self.poll(run_id)

    def get_result(self, run_id):
        return ApiResult("NOT_VERIFIED", "get_result", error_code="RESULT_COMPLETION_UNDEFINED",
                         error_summary="Message history does not define a terminal result event for an individual run.",
                         run_id=run_id).as_dict()

    def reconcile(self, run_id):
        return ApiResult("NOT_VERIFIED", "reconcile", error_code="RECONCILIATION_UNAVAILABLE",
                         error_summary="No durable run-to-message mapping exists across adapter restarts.",
                         run_id=run_id).as_dict()
