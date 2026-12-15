# -*- coding: utf-8 -*-
"""One async-job MCP adapter shared by both entries.

The Controller entry (``agenthub_job_*``) and the lightweight Worker entry
(``ah_job_*``) call the *same* service methods and therefore return the same
status, reason codes, unit states and usage.  The only difference is that the
Controller keeps the legacy deterministic N02 ``task_id`` submit shape.

Host environment (trusted, set by whoever starts the MCP process):

``AGENTHUB_N02_CONFIG``      absolute path to the N02 config
``AGENTHUB_JOB_MODE``        ``local`` (legacy only) or ``queued`` (async)
``AGENTHUB_JOB_CALLER``      caller identity
``AGENTHUB_JOB_ROLE``        ``LEADER`` / ``WORKER`` / ``SUPERVISOR``
``AGENTHUB_JOB_SESSION``     optional stable session id
``AGENTHUB_JOB_PARENT``      optional parent job bound to this process
``AGENTHUB_ASYNC_EXECUTION`` ``synthetic`` enables the synthetic tier
``AGENTHUB_ONLINE_ADMISSION`` optional ``module:function`` authority adapter
"""

from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path

OPS = ("submit", "status", "list", "collect", "verify", "cancel",
       "reconcile", "rework", "disconnect")

_DESCRIPTIONS = {
    "submit": "Durably enqueue one async Agent job; returns before execution and is idempotent.",
    "status": "Read the durable job, unit, launch, cancellation and reconcile state.",
    "list": "List durable async jobs in this project, including jobs from earlier sessions.",
    "collect": "Return hash-verified artifacts of a COMPLETED job.",
    "verify": "Independently recompute artifacts, plan fingerprint and ledger projection.",
    "cancel": "Record a real cancellation intent; terminal CANCELLED needs termination evidence.",
    "reconcile": "Fence an expired supervisor lease and return a HELD receipt; never replay.",
    "rework": "Create a brand-new job that references a terminal job; old artifacts are never reused.",
    "disconnect": "Record a session detach; execution continues and the job stays queryable.",
}


def definitions(prefix: str = "ah_job_", *, include_legacy: bool = False) -> list[dict]:
    tools = []
    for op in OPS:
        if op == "submit":
            properties = {"job": {"type": "object",
                                  "description": "agenthub.async-job/1 submission"}}
            required = ["job"]
            one_of = None
            if include_legacy:
                properties["task_id"] = {
                    "type": "string",
                    "description": "legacy deterministic N02 task id (Controller only)",
                }
                required = []
                one_of = [{"required": ["task_id"]}, {"required": ["job"]}]
        elif op == "list":
            properties = {
                "project_id": {"type": "string"},
                "state": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            }
            required = []
            one_of = None
        elif op == "rework":
            properties = {"job_id": {"type": "string"}, "job": {"type": "object"}}
            required = ["job_id", "job"]
            one_of = None
        elif op == "cancel":
            properties = {"job_id": {"type": "string"}, "reason": {"type": "string"}}
            required = ["job_id"]
            one_of = None
        elif op == "reconcile":
            properties = {"job_id": {"type": "string"}, "note": {"type": "string"}}
            required = ["job_id"]
            one_of = None
        elif op == "disconnect":
            properties = {"job_id": {"type": "string"},
                          "session_id": {"type": "string"},
                          "reason": {"type": "string"}}
            required = ["job_id"]
            one_of = None
        else:
            properties = {"job_id": {"type": "string"}}
            required = ["job_id"]
            one_of = None
        schema = {"type": "object", "properties": properties,
                  "additionalProperties": False}
        if required:
            schema["required"] = required
        if one_of:
            schema["oneOf"] = one_of
        tools.append({"name": prefix + op,
                      "description": _DESCRIPTIONS[op],
                      "inputSchema": schema})
    return tools


def _error(code: str, message: str, *, status="REFUSED", blockers=None) -> dict:
    return {"ok": False, "status": status, "reason_code": code,
            "message": message, "blockers": sorted(set(blockers or [])),
            "model_requests": 0, "provider_requests": 0}


def _env_role(default_role: str) -> str:
    return str(os.environ.get("AGENTHUB_JOB_ROLE") or default_role).upper()


def _load_config(path: str):
    from src.n02 import config
    root = str(os.environ.get("AGENTHUB_JOB_DATA_ROOT") or "")
    if root:
        if not Path(root).is_absolute():
            raise ValueError("AGENTHUB_JOB_DATA_ROOT must be absolute")
        config.data_root = lambda: Path(root)
    cfg = config.load(Path(path))
    if not cfg.ledger.is_file():
        raise FileNotFoundError("NO_LEDGER")
    return cfg


def _open_store(cfg, *, read_only: bool):
    from src.n02 import store
    return store.TaskStore(cfg.ledger, read_only=read_only)


def _legacy_runtime(cfg, db, caller):
    from agenthub_orchestration.jobs import Runtime
    return Runtime(cfg, db, caller)


