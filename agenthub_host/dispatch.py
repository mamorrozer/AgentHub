"""Authenticated Host dispatch protocol and Windows Named Pipe transport.

Every dispatch request is CNG-signed by a pinned Authority key and verified
against a per-nonce replay cache before reaching ProductionHostBroker. Responses
are CNG-signed by the Host key. On Windows, Named Pipe transport enforces a
strict SDDL ACL and measures the peer process TokenUser SID via
``GetNamedPipeClientProcessId`` before reading request bytes.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import re
import struct
import threading
import time
import uuid

from .keys import KeyPurpose, VerificationError, verify_envelope
from .protocol import SecurityError, canonical
from .state import StateError
from .windows import WindowsHostBlocked, measure_process


DISPATCH_REQUEST_SCHEMA = "agenthub.production-dispatch-request/1"
DISPATCH_RESPONSE_SCHEMA = "agenthub.production-dispatch-response/1"
ALLOWED_DISPATCH_ACTIONS = frozenset((
    "doctor", "prepare", "start", "poll", "cancel", "reconcile", "cleanup",
))
MAX_FRAME_BYTES = 262144
MAX_DISPATCH_LIFETIME = 60
MAX_PIPE_IO_SECONDS = 30.0
DEFAULT_PIPE_IO_SECONDS = 5.0
_PIPE_RESPONSE_ACK = b"\x01"

_PIPE_NAME_RE = re.compile(r"^\\\\\.\\pipe\\AgentHub\.ProductionHost\.[A-Za-z0-9_.-]{1,80}$")
_SID_RE = re.compile(r"^S-1-\d+(?:-\d+)+$")
_REQUEST_FIELDS = frozenset((
    "schema", "request_id", "nonce", "action",
    "host_instance", "service_instance", "payload",
    "issued_at", "expires_at",
))
_RESPONSE_FIELDS = frozenset((
    "schema", "request_id", "nonce", "action",
    "host_instance", "service_instance", "status", "body",
))


def encode_frame(obj: dict) -> bytes:
    """Serialize a strict JSON dict into a 4-byte big-endian length-prefixed frame."""
    if type(obj) is not dict:
        raise SecurityError("DISPATCH_FRAME_INVALID")
    body = canonical(obj)
    if len(body) > MAX_FRAME_BYTES:
        raise SecurityError("DISPATCH_FRAME_TOO_LARGE")
    return struct.pack(">I", len(body)) + body


def decode_frame(data: bytes) -> dict:
    """Decode a 4-byte big-endian length-prefixed JSON dict."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 4:
        raise SecurityError("DISPATCH_FRAME_TRUNCATED")
    length = struct.unpack(">I", data[:4])[0]
    if length == 0 or length > MAX_FRAME_BYTES:
        raise SecurityError("DISPATCH_FRAME_TOO_LARGE")
    if len(data) != 4 + length:
        raise SecurityError("DISPATCH_FRAME_LENGTH_MISMATCH")
    try:
        parsed = json.loads(bytes(data[4:]).decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise SecurityError("DISPATCH_FRAME_INVALID_JSON") from exc
    if type(parsed) is not dict:
        raise SecurityError("DISPATCH_FRAME_INVALID")
    return parsed


def read_frame(read_exact_fn) -> dict:
    """Read a length-prefixed JSON dict using ``read_exact_fn(n) -> bytes``."""
    header = read_exact_fn(4)
    if not isinstance(header, (bytes, bytearray)) or len(header) != 4:
        raise SecurityError("DISPATCH_FRAME_TRUNCATED")
    length = struct.unpack(">I", header)[0]
    if length == 0 or length > MAX_FRAME_BYTES:
        raise SecurityError("DISPATCH_FRAME_TOO_LARGE")
    payload = read_exact_fn(length)
    if not isinstance(payload, (bytes, bytearray)) or len(payload) != length:
        raise SecurityError("DISPATCH_FRAME_TRUNCATED")
    try:
        parsed = json.loads(bytes(payload).decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise SecurityError("DISPATCH_FRAME_INVALID_JSON") from exc
    if type(parsed) is not dict:
        raise SecurityError("DISPATCH_FRAME_INVALID")
    return parsed


def write_frame(write_all_fn, obj: dict) -> None:
    """Encode and write a length-prefixed frame via ``write_all_fn(bytes)``."""
    write_all_fn(encode_frame(obj))


def _nonempty_str(value, max_len: int = 256) -> bool:
    return type(value) is str and 0 < len(value) <= max_len and "\x00" not in value


class AuthenticatedDispatchServer:
    """Verify Authority-signed dispatch requests and sign Host responses."""

    def __init__(
        self,
        broker,
        *,
        deployment,
        host_key,
        authority_catalogue,
        expected_authority_sid: str | None = None,
        max_nonce_cache: int = 4096,
        journal=None,
    ):
        self.broker = broker
        self.deployment = deployment
        self.host_key = host_key
        self.authority_catalogue = authority_catalogue
        self.expected_authority_sid = expected_authority_sid
        self.max_nonce_cache = int(max_nonce_cache)
        self.journal = journal if journal is not None else getattr(broker, "journal", None)
        self._lock = threading.RLock()

    def _burn_nonce(self, nonce: str, expires_at: int, now: int, service_instance: str) -> None:
        if self.journal is None:
            raise StateError("DISPATCH_REPLAY_JOURNAL_REQUIRED")
        try:
            self.journal.burn_dispatch_nonce(
                nonce, expires_at, service_instance or "doctor", now=now
            )
        except StateError as exc:
            raise SecurityError(exc.code) from exc

    def _dispatch_action(self, action: str, payload: dict, service_instance: str | None):
        if action == "doctor":
            challenge_nonce = payload.get("challenge_nonce")
            try:
                return self.broker.doctor(challenge_nonce=challenge_nonce)
            except TypeError:
                return self.broker.doctor()
        if action == "prepare":
            return self.broker.prepare(payload.get("request"), service_instance=service_instance)
        if action == "start":
            return self.broker.start(payload.get("prepared"), service_instance=service_instance)
        if action == "poll":
            return self.broker.poll(payload.get("handle"), service_instance=service_instance)
        if action == "cancel":
            return self.broker.cancel(payload.get("handle"), service_instance=service_instance)
        if action == "reconcile":
            return self.broker.reconcile(payload.get("handle"), service_instance=service_instance)
        if action == "cleanup":
            return self.broker.cleanup(payload.get("handle"), service_instance=service_instance)
        raise SecurityError("DISPATCH_ACTION_UNSUPPORTED")

    def handle_request_envelope(
        self,
        envelope: dict,
        *,
        peer_sid: str | None = None,
        now: int | None = None,
    ) -> dict:
        if self.expected_authority_sid is not None and peer_sid != self.expected_authority_sid:
            raise SecurityError("DISPATCH_PEER_SID_MISMATCH")
        current = int(time.time()) if now is None else int(now)
        req = verify_envelope(
            envelope,
            self.authority_catalogue,
            expected_purpose=KeyPurpose.AUTHORITY,
            expected_operation="dispatch-request",
            now=current,
            max_lifetime=MAX_DISPATCH_LIFETIME,
        )
        if type(req) is not dict or set(req) != _REQUEST_FIELDS:
            raise SecurityError("DISPATCH_REQUEST_SCHEMA_INVALID")
        if req["schema"] != DISPATCH_REQUEST_SCHEMA:
            raise SecurityError("DISPATCH_REQUEST_SCHEMA_INVALID")
        if not _nonempty_str(req["request_id"]) or not _nonempty_str(req["nonce"]):
            raise SecurityError("DISPATCH_REQUEST_ID_INVALID")
        action = req["action"]
        if action not in ALLOWED_DISPATCH_ACTIONS:
            raise SecurityError("DISPATCH_ACTION_UNSUPPORTED")
        if req["host_instance"] != self.deployment.host_instance:
            raise SecurityError("DISPATCH_HOST_INSTANCE_MISMATCH")
        svc = req["service_instance"]
        if action != "doctor" and (type(svc) is not str or not svc):
            raise SecurityError("DISPATCH_SERVICE_INSTANCE_REQUIRED")
        if svc is not None and svc != getattr(self.broker, "service_instance", None):
            raise SecurityError("DISPATCH_SERVICE_INSTANCE_MISMATCH")
        if type(req["payload"]) is not dict:
            raise SecurityError("DISPATCH_PAYLOAD_INVALID")
        issued, expires = req["issued_at"], req["expires_at"]
        if (
            type(issued) is not int
            or type(expires) is not int
            or not (issued <= current < expires)
            or expires - issued > MAX_DISPATCH_LIFETIME
            or issued < envelope["issued_at"]
            or expires > envelope["expires_at"]
        ):
            raise SecurityError("DISPATCH_REQUEST_EXPIRED")

        self._burn_nonce(req["nonce"], expires, current, svc)

        try:
            result = self._dispatch_action(action, req["payload"], svc)
            status = "OK"
            body = result if isinstance(result, dict) else {"result": result}
        except (SecurityError, WindowsHostBlocked, StateError, VerificationError, ValueError) as exc:
            status = "ERROR"
            body = {"error_code": getattr(exc, "code", type(exc).__name__)}

        response_payload = {
            "schema": DISPATCH_RESPONSE_SCHEMA,
            "request_id": req["request_id"],
            "nonce": req["nonce"],
            "action": action,
            "host_instance": self.deployment.host_instance,
            "service_instance": getattr(self.broker, "service_instance", ""),
            "status": status,
            "body": body,
        }
        return self.host_key.sign_envelope(
            response_payload,
            operation="dispatch-response",
            issued_at=current,
            expires_at=current + MAX_DISPATCH_LIFETIME,
        )

    def handle_frame(
        self,
        raw_frame: bytes,
        *,
        peer_sid: str | None = None,
        now: int | None = None,
    ) -> bytes:
        envelope = decode_frame(raw_frame)
        response_env = self.handle_request_envelope(envelope, peer_sid=peer_sid, now=now)
        return encode_frame(response_env)


class AuthenticatedDispatchClient:
    """Sign Authority dispatch requests and verify Host responses."""

    def __init__(self, transport_fn, *, deployment, authority_key, host_catalogue):
        if not callable(transport_fn):
            raise ValueError("transport_fn must be callable")
        self.transport_fn = transport_fn
        self.deployment = deployment
        self.authority_key = authority_key
        self.host_catalogue = host_catalogue

    def call(
        self,
        action: str,
        payload: dict | None = None,
        *,
        service_instance: str | None = None,
        now: int | None = None,
    ) -> dict:
        if action not in ALLOWED_DISPATCH_ACTIONS:
            raise SecurityError("DISPATCH_ACTION_UNSUPPORTED")
        if action != "doctor" and (type(service_instance) is not str or not service_instance):
            raise SecurityError("DISPATCH_SERVICE_INSTANCE_REQUIRED")
        current = int(time.time()) if now is None else int(now)
        request_id = "req-" + uuid.uuid4().hex
        nonce = uuid.uuid4().hex
        req_payload = {
            "schema": DISPATCH_REQUEST_SCHEMA,
            "request_id": request_id,
            "nonce": nonce,
            "action": action,
            "host_instance": self.deployment.host_instance,
            "service_instance": service_instance,
            "payload": dict(payload or {}),
            "issued_at": current,
            "expires_at": current + MAX_DISPATCH_LIFETIME,
        }
        envelope = self.authority_key.sign_envelope(
            req_payload,
            operation="dispatch-request",
            issued_at=current,
            expires_at=current + MAX_DISPATCH_LIFETIME,
        )
        raw_response = self.transport_fn(encode_frame(envelope))
        response_env = decode_frame(raw_response)
        resp = verify_envelope(
            response_env,
            self.host_catalogue,
            expected_purpose=KeyPurpose.HOST,
            expected_operation="dispatch-response",
            now=current,
            max_lifetime=MAX_DISPATCH_LIFETIME,
        )
        if type(resp) is not dict or set(resp) != _RESPONSE_FIELDS:
            raise SecurityError("DISPATCH_RESPONSE_SCHEMA_INVALID")
        if (
            resp["schema"] != DISPATCH_RESPONSE_SCHEMA
            or resp["request_id"] != request_id
            or resp["nonce"] != nonce
            or resp["action"] != action
            or resp["host_instance"] != self.deployment.host_instance
        ):
            raise SecurityError("DISPATCH_RESPONSE_BINDING_MISMATCH")
        if service_instance is not None and resp["service_instance"] != service_instance:
            raise SecurityError("DISPATCH_RESPONSE_BINDING_MISMATCH")
        if resp["status"] == "ERROR":
            code = (resp.get("body") or {}).get("error_code") or "DISPATCH_REMOTE_ERROR"
            raise SecurityError(str(code))
        if resp["status"] != "OK":
            raise SecurityError("DISPATCH_RESPONSE_SCHEMA_INVALID")
        return resp["body"]


def build_pipe_sddl(host_sid: str, authority_sid: str) -> str:
    """Build a strict DACL SDDL granting access only to the Host and Authority SIDs."""
    for sid in (host_sid, authority_sid):
        if type(sid) is not str or not _SID_RE.fullmatch(sid):
            raise ValueError("invalid SID for pipe SDDL")
    # FILE_GENERIC_READ | FILE_GENERIC_WRITE includes the named-pipe
    # FILE_CREATE_PIPE_INSTANCE bit required by the server. No GENERIC_ALL.
    server_mask = "0x0012019F"
    if host_sid == authority_sid:
        return f"D:P(A;;{server_mask};;;{host_sid})"
    return f"D:P(A;;{server_mask};;;{host_sid})(A;;GRGW;;;{authority_sid})"


def validate_pipe_name(pipe_name: str) -> str:
    if type(pipe_name) is not str or not _PIPE_NAME_RE.fullmatch(pipe_name):
        raise ValueError("pipe_name must match \\\\.\\pipe\\AgentHub.ProductionHost.<name>")
    return pipe_name


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


def _pipe_win32():
    if os.name != "nt":
        raise WindowsHostBlocked("WINDOWS_REQUIRED")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    kernel32.CreateNamedPipeW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    ]
    kernel32.CreateNamedPipeW.restype = wintypes.HANDLE
    kernel32.ConnectNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel32.ConnectNamedPipe.restype = wintypes.BOOL
    kernel32.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
    kernel32.DisconnectNamedPipe.restype = wintypes.BOOL
    kernel32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    kernel32.FlushFileBuffers.restype = wintypes.BOOL
    kernel32.GetNamedPipeClientProcessId.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
    kernel32.GetNamedPipeClientProcessId.restype = wintypes.BOOL
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.WriteFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    kernel32.WriteFile.restype = wintypes.BOOL
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED),
                                            ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
    kernel32.GetOverlappedResult.restype = wintypes.BOOL
    kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED)]
    kernel32.CancelIoEx.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.ULONG),
    ]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    return kernel32, advapi32


