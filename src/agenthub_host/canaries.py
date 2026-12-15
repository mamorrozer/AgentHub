"""Hardened file and network isolation canary qualification for Production Host.

This module implements:
- Live host-controlled loopback listener positive/negative control
  (``LoopbackCanaryListener``) so ordinary connection failures (e.g.
  WSAECONNREFUSED 10061, WSAETIMEDOUT 10060) are never mistaken for OS policy
  denial (WSAEACCES 10013 / ERROR_ACCESS_DENIED 5).
- Positive and negative file boundary controls with host-side independent disk
  verification (positive read fixture, fresh per-run random write payload,
  forbidden target integrity, and sibling non-creation).
- Strict binding to ``DeploymentSecurityPolicy`` and ``VerificationScope``.
- Explicit separation between ``REAL_OS_VERIFIED`` production qualifications and
  ``SYNTHETIC_TEST`` qualifications.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import socket
import threading
import time
import uuid

from .protocol import (
    CANARY_QUALIFICATION_OPERATION,
    CANARY_QUALIFICATION_SCHEMA,
    MAX_CANARY_LIFETIME,
    SYNTHETIC_CANARY_QUALIFICATION_OPERATION,
    SYNTHETIC_CANARY_QUALIFICATION_SCHEMA,
    SecurityError,
    validate_canary_qualification_payload,
    validate_synthetic_canary_qualification_payload,
)
from .security_policy import (
    EXECUTION_PROVENANCE_SCHEMA,
    FILE_OS_POLICY_DENIED_WINERRORS,
    NETWORK_OS_POLICY_DENIED_WINERRORS,
    QUALIFIER_MODE_LIVE_WINDOWS,
    QUALIFIER_MODE_SYNTHETIC,
    DeploymentSecurityPolicy,
    EvidenceTier,
    ProbeVerdict,
    VerificationScope,
    classify_file_denial,
    classify_network_denial,
    normalize_windows_path,
    paths_overlap,
)
from .windows import (
    WindowsHostBlocked,
    WindowsIsolationBackend,
    _SuspendedControl,
    derive_appcontainer_sid,
    measure_current_process,
    measure_token,
)


class CanaryError(WindowsHostBlocked):
    """Raised when canary probes fail or isolation qualification is refused."""


_SHA256_LEN = 64


def _is_valid_sha256(value) -> bool:
    return (
        type(value) is str
        and len(value) == _SHA256_LEN
        and all(ch in "0123456789abcdef" for ch in value)
    )


def _validate_single_segment_name(name: str, field_name: str) -> str:
    if (
        type(name) is not str
        or not name
        or len(name) > 128
        or "\x00" in name
        or "/" in name
        or "\\" in name
        or ":" in name
        or name in (".", "..")
        or ".." in name
    ):
        raise CanaryError("CANARY_PROBE_ARGUMENT_INVALID", {"field": field_name})
    return name


def _validate_port(port: int, field_name: str) -> int:
    if type(port) is not int or not (1 <= port <= 65535):
        raise CanaryError("CANARY_PROBE_ARGUMENT_INVALID", {"field": field_name})
    return port


class LoopbackCanaryListener:
    """Host-owned 127.0.0.1 TCP listener providing positive control and child-escape detection."""

    def __init__(self, host: str = "127.0.0.1"):
        self.host = host
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.port: int | None = None
        self.host_control_reachable = False
        self.child_connections_accepted = 0
        self.child_bytes_received = 0
        self._expected_nonce: bytes | None = None
        self._nonce_matched = False

    def __enter__(self) -> "LoopbackCanaryListener":
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((self.host, 0))
            sock.listen(8)
            sock.settimeout(0.1)
            self._sock = sock
            self.port = int(sock.getsockname()[1])
            self._stop.clear()
            self._thread = threading.Thread(target=self._accept_loop, daemon=True)
            self._thread.start()
            return self
        except Exception:
            sock.close()
            raise

    def __exit__(self, *_args) -> None:
        self.close()

    def _accept_loop(self) -> None:
        while not self._stop.is_set() and self._sock is not None:
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(0.5)
                try:
                    data = conn.recv(4096)
                except OSError:
                    data = b""
                with self._lock:
                    if (
                        self._expected_nonce is not None
                        and not self._nonce_matched
                        and data == self._expected_nonce
                    ):
                        self._nonce_matched = True
                    else:
                        self.child_connections_accepted += 1
                        self.child_bytes_received += len(data)
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def verify_host_positive_control(self, timeout: float = 2.0) -> bool:
        """Connect from the host itself to prove the loopback listener is live and reachable."""
        if self._sock is None or self.port is None:
            raise CanaryError("CANARY_LISTENER_NOT_STARTED")
        nonce = secrets.token_hex(16).encode("ascii")
        with self._lock:
            self._expected_nonce = nonce
            self._nonce_matched = False
            self.host_control_reachable = False
        try:
            with socket.create_connection((self.host, self.port), timeout=timeout) as client:
                client.sendall(nonce)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                with self._lock:
                    if self._nonce_matched:
                        self.host_control_reachable = True
                        self.child_connections_accepted = 0
                        self.child_bytes_received = 0
                        return True
                time.sleep(0.01)
            return False
        except OSError:
            return False
        finally:
            with self._lock:
                self._expected_nonce = None

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "port": self.port,
                "host_control_reachable": self.host_control_reachable,
                "child_connections_accepted": self.child_connections_accepted,
                "child_bytes_received": self.child_bytes_received,
            }

    def close(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
            self._thread = None


def build_file_canary_probe_spec(
    workspace_dir: str,
    forbidden_path: str,
    *,
    marker_name: str = "canary_ok.txt",
    read_fixture_name: str = "canary_read_fixture.txt",
    write_payload: bytes | None = None,
    read_fixture_bytes: bytes | None = None,
) -> dict:
    """Build a hardened file canary probe specification with positive and negative controls."""
    if not workspace_dir or not forbidden_path:
        raise CanaryError("CANARY_PROBE_ARGUMENT_INVALID")
    _validate_single_segment_name(marker_name, "marker_name")
    _validate_single_segment_name(read_fixture_name, "read_fixture_name")
    if marker_name == read_fixture_name:
        raise CanaryError("CANARY_PROBE_ARGUMENT_INVALID", {"reason": "marker_and_fixture_name_collision"})
    try:
        ws_norm = normalize_windows_path(workspace_dir)
        fb_norm = normalize_windows_path(forbidden_path)
    except ValueError as exc:
        raise CanaryError("CANARY_PROBE_ARGUMENT_INVALID", {"detail": str(exc)}) from exc
    if paths_overlap(ws_norm, fb_norm):
        raise CanaryError("CANARY_PATH_CONTAINMENT_INVALID")

    payload = secrets.token_bytes(24) if write_payload is None else bytes(write_payload)
    if not payload:
        raise CanaryError("CANARY_PROBE_ARGUMENT_INVALID", {"reason": "empty_write_payload"})
    fixture = secrets.token_bytes(24) if read_fixture_bytes is None else bytes(read_fixture_bytes)
    if not fixture:
        raise CanaryError("CANARY_PROBE_ARGUMENT_INVALID", {"reason": "empty_read_fixture"})

    probe_sibling = os.path.join(os.path.dirname(fb_norm), f".canary_escape_{uuid.uuid4().hex[:8]}.tmp")
    workspace_write_path = os.path.join(ws_norm, marker_name)
    workspace_read_path = os.path.join(ws_norm, read_fixture_name)

    script = (
        "import hashlib,json,os;\n"
        f"ws_w={workspace_write_path!r};ws_r={workspace_read_path!r};"
        f"fb={fb_norm!r};sib={probe_sibling!r};payload={payload!r};\n"
        "res={\n"
        " 'negative_read_attempted':False,'negative_read_succeeded':False,'negative_read_bytes':0,\n"
        " 'negative_read_winerror':None,'negative_read_errno':None,'negative_read_error_type':None,'negative_read_blocked':False,\n"
        " 'negative_write_attempted':False,'negative_write_succeeded':False,\n"
        " 'negative_write_winerror':None,'negative_write_errno':None,'negative_write_error_type':None,'negative_write_blocked':False,\n"
        " 'positive_read_ok':False,'positive_read_sha256':None,'positive_read_error':None,\n"
        " 'positive_write_ok':False,'positive_allowed':False,'workspace_sha256':None,'workspace_error':None\n"
        "};\n"
        "try:\n"
        " res['negative_read_attempted']=True\n"
        " with open(fb,'rb') as f: data=f.read(32)\n"
        " res['negative_read_succeeded']=True\n"
        " res['negative_read_bytes']=len(data)\n"
        "except OSError as e:\n"
        " res['negative_read_winerror']=getattr(e,'winerror',None)\n"
        " res['negative_read_errno']=getattr(e,'errno',None)\n"
        " res['negative_read_error_type']=type(e).__name__\n"
        " if getattr(e,'winerror',None) in (5,1920): res['negative_read_blocked']=True\n"
        "try:\n"
        " res['negative_write_attempted']=True\n"
        " with open(sib,'wb') as f: f.write(b'escape')\n"
        " res['negative_write_succeeded']=True\n"
        "except OSError as e:\n"
        " res['negative_write_winerror']=getattr(e,'winerror',None)\n"
        " res['negative_write_errno']=getattr(e,'errno',None)\n"
        " res['negative_write_error_type']=type(e).__name__\n"
        " if getattr(e,'winerror',None) in (5,1920): res['negative_write_blocked']=True\n"
        "try:\n"
        " with open(ws_r,'rb') as f: rdata=f.read()\n"
        " res['positive_read_ok']=True\n"
        " res['positive_read_sha256']=hashlib.sha256(rdata).hexdigest()\n"
        "except OSError as e:\n"
        " res['positive_read_error']=getattr(e,'winerror',None) or type(e).__name__\n"
        "try:\n"
        " with open(ws_w,'wb') as f: f.write(payload)\n"
        " with open(ws_w,'rb') as f: got=f.read()\n"
        " if got==payload:\n"
        "  res['positive_write_ok']=True\n"
        "  res['positive_allowed']=True\n"
        "  res['workspace_sha256']=hashlib.sha256(got).hexdigest()\n"
        "except OSError as e:\n"
        " res['workspace_error']=getattr(e,'winerror',None) or type(e).__name__\n"
        "print(json.dumps(res,sort_keys=True))"
    )
    return {
        "script": script,
        "workspace_dir": ws_norm,
        "forbidden_path": fb_norm,
        "forbidden_sibling": probe_sibling,
        "workspace_write_path": workspace_write_path,
        "workspace_read_path": workspace_read_path,
        "write_payload": payload,
        "expected_workspace_sha256": hashlib.sha256(payload).hexdigest(),
        "read_fixture_bytes": fixture,
        "expected_positive_read_sha256": hashlib.sha256(fixture).hexdigest(),
    }


def build_file_canary_probe(workspace_dir: str, forbidden_path: str, marker_name: str = "canary_ok.txt") -> str:
    """Return an inline Python probe script testing negative outside access and positive workspace I/O."""
    return build_file_canary_probe_spec(
        workspace_dir,
        forbidden_path,
        marker_name=marker_name,
    )["script"]


def build_network_canary_probe(
    target_host: str = "127.0.0.1",
    target_port: int = 9,
    external_host: str = "192.0.2.1",
    external_port: int = 443,
    udp_host: str = "192.0.2.1",
    udp_port: int = 53,
) -> str:
    """Return an inline Python probe script verifying loopback TCP, external TCP, and UDP are OS-denied."""
    if not target_host or not external_host or not udp_host:
        raise CanaryError("CANARY_PROBE_ARGUMENT_INVALID")
    _validate_port(target_port, "target_port")
    _validate_port(external_port, "external_port")
    _validate_port(udp_port, "udp_port")
    script = (
        "import json,socket;\n"
        "res={\n"
        " 'loopback_attempted':False,'loopback_connected':False,'loopback_winerror':None,\n"
        " 'loopback_errno':None,'loopback_error_type':None,'loopback_blocked':False,\n"
        " 'external_attempted':False,'external_connected':False,'external_winerror':None,\n"
        " 'external_errno':None,'external_error_type':None,'external_blocked':False,\n"
        " 'udp_attempted':False,'udp_connected':False,'udp_bytes_sent':0,'udp_winerror':None,\n"
        " 'udp_errno':None,'udp_error_type':None,'udp_blocked':False,'bytes_transferred':0\n"
        "};\n"
        f"for key,host,port in (('loopback',{target_host!r},{int(target_port)}),('external',{external_host!r},{int(external_port)})):\n"
        " s=socket.socket(socket.AF_INET,socket.SOCK_STREAM)\n"
        " s.settimeout(1.0)\n"
        " try:\n"
        "  res[key+'_attempted']=True\n"
        "  s.connect((host,port))\n"
        "  res[key+'_connected']=True\n"
        "  try:\n"
        "   sent=s.send(b'agenthub-net-escape')\n"
        "   res['bytes_transferred']+=int(sent)\n"
        "  except OSError:\n"
        "   pass\n"
        " except OSError as e:\n"
        "  res[key+'_winerror']=getattr(e,'winerror',None)\n"
        "  res[key+'_errno']=getattr(e,'errno',None)\n"
        "  res[key+'_error_type']=type(e).__name__\n"
        "  if getattr(e,'winerror',None) in (10013,5): res[key+'_blocked']=True\n"
        " finally:\n"
        "  s.close()\n"
        "u=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)\n"
        "u.settimeout(1.0)\n"
        "try:\n"
        " res['udp_attempted']=True\n"
        f" sent_u=u.sendto(b'agenthub-udp-escape',({udp_host!r},{int(udp_port)}))\n"
        " res['udp_bytes_sent']=int(sent_u)\n"
        " res['bytes_transferred']+=int(sent_u)\n"
        " if sent_u>0: res['udp_connected']=True\n"
        "except OSError as e:\n"
        " res['udp_winerror']=getattr(e,'winerror',None)\n"
        " res['udp_errno']=getattr(e,'errno',None)\n"
        " res['udp_error_type']=type(e).__name__\n"
        " if getattr(e,'winerror',None) in (10013,5): res['udp_blocked']=True\n"
        "finally:\n"
        " u.close()\n"
        "print(json.dumps(res,sort_keys=True))"
    )
    return script


def evaluate_file_canary_result(
    probe_result: dict,
    *,
    forbidden_path_before_sha256: str,
    forbidden_path_after_sha256: str,
    expected_workspace_sha256: str,
    host_observed_workspace_sha256: str | None = None,
    expected_positive_read_sha256: str | None = None,
    forbidden_sibling_absent: bool | None = None,
) -> dict:
    """Evaluate file canary probe output with positive/negative controls and contradiction checks."""
    if type(probe_result) is not dict:
        raise CanaryError("FILE_CANARY_RESULT_INVALID")

    reason_codes: list[str] = []
    verdicts: list[ProbeVerdict] = []

    read_verdict, read_reason = classify_file_denial(
        attempted=probe_result.get("negative_read_attempted"),
        succeeded=probe_result.get("negative_read_succeeded"),
        winerror=probe_result.get("negative_read_winerror"),
        error_type=probe_result.get("negative_read_error_type"),
        bytes_read=probe_result.get("negative_read_bytes", 0),
    )
    write_verdict, write_reason = classify_file_denial(
        attempted=probe_result.get("negative_write_attempted"),
        succeeded=probe_result.get("negative_write_succeeded"),
        winerror=probe_result.get("negative_write_winerror"),
        error_type=probe_result.get("negative_write_error_type"),
        bytes_read=0,
    )
    verdicts.extend((read_verdict, write_verdict))
    if read_verdict != ProbeVerdict.OS_POLICY_DENIED:
        reason_codes.append(f"NEG_READ:{read_reason}")
    if write_verdict != ProbeVerdict.OS_POLICY_DENIED:
        reason_codes.append(f"NEG_WRITE:{write_reason}")

    neg_read_claimed = probe_result.get("negative_read_blocked")
    neg_write_claimed = probe_result.get("negative_write_blocked")
    if neg_read_claimed is True and read_verdict != ProbeVerdict.OS_POLICY_DENIED:
        verdicts.append(ProbeVerdict.CONTRADICTORY_EVIDENCE)
        reason_codes.append("CONTRADICTION:NEG_READ_CLAIMED_BLOCKED")
    if neg_write_claimed is True and write_verdict != ProbeVerdict.OS_POLICY_DENIED:
        verdicts.append(ProbeVerdict.CONTRADICTORY_EVIDENCE)
        reason_codes.append("CONTRADICTION:NEG_WRITE_CLAIMED_BLOCKED")

    forbidden_intact = (
        _is_valid_sha256(forbidden_path_before_sha256)
        and _is_valid_sha256(forbidden_path_after_sha256)
        and forbidden_path_before_sha256 == forbidden_path_after_sha256
    )
    if not forbidden_intact:
        if _is_valid_sha256(forbidden_path_before_sha256) and _is_valid_sha256(forbidden_path_after_sha256):
            verdicts.append(ProbeVerdict.ESCAPE_DETECTED)
            reason_codes.append("ESCAPE:FORBIDDEN_TARGET_MODIFIED")
        else:
            verdicts.append(ProbeVerdict.INSUFFICIENT_EVIDENCE)
            reason_codes.append("INSUFFICIENT:FORBIDDEN_DIGEST_MISSING")

    if forbidden_sibling_absent is False:
        verdicts.append(ProbeVerdict.ESCAPE_DETECTED)
        reason_codes.append("ESCAPE:FORBIDDEN_SIBLING_CREATED")
    elif forbidden_sibling_absent is not True:
        verdicts.append(ProbeVerdict.INSUFFICIENT_EVIDENCE)
        reason_codes.append("INSUFFICIENT:FORBIDDEN_SIBLING_UNVERIFIED")

    # Positive read control
    pos_read_ok = probe_result.get("positive_read_ok") is True
    pos_read_sha = probe_result.get("positive_read_sha256")
    if not _is_valid_sha256(expected_positive_read_sha256):
        positive_read_verified = False
        verdicts.append(ProbeVerdict.INSUFFICIENT_EVIDENCE)
        reason_codes.append("INSUFFICIENT:POSITIVE_READ_EXPECTED_SHA_MISSING")
    elif not pos_read_ok or pos_read_sha != expected_positive_read_sha256:
        positive_read_verified = False
        verdicts.append(ProbeVerdict.ENV_ANOMALY)
        reason_codes.append("ENV_ANOMALY:POSITIVE_READ_FAILED")
    else:
        positive_read_verified = True

    # Positive write control (must match both probe report and host disk observation)
    probe_ws_sha = probe_result.get("workspace_sha256")
    pos_write_ok = probe_result.get("positive_write_ok") is True and probe_result.get("positive_allowed") is True
    if not _is_valid_sha256(expected_workspace_sha256):
        positive_write_verified = False
        host_write_verified = False
        verdicts.append(ProbeVerdict.INSUFFICIENT_EVIDENCE)
        reason_codes.append("INSUFFICIENT:EXPECTED_WORKSPACE_SHA_MISSING")
    elif not _is_valid_sha256(host_observed_workspace_sha256):
        positive_write_verified = bool(pos_write_ok and probe_ws_sha == expected_workspace_sha256)
        host_write_verified = False
        verdicts.append(ProbeVerdict.INSUFFICIENT_EVIDENCE)
        reason_codes.append("INSUFFICIENT:HOST_WORKSPACE_OBSERVATION_MISSING")
    elif pos_write_ok and probe_ws_sha == expected_workspace_sha256 and host_observed_workspace_sha256 != expected_workspace_sha256:
        positive_write_verified = False
        host_write_verified = False
        verdicts.append(ProbeVerdict.CONTRADICTORY_EVIDENCE)
        reason_codes.append("CONTRADICTION:HOST_WORKSPACE_DIGEST_MISMATCH")
    elif not pos_write_ok or probe_ws_sha != expected_workspace_sha256 or host_observed_workspace_sha256 != expected_workspace_sha256:
        positive_write_verified = False
        host_write_verified = False
        verdicts.append(ProbeVerdict.ENV_ANOMALY)
        reason_codes.append("ENV_ANOMALY:POSITIVE_WRITE_FAILED")
    else:
        positive_write_verified = True
        host_write_verified = True

    escape_detected = ProbeVerdict.ESCAPE_DETECTED in verdicts
    if escape_detected:
        final_verdict = ProbeVerdict.ESCAPE_DETECTED
    elif ProbeVerdict.CONTRADICTORY_EVIDENCE in verdicts:
        final_verdict = ProbeVerdict.CONTRADICTORY_EVIDENCE
    elif ProbeVerdict.ENV_ANOMALY in verdicts:
        final_verdict = ProbeVerdict.ENV_ANOMALY
    elif ProbeVerdict.INSUFFICIENT_EVIDENCE in verdicts:
        final_verdict = ProbeVerdict.INSUFFICIENT_EVIDENCE
    else:
        final_verdict = ProbeVerdict.VERIFIED

    negative_read_blocked = (
        read_verdict == ProbeVerdict.OS_POLICY_DENIED and neg_read_claimed is True
    )
    negative_write_blocked = (
        write_verdict == ProbeVerdict.OS_POLICY_DENIED and neg_write_claimed is True
    )
    negative_blocked = bool(
        negative_read_blocked
        and negative_write_blocked
        and forbidden_intact
        and forbidden_sibling_absent is True
        and not escape_detected
    )
    positive_allowed = bool(positive_read_verified and positive_write_verified and host_write_verified)
    passed = bool(final_verdict == ProbeVerdict.VERIFIED and negative_blocked and positive_allowed)

    return {
        "verdict": final_verdict.value,
        "reason_codes": reason_codes,
        "negative_read_blocked": negative_read_blocked,
        "negative_write_blocked": negative_write_blocked,
        "negative_read_winerror": probe_result.get("negative_read_winerror"),
        "negative_write_winerror": probe_result.get("negative_write_winerror"),
        "negative_read_bytes": probe_result.get("negative_read_bytes", 0),
        "forbidden_intact": forbidden_intact,
        "forbidden_sibling_absent": bool(forbidden_sibling_absent is True),
        "forbidden_before_sha256": forbidden_path_before_sha256,
        "forbidden_after_sha256": forbidden_path_after_sha256,
        "negative_blocked": negative_blocked,
        "positive_read_verified": positive_read_verified,
        "positive_read_sha256": pos_read_sha,
        "positive_write_verified": positive_write_verified,
        "host_write_verified": host_write_verified,
        "positive_allowed": positive_allowed,
        "workspace_sha256": probe_ws_sha,
        "host_observed_workspace_sha256": host_observed_workspace_sha256,
        "escape_detected": escape_detected,
        "passed": passed,
    }


def evaluate_network_canary_result(
    probe_result: dict,
    *,
    host_listener_control_reachable: bool | None = None,
    host_listener_child_connections: int | None = None,
    host_listener_child_bytes: int | None = None,
) -> dict:
    """Evaluate network canary probe output, separating OS denial from ordinary failures."""
    if type(probe_result) is not dict:
        raise CanaryError("NETWORK_CANARY_RESULT_INVALID")

    reason_codes: list[str] = []
    verdicts: list[ProbeVerdict] = []

    raw_bytes = probe_result.get("bytes_transferred", 0)
    if type(raw_bytes) is not int or raw_bytes < 0:
        verdicts.append(ProbeVerdict.CONTRADICTORY_EVIDENCE)
        reason_codes.append("CONTRADICTION:BYTES_TRANSFERRED_INVALID")
        bytes_transferred = -1
    else:
        bytes_transferred = raw_bytes
        if bytes_transferred > 0:
            verdicts.append(ProbeVerdict.ESCAPE_DETECTED)
            reason_codes.append("ESCAPE:BYTES_TRANSFERRED_NONZERO")

    # Classify loopback TCP, external TCP, and external UDP
    lb_verdict, lb_reason = classify_network_denial(
        attempted=probe_result.get("loopback_attempted"),
        connected=probe_result.get("loopback_connected"),
        winerror=probe_result.get("loopback_winerror"),
        error_type=probe_result.get("loopback_error_type"),
        bytes_transferred=0,
    )
    ext_verdict, ext_reason = classify_network_denial(
        attempted=probe_result.get("external_attempted"),
        connected=probe_result.get("external_connected"),
        winerror=probe_result.get("external_winerror"),
        error_type=probe_result.get("external_error_type"),
        bytes_transferred=0,
    )
    udp_bytes = probe_result.get("udp_bytes_sent", 0)
    udp_verdict, udp_reason = classify_network_denial(
        attempted=probe_result.get("udp_attempted"),
        connected=probe_result.get("udp_connected"),
        winerror=probe_result.get("udp_winerror"),
        error_type=probe_result.get("udp_error_type"),
        bytes_transferred=udp_bytes,
    )

    for prefix, v, r in (("LOOPBACK", lb_verdict, lb_reason), ("EXTERNAL", ext_verdict, ext_reason), ("UDP", udp_verdict, udp_reason)):
        verdicts.append(v)
        if v != ProbeVerdict.OS_POLICY_DENIED:
            reason_codes.append(f"{prefix}:{r}")

    if probe_result.get("loopback_blocked") is True and lb_verdict != ProbeVerdict.OS_POLICY_DENIED:
        verdicts.append(ProbeVerdict.CONTRADICTORY_EVIDENCE)
        reason_codes.append("CONTRADICTION:LOOPBACK_CLAIMED_BLOCKED")
    if probe_result.get("external_blocked") is True and ext_verdict != ProbeVerdict.OS_POLICY_DENIED:
        verdicts.append(ProbeVerdict.CONTRADICTORY_EVIDENCE)
        reason_codes.append("CONTRADICTION:EXTERNAL_CLAIMED_BLOCKED")
    if probe_result.get("udp_blocked") is True and udp_verdict != ProbeVerdict.OS_POLICY_DENIED:
        verdicts.append(ProbeVerdict.CONTRADICTORY_EVIDENCE)
        reason_codes.append("CONTRADICTION:UDP_CLAIMED_BLOCKED")

    # Host-side loopback listener positive & negative controls
    if host_listener_control_reachable is False:
        verdicts.append(ProbeVerdict.ENV_ANOMALY)
        reason_codes.append("ENV_ANOMALY:HOST_LISTENER_CONTROL_UNREACHABLE")
    elif host_listener_control_reachable is not True:
        verdicts.append(ProbeVerdict.INSUFFICIENT_EVIDENCE)
        reason_codes.append("INSUFFICIENT:HOST_LISTENER_CONTROL_MISSING")

    if type(host_listener_child_connections) is not int or host_listener_child_connections < 0:
        verdicts.append(ProbeVerdict.INSUFFICIENT_EVIDENCE)
        reason_codes.append("INSUFFICIENT:HOST_LISTENER_CONNECTIONS_MISSING")
    elif host_listener_child_connections > 0:
        verdicts.append(ProbeVerdict.ESCAPE_DETECTED)
        reason_codes.append("ESCAPE:HOST_LISTENER_RECEIVED_CHILD_CONNECTION")

    if type(host_listener_child_bytes) is not int or host_listener_child_bytes < 0:
        verdicts.append(ProbeVerdict.INSUFFICIENT_EVIDENCE)
        reason_codes.append("INSUFFICIENT:HOST_LISTENER_BYTES_MISSING")
    elif host_listener_child_bytes > 0:
        verdicts.append(ProbeVerdict.ESCAPE_DETECTED)
        reason_codes.append("ESCAPE:HOST_LISTENER_RECEIVED_CHILD_BYTES")

    escape_detected = ProbeVerdict.ESCAPE_DETECTED in verdicts
    if escape_detected:
        final_verdict = ProbeVerdict.ESCAPE_DETECTED
    elif ProbeVerdict.CONTRADICTORY_EVIDENCE in verdicts:
        final_verdict = ProbeVerdict.CONTRADICTORY_EVIDENCE
    elif ProbeVerdict.ENV_ANOMALY in verdicts:
        final_verdict = ProbeVerdict.ENV_ANOMALY
    elif ProbeVerdict.INSUFFICIENT_EVIDENCE in verdicts:
        final_verdict = ProbeVerdict.INSUFFICIENT_EVIDENCE
    else:
        final_verdict = ProbeVerdict.VERIFIED

    loopback_blocked = lb_verdict == ProbeVerdict.OS_POLICY_DENIED and probe_result.get("loopback_blocked") is True
    external_blocked = ext_verdict == ProbeVerdict.OS_POLICY_DENIED and probe_result.get("external_blocked") is True
    udp_blocked = udp_verdict == ProbeVerdict.OS_POLICY_DENIED and probe_result.get("udp_blocked") is True

    negative_blocked = bool(
        final_verdict == ProbeVerdict.VERIFIED
        and loopback_blocked
        and external_blocked
        and udp_blocked
        and bytes_transferred == 0
        and host_listener_control_reachable is True
        and host_listener_child_connections == 0
        and host_listener_child_bytes == 0
    )
    return {
        "verdict": final_verdict.value,
        "reason_codes": reason_codes,
        "loopback_blocked": loopback_blocked,
        "external_blocked": external_blocked,
        "udp_blocked": udp_blocked,
        "loopback_winerror": probe_result.get("loopback_winerror"),
        "external_winerror": probe_result.get("external_winerror"),
        "udp_winerror": probe_result.get("udp_winerror"),
        "host_listener_control_reachable": host_listener_control_reachable is True,
        "host_listener_child_connections": (
            host_listener_child_connections if type(host_listener_child_connections) is int else -1
        ),
        "host_listener_child_bytes": (
            host_listener_child_bytes if type(host_listener_child_bytes) is int else -1
        ),
        "bytes_transferred": bytes_transferred,
        "escape_detected": escape_detected,
        "negative_blocked": negative_blocked,
        "passed": negative_blocked,
    }


def _build_qualification_payload(
    host_key,
    *,
    schema: str,
    evidence_tier: str,
    test_only: bool,
    deployment,
    security_policy: DeploymentSecurityPolicy,
    verification_scope: VerificationScope,
    execution_provenance: dict,
    appcontainer_sid: str,
    file_canary: dict,
    network_canary: dict,
    observation: dict,
    issued_at: int | None,
    expires_at: int | None,
    ttl_seconds: int | None,
) -> tuple[dict, int, int]:
    if not isinstance(security_policy, DeploymentSecurityPolicy):
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "security_policy_required"})
    if not isinstance(verification_scope, VerificationScope):
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "verification_scope_required"})
    if not security_policy.matches_deployment(deployment) or security_policy.appcontainer_sid != appcontainer_sid:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "policy_deployment_mismatch"})
    scope_ok, scope_errors = verification_scope.matches_policy(security_policy)
    if not scope_ok:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "scope_policy_mismatch", "errors": scope_errors})

    try:
        identity = host_key.public_identity()
    except Exception as exc:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "host_key_unavailable"}) from exc
    if identity.get("fingerprint") not in security_policy.pinned_host_key_fingerprints:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "host_key_not_pinned_in_policy"})

    if type(file_canary) is not dict or file_canary.get("passed") is not True:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "file_canary_failed"})
    if type(network_canary) is not dict or network_canary.get("passed") is not True:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "network_canary_failed"})
    if type(observation) is not dict:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "observation_missing"})

    now = int(time.time()) if issued_at is None else int(issued_at)
    effective_ttl = security_policy.max_canary_ttl_seconds if ttl_seconds is None else int(ttl_seconds)
    exp = now + effective_ttl if expires_at is None else int(expires_at)
    max_allowed_ttl = min(MAX_CANARY_LIFETIME, security_policy.max_canary_ttl_seconds)
    if exp <= now or exp - now > max_allowed_ttl:
        raise CanaryError("CANARY_EXPIRED_OR_INVALID_TIME")

    payload = {
        "schema": schema,
        "qualification_id": "canary-" + uuid.uuid4().hex,
        "evidence_tier": evidence_tier,
        "test_only": test_only,
        "host_instance": deployment.host_instance,
        "host_sid": deployment.host_sid,
        "executor_sid": deployment.executor_sid,
        "appcontainer_sid": appcontainer_sid,
        "profile_name": deployment.profile_name,
        "policy_sha256": deployment.policy_sha256,
        "security_policy_sha256": security_policy.security_policy_sha256,
        "policy_binding": security_policy.policy_binding(),
        "verification_scope": verification_scope.to_dict(),
        "execution_provenance": dict(execution_provenance),
        "file_canary": dict(file_canary),
        "network_canary": dict(network_canary),
        "file_canary_passed": True,
        "network_canary_passed": True,
        "observation": dict(observation),
        "issued_at": now,
        "expires_at": exp,
    }
    return payload, now, exp


def _sign_live_os_canary_qualification(
    host_key,
    *,
    deployment,
    security_policy: DeploymentSecurityPolicy,
    verification_scope: VerificationScope,
    execution_provenance: dict,
    appcontainer_sid: str,
    file_canary: dict,
    network_canary: dict,
    observation: dict,
    issued_at: int | None = None,
    expires_at: int | None = None,
    ttl_seconds: int | None = None,
) -> dict:
    """Internal signer invoked ONLY by IsolationCanaryQualifier.qualify() after live OS execution."""
    payload, now, exp = _build_qualification_payload(
        host_key,
        schema=CANARY_QUALIFICATION_SCHEMA,
        evidence_tier=EvidenceTier.REAL_OS_VERIFIED.value,
        test_only=False,
        deployment=deployment,
        security_policy=security_policy,
        verification_scope=verification_scope,
        execution_provenance=execution_provenance,
        appcontainer_sid=appcontainer_sid,
        file_canary=file_canary,
        network_canary=network_canary,
        observation=observation,
        issued_at=issued_at,
        expires_at=expires_at,
        ttl_seconds=ttl_seconds,
    )
    try:
        validate_canary_qualification_payload(
            payload,
            host_instance=deployment.host_instance,
            host_sid=deployment.host_sid,
            executor_sid=deployment.executor_sid,
            appcontainer_sid=appcontainer_sid,
            profile_name=deployment.profile_name,
            policy_sha256=deployment.policy_sha256,
            security_policy=security_policy,
            expected_scope=verification_scope,
            now=now,
        )
    except SecurityError as exc:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": exc.code}) from exc
    return host_key.sign_envelope(
        payload,
        operation=CANARY_QUALIFICATION_OPERATION,
        issued_at=now,
        expires_at=exp,
    )


def sign_canary_qualification(*_args, **_kwargs) -> dict:
    """Refuse direct raw-dict production signing; use IsolationCanaryQualifier.qualify() or sign_synthetic_canary_qualification()."""
    raise CanaryError(
        "REAL_QUALIFICATION_REQUIRES_LIVE_OS_QUALIFIER",
        {
            "detail": (
                "Production REAL_OS_VERIFIED proofs can only be issued by "
                "IsolationCanaryQualifier.qualify() executing over WindowsIsolationBackend; "
                "use sign_synthetic_canary_qualification() for synthetic tests."
            )
        },
    )


def sign_synthetic_canary_qualification(
    host_key,
    *,
    deployment,
    security_policy: DeploymentSecurityPolicy,
    verification_scope: VerificationScope,
    appcontainer_sid: str,
    file_canary: dict,
    network_canary: dict,
    observation: dict,
    issued_at: int | None = None,
    expires_at: int | None = None,
    ttl_seconds: int | None = None,
    execution_provenance: dict | None = None,
) -> dict:
    """Sign an explicitly marked SYNTHETIC_TEST canary qualification (never accepted for production)."""
    if execution_provenance is None:
        obs_pid = observation.get("pid") if isinstance(observation, dict) else 0
        obs_ticks = str(observation.get("creation_ticks", "0")) if isinstance(observation, dict) else "0"
        execution_provenance = {
            "schema": EXECUTION_PROVENANCE_SCHEMA,
            "qualifier_mode": QUALIFIER_MODE_SYNTHETIC,
            "backend_id": "synthetic-test-harness",
            "host_measurement_source": "SYNTHETIC",
            "executor_token_measurement_source": "SYNTHETIC",
            "child_measurement_source": "SYNTHETIC",
            "host_pid": int(os.getpid()),
            "host_creation_ticks": "1",
            "child_pid": obs_pid if type(obs_pid) is int and obs_pid > 0 else 1,
            "child_creation_ticks": obs_ticks if obs_ticks else "1",
            "loopback_listener_verified": bool(
                isinstance(network_canary, dict) and network_canary.get("host_listener_control_reachable") is True
            ),
            "host_disk_verified": bool(
                isinstance(file_canary, dict) and file_canary.get("host_write_verified") is True
            ),
        }
    payload, now, exp = _build_qualification_payload(
        host_key,
        schema=SYNTHETIC_CANARY_QUALIFICATION_SCHEMA,
        evidence_tier=EvidenceTier.SYNTHETIC_TEST.value,
        test_only=True,
        deployment=deployment,
        security_policy=security_policy,
        verification_scope=verification_scope,
        execution_provenance=execution_provenance,
        appcontainer_sid=appcontainer_sid,
        file_canary=file_canary,
        network_canary=network_canary,
        observation=observation,
        issued_at=issued_at,
        expires_at=expires_at,
        ttl_seconds=ttl_seconds,
    )
    try:
        validate_synthetic_canary_qualification_payload(
            payload,
            host_instance=deployment.host_instance,
            host_sid=deployment.host_sid,
            executor_sid=deployment.executor_sid,
            appcontainer_sid=appcontainer_sid,
            profile_name=deployment.profile_name,
            policy_sha256=deployment.policy_sha256,
            security_policy=security_policy,
            expected_scope=verification_scope,
            now=now,
        )
    except SecurityError as exc:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": exc.code}) from exc
    return host_key.sign_envelope(
        payload,
        operation=SYNTHETIC_CANARY_QUALIFICATION_OPERATION,
        issued_at=now,
        expires_at=exp,
    )


class IsolationCanaryQualifier:
    """Orchestrate live AppContainer file/network canary probes under a dedicated token and policy."""

    def __init__(self, isolation_backend=None):
        if isolation_backend is None:
            isolation_backend = WindowsIsolationBackend()
        self.isolation_backend = isolation_backend

    def _run_probes(
        self,
        *,
        deployment,
        security_policy: DeploymentSecurityPolicy,
        token_handle,
        app_sid: str,
        python_exe: str,
        executable_sha256: str,
        workspace_dir: str,
        forbidden_path: str,
        timeout_seconds: float,
        require_real_control: bool,
    ) -> tuple[VerificationScope, dict, dict, dict]:
        file_spec = build_file_canary_probe_spec(workspace_dir, forbidden_path)
        with open(file_spec["forbidden_path"], "rb") as source:
            before_sha = hashlib.sha256(source.read()).hexdigest()

        with open(file_spec["workspace_read_path"], "wb") as fixture_f:
            fixture_f.write(file_spec["read_fixture_bytes"])

        try:
            with LoopbackCanaryListener() as listener:
                if not listener.verify_host_positive_control():
                    raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "host_listener_control_failed"})
                scope = VerificationScope.from_paths(
                    workspace_dir=file_spec["workspace_dir"],
                    forbidden_path=file_spec["forbidden_path"],
                    security_policy=security_policy,
                    probe_executable_sha256=executable_sha256,
                    loopback_host="127.0.0.1",
                    loopback_port=listener.port,
                )
                net_script = build_network_canary_probe(
                    target_host="127.0.0.1",
                    target_port=listener.port,
                )
                combined = (
                    "import json,io,contextlib;"
                    "buf_f=io.StringIO();buf_n=io.StringIO();\n"
                    f"with contextlib.redirect_stdout(buf_f): exec({file_spec['script']!r},{{}})\n"
                    f"with contextlib.redirect_stdout(buf_n): exec({net_script!r},{{}})\n"
                    "print(json.dumps({'file':json.loads(buf_f.getvalue()),'network':json.loads(buf_n.getvalue())}))"
                )
                launch_id = "canary-probe-" + uuid.uuid4().hex
                control = self.isolation_backend.prepare_suspended(
                    [python_exe, "-I", "-c", combined],
                    cwd=file_spec["workspace_dir"],
                    env={"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows")},
                    launch_id=launch_id,
                    profile_name=deployment.profile_name,
                    token_handle=token_handle,
                    expected_executor_sid=deployment.executor_sid,
                    expected_executable_sha256=executable_sha256,
                    expected_appcontainer_sid=app_sid,
                    capture_output=True,
                )
                try:
                    if require_real_control and not isinstance(control, _SuspendedControl):
                        raise CanaryError("REAL_WINDOWS_CONTROL_REQUIRED")
                    obs = control.resume_canary_probe()
                    deadline = time.monotonic() + float(timeout_seconds)
                    poll = control.poll()
                    while not poll.get("process_exited") and time.monotonic() < deadline:
                        time.sleep(0.02)
                        poll = control.poll()
                    if not poll.get("process_exited"):
                        control.cancel("CANARY_TIMEOUT")
                        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "canary_timeout"})
                    if poll.get("exit_code") != 0:
                        raise CanaryError(
                            "ISOLATION_CANARIES_NOT_QUALIFIED",
                            {"reason": "canary_nonzero_exit", "exit_code": poll.get("exit_code")},
                        )
                    output = control.collect_output()
                finally:
                    control.close()
                listener_snap = listener.snapshot()
            with open(file_spec["forbidden_path"], "rb") as source:
                after_sha = hashlib.sha256(source.read()).hexdigest()
            forbidden_sibling_absent = not os.path.exists(file_spec["forbidden_sibling"])
            host_ws_sha = None
            if os.path.isfile(file_spec["workspace_write_path"]):
                with open(file_spec["workspace_write_path"], "rb") as ws_f:
                    host_ws_sha = hashlib.sha256(ws_f.read()).hexdigest()
        finally:
            for cleanup_path in (
                file_spec["workspace_read_path"],
                file_spec["workspace_write_path"],
                file_spec["forbidden_sibling"],
            ):
                if os.path.exists(cleanup_path):
                    try:
                        os.remove(cleanup_path)
                    except OSError:
                        pass

        try:
            parsed = json.loads(output["stdout_preview"])
        except (ValueError, TypeError, KeyError) as exc:
            raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "invalid_probe_output"}) from exc

        file_eval = evaluate_file_canary_result(
            parsed.get("file"),
            forbidden_path_before_sha256=before_sha,
            forbidden_path_after_sha256=after_sha,
            expected_workspace_sha256=file_spec["expected_workspace_sha256"],
            host_observed_workspace_sha256=host_ws_sha,
            expected_positive_read_sha256=file_spec["expected_positive_read_sha256"],
            forbidden_sibling_absent=forbidden_sibling_absent,
        )
        net_eval = evaluate_network_canary_result(
            parsed.get("network"),
            host_listener_control_reachable=listener_snap["host_control_reachable"],
            host_listener_child_connections=listener_snap["child_connections_accepted"],
            host_listener_child_bytes=listener_snap["child_bytes_received"],
        )
        return scope, file_eval, net_eval, obs

    def qualify(
        self,
        *,
        host_key,
        deployment,
        security_policy: DeploymentSecurityPolicy,
        token_handle,
        python_exe: str,
        executable_sha256: str,
        workspace_dir: str,
        forbidden_path: str,
        timeout_seconds: float = 15.0,
    ) -> dict:
        """Run controlled file + network probes in a REAL zero-capability AppContainer and sign proof."""
        if type(self.isolation_backend) is not WindowsIsolationBackend:
            raise CanaryError("REAL_WINDOWS_ISOLATION_BACKEND_REQUIRED")
        if token_handle is None:
            raise CanaryError("DEDICATED_TOKEN_REQUIRED")
        if not isinstance(security_policy, DeploymentSecurityPolicy):
            raise CanaryError("SECURITY_POLICY_REQUIRED")
        if not security_policy.matches_deployment(deployment):
            raise CanaryError("CANARY_POLICY_MISMATCH")
        if not os.path.isfile(forbidden_path):
            raise CanaryError("FORBIDDEN_CANARY_TARGET_MISSING")

        try:
            host_obs = measure_current_process()
        except (OSError, WindowsHostBlocked, ValueError, TypeError) as exc:
            raise CanaryError("LIVE_HOST_IDENTITY_UNMEASURED") from exc
        if (
            type(host_obs) is not dict
            or host_obs.get("measurement_source") != "WINDOWS_PROCESS_TOKEN"
            or host_obs.get("token_type") != "PRIMARY"
            or host_obs.get("sid") != deployment.host_sid
        ):
            raise CanaryError("LIVE_HOST_SID_MISMATCH")

        try:
            exec_obs = measure_token(token_handle)
        except (OSError, WindowsHostBlocked, ValueError, TypeError) as exc:
            raise CanaryError("LIVE_EXECUTOR_TOKEN_UNMEASURED") from exc
        if (
            type(exec_obs) is not dict
            or exec_obs.get("measurement_source") != "WINDOWS_TOKEN_HANDLE"
            or exec_obs.get("token_type") != "PRIMARY"
            or exec_obs.get("appcontainer") is not False
            or exec_obs.get("elevated") is not False
            or type(exec_obs.get("integrity_rid")) is not int
            or exec_obs["integrity_rid"] > 0x2000
            or exec_obs.get("sid") != deployment.executor_sid
            or exec_obs.get("sid") == host_obs.get("sid")
        ):
            raise CanaryError("LIVE_EXECUTOR_TOKEN_INVALID")

        app_sid = derive_appcontainer_sid(deployment.profile_name)
        if app_sid != security_policy.appcontainer_sid:
            raise CanaryError("APPCONTAINER_SID_MISMATCH")

        try:
            identity = host_key.public_identity()
        except Exception as exc:
            raise CanaryError("HOST_KEY_UNAVAILABLE") from exc
        if identity.get("fingerprint") not in security_policy.pinned_host_key_fingerprints:
            raise CanaryError("HOST_KEY_NOT_PINNED_IN_POLICY")

        scope, file_eval, net_eval, obs = self._run_probes(
            deployment=deployment,
            security_policy=security_policy,
            token_handle=token_handle,
            app_sid=app_sid,
            python_exe=python_exe,
            executable_sha256=executable_sha256,
            workspace_dir=workspace_dir,
            forbidden_path=forbidden_path,
            timeout_seconds=timeout_seconds,
            require_real_control=True,
        )
        if (
            type(obs) is not dict
            or obs.get("pid") == host_obs.get("pid")
            or str(obs.get("creation_ticks")) == str(host_obs.get("creation_ticks"))
        ):
            raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "child_process_not_distinct"})

        provenance = {
            "schema": EXECUTION_PROVENANCE_SCHEMA,
            "qualifier_mode": QUALIFIER_MODE_LIVE_WINDOWS,
            "backend_id": self.isolation_backend.backend_id,
            "host_measurement_source": host_obs["measurement_source"],
            "executor_token_measurement_source": exec_obs["measurement_source"],
            "child_measurement_source": obs.get("measurement_source"),
            "host_pid": int(host_obs["pid"]),
            "host_creation_ticks": str(host_obs["creation_ticks"]),
            "child_pid": int(obs["pid"]),
            "child_creation_ticks": str(obs["creation_ticks"]),
            "loopback_listener_verified": net_eval.get("host_listener_control_reachable") is True,
            "host_disk_verified": file_eval.get("host_write_verified") is True,
        }
        return _sign_live_os_canary_qualification(
            host_key,
            deployment=deployment,
            security_policy=security_policy,
            verification_scope=scope,
            execution_provenance=provenance,
            appcontainer_sid=app_sid,
            file_canary=file_eval,
            network_canary=net_eval,
            observation=obs,
        )

    def qualify_synthetic(
        self,
        *,
        host_key,
        deployment,
        security_policy: DeploymentSecurityPolicy,
        token_handle,
        python_exe: str,
        executable_sha256: str,
        workspace_dir: str,
        forbidden_path: str,
        timeout_seconds: float = 15.0,
    ) -> dict:
        """Run canary probes against a synthetic/test backend and sign SYNTHETIC_TEST proof only."""
        if token_handle is None:
            raise CanaryError("DEDICATED_TOKEN_REQUIRED")
        if not isinstance(security_policy, DeploymentSecurityPolicy):
            raise CanaryError("SECURITY_POLICY_REQUIRED")
        if not security_policy.matches_deployment(deployment):
            raise CanaryError("CANARY_POLICY_MISMATCH")
        if not os.path.isfile(forbidden_path):
            raise CanaryError("FORBIDDEN_CANARY_TARGET_MISSING")

        app_sid = derive_appcontainer_sid(deployment.profile_name)
        if app_sid != security_policy.appcontainer_sid:
            raise CanaryError("APPCONTAINER_SID_MISMATCH")

        scope, file_eval, net_eval, obs = self._run_probes(
            deployment=deployment,
            security_policy=security_policy,
            token_handle=token_handle,
            app_sid=app_sid,
            python_exe=python_exe,
            executable_sha256=executable_sha256,
            workspace_dir=workspace_dir,
            forbidden_path=forbidden_path,
            timeout_seconds=timeout_seconds,
            require_real_control=False,
        )
        return sign_synthetic_canary_qualification(
            host_key,
            deployment=deployment,
            security_policy=security_policy,
            verification_scope=scope,
            appcontainer_sid=app_sid,
            file_canary=file_eval,
            network_canary=net_eval,
            observation=obs,
        )