def call(name: str, args: dict, *, prefix: str, default_role: str,
         allow_legacy: bool) -> dict:
    args = args if isinstance(args, dict) else {}
    if not isinstance(name, str) or not name.startswith(prefix):
        return _error("TOOL_UNKNOWN", "unknown async job tool")
    op = name[len(prefix):]
    if op not in OPS:
        return _error("TOOL_UNKNOWN", "unknown async job operation %r" % op)

    mode = os.environ.get("AGENTHUB_JOB_MODE")
    path = str(os.environ.get("AGENTHUB_N02_CONFIG") or "")
    if not path or not Path(path).is_absolute():
        return _error("HOST_DISABLED", "AGENTHUB_N02_CONFIG must be an absolute path")
    caller = os.environ.get("AGENTHUB_JOB_CALLER") or "unknown"
    role = _env_role(default_role)
    session_id = os.environ.get("AGENTHUB_JOB_SESSION") or None
    parent = os.environ.get("AGENTHUB_JOB_PARENT") or None

    if op == "submit" and "task_id" in args and allow_legacy:
        if set(args) != {"task_id"}:
            return _error("INPUT_INVALID", "legacy submit accepts only task_id")
        if mode not in ("local", "queued"):
            return _error("HOST_DISABLED", "legacy job mode is unset")
        from agenthub_workers.ids import require_id
        try:
            require_id(args["task_id"], "task_id")
        except ValueError as exc:
            return _error("INPUT_INVALID", str(exc))
        try:
            cfg = _load_config(path)
            with closing(_open_store(cfg, read_only=False)) as db:
                runtime = _legacy_runtime(cfg, db, caller)
                return runtime.submit(args["task_id"], inline=mode == "local")
        except FileNotFoundError:
            return _error("NO_LEDGER", "N02 ledger is missing")
        except Exception as exc:
            return _error(getattr(exc, "code", "JOB_UNAVAILABLE"), str(exc)[:300])

    if mode != "queued":
        return _error("ASYNC_REQUIRES_QUEUED_MODE",
                      "async jobs require AGENTHUB_JOB_MODE=queued")

    allowed_keys = {
        "submit": {"job"},
        "status": {"job_id"},
        "list": {"project_id", "state", "limit"},
        "collect": {"job_id"},
        "verify": {"job_id"},
        "cancel": {"job_id", "reason"},
        "reconcile": {"job_id", "note"},
        "rework": {"job_id", "job"},
        "disconnect": {"job_id", "session_id", "reason"},
    }[op]
    unknown = sorted(set(args) - allowed_keys)
    if unknown:
        return _error("INPUT_INVALID", "unknown arguments: %s" % unknown)

    read_only = op in ("status", "list", "collect", "verify")
    try:
        cfg = _load_config(path)
    except FileNotFoundError:
        return _error("NO_LEDGER", "N02 ledger is missing")
    except Exception as exc:
        return _error(getattr(exc, "code", "CONFIG_INVALID"), str(exc)[:300])

    from agenthub_orchestration.async_jobs import AsyncJobError, AsyncJobService
    from src.n02.store import StoreError
    from src.n02 import protocol

    job_id = args.get("job_id")
    if op != "submit" and job_id is not None:
        try:
            from agenthub_workers.ids import require_id
            protocol_id = require_id(job_id, "job_id")
        except ValueError as exc:
            return _error("INPUT_INVALID", str(exc))
        job_id = protocol_id

    try:
        with closing(_open_store(cfg, read_only=read_only)) as db:
            service = AsyncJobService(cfg, db, caller, role=role,
                                      session_id=session_id,
                                      parent_job_id=parent)
            if op == "submit":
                return service.submit(args.get("job") or {})
            if op == "list":
                return service.list(project_id=args.get("project_id"),
                                    state=args.get("state"),
                                    limit=int(args.get("limit", 50)))
            if op == "cancel":
                return service.cancel(job_id, reason=args.get("reason") or "LEADER_CANCELLED")
            if op == "reconcile":
                return service.reconcile(job_id, note=args.get("note") or "")
            if op == "rework":
                return service.rework(job_id, args.get("job") or {})
            if op == "disconnect":
                return service.disconnect(job_id,
                                          session_id=args.get("session_id") or session_id,
                                          reason=args.get("reason") or "SESSION_DISCONNECTED")
            try:
                if op == "status":
                    return service.status(job_id)
                if op == "collect":
                    return service.collect(job_id)
                if op == "verify":
                    return service.verify(job_id)
            except AsyncJobError as exc:
                if exc.code not in ("NOT_ASYNC_JOB",) or not allow_legacy:
                    raise
            # Legacy deterministic N02 job: same Controller ledger, old path.
            if allow_legacy:
                runtime = _legacy_runtime(cfg, db, caller)
                return runtime.operation(op, job_id)
            raise AsyncJobError("JOB_NOT_FOUND", "no such async job")
    except AsyncJobError as exc:
        return exc.payload()
    except StoreError as exc:
        if exc.code == "NOT_FOUND" and allow_legacy and op in ("status", "collect", "verify"):
            try:
                with closing(_open_store(cfg, read_only=False)) as db:
                    return _legacy_runtime(cfg, db, caller).operation(op, job_id)
            except Exception as inner:
                return _error(getattr(inner, "code", "JOB_UNAVAILABLE"), str(inner)[:300])
        return _error(exc.code, exc.message[:300], status="REFUSED")
    except Exception as exc:
        return _error(getattr(exc, "code", "JOB_UNAVAILABLE"), str(exc)[:300])