def _validate_io_timeout(timeout_seconds):
    if (type(timeout_seconds) not in (int, float) or timeout_seconds <= 0
            or timeout_seconds > MAX_PIPE_IO_SECONDS):
        raise ValueError("pipe I/O timeout must be within (0, 30] seconds")


def _cancel_overlapped_and_wait(kernel32, handle, overlapped, transferred):
    """Request cancellation and retain every OVERLAPPED resource until completion.

    CancelIoEx is asynchronous. GetOverlappedResult(wait=True) is the completion
    barrier: only after it returns (successfully or with the completed I/O error)
    may the event, OVERLAPPED structure, and caller-owned buffer be released.
    """
    kernel32.CancelIoEx(handle, ctypes.byref(overlapped))
    while True:
        if kernel32.GetOverlappedResult(
            handle, ctypes.byref(overlapped), ctypes.byref(transferred), True
        ):
            return None
        error = ctypes.get_last_error()
        if error == 996:  # ERROR_IO_INCOMPLETE; remain the owner and wait again.
            continue
        return error


def _overlapped_io(kernel32, handle, buffer, count, *, write, deadline, stop_event=None):
    event = kernel32.CreateEventW(None, True, False, None)
    if not event:
        raise ctypes.WinError(ctypes.get_last_error())
    overlapped = _OVERLAPPED()
    overlapped.hEvent = event
    transferred = wintypes.DWORD()
    try:
        operation = kernel32.WriteFile if write else kernel32.ReadFile
        ok = operation(handle, buffer, count, ctypes.byref(transferred), ctypes.byref(overlapped))
        error = 0 if ok else ctypes.get_last_error()
        if not ok and error != 997:  # ERROR_IO_PENDING
            raise OSError(error, "pipe write failed" if write else "pipe read failed")
        if not ok:
            while True:
                if stop_event is not None and stop_event.is_set():
                    _cancel_overlapped_and_wait(kernel32, handle, overlapped, transferred)
                    raise SecurityError("DISPATCH_IO_CANCELLED")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _cancel_overlapped_and_wait(kernel32, handle, overlapped, transferred)
                    raise SecurityError("DISPATCH_IO_TIMEOUT")
                wait_ms = max(1, min(50, int(remaining * 1000)))
                wait = kernel32.WaitForSingleObject(event, wait_ms)
                if wait == 0:
                    break
                if wait == 0xFFFFFFFF:
                    wait_error = ctypes.get_last_error()
                    _cancel_overlapped_and_wait(kernel32, handle, overlapped, transferred)
                    raise ctypes.WinError(wait_error)
            if not kernel32.GetOverlappedResult(handle, ctypes.byref(overlapped),
                                                ctypes.byref(transferred), False):
                err = ctypes.get_last_error()
                if err == 995 and stop_event is not None and stop_event.is_set():
                    raise SecurityError("DISPATCH_IO_CANCELLED")
                raise OSError(err, "overlapped pipe operation failed")
        if transferred.value <= 0:
            raise SecurityError("DISPATCH_FRAME_TRUNCATED")
        return int(transferred.value)
    finally:
        # Every pending operation has crossed GetOverlappedResult's completion
        # barrier before this event is released.
        kernel32.CloseHandle(event)

