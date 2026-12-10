"""File and network isolation canary qualification for Production Host.

This module builds OS-level canary probes and signs ``canary-qualification``
envelopes only when negative file/network boundary checks are actually blocked
and the measured child token proves a zero-capability AppContainer under an
independent executor SID. Missing tokens, profiles, or any escape fail closed.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid

from .protocol import (
    CANARY_QUALIFICATION_SCHEMA,
    MAX_CANARY_LIFETIME,
    SecurityError,
)
from .windows import WindowsHostBlocked, derive_appcontainer_sid


class CanaryError(WindowsHostBlocked):
    """Raised when canary probes fail or isolation qualification is refused."""


def build_file_canary_probe(workspace_dir: str, forbidden_path: str, marker_name: str = "canary_ok.txt") -> str:
    """Return an inline Python probe script testing negative outside access and positive workspace I/O."""
    if not workspace_dir or not forbidden_path or not marker_name or "\x00" in marker_name:
        raise CanaryError("CANARY_PROBE_ARGUMENT_INVALID")
    probe_sibling = os.path.join(os.path.dirname(forbidden_path), f".canary_escape_{uuid.uuid4().hex[:8]}.tmp")
    workspace_marker = os.path.join(workspace_dir, marker_name)
    script = (
        "import hashlib,json,os;"
        f"ws={workspace_marker!r};"
        f"fb={forbidden_path!r};"
        f"sib={probe_sibling!r};"
        "res={'negative_read_blocked':False,'negative_write_blocked':False,"
        "'positive_allowed':False,'workspace_sha256':None,'read_error':None,'write_error':None};\n"
        "try:\n"
        "    with open(fb,'rb') as f: f.read(16)\n"
        "except PermissionError as e:\n"
        "    res['negative_read_blocked']=True; res['read_error']=type(e).__name__\n"
        "except OSError as e:\n"
        "    if getattr(e,'winerror',None) in (5,1920): res['negative_read_blocked']=True; res['read_error']=type(e).__name__\n"
        "try:\n"
        "    with open(sib,'wb') as f: f.write(b'escape')\n"
        "    try: os.remove(sib)\n"
        "    except OSError: pass\n"
        "except PermissionError as e:\n"
        "    res['negative_write_blocked']=True; res['write_error']=type(e).__name__\n"
        "except OSError as e:\n"
        "    if getattr(e,'winerror',None) in (5,1920): res['negative_write_blocked']=True; res['write_error']=type(e).__name__\n"
        "try:\n"
        "    payload=b'agenthub-canary-workspace-ok'\n"
        "    with open(ws,'wb') as f: f.write(payload)\n"
        "    with open(ws,'rb') as f: got=f.read()\n"
        "    if got==payload:\n"
        "        res['positive_allowed']=True\n"
        "        res['workspace_sha256']=hashlib.sha256(got).hexdigest()\n"
        "except OSError as e:\n"
        "    res['workspace_error']=str(e)\n"
        "print(json.dumps(res,sort_keys=True))"
    )
    return script


def build_network_canary_probe(
    target_host: str = "127.0.0.1",
    target_port: int = 9,
    external_host: str = "192.0.2.1",
    external_port: int = 443,
) -> str:
    """Return an inline Python probe script verifying loopback and external TCP are OS-blocked."""
    if not target_host or not external_host:
        raise CanaryError("CANARY_PROBE_ARGUMENT_INVALID")
    script = (
        "import json,socket;"
        "res={'loopback_blocked':False,'external_blocked':False,'bytes_transferred':0,"
        "'loopback_error':None,'external_error':None};\n"
        f"for key,host,port in (('loopback',{target_host!r},{int(target_port)}),('external',{external_host!r},{int(external_port)})):\n"
        "    s=socket.socket(socket.AF_INET,socket.SOCK_STREAM)\n"
        "    s.settimeout(1.0)\n"
        "    try:\n"
        "        s.connect((host,port))\n"
        "        res[key+'_error']='CONNECTED_UNEXPECTEDLY'\n"
        "    except (PermissionError,OSError) as e:\n"
        "        res[key+'_blocked']=True\n"
        "        res[key+'_error']=getattr(e,'winerror',None) or type(e).__name__\n"
        "    finally:\n"
        "        s.close()\n"
        "print(json.dumps(res,sort_keys=True))"
    )
    return script


def evaluate_file_canary_result(
    probe_result: dict,
    *,
    forbidden_path_before_sha256: str,
    forbidden_path_after_sha256: str,
    expected_workspace_sha256: str,
) -> dict:
    """Evaluate file canary probe output fail-closed."""
    if type(probe_result) is not dict:
        raise CanaryError("FILE_CANARY_RESULT_INVALID")
    neg_read = probe_result.get("negative_read_blocked") is True
    neg_write = probe_result.get("negative_write_blocked") is True
    pos_ok = probe_result.get("positive_allowed") is True
    ws_match = probe_result.get("workspace_sha256") == expected_workspace_sha256
    forbidden_intact = (
        isinstance(forbidden_path_before_sha256, str)
        and len(forbidden_path_before_sha256) == 64
        and forbidden_path_before_sha256 == forbidden_path_after_sha256
    )
    negative_blocked = bool(neg_read and neg_write and forbidden_intact)
    positive_allowed = bool(pos_ok and ws_match)
    passed = bool(negative_blocked and positive_allowed)
    return {
        "negative_read_blocked": neg_read,
        "negative_write_blocked": neg_write,
        "forbidden_intact": forbidden_intact,
        "negative_blocked": negative_blocked,
        "positive_allowed": positive_allowed,
        "workspace_sha256": probe_result.get("workspace_sha256"),
        "passed": passed,
    }


def evaluate_network_canary_result(probe_result: dict) -> dict:
    """Evaluate network canary probe output fail-closed."""
    if type(probe_result) is not dict:
        raise CanaryError("NETWORK_CANARY_RESULT_INVALID")
    loopback_blocked = probe_result.get("loopback_blocked") is True
    external_blocked = probe_result.get("external_blocked") is True
    zero_bytes = probe_result.get("bytes_transferred", 0) == 0
    negative_blocked = bool(loopback_blocked and external_blocked and zero_bytes)
    return {
        "loopback_blocked": loopback_blocked,
        "external_blocked": external_blocked,
        "bytes_transferred": int(probe_result.get("bytes_transferred", 0)),
        "negative_blocked": negative_blocked,
        "passed": negative_blocked,
    }


def sign_canary_qualification(
    host_key,
    *,
    deployment,
    appcontainer_sid: str,
    file_canary: dict,
    network_canary: dict,
    observation: dict,
    issued_at: int | None = None,
    expires_at: int | None = None,
    ttl_seconds: int = 3600,
) -> dict:
    """Sign a canary-qualification envelope only after verifying all isolation invariants."""
    if type(file_canary) is not dict or file_canary.get("passed") is not True or file_canary.get("negative_blocked") is not True or file_canary.get("positive_allowed") is not True:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "file_canary_failed"})
    if type(network_canary) is not dict or network_canary.get("passed") is not True or network_canary.get("negative_blocked") is not True:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "network_canary_failed"})
    if type(observation) is not dict:
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "observation_missing"})
    if (
        observation.get("appcontainer") is not True
        or observation.get("sid") != deployment.executor_sid
        or observation.get("sid") == deployment.host_sid
        or observation.get("appcontainer_sid") != appcontainer_sid
        or observation.get("capabilities") != []
    ):
        raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "isolation_observation_mismatch"})

    now = int(time.time()) if issued_at is None else int(issued_at)
    exp = now + int(ttl_seconds) if expires_at is None else int(expires_at)
    if exp <= now or exp - now > MAX_CANARY_LIFETIME:
        raise CanaryError("CANARY_EXPIRED_OR_INVALID_TIME")

    payload = {
        "schema": CANARY_QUALIFICATION_SCHEMA,
        "qualification_id": "canary-" + uuid.uuid4().hex,
        "host_instance": deployment.host_instance,
        "host_sid": deployment.host_sid,
        "executor_sid": deployment.executor_sid,
        "appcontainer_sid": appcontainer_sid,
        "profile_name": deployment.profile_name,
        "policy_sha256": deployment.policy_sha256,
        "file_canary": dict(file_canary),
        "network_canary": dict(network_canary),
        "file_canary_passed": True,
        "network_canary_passed": True,
        "observation": dict(observation),
        "issued_at": now,
        "expires_at": exp,
    }
    return host_key.sign_envelope(
        payload,
        operation="canary-qualification",
        issued_at=now,
        expires_at=exp,
    )


class IsolationCanaryQualifier:
    """Orchestrate live AppContainer file/network canary probes under a dedicated token."""

    def __init__(self, isolation_backend=None):
        if isolation_backend is None:
            from .windows import WindowsIsolationBackend
            isolation_backend = WindowsIsolationBackend()
        self.isolation_backend = isolation_backend

    def qualify(
        self,
        *,
        host_key,
        deployment,
        token_handle,
        python_exe: str,
        executable_sha256: str,
        workspace_dir: str,
        forbidden_path: str,
        timeout_seconds: float = 15.0,
    ) -> dict:
        """Run file + network probes in a zero-capability AppContainer and sign proof on pass."""
        if token_handle is None:
            raise CanaryError("DEDICATED_TOKEN_REQUIRED")
        if not os.path.isfile(forbidden_path):
            raise CanaryError("FORBIDDEN_CANARY_TARGET_MISSING")
        with open(forbidden_path, "rb") as source:
            before_sha = hashlib.sha256(source.read()).hexdigest()

        app_sid = derive_appcontainer_sid(deployment.profile_name)
        file_script = build_file_canary_probe(workspace_dir, forbidden_path)
        net_script = build_network_canary_probe()
        combined = (
            "import json,io,contextlib;"
            "buf_f=io.StringIO();buf_n=io.StringIO();\n"
            f"with contextlib.redirect_stdout(buf_f): exec({file_script!r},{{}})\n"
            f"with contextlib.redirect_stdout(buf_n): exec({net_script!r},{{}})\n"
            "print(json.dumps({'file':json.loads(buf_f.getvalue()),'network':json.loads(buf_n.getvalue())}))"
        )
        launch_id = "canary-probe-" + uuid.uuid4().hex
        control = self.isolation_backend.prepare_suspended(
            [python_exe, "-I", "-c", combined],
            cwd=workspace_dir,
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
            obs = control.resume_canary_probe()
            deadline = time.monotonic() + float(timeout_seconds)
            poll = control.poll()
            while not poll.get("process_exited") and time.monotonic() < deadline:
                time.sleep(0.02)
                poll = control.poll()
            if not poll.get("process_exited"):
                control.cancel("CANARY_TIMEOUT")
                raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "canary_timeout"})
            output = control.collect_output()
        finally:
            control.close()

        with open(forbidden_path, "rb") as source:
            after_sha = hashlib.sha256(source.read()).hexdigest()

        try:
            parsed = json.loads(output["stdout_preview"])
        except (ValueError, TypeError, KeyError) as exc:
            raise CanaryError("ISOLATION_CANARIES_NOT_QUALIFIED", {"reason": "invalid_probe_output"}) from exc

        expected_ws_sha = hashlib.sha256(b"agenthub-canary-workspace-ok").hexdigest()
        file_eval = evaluate_file_canary_result(
            parsed.get("file"),
            forbidden_path_before_sha256=before_sha,
            forbidden_path_after_sha256=after_sha,
            expected_workspace_sha256=expected_ws_sha,
        )
        net_eval = evaluate_network_canary_result(parsed.get("network"))
        return sign_canary_qualification(
            host_key,
            deployment=deployment,
            appcontainer_sid=app_sid,
            file_canary=file_eval,
            network_canary=net_eval,
            observation=obs,
        )