def _read_exact_handle(kernel32, handle, count: int, *, timeout_seconds=DEFAULT_PIPE_IO_SECONDS,
                       stop_event=None) -> bytes:
    _validate_io_timeout(timeout_seconds)
    deadline = time.monotonic() + float(timeout_seconds)
    buf = bytearray()
    while len(buf) < count:
        chunk_size = count - len(buf)
        chunk = ctypes.create_string_buffer(chunk_size)
        try:
            read_n = _overlapped_io(kernel32, handle, chunk, chunk_size, write=False,
                                    deadline=deadline, stop_event=stop_event)
        except OSError as exc:
            if getattr(exc, "winerror", None) in (109, 232):  # broken/no data
                raise SecurityError("DISPATCH_FRAME_TRUNCATED") from exc
            raise
        if read_n == 0:
            raise SecurityError("DISPATCH_FRAME_TRUNCATED")
        buf.extend(chunk.raw[:read_n])
    return bytes(buf)


def _write_all_handle(kernel32, handle, data: bytes, *, timeout_seconds=DEFAULT_PIPE_IO_SECONDS,
                      stop_event=None) -> None:
    _validate_io_timeout(timeout_seconds)
    deadline = time.monotonic() + float(timeout_seconds)
    view = memoryview(data)
    offset = 0
    while offset < len(data):
        chunk = ctypes.create_string_buffer(bytes(view[offset:]))
        written = _overlapped_io(kernel32, handle, chunk, len(chunk) - 1,
                                 write=True, deadline=deadline, stop_event=stop_event)
        offset += written


def _connect_pipe(kernel32, handle, *, stop_event):
    event = kernel32.CreateEventW(None, True, False, None)
    if not event:
        raise ctypes.WinError(ctypes.get_last_error())
    overlapped = _OVERLAPPED()
    overlapped.hEvent = event
    transferred = wintypes.DWORD()
    try:
        connected = kernel32.ConnectNamedPipe(handle, ctypes.byref(overlapped))
        if connected:
            return True
        error = ctypes.get_last_error()
        if error == 535:  # ERROR_PIPE_CONNECTED
            return True
        if error != 997:  # ERROR_IO_PENDING
            if stop_event.is_set() and error == 995:
                return False
            raise ctypes.WinError(error)
        while True:
            if stop_event.is_set():
                _cancel_overlapped_and_wait(kernel32, handle, overlapped, transferred)
                return False
            wait = kernel32.WaitForSingleObject(event, 50)
            if wait == 0:
                break
            if wait == 0xFFFFFFFF:
                wait_error = ctypes.get_last_error()
                _cancel_overlapped_and_wait(kernel32, handle, overlapped, transferred)
                raise ctypes.WinError(wait_error)
        if kernel32.GetOverlappedResult(handle, ctypes.byref(overlapped),
                                        ctypes.byref(transferred), False):
            return True
        error = ctypes.get_last_error()
        if stop_event.is_set() and error == 995:
            return False
        raise ctypes.WinError(error)
    finally:
        # Do not release the event or OVERLAPPED while ConnectNamedPipe is pending.
        kernel32.CloseHandle(event)

class WindowsNamedPipeServer:
    """Single-instance local Windows Named Pipe server with SDDL + peer-SID checks."""

    def __init__(
        self,
        pipe_name: str,
        handler: AuthenticatedDispatchServer,
        *,
        host_sid: str,
        authority_sid: str,
    ):
        self.pipe_name = validate_pipe_name(pipe_name)
        self.handler = handler
        self.host_sid = host_sid
        self.authority_sid = authority_sid
        self.sddl = build_pipe_sddl(host_sid, authority_sid)
        self.io_timeout = DEFAULT_PIPE_IO_SECONDS
        self.shutdown_timeout = 3.0
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self._startup_error: BaseException | None = None
        self._active_handle = None
        self._active_lock = threading.RLock()

    @property
    def ready(self):
        return bool(self._ready_event.is_set() and self._startup_error is None
                    and self._thread is not None and self._thread.is_alive()
                    and not self._stop_event.is_set())

    def _create_pipe(self, kernel32, advapi32, *, first_instance: bool):
        sd = ctypes.c_void_p()
        if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            self.sddl, 1, ctypes.byref(sd), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), sd, False)
            open_mode = 0x00000003 | 0x40000000  # DUPLEX | FILE_FLAG_OVERLAPPED
            if first_instance:
                open_mode |= 0x00080000  # FILE_FLAG_FIRST_PIPE_INSTANCE
            pipe_mode = 0x00000000 | 0x00000008  # PIPE_TYPE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS
            handle = kernel32.CreateNamedPipeW(
                self.pipe_name, open_mode, pipe_mode, 1,
                MAX_FRAME_BYTES + 4, MAX_FRAME_BYTES + 4, 5000, ctypes.byref(sa),
            )
            if handle == wintypes.HANDLE(-1).value or not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            return handle
        finally:
            if sd:
                kernel32.LocalFree(sd)

    def _handle_client(self, kernel32, pipe_handle) -> None:
        client_pid = wintypes.ULONG()
        if not kernel32.GetNamedPipeClientProcessId(pipe_handle, ctypes.byref(client_pid)):
            raise ctypes.WinError(ctypes.get_last_error())
        peer = measure_process(int(client_pid.value))
        if peer["sid"] != self.authority_sid:
            raise SecurityError("DISPATCH_PEER_SID_MISMATCH")
        req_env = read_frame(lambda n: _read_exact_handle(
            kernel32, pipe_handle, n, timeout_seconds=self.io_timeout,
            stop_event=self._stop_event))
        resp_env = self.handler.handle_request_envelope(req_env, peer_sid=peer["sid"])
        write_frame(lambda data: _write_all_handle(
            kernel32, pipe_handle, data, timeout_seconds=self.io_timeout,
            stop_event=self._stop_event), resp_env)
        # Disconnecting a byte-mode pipe discards unread response bytes. Wait
        # for a one-byte client acknowledgment under the same bounded I/O rule.
        ack = _read_exact_handle(kernel32, pipe_handle, 1,
                                 timeout_seconds=self.io_timeout,
                                 stop_event=self._stop_event)
        if ack != _PIPE_RESPONSE_ACK:
            raise SecurityError("DISPATCH_RESPONSE_ACK_INVALID")

    def serve_once(self) -> bool:
        kernel32, advapi32 = _pipe_win32()
        pipe_handle = self._create_pipe(kernel32, advapi32, first_instance=True)
        try:
            connected = _connect_pipe(kernel32, pipe_handle, stop_event=self._stop_event)
            if not connected:
                return False
            try:
                if self._stop_event.is_set():
                    return False
                self._handle_client(kernel32, pipe_handle)
                return True
            finally:
                kernel32.DisconnectNamedPipe(pipe_handle)
        finally:
            kernel32.CloseHandle(pipe_handle)

    def _serve_loop(self) -> None:
        kernel32, advapi32 = _pipe_win32()
        try:
            pipe_handle = self._create_pipe(kernel32, advapi32, first_instance=True)
        except BaseException as exc:
            self._startup_error = exc
            self._ready_event.set()
            return
        with self._active_lock:
            self._active_handle = pipe_handle
        self._ready_event.set()
        try:
            while not self._stop_event.is_set():
                connected = _connect_pipe(kernel32, pipe_handle, stop_event=self._stop_event)
                if not connected:
                    break
                try:
                    if self._stop_event.is_set():
                        break
                    try:
                        self._handle_client(kernel32, pipe_handle)
                    except Exception:
                        pass
                finally:
                    kernel32.DisconnectNamedPipe(pipe_handle)
        finally:
            try:
                kernel32.CloseHandle(pipe_handle)
            finally:
                with self._active_lock:
                    self._active_handle = None

    def start(self, timeout: float = 5.0) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._ready_event.clear()
        self._startup_error = None
        self._thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread.start()
        if not self._ready_event.wait(timeout):
            self.stop(timeout=min(timeout, self.shutdown_timeout))
            raise TimeoutError("WindowsNamedPipeServer failed to start")
        if self._startup_error is not None:
            raise self._startup_error

    def stop(self, timeout: float | None = None) -> None:
        timeout = self.shutdown_timeout if timeout is None else float(timeout)
        _validate_io_timeout(timeout)
        self._stop_event.set()
        with self._active_lock:
            active = self._active_handle
        cancel_error = None
        if active:
            try:
                kernel32, _ = _pipe_win32()
                if not kernel32.CancelIoEx(active, None):
                    error = ctypes.get_last_error()
                    if error not in (6, 1168):  # closed handle or no pending I/O
                        cancel_error = ctypes.WinError(error)
            except OSError as exc:
                cancel_error = exc
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout)
            if self._thread.is_alive():
                raise TimeoutError("DISPATCH_STOP_TIMEOUT")
        if cancel_error is not None:
            raise WindowsHostBlocked("DISPATCH_IO_CANCEL_FAILED", str(cancel_error)) from cancel_error


class WindowsNamedPipeClient:
    """Connect to a local Windows Named Pipe with SECURITY_IDENTIFICATION."""

    def __init__(self, pipe_name: str, *, io_timeout=DEFAULT_PIPE_IO_SECONDS):
        self.pipe_name = validate_pipe_name(pipe_name)
        _validate_io_timeout(io_timeout)
        self.io_timeout = float(io_timeout)

    def send(self, raw_frame: bytes) -> bytes:
        kernel32, _ = _pipe_win32()
        # GENERIC_READ | GENERIC_WRITE (0xC0000000), OPEN_EXISTING (3),
        # SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION (0x00100000 | 0x00010000)
        handle = kernel32.CreateFileW(
            self.pipe_name, 0xC0000000, 0, None, 3,
            0x00100000 | 0x00010000 | 0x40000000, None,
        )
        if handle == wintypes.HANDLE(-1).value or not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            _write_all_handle(kernel32, handle, raw_frame, timeout_seconds=self.io_timeout)
            resp = read_frame(lambda n: _read_exact_handle(
                kernel32, handle, n, timeout_seconds=self.io_timeout))
            _write_all_handle(kernel32, handle, _PIPE_RESPONSE_ACK,
                              timeout_seconds=self.io_timeout)
            return encode_frame(resp)
        finally:
            kernel32.CloseHandle(handle)